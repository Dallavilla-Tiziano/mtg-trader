"""Morning digest: the day's best ideas, the Zero order countdown and shop alerts, as
short text. Sent to Telegram after the daily scan when TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID are set (GitHub secrets); otherwise only shown on the Settings page."""
from __future__ import annotations

import datetime as dt
import json
import os
import urllib.parse
import urllib.request

from sqlalchemy import desc, func, select

from . import db, settings as settings_mod

APP_URL = os.environ.get("APP_URL", "https://mtg-trader-gray.vercel.app")


def _version(r) -> str:
    if r.condition == "-":
        return "sealed" + (f", {r.language}" if r.language and r.language != "-" else "")
    return f"{r.condition}, {r.language}" + (", foil" if r.foil == "foil" else "")


def idea_value(r) -> float:
    """Expected profit (profit x chance of selling); half the profit when the chance is unknown."""
    if r.exp_profit is not None:
        return r.exp_profit
    return (r.profit or 0) * 0.5


def pick_ideas(rows, budget: float, n: int, min_chance: float = 0.0):
    """Best confident buy ideas by expected profit that fit in the cash budget."""
    out, cash = [], 0.0
    for r in sorted(rows, key=lambda r: -idea_value(r)):
        if r.confidence not in ("high", "medium") or r.side != "buy" or getattr(r, "live", None) == "gone":
            continue
        if r.sell_chance is not None and r.sell_chance < min_chance:
            continue
        if cash + (r.cash or 0) > budget:
            continue
        out.append(r)
        cash += r.cash or 0
        if len(out) >= n:
            break
    return out, cash


def build(conn) -> str:
    s = settings_mod.load(conn)
    d = conn.execute(select(func.max(db.market_stats.c.date))).scalar()
    lines = [f"mtg-trader · {dt.date.today():%a %d %b}"]
    if d is None:
        return "\n".join(lines + ["No market scan yet."])
    st = conn.execute(select(db.market_stats).where(db.market_stats.c.date == d)).first()
    if d < dt.date.today():
        lines.append(f"⚠ Latest market scan is from {d:%d %b}: the daily scan did not run today.")
    lines.append(f"Market: {st.items:,} items, price history {st.history_days or 0} days.")

    for o in conn.execute(select(db.orders).where(db.orders.c.state == "paid", db.orders.c.zero,
                                                  db.orders.c.role.is_distinct_from("buyer"))):
        if o.ship_by:
            left = (o.ship_by - dt.date.today()).days
            lines.append(f"📦 Zero order: {o.cards} cards, €{o.subtotal or 0:.2f}, ship by {o.ship_by:%a %d %b} "
                         f"({left} day{'s' if left != 1 else ''} left).")

    sigs = conn.execute(select(db.signals).where(db.signals.c.date == d)).fetchall()
    ideas, cash = pick_ideas(sigs, s["cash_budget"], s["digest_items"], s["min_sell_chance"])
    if ideas:
        lines.append(f"\nBuy ideas (€{cash:.2f} of your €{s['cash_budget']:.0f} budget):")
        for r in ideas:
            chance = f", {r.sell_chance * 100:.0f}% to sell in {s['sell_horizon_days']} days" if r.sell_chance is not None else ""
            lines.append(f"• {r.name} ({r.set_name}, {_version(r)}): buy €{r.price:.2f} → list €{r.target:.2f}, "
                         f"profit €{r.profit:.2f}{chance} [{r.confidence}]")
    else:
        low = sum(1 for r in sigs if r.side == "buy")
        lines.append(f"\nNo confident buy ideas today; {low} to have a look at on the Buy page"
                     + (" (confidence needs about 2 weeks of price history)." if (st.history_days or 0) < 14 else "."))
    order = {"reprint": 0, "buyout_held": 1, "spike": 2, "target_reached": 3, "new_set": 4}
    sells = [r for r in sigs if r.side == "sell"]
    if sells:
        lines.append("\nSell signals on your stock:")
        for r in sorted(sells, key=lambda r: (order.get(r.kind, 9), -(r.price or 0)))[:6]:
            lines.append(f"• {r.name} ({_version(r)}): {r.kind.replace('_', ' ')} at €{r.target or r.price:.2f}")
    n_buyouts = sum(1 for r in sigs if r.kind == "buyout")
    if n_buyouts:
        lines.append(f"\n{n_buyouts} possible buyout{'s' if n_buyouts != 1 else ''} today: don't chase them (Buy page).")
    for a in conn.execute(select(db.alerts).where(db.alerts.c.date == d, db.alerts.c.level == "high")):
        lines.append(f"\n⚠ {a.message}")
    lines.append(f"\n{APP_URL}")
    return "\n".join(lines)


def send_telegram(text: str) -> bool:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("Telegram not set up (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID): digest not sent")
        return False
    body = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
    with urllib.request.urlopen(req, timeout=30) as r:
        ok = json.loads(r.read()).get("ok", False)
    print("digest sent" if ok else "Telegram refused the digest")
    return ok


def run() -> dict:
    with db.engine().connect() as conn:
        text = build(conn)
    print(text)
    return {"sent": send_telegram(text), "chars": len(text)}
