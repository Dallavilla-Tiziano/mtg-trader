"""Website: FastAPI app. Vercel detects `app` in this file and serves it as a function."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Form, Request                            # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse  # noqa: E402
from fastapi.templating import Jinja2Templates                       # noqa: E402
from sqlalchemy import desc, func, select                             # noqa: E402

from ctapp import config, db, fees, orders as orders_mod              # noqa: E402

app = FastAPI(title="mtg-trader", docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=str(ROOT / "web" / "templates"))
COOKIE = "mtg_session"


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


def _open_orders(conn):
    rows = conn.execute(select(db.orders).where(db.orders.c.state == "paid")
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
                     .where(db.orders.c.zero, db.orders.c.state == "hub_pending")).one()
    return {"orders": r[0] or 0, "cards": r[1] or 0, "value": r[2] or 0.0}


def _last_run(conn, kind):
    return conn.execute(select(db.runs).where(db.runs.c.kind.in_([kind, "all"]))
                        .order_by(desc(db.runs.c.started_at)).limit(1)).first()


# ---------- pages ----------
@app.get("/", response_class=HTMLResponse)
def today(request: Request):
    with db.engine().connect() as conn:
        d = _latest_date(conn, db.market_stats)
        stats = conn.execute(select(db.market_stats).where(db.market_stats.c.date == d)).first() if d else None
        top = conn.execute(select(db.candidates).where(db.candidates.c.date == d)
                           .where(db.candidates.c.buy_price <= 50)
                           .order_by(desc(db.candidates.c.profit)).limit(10)).fetchall() if d else []
        alerts = conn.execute(select(db.alerts).where(db.alerts.c.date == d)).fetchall() if d else []
        ctx = {"stats": stats, "top": top, "alerts": alerts, "open_orders": _open_orders(conn),
               "week": _week_so_far(conn), "market_run": _last_run(conn, "market"),
               "orders_run": _last_run(conn, "orders"), "page": "today"}
    return templates.TemplateResponse(request, "today.html", ctx)


@app.get("/buy", response_class=HTMLResponse)
def buy(request: Request):
    with db.engine().connect() as conn:
        d = _latest_date(conn, db.candidates)
        rows = conn.execute(select(db.candidates).where(db.candidates.c.date == d)
                            .order_by(desc(db.candidates.c.profit))).fetchall() if d else []
    return templates.TemplateResponse(request, "buy.html", {"rows": rows, "date": d, "page": "buy",
                                      "ship_in": config.SHIP_IN_PER_CARD})


@app.get("/orders", response_class=HTMLResponse)
def orders_page(request: Request):
    with db.engine().connect() as conn:
        opened = _open_orders(conn)
        for o in opened:
            o["lines"] = orders_mod.pick_list(conn, o["id"])
        ctx = {"open_orders": opened, "week": _week_so_far(conn), "orders_run": _last_run(conn, "orders"),
               "sort": ", then ".join(k.replace("_", " ").replace("expansion", "set") for k in config.PICK_SORT), "page": "orders"}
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


@app.get("/shop", response_class=HTMLResponse)
def shop(request: Request):
    with db.engine().connect() as conn:
        rows = conn.execute(select(db.shop_check).order_by(db.shop_check.c.status, desc(db.shop_check.c.my_price))).fetchall()
        d = _latest_date(conn, db.alerts)
        alerts = conn.execute(select(db.alerts).where(db.alerts.c.date == d)).fetchall() if d else []
    counts = {}
    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
    return templates.TemplateResponse(request, "shop.html", {"rows": rows, "counts": counts,
                                      "alerts": alerts, "page": "shop"})


@app.get("/history", response_class=HTMLResponse)
def history(request: Request):
    with db.engine().connect() as conn:
        rows = conn.execute(select(db.orders).where(db.orders.c.paid_at.is_not(None))
                            .order_by(desc(db.orders.c.paid_at))).fetchall()
    weeks = {}
    for r in rows:
        y, w, _ = r.paid_at.isocalendar()
        k = f"{y}-W{w:02d}"
        a = weeks.setdefault(k, {"week": k, "orders": 0, "cards": 0, "subtotal": 0.0, "fee": 0.0, "zero": 0})
        a["orders"] += 1
        a["cards"] += r.cards or 0
        a["subtotal"] += r.subtotal or 0
        a["fee"] += r.fee or 0
        a["zero"] += 1 if r.zero else 0
    totals = {k: sum(w[k] for w in weeks.values()) for k in ("orders", "cards", "subtotal", "fee")}
    return templates.TemplateResponse(request, "history.html", {"weeks": list(weeks.values()), "orders": rows[:50],
                                      "totals": totals, "page": "history"})


# ---------- cron (Vercel calls this once a day) ----------
@app.get("/api/cron/orders")
def cron_orders(request: Request):
    if not config.CRON_SECRET or request.headers.get("authorization") != f"Bearer {config.CRON_SECRET}":
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return orders_mod.sync(max_pages=10)


@app.get("/fees.json")
def fee_table():
    return {"zero_fee_rate_with_vat": round(fees.ZERO_FEE_RATE * (1 + fees.VAT), 4),
            "safeguard_bands": fees.SAFEGUARD_BANDS[:-1] + [("over 40", fees.SAFEGUARD_BANDS[-1][1])]}
