"""Hourly live re-check of the latest buy ideas.

The daily scan finds ideas in the morning; good deals sell within hours. Every hour this looks up the best
ideas on CardTrader (one read-only lookup per card, all its versions), applies the same buy rules to the live
offers and marks each idea:
  ok       still worth buying at the price the scan found (resale price and profit updated if they moved)
  changed  still worth buying, at a different buy price (price, profit... updated; scan_price keeps what the
           scan found)
  gone     not worth buying any more (sold, repriced, or the ladder changed); hidden on the pages
No numpy here: the hourly job installs only requirements.txt."""
from __future__ import annotations

import datetime as dt
import re
import time
from collections import defaultdict

from sqlalchemy import and_, bindparam, func, or_, select, update

from . import config, db, digest, settings as settings_mod, shipping, signals
from .cardtrader import CardTrader


def item_key(blueprint_id: int, ph: dict) -> tuple:
    """Same key as the daily scan: (blueprint, condition, language, foil)."""
    f = ph.get("mtg_foil")
    return (blueprint_id, ph.get("condition") or "-", ph.get("mtg_language") or "-",
            "-" if f is None else ("foil" if f else "nonfoil"))


def usable(o: dict) -> bool:
    ph = o.get("properties_hash") or {}
    return not (ph.get("altered") or ph.get("signed") or o.get("graded"))


def live_ladders(bp: int, offers: list, me: int, slow: set, direct_set=frozenset()):
    """Zero offers outside the ignored countries, by version: key -> [(shown, qty, seller, country)] by price;
    and offers from sellers outside Zero in your direct-buy countries: key -> [(..., username)]."""
    zero, direct = defaultdict(list), defaultdict(list)
    for o in offers:
        u = o.get("user") or {}
        if not usable(o) or u.get("id") == me:
            continue
        k = item_key(bp, o.get("properties_hash") or {})
        row = (o["price"]["cents"] / 100, o.get("quantity", 1) or 1, u.get("id"), u.get("country_code"))
        if not u.get("can_sell_via_hub"):
            if u.get("country_code") in direct_set:
                direct[k].append(row + (u.get("username") or "",))
        elif u.get("country_code") not in slow:
            zero[k].append(row)
    for lad in list(zero.values()) + list(direct.values()):
        lad.sort(key=lambda x: x[0])
    return zero, direct


# the first sentence of the scan's explanation, rewritten from the live offers
UNDERPRICED_TEXT = re.compile(r"^Next offers €[\d.]+, €[\d.]+; you would list at €[\d.]+\.")
DIRECT_TEXT = re.compile(r"^Cheapest copy is from .+?; you would list at €[\d.]+\.")
VARIANT_TEXT = re.compile(r"^Cheapest .+? copy costs €[\d.]+; this one €[\d.]+\. Resale counted just under the .+? price: €[\d.]+\.")


def judge(r, ladders: dict, s: dict, direct: dict | None = None, look=None) -> dict:
    """New values for one idea from live ladders. {'live': 'gone'} when it no longer qualifies.
    `look` gives a seller's real postage (shipping.Lookup) for direct buys."""
    k = (r.blueprint_id, r.condition, r.language, r.foil)
    lad = ladders.get(k) or []
    if not lad:
        return {"live": "gone"}
    detail, extra = r.detail, {}
    if r.kind == "direct_buy":
        dlad = (direct or {}).get(k) or []
        post = look.postage(dlad[0][4], 1, dlad[0][0], s)[:3] if (dlad and look) else None
        d = signals.direct_rule(dlad, lad, s, post)
        res = d[:5] if d else None
        if d:
            detail = DIRECT_TEXT.sub(signals.direct_text(d, lad), r.detail or "", count=1)
            extra = {"seller": d[6], "seller_country": d[7], "cash": round(d[0] + d[5][0], 2)}
    elif r.kind == "underpriced":
        res = signals.underpriced_rule(lad, s)
        if res:
            detail = UNDERPRICED_TEXT.sub(f"Next offers €{lad[1][0]:.2f}, €{lad[2][0]:.2f}; "
                                          f"you would list at €{res[2]:.2f}.", r.detail or "", count=1)
    elif r.kind == "variant_gap":
        v = signals.variant_gap_rule(k, lad, ladders, s)
        res = v[:5] if v else None
        if v:
            detail = VARIANT_TEXT.sub(f"Cheapest {v[6]} copy costs €{v[5]:.2f}; this one €{v[0]:.2f}. "
                                      f"Resale counted just under the {v[6]} price: €{v[2]:.2f}.", r.detail or "", count=1)
    else:   # trend ideas: their resale price comes from history, so keep it and re-price the buy side
        p, m = signals.flip_for(s)(lad[0][0], r.target) if r.target else (None, None)
        res = (lad[0][0], lad[0][1], r.target, p, m) if p is not None and signals.profit_ok(p, m, s) else None
    if not res:
        return {"live": "gone"}
    price, qty, resale, p, m = res
    new = {"price": round(price, 2), "qty": qty, "target": round(resale, 2), "profit": round(p, 2),
           "margin": round(m, 3), "cash": round(price + s["ship_in_per_card"], 2), "offers": len(lad),
           "seller_country": lad[0][3], "detail": detail, "seller": r.seller}
    new.update(extra)
    new["exp_profit"] = round(new["profit"] * r.sell_chance, 2) if r.sell_chance is not None else None
    scan = r.scan_price if r.scan_price is not None else r.price
    new["live"] = "ok" if abs(new["price"] - (scan or 0)) < 0.005 else "changed"
    return new


