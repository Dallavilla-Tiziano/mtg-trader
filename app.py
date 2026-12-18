"""Website: FastAPI app. Vercel detects `app` in this file and serves it as a function."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Form, Request                            # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse  # noqa: E402
from fastapi.templating import Jinja2Templates                       # noqa: E402
from markupsafe import Markup                                         # noqa: E402
from sqlalchemy import and_, desc, distinct, func, or_, select        # noqa: E402

from ctapp import (charts, config, db, digest, fees, history, orders as orders_mod,  # noqa: E402
                   portfolio, settings as settings_mod)
from ctapp.cardtrader import CardTrader                               # noqa: E402

app = FastAPI(title="mtg-trader", docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=str(ROOT / "web" / "templates"))
COOKIE = "mtg_session"


def version(c, l, f) -> str:
    if c == "-":
        return "sealed" + (f" · {l}" if l and l != "-" else "")
    return f"{c} · {l}" + (" · foil" if f == "foil" else "")


templates.env.globals["version"] = version


def eur(v, signed: bool = False) -> str:
    """€1,234.56 with a real minus sign for negative amounts."""
    if v is None:
        return ""
    sign = "−" if v < 0 else ("+" if signed and v > 0 else "")
    return f"{sign}€{abs(v):,.2f}"


def plural(n, word: str, many: str | None = None) -> str:
    n = int(n or 0)
    return f"{n} {word if n == 1 else (many or word + 's')}"


templates.env.filters["eur"] = eur
templates.env.globals["COND_SHORT"] = {"Mint": "M", "Near Mint": "NM", "Slightly Played": "SP",
                                       "Moderately Played": "MP", "Played": "PL", "Poor": "PO"}
templates.env.globals["STATUS_SHORT"] = {"above rule": "above", "below rule": "below", "on rule": "on rule",
                                         "at minimum": "at €0.02", "no competitor": "alone"}
templates.env.globals["plural"] = plural


def card_url(bp, c=None, l=None, f=None) -> str:
    q = f"?c={c}&l={l}&f={f}" if c else ""
    return f"/card/{bp}{q}"


templates.env.globals["card_url"] = card_url


# ---------- login ----------
def _secret() -> bytes:
    return (config.APP_SECRET or ("pw:" + config.APP_PASSWORD)).encode()


def _token() -> str:
    return hmac.new(_secret(), b"logged-in", hashlib.sha256).hexdigest()


def _logged_in(request: Request) -> bool:
    return bool(config.APP_PASSWORD) and hmac.compare_digest(request.cookies.get(COOKIE, ""), _token())


@app.middleware("http")
async def require_login(request: Request, call_next):
    open_paths = ("/login", "/health", "/api/cron/orders", "/static")
    if request.url.path.startswith(open_paths) or _logged_in(request):
        return await call_next(request)
    if request.method != "GET":
        return JSONResponse({"error": "log in first"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = ""):
    return templates.TemplateResponse(request, "login.html",
                                      {"error": error, "configured": bool(config.APP_PASSWORD)})


@app.post("/login")
def login(password: str = Form(...)):
    if config.APP_PASSWORD and hmac.compare_digest(password, config.APP_PASSWORD):
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(COOKIE, _token(), max_age=60 * 60 * 24 * 30, httponly=True, secure=True, samesite="lax")
        return r
    return RedirectResponse("/login?error=1", status_code=303)


@app.get("/logout")
def logout():
    r = RedirectResponse("/login", status_code=303)
    r.delete_cookie(COOKIE)
    return r


@app.get("/health")
def health():
    return {"ok": True}


# ---------- helpers ----------
def _latest_date(conn, table):
    return conn.execute(select(func.max(table.c.date))).scalar()


def _seller():
    return db.orders.c.role.is_distinct_from("buyer")


def _open_orders(conn):
    rows = conn.execute(select(db.orders).where(db.orders.c.state == "paid", _seller())
                        .order_by(db.orders.c.paid_at)).fetchall()
    today = dt.date.today()
    out = []
    for r in rows:
        d = dict(r._mapping)
        d["days_left"] = (r.ship_by - today).days if r.ship_by else None
        out.append(d)
    return out


def _week_so_far(conn):
    r = conn.execute(select(func.count(), func.sum(db.orders.c.cards), func.sum(db.orders.c.subtotal))
                     .where(db.orders.c.zero, db.orders.c.state == "hub_pending", _seller())).one()
    return {"orders": r[0] or 0, "cards": r[1] or 0, "value": r[2] or 0.0}


def _last_run(conn, kinds):
    return conn.execute(select(db.runs).where(db.runs.c.kind.in_(kinds), db.runs.c.status == "ok")
                        .order_by(desc(db.runs.c.started_at)).limit(1)).first()


def _recheck(conn, ideas_date):
    """The last hourly live re-check of these ideas: when, and how many were still there."""
    r = _last_run(conn, ["recheck"])
    if r is None or ideas_date is None:
        return None
    try:
        info = json.loads(r.info or "{}").get("recheck") or {}
    except ValueError:
        return None
    if info.get("ideas_date") != str(ideas_date) or not info.get("checked"):
        return None
    return {"at": r.finished_at, **info}


def _live(r) -> bool:
    """Not marked gone by the hourly live re-check."""
    return r.live != "gone"


def _keyset(conn, table):
    return {(r.blueprint_id, r.condition, r.language, r.foil) for r in conn.execute(select(table))}


def _scan_alert(stats_date):
    if stats_date is None:
        return None
    late = (dt.date.today() - stats_date).days
    if late >= 2:
        return (f"The daily market scan last ran on {stats_date:%d %b} ({late} days ago). Check GitHub → Actions → "
                "Daily market scan. GitHub pauses scheduled runs after 60 days without changes to the repository; "
                "re-enable it there if so.")
    return None


_me_cache = {}


def _me(ct):
    if "id" not in _me_cache:
        _me_cache["id"] = config.MY_USER_ID or ct.info().get("user_id")
    return _me_cache["id"]


def _live_offers(bp: int):
    ct = CardTrader()
    return ct.blueprint_offers(bp), _me(ct)


def _item_key(bp, ph):
    f = ph.get("mtg_foil")
    return (bp, ph.get("condition") or "-", ph.get("mtg_language") or "-",
            "-" if f is None else ("foil" if f else "nonfoil"))


def _usable(o):
    ph = o.get("properties_hash") or {}
    return not (ph.get("altered") or ph.get("signed") or o.get("graded"))


def market_board(conn, days: int = 45):
    """How the 14-day projections did against 'the price will not change' (see market.forecast_scoreboard)."""
    f = db.forecasts.c
    rows = conn.execute(select(db.forecasts).where(f.scored_on.is_not(None),
                                                   f.scored_on >= dt.date.today() - dt.timedelta(days=days))).fetchall()
    if not rows:
        return None
    n = len(rows)
    return {"n": n, "days": days,
            "err_model": sum(abs(r.actual - r.mid) for r in rows) / n,
            "err_naive": sum(abs(r.actual - r.last_price) for r in rows) / n,
            "closer": sum(1 for r in rows if abs(r.actual - r.mid) < abs(r.actual - r.last_price)) / n,
            "inside": sum(1 for r in rows if r.low <= r.actual <= r.high) / n}


# ---------- Today ----------
@app.get("/", response_class=HTMLResponse)
def today(request: Request):
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        d = _latest_date(conn, db.market_stats)
        stats = conn.execute(select(db.market_stats).where(db.market_stats.c.date == d)).first() if d else None
        sigs = conn.execute(select(db.signals).where(db.signals.c.date == d)).fetchall() if d else []
        n_gone = sum(1 for r in sigs if r.side == "buy" and not _live(r))
        sigs = [r for r in sigs if _live(r)]
        ideas, cash = digest.pick_ideas([r for r in sigs if (r.price or 0) <= s["max_buy"]], s["cash_budget"], 10,
                                        s["min_sell_chance"])
        look = [] if ideas else sorted([r for r in sigs if r.side == "buy" and (r.price or 0) <= s["max_buy"]],
                                       key=lambda r: -digest.idea_value(r))[:10]
        sell_counts = defaultdict(int)
        for r in sigs:
            if r.side in ("sell", "reprice"):
                sell_counts[r.kind] += 1
        n_buyouts = sum(1 for r in sigs if r.kind == "buyout")
        n_reprints = conn.execute(select(func.count()).select_from(db.reprints).where(
            db.reprints.c.first_seen >= dt.date.today() - dt.timedelta(days=s["reprint_days"]))).scalar() or 0
        alerts = conn.execute(select(db.alerts).where(db.alerts.c.date == d)).fetchall() if d else []
        movers = conn.execute(select(db.tracked).where(db.tracked.c.change_7d.is_not(None))
                              .order_by(desc(func.abs(db.tracked.c.change_7d))).limit(8)).fetchall()
        bask = conn.execute(select(func.count(), func.sum(db.basket.c.qty))).one()
        ctx = {"stats": stats, "ideas": ideas, "cash": cash, "look": look, "s": s, "alerts": alerts,
               "late": _scan_alert(d), "sell_counts": dict(sell_counts), "n_buyouts": n_buyouts, "n_reprints": n_reprints,
               "n_buy": sum(1 for r in sigs if r.side == "buy"),
               "n_conf": sum(1 for r in sigs if r.side == "buy" and r.confidence in ("high", "medium")),
               "open_orders": _open_orders(conn), "week": _week_so_far(conn), "movers": movers,
               "basket": {"n": bask[0] or 0, "cards": bask[1] or 0},
               "market_run": _last_run(conn, ["market", "all"]), "orders_run": _last_run(conn, ["orders", "all"]),
               "recheck": _recheck(conn, d), "n_gone": n_gone, "page": "today"}
    return templates.TemplateResponse(request, "today.html", ctx)


# ---------- Buy ----------
KIND_LABEL = {"underpriced": "Underpriced", "variant_gap": "Variant gap", "supply_drying": "Supply drying up",
              "sealed_oop": "Sealed going out of print", "spike": "Spike", "target_reached": "Target reached",
              "dead_stock": "Dead stock", "undercut": "Undercut", "buyout": "Possible buyout",
              "buyout_held": "Buyout on your card", "reprint": "Reprint coming", "new_set": "New set"}
templates.env.globals["KIND_LABEL"] = KIND_LABEL


@app.get("/buy", response_class=HTMLResponse)
def buy(request: Request):
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        d = _latest_date(conn, db.signals)
        rows = conn.execute(select(db.signals).where(db.signals.c.date == d, db.signals.c.side == "buy")).fetchall() if d else []
        gone = sorted([r for r in rows if not _live(r)], key=lambda r: -(r.profit or 0))
        rows = sorted([r for r in rows if _live(r)], key=lambda r: (-(r.score or 0), -digest.idea_value(r)))
        recheck = _recheck(conn, d)
        buyouts = conn.execute(select(db.signals).where(db.signals.c.date == d, db.signals.c.kind == "buyout")
                               .order_by(desc(db.signals.c.price))).fetchall() if d else []
        reprints = conn.execute(select(db.reprints).where(
            db.reprints.c.first_seen >= dt.date.today() - dt.timedelta(days=s["reprint_days"]))
            .order_by(desc(db.reprints.c.first_seen), db.reprints.c.name)).fetchall()
        mine_names = {r.name for r in conn.execute(select(db.shop_check.c.name))}
        in_basket = _keyset(conn, db.basket)
        hist_days = conn.execute(select(func.count(distinct(db.price_days.c.date)))).scalar() or 0
    kinds = defaultdict(int)
    for r in rows:
        kinds[r.kind] += 1
    return templates.TemplateResponse(request, "buy.html", {
        "rows": rows, "date": d, "page": "buy", "s": s, "kinds": dict(kinds), "in_basket": in_basket,
        "buyouts": buyouts, "reprints": reprints, "mine_names": mine_names, "gone": gone, "recheck": recheck,
        "has_conf": any(r.confidence in ("high", "medium") for r in rows), "hist_days": hist_days})


# ---------- Card ----------
@app.get("/card/{bp}", response_class=HTMLResponse)
def card(request: Request, bp: int, c: str = "", l: str = "", f: str = ""):
    today_ = dt.date.today()
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        b = conn.execute(select(db.blueprints).where(db.blueprints.c.id == bp)).first()
        exp = conn.execute(select(db.expansions).where(db.expansions.c.id == b.expansion_id)).first() if b else None
        error, offers, me = None, [], None
        try:
            offers, me = _live_offers(bp)
        except Exception as ex:      # CardTrader down or token missing: show the stored part
            error = f"Could not read today's offers from CardTrader ({type(ex).__name__})."
        name = (b.name if b else None) or (offers[0].get("name_en") if offers else f"Card {bp}")
        eid = (b.expansion_id if b else None) or ((offers[0].get("expansion") or {}).get("id") if offers else None)
        set_name = exp.name if exp else ""
        variants = defaultdict(lambda: {"zero": [], "other": [], "mine": []})
        for o in offers:
            if not _usable(o):
                continue
            k = _item_key(bp, o.get("properties_hash") or {})
            u = o.get("user") or {}
            row = (o["price"]["cents"] / 100, o.get("quantity") or 1, u.get("username") or "",
                   u.get("country_code") or "", bool(u.get("can_sell_via_hub")))
            if u.get("id") == me:
                variants[k]["mine"].append(row)
            elif row[4] and row[3] not in s["slow"]:
                variants[k]["zero"].append(row)
            else:
                variants[k]["other"].append(row)
        for v in variants.values():
            for lst in v.values():
                lst.sort()
        sel = (bp, c, l, f) if c else None
        if sel is None and variants:
            pref = [k for k in variants if k[1] in ("Near Mint", "-") and k[2] in ("en", "-") and k[3] != "foil"]
            sel = max(pref or variants, key=lambda k: len(variants[k]["zero"]))
        v = variants.get(sel) if sel else None
        lines, resale = None, None
        if v and len(v["zero"]) >= 2:
            prices = [x[0] for x in v["zero"]]
            remaining = ([prices[0]] if v["zero"][0][1] > 1 else []) + prices[1:]
            resale = fees.autopricer_listing(remaining[:3])
            lines = fees.profit_lines(prices[0], resale, s)
        series, fc, chart = [], None, ""
        if sel and eid:
            series = history.series(conn, eid, sel, today_ - dt.timedelta(days=180), today_)
            pts = [(p["date"].toordinal(), p["floor"]) for p in series if p["floor"]]
            f14 = history.forecast(pts)
            if f14:
                fc = (series[-1]["date"] + dt.timedelta(days=14), *f14)
            chart = charts.history(series, fc)
        my_price = v["mine"][0][0] if v and v["mine"] else None
        ladder_svg = charts.ladder([(x[0], x[1]) for x in v["zero"][:40]], my_price) if v else ""
        sigs = conn.execute(select(db.signals).where(and_(
            db.signals.c.blueprint_id == bp, db.signals.c.date >= today_ - dt.timedelta(days=30)))
            .order_by(desc(db.signals.c.date))).fetchall()
        tracked = conn.execute(select(db.tracked).where(and_(
            db.tracked.c.blueprint_id == bp, db.tracked.c.condition == sel[1], db.tracked.c.language == sel[2],
            db.tracked.c.foil == sel[3]))).first() if sel else None
        mine = conn.execute(select(db.shop_check).where(db.shop_check.c.blueprint_id == bp)).fetchall()
        board = market_board(conn)
        reprint = conn.execute(select(db.reprints).where(db.reprints.c.name == name).order_by(
            desc(db.reprints.c.first_seen)).limit(1)).first() if name else None
        watched, in_basket = (sel in _keyset(conn, db.watchlist)), (sel in _keyset(conn, db.basket))
    var_rows = sorted(((k, {"floor": vv["zero"][0][0] if vv["zero"] else None, "offers": len(vv["zero"]),
                            "copies": sum(x[1] for x in vv["zero"]),
                            "any_floor": min([x[0] for x in vv["zero"] + vv["other"]], default=None),
                            "mine": len(vv["mine"])}) for k, vv in variants.items()),
                      key=lambda kv: (kv[0][1] != "Near Mint", kv[0][2] != "en", kv[0][3], kv[0][1], kv[0][2]))
    return templates.TemplateResponse(request, "card.html", {
        "page": "", "bp": bp, "name": name, "set_name": set_name, "sel": sel, "v": v, "error": error,
        "variants": var_rows, "lines": lines, "resale": resale, "series": series[-30:][::-1], "fc": fc,
        "chart": Markup(chart), "ladder": Markup(ladder_svg), "sigs": sigs, "tracked": tracked, "mine": mine,
        "watched": watched, "in_basket": in_basket, "s": s, "n_hist": len([p for p in series if p["floor"]]),
        "board": board, "reprint": reprint})


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    rows = []
    q = q.strip()
    if len(q) >= 2:
        with db.engine().connect() as conn:
            like = db.blueprints.c.name.ilike(f"%{q}%")
            rows = conn.execute(select(db.blueprints, db.expansions.c.name.label("set_name"))
                                .join(db.expansions, db.expansions.c.id == db.blueprints.c.expansion_id, isouter=True)
                                .where(like).order_by(db.blueprints.c.name).limit(100)).fetchall()
    return templates.TemplateResponse(request, "search.html", {"rows": rows, "q": q, "page": ""})


# ---------- watchlist and basket ----------
def _key_from(form) -> tuple:
    return (int(form["blueprint_id"]), form["condition"], form["language"], form["foil"])


def _where(table, k):
    return and_(table.c.blueprint_id == k[0], table.c.condition == k[1],
                table.c.language == k[2], table.c.foil == k[3])


@app.post("/watchlist/add")
async def watch_add(request: Request):
    form = dict(await request.form())
    k = _key_from(form)
    with db.engine().begin() as conn:
        conn.execute(db.watchlist.delete().where(_where(db.watchlist, k)))
        conn.execute(db.watchlist.insert(), [{"blueprint_id": k[0], "condition": k[1], "language": k[2], "foil": k[3],
                                              "note": form.get("note") or None, "added_on": dt.date.today()}])
    return JSONResponse({"ok": True})


@app.post("/watchlist/remove")
async def watch_remove(request: Request):
    k = _key_from(dict(await request.form()))
    with db.engine().begin() as conn:
        conn.execute(db.watchlist.delete().where(_where(db.watchlist, k)))
    return JSONResponse({"ok": True})


@app.get("/watchlist", response_class=HTMLResponse)
def watchlist(request: Request):
    with db.engine().connect() as conn:
        w = conn.execute(select(db.watchlist).order_by(desc(db.watchlist.c.added_on))).fetchall()
        tr = {(r.blueprint_id, r.condition, r.language, r.foil): r for r in conn.execute(select(db.tracked))}
        names = {r.id: r for r in conn.execute(select(db.blueprints).where(
            db.blueprints.c.id.in_([x.blueprint_id for x in w] or [0])))}
        exps = {r.id: r.name for r in conn.execute(select(db.expansions))}
    rows = []
    for x in w:
        k = (x.blueprint_id, x.condition, x.language, x.foil)
        b = names.get(x.blueprint_id)
        rows.append({"k": k, "w": x, "t": tr.get(k), "name": b.name if b else f"Card {x.blueprint_id}",
                     "set_name": exps.get(b.expansion_id, "") if b else ""})
    return templates.TemplateResponse(request, "watchlist.html", {"rows": rows, "page": "watchlist"})


@app.post("/basket/add")
async def basket_add(request: Request):
    form = dict(await request.form())
    k = _key_from(form)
    with db.engine().begin() as conn:
        old = conn.execute(select(db.basket).where(_where(db.basket, k))).first()
        qty = int(form.get("qty") or 1) + (old.qty if old else 0)
        conn.execute(db.basket.delete().where(_where(db.basket, k)))
        conn.execute(db.basket.insert(), [{"blueprint_id": k[0], "condition": k[1], "language": k[2], "foil": k[3],
                                           "qty": qty, "max_price": float(form["max_price"]) if form.get("max_price") else None,
                                           "added_on": dt.date.today(), "note": form.get("note") or None}])
    return JSONResponse({"ok": True, "qty": qty})


@app.post("/basket/set")
async def basket_set(request: Request):
    form = dict(await request.form())
    k = _key_from(form)
    qty = int(form.get("qty") or 0)
    with db.engine().begin() as conn:
        if qty <= 0:
            conn.execute(db.basket.delete().where(_where(db.basket, k)))
        else:
            mp = form.get("max_price")
            conn.execute(db.basket.update().where(_where(db.basket, k)).values(
                qty=qty, max_price=float(mp) if mp else None))
    return RedirectResponse("/basket", status_code=303)


@app.get("/basket", response_class=HTMLResponse)
def basket(request: Request):
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        entries = conn.execute(select(db.basket).order_by(db.basket.c.added_on)).fetchall()
        names = {r.id: r for r in conn.execute(select(db.blueprints).where(
            db.blueprints.c.id.in_([x.blueprint_id for x in entries] or [0])))}
        exps = {r.id: r.name for r in conn.execute(select(db.expansions))}
    live, errors = {}, []
    ct = None
    for bp in sorted({e.blueprint_id for e in entries}):
        try:
            ct = ct or CardTrader()
            live[bp] = ct.blueprint_offers(bp)
            me = _me(ct)
        except Exception as ex:
            errors.append(f"Card {bp}: could not read offers ({type(ex).__name__}).")
            live[bp] = []
            me = None
    sellers = {}
    lines = []
    for e in entries:
        k = (e.blueprint_id, e.condition, e.language, e.foil)
        b = names.get(e.blueprint_id)
        nm = b.name if b else f"Card {e.blueprint_id}"
        zero, direct = [], []
        for o in live.get(e.blueprint_id, []):
            if not _usable(o) or _item_key(e.blueprint_id, o.get("properties_hash") or {}) != k:
                continue
            u = o.get("user") or {}
            if u.get("id") == me:
                continue
            p = o["price"]["cents"] / 100
            if e.max_price and p > e.max_price:
                continue
            row = (p, o.get("quantity") or 1, u.get("username") or "?", u.get("country_code") or "")
            (zero if (u.get("can_sell_via_hub") and row[3] not in s["slow"]) else direct).append(row)
        zero.sort()
        direct.sort()
        need, got = e.qty, []
        for p, q, user, country in zero:
            if need <= 0:
                break
            take = min(need, q)
            got.append((user, country, True, p, take))
            need -= take
        for p, q, user, country in direct:
            if need <= 0:
                break
            if country in s["slow"]:
                continue
            take = min(need, q)
            got.append((user, country, False, p, take))
            need -= take
        for user, country, is_zero, p, take in got:
            sl = sellers.setdefault((user, is_zero), {"user": user, "country": country, "zero": is_zero,
                                                      "items": [], "subtotal": 0.0, "cards": 0})
            sl["items"].append({"name": nm, "version": version(*k[1:]), "price": p, "qty": take, "bp": k[0], "k": k})
            sl["subtotal"] += p * take
            sl["cards"] += take
        lines.append({"e": e, "k": k, "name": nm, "set_name": exps.get(b.expansion_id, "") if b else "",
                      "found": e.qty - max(0, need), "missing": max(0, need),
                      "best": zero[0][0] if zero else None})
    groups = sorted(sellers.values(), key=lambda g: (not g["zero"], -g["subtotal"]))
    zero_sub = sum(g["subtotal"] for g in groups if g["zero"])
    zero_cards = sum(g["cards"] for g in groups if g["zero"])
    direct_sub = sum(g["subtotal"] for g in groups if not g["zero"])
    total = zero_sub + zero_cards * s["ship_in_per_card"] + direct_sub
    return templates.TemplateResponse(request, "basket.html", {
        "page": "basket", "lines": lines, "groups": groups, "zero_sub": zero_sub, "zero_cards": zero_cards,
        "direct_sub": direct_sub, "total": total, "s": s, "errors": errors})


# ---------- Orders ----------
@app.get("/orders", response_class=HTMLResponse)
def orders_page(request: Request):
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        opened = _open_orders(conn)
        for o in opened:
            o["lines"] = orders_mod.pick_list(conn, o["id"], s["pick_sort_list"])
            o["has_location"] = any(l["location"] for l in o["lines"])
            o["set_counts"] = defaultdict(int)
            for l in o["lines"]:
                o["set_counts"][l["set_name"]] += l["qty"] or 1
        ctx = {"open_orders": opened, "week": _week_so_far(conn), "orders_run": _last_run(conn, ["orders", "all"]),
               "sort": ", then ".join(k.replace("_", " ").replace("expansion", "set") for k in s["pick_sort_list"]),
               "sort_keys": s["pick_sort_list"],
               "page": "orders"}
    return templates.TemplateResponse(request, "orders.html", ctx)


@app.post("/orders/refresh")
def orders_refresh():
    started = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    info = orders_mod.sync(max_pages=5)
    with db.engine().begin() as conn:
        conn.execute(db.runs.insert(), [{"kind": "orders", "started_at": started,
                                         "finished_at": dt.datetime.now(dt.UTC).replace(tzinfo=None),
                                         "status": "ok", "info": str(info)}])
    return RedirectResponse("/orders", status_code=303)


# ---------- Shop ----------
@app.get("/shop", response_class=HTMLResponse)
def shop(request: Request):
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        rows = conn.execute(select(db.shop_check).order_by(db.shop_check.c.status, desc(db.shop_check.c.my_price))).fetchall()
        d = _latest_date(conn, db.alerts)
        alerts = conn.execute(select(db.alerts).where(db.alerts.c.date == d)).fetchall() if d else []
        sd = _latest_date(conn, db.signals)
        sells = conn.execute(select(db.signals).where(db.signals.c.date == sd, db.signals.c.side.in_(["sell", "reprice"]))
                             .order_by(desc(db.signals.c.price))).fetchall() if sd else []
    counts = defaultdict(int)
    value = {"copies": 0, "listed": 0.0, "net": 0.0, "cost": 0.0, "with_cost": 0}
    for r in rows:
        counts[r.status] += 1
        q = r.qty or 0
        value["copies"] += q
        value["listed"] += q * r.my_price
        value["net"] += q * fees.net_from_sale(r.my_price, s["drop_off_per_card"], s["zero_fee_rate"], s["vat"])
        if r.unit_cost:
            value["cost"] += q * r.unit_cost
            value["with_cost"] += q
    by_kind = defaultdict(list)
    for r in sells:
        by_kind[r.kind].append(r)
    return templates.TemplateResponse(request, "shop.html", {"rows": rows, "counts": dict(counts), "alerts": alerts,
                                      "by_kind": dict(by_kind), "value": value, "page": "shop"})


# ---------- History ----------
@app.get("/history", response_class=HTMLResponse)
def history_page(request: Request):
    today_ = dt.date.today()
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        book = portfolio.load(conn, s)
        seller_orders = conn.execute(select(db.orders).where(_seller(), db.orders.c.paid_at.is_not(None))
                                     .order_by(desc(db.orders.c.paid_at))).fetchall()
        outs = conn.execute(select(db.outcomes, db.signals.c.name, db.signals.c.set_name, db.signals.c.price,
                                   db.signals.c.target, db.signals.c.profit, db.signals.c.confidence)
                            .join(db.signals, and_(db.signals.c.date == db.outcomes.c.date,
                                                   db.signals.c.kind == db.outcomes.c.kind,
                                                   db.signals.c.blueprint_id == db.outcomes.c.blueprint_id,
                                                   db.signals.c.condition == db.outcomes.c.condition,
                                                   db.signals.c.language == db.outcomes.c.language,
                                                   db.signals.c.foil == db.outcomes.c.foil))
                            .order_by(desc(db.outcomes.c.date), desc(db.signals.c.profit)).limit(300)).fetchall()

    def wk(d):
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"

    weeks = defaultdict(lambda: defaultdict(float))
    for x in book.sales:
        a = weeks[wk(x["date"])]
        a["cards"] += x["qty"]
        a["value"] += x["value"]
        a["fee"] += x["fee"]
        a["drop"] += x["drop_off"]
        a["net"] += x["net"]
        if x["profit"] is not None:
            a["profit"] += x["profit"]
    for x in book.charges:
        a = weeks[wk(x["date"])]
        a["lost"] += x["lost_sale"]
        a["surcharge"] += x["surcharge"]
    for x in book.purchases:
        a = weeks[wk(x["date"])]
        a["bought"] += x["unit_cost"] * x["qty"]
        a["bought_cards"] += x["qty"]
    fields = ("cards", "value", "fee", "drop", "net", "profit", "lost", "surcharge", "bought", "bought_cards")
    week_rows = [dict({f: 0.0 for f in fields}, **v, week=k) for k, v in sorted(weeks.items(), reverse=True)]
    tot = {f: 0.0 for f in fields}
    for w in week_rows:
        for k, v in w.items():
            if k != "week":
                tot[k] += v
    by_set, by_card = defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0])
    for x in book.sales:
        by_set[x["set_name"] or "?"][0] += x["qty"]
        by_set[x["set_name"] or "?"][1] += x["net"]
        by_card[(x["name"], x["set_name"])][0] += x["qty"]
        by_card[(x["name"], x["set_name"])][1] += x["net"]
    # cash
    pending = [o for o in seller_orders if o.credit_at is None and o.state not in ("canceled", "lost", "request_for_cancel")
               and o.state != "paid"]
    pend_total = sum(o.total or 0 for o in pending)
    pend_zero = sum(o.total or 0 for o in pending if o.zero)
    credited_30 = sum(o.total or 0 for o in seller_orders if o.credit_at and o.credit_at.date() >= today_ - dt.timedelta(days=30))
    # SLOW threshold: share of cards per Zero order that were missing
    slow = []
    lost_by_order = defaultdict(int)
    for x in book.charges:
        lost_by_order[x["order_id"]] += x["qty"]
    sold_by_order = defaultdict(int)
    for x in book.sales:
        sold_by_order[x["order_id"]] += x["qty"]
    for o in seller_orders:
        if o.zero and o.state not in ("paid",):
            n = sold_by_order[o.id] + lost_by_order[o.id]
            if n:
                slow.append({"o": o, "cards": n, "missing": lost_by_order[o.id], "share": lost_by_order[o.id] / n})
    slow = slow[:12]
    # track record
    tr = {"n": len(outs), "bought": sum(1 for r in outs if r.bought),
          "holds": sum(1 for r in outs if r.profit_now is not None and r.profit_now >= s["min_profit"])}
    return templates.TemplateResponse(request, "history.html", {
        "page": "history", "weeks": week_rows, "tot": tot, "sales": book.sales[::-1][:150],
        "purchases": book.purchases[::-1][:150], "charges": book.charges[::-1],
        "by_set": sorted(by_set.items(), key=lambda kv: -kv[1][1])[:20],
        "by_card": sorted(by_card.items(), key=lambda kv: -kv[1][1])[:20],
        "pending": pending, "pend_total": pend_total, "held_back": 0.25 * pend_zero, "credited_30": credited_30,
        "slow": slow, "outs": outs, "tr": tr, "s": s, "n_known_cost": sum(1 for x in book.sales if x["cost"] is not None)})


# ---------- Settings ----------
@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, saved: int = 0, err: str = ""):
    with db.engine().connect() as conn:
        s = settings_mod.load(conn)
        size = db.size_mb(conn)
        hist = conn.execute(select(func.count(distinct(db.price_days.c.date)), func.min(db.price_days.c.date),
                                   func.count())).one()
        zero_boxes = conn.execute(select(db.orders).where(db.orders.c.role == "buyer", db.orders.c.zero,
                                                          db.orders.c.state.not_in(["canceled"]))
                                  .order_by(desc(db.orders.c.paid_at)).limit(10)).fetchall()
        preview = digest.build(conn)
        board = market_board(conn)
        sets = conn.execute(select(db.expansions).order_by(desc(db.expansions.c.id)).limit(40)).fetchall()
    ship = sum(o.shipping or 0 for o in zero_boxes)
    cards = sum(o.cards or 0 for o in zero_boxes)
    groups = defaultdict(list)
    for k, (default, typ, group, label, help_) in settings_mod.FIELDS.items():
        groups[group].append({"key": k, "label": label, "help": help_, "value": s[k], "default": default,
                              "changed": s[k] != default})
    return templates.TemplateResponse(request, "settings.html", {
        "page": "settings", "groups": dict(groups), "saved": saved, "err": err, "size": size,
        "hist_days": hist[0] or 0, "hist_from": hist[1], "hist_rows": hist[2] or 0,
        "boxes": len(zero_boxes), "box_ship": ship, "box_cards": cards, "preview": preview,
        "board": board, "sets": sets})


@app.post("/settings/sets")
async def settings_sets(request: Request):
    """Release dates typed for recent sets (empty = not known)."""
    form = dict(await request.form())
    with db.engine().begin() as conn:
        for k, v in form.items():
            if not k.startswith("rel_"):
                continue
            eid = int(k[4:])
            try:
                d = dt.date.fromisoformat(v) if v else None
            except ValueError:
                continue
            conn.execute(db.expansions.update().where(db.expansions.c.id == eid).values(release_date=d))
    return RedirectResponse("/settings?saved=1#sets", status_code=303)


@app.post("/settings")
async def settings_save(request: Request):
    form = dict(await request.form())
    with db.engine().begin() as conn:
        errors = settings_mod.save(conn, form)
    if errors:
        from urllib.parse import quote
        return RedirectResponse("/settings?err=" + quote("; ".join(errors)), status_code=303)
    return RedirectResponse("/settings?saved=1", status_code=303)


# ---------- cron (Vercel calls this once a day) ----------
@app.get("/api/cron/orders")
def cron_orders(request: Request):
    if not config.CRON_SECRET or not hmac.compare_digest(request.headers.get("authorization", ""),
                                                         f"Bearer {config.CRON_SECRET}"):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return orders_mod.sync(max_pages=10)


@app.get("/fees.json")
def fee_table():
    return {"zero_fee_rate_with_vat": round(fees.ZERO_FEE_RATE * (1 + fees.VAT), 4),
            "safeguard_bands": fees.SAFEGUARD_BANDS[:-1] + [("over 40", fees.SAFEGUARD_BANDS[-1][1])]}