def run(limit: int | None = None, client=None, now: dt.datetime | None = None) -> dict:
    t0 = time.time()
    now = now or dt.datetime.now(dt.UTC).replace(tzinfo=None)
    eng = db.engine()
    with eng.connect() as conn:
        s = settings_mod.load(conn)
        d = conn.execute(select(func.max(db.signals.c.date)).where(db.signals.c.side == "buy")).scalar()
        if d is None:
            return {"checked": 0, "note": "no buy ideas yet"}
        rows = conn.execute(select(db.signals).where(and_(
            db.signals.c.date == d, db.signals.c.side == "buy",
            or_(db.signals.c.live.is_(None), db.signals.c.live != "gone")))).fetchall()
    n = limit if limit is not None else s["recheck_ideas"]
    rows = sorted(rows, key=lambda r: -digest.idea_value(r))[:n]
    ct = client or CardTrader()
    me = config.MY_USER_ID or (ct.info() or {}).get("user_id")
    look = shipping.Lookup(eng, ct)
    by_bp = defaultdict(list)
    for r in rows:
        by_bp[r.blueprint_id].append(r)
    changes, counts, errors = [], defaultdict(int), 0
    for bp, group in by_bp.items():
        try:
            ladders, direct = live_ladders(bp, ct.blueprint_offers(bp), me, s["slow"], s["direct_set"])
        except Exception:            # a failed lookup leaves the idea as it was; the next hour tries again
            errors += 1
            continue
        for r in group:
            new = judge(r, ladders, s, direct, look)
            counts[new["live"]] += 1
            row = {f: getattr(r, f) for f in ("price", "qty", "target", "profit", "margin", "cash", "offers",
                                               "seller_country", "exp_profit", "detail", "seller")}
            row.update(new)
            row.update({"b_date": r.date, "b_kind": r.kind, "b_bp": r.blueprint_id, "b_cond": r.condition,
                        "b_lang": r.language, "b_foil": r.foil, "checked_at": now,
                        "scan_price": r.scan_price if r.scan_price is not None else r.price})
            changes.append(row)
    if changes:
        t = db.signals.c
        stmt = update(db.signals).where(and_(
            t.date == bindparam("b_date"), t.kind == bindparam("b_kind"), t.blueprint_id == bindparam("b_bp"),
            t.condition == bindparam("b_cond"), t.language == bindparam("b_lang"), t.foil == bindparam("b_foil"))
        ).values({f: bindparam(f) for f in ("price", "qty", "target", "profit", "margin", "cash", "offers",
                                            "seller_country", "exp_profit", "detail", "seller", "live", "checked_at",
                                            "scan_price")})
        with eng.begin() as conn:
            conn.execute(stmt, changes)
    return {"ideas_date": str(d), "checked": len(changes), "ok": counts["ok"], "changed": counts["changed"],
            "gone": counts["gone"], "lookup_errors": errors, "seconds": round(time.time() - t0)}
