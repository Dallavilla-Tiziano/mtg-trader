"""Daily market job: download every Magic set from CardTrader, build a price ladder
per comparable item (card + condition + language + foil), find buy candidates,
estimate sales from copies that disappeared since yesterday, check your shop.

Only CardTrader Zero offers from sellers outside the US and Canada are used for the
ladders: that is what your autopricer follows and what arrives in normal Zero time.
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import statistics
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from sqlalchemy import and_, select

from . import config, db, fees
from .cardtrader import CardTrader

SNAPSHOT_DIR = Path(os.environ.get("SNAPSHOT_DIR", "data/offers"))   # yesterday's offers, for sales


def item_key(blueprint_id: int, ph: dict) -> tuple:
    f = ph.get("mtg_foil")
    return (blueprint_id, ph.get("condition") or "-", ph.get("mtg_language") or "-",
            "-" if f is None else ("foil" if f else "nonfoil"))


def _usable(o: dict) -> bool:
    ph = o.get("properties_hash") or {}
    return not (ph.get("altered") or ph.get("signed") or o.get("graded"))


def process_set(exp: dict, bps: list, prods: dict, ctx: dict) -> dict:
    """Turn one set's offers into ladders, candidates, tracked rows and sales."""
    me, inv_keys, tracked_keys, cats = ctx["me"], ctx["inv_keys"], ctx["tracked_keys"], ctx["cats"]
    bp_by_id = {b["id"]: b for b in bps}
    ladders: dict[tuple, list] = defaultdict(list)       # key -> [(shown, qty, seller, country)]
    competitors: dict[tuple, list] = defaultdict(list)   # inventory key -> other sellers' shown prices
    today_offers = {}                                     # offer id -> (key, qty, seller)
    n_offers = n_zero = own = 0
    for bid, offers in prods.items():
        b = int(bid)
        for o in offers:
            n_offers += 1
            u = o.get("user") or {}
            if not _usable(o):
                continue
            k = item_key(b, o.get("properties_hash") or {})
            qty = o.get("quantity", 1) or 1
            if u.get("id") == me:
                own += 1
                continue
            if not u.get("can_sell_via_hub") or u.get("country_code") in config.SLOW_COUNTRIES:
                continue
            n_zero += 1
            today_offers[o["id"]] = (k, qty, u.get("id"))
            shown = o["price"]["cents"] / 100
            ladders[k].append((shown, qty, u.get("id"), u.get("country_code")))
            if k in inv_keys:
                competitors[k].append(shown)

    # sales estimate: copies gone since yesterday (whole sellers vanishing are ignored)
    sold = defaultdict(int)
    prev_path = SNAPSHOT_DIR / f"{exp['id']}.json.gz"
    if prev_path.exists():
        prev = json.load(gzip.open(prev_path, "rt"))
        sellers_today = {v[2] for v in today_offers.values()}
        for oid, (k, qty, seller) in prev.items():
            if seller == me or seller not in sellers_today:
                continue
            now = today_offers.get(int(oid))
            gone = qty if now is None else max(0, qty - now[1])
            if gone:
                sold[tuple(k)] += gone
    ctx["new_snapshots"][exp["id"]] = {str(oid): [list(v[0]), v[1], v[2]] for oid, v in today_offers.items()}

    cands, tracked = [], []
    floors = {}
    for k, lad in ladders.items():
        lad.sort(key=lambda x: x[0])
        prices = [x[0] for x in lad]
        floor, floor_qty = prices[0], lad[0][1]
        depth = sum(q for p, q, _, _ in lad if p <= floor * 1.10)
        floors[k] = floor
        row = {"blueprint_id": k[0], "condition": k[1], "language": k[2], "foil": k[3],
               "floor": floor, "next_price": prices[1] if len(prices) > 1 else None,
               "third_price": prices[2] if len(prices) > 2 else None,
               "offers": len(prices), "copies": sum(x[1] for x in lad), "depth": depth,
               "sold_est": sold.get(k, 0)}
        if k in tracked_keys:
            tracked.append(row)
        # buy candidate: buy the floor copy, resell at your autopricer's price
        if len(prices) < config.MIN_OFFERS or prices[5] / prices[1] > config.MAX_SPREAD:
            continue
        remaining = ([floor] if floor_qty > 1 else []) + prices[1:]
        resale = fees.autopricer_listing(remaining[:3])
        profit, margin = fees.flip_profit(floor, resale, config.SHIP_IN_PER_CARD, config.DROP_OFF_PER_CARD)
        if profit >= config.MIN_PROFIT and config.MIN_MARGIN <= margin <= config.MAX_MARGIN:
            bp = bp_by_id.get(k[0], {})
            cands.append({"blueprint_id": k[0], "condition": k[1], "language": k[2], "foil": k[3],
                          "name": bp.get("name"), "set_name": exp.get("name"),
                          "category": cats.get(bp.get("category_id"), ""),
                          "buy_price": floor, "buy_qty": floor_qty, "buy_country": lad[0][3],
                          "next_price": prices[1], "third_price": prices[2], "sixth_price": prices[5],
                          "offers": len(prices), "resale_listing": resale,
                          "profit": round(profit, 2), "margin": round(margin, 3),
                          "median_30d": statistics.median(prices[1:6]), "variant_gap": False})
    # variant gap: Near Mint cheaper than the cheapest Slightly Played of the same card
    for c in cands:
        if c["condition"] == "Near Mint":
            sp = floors.get((c["blueprint_id"], "Slightly Played", c["language"], c["foil"]))
            c["variant_gap"] = bool(sp and c["buy_price"] < sp)
    return {"cands": cands, "tracked": tracked, "competitors": dict(competitors),
            "n_offers": n_offers, "n_zero": n_zero, "own": own, "n_items": len(ladders),
            "sold_total": sum(sold.values())}


def run(limit_sets: int | None = None, workers: int = 4, from_dir: str | None = None) -> dict:
    """Run the whole job. `from_dir` replays raw files saved earlier ({eid}_marketplace.json.gz)."""
    t0 = time.time()
    today = dt.date.today()
    eng = db.engine()
    ct = CardTrader()
    me = config.MY_USER_ID or ct.info().get("user_id")
    gid = ct.magic_game_id()
    cats = {c["id"]: c["name"].replace("Magic ", "").strip() for c in ct.categories(gid)}
    exps = sorted(ct.expansions(gid), key=lambda e: -e["id"])
    if limit_sets:
        exps = exps[:limit_sets]

    inventory = ct.inventory()
    inv_keys = {item_key(p["blueprint_id"], p.get("properties_hash") or {}) for p in inventory}
    with eng.connect() as conn:
        watch = {(r.blueprint_id, r.condition, r.language, r.foil) for r in conn.execute(select(db.watchlist))}
        prev_cands = {(r.blueprint_id, r.condition, r.language, r.foil)
                      for r in conn.execute(select(db.candidates).where(db.candidates.c.date >= today - dt.timedelta(days=30)))}
    ctx = {"me": me, "inv_keys": inv_keys, "tracked_keys": inv_keys | watch | prev_cands,
           "cats": cats, "new_snapshots": {}}

    clients = [CardTrader(min_gap_s=0.5) for _ in range(workers)]
    lock = threading.Lock()
    results, errors = [], []

    def one(i, exp):
        if from_dir:
            base = Path(from_dir)
            f_mk, f_bp = base / f"{exp['id']}_marketplace.json.gz", base / f"{exp['id']}_blueprints.json.gz"
            if not f_mk.exists():
                return None
            prods, bps = json.load(gzip.open(f_mk, "rt")), json.load(gzip.open(f_bp, "rt"))
        else:
            c = clients[i % workers]
            bps, prods = c.blueprints(exp["id"]), c.marketplace(exp["id"])
        r = process_set(exp, bps, prods, ctx)
        with lock:
            results.append(r)
        return r

    with ThreadPoolExecutor(workers) as pool:
        futs = {pool.submit(one, i, e): e for i, e in enumerate(exps)}
        for n, fut in enumerate(as_completed(futs), 1):
            try:
                fut.result()
            except Exception as ex:  # one bad set must not stop the run
                errors.append((futs[fut]["id"], str(ex)[:200]))
            if n % 100 == 0:
                print(f"{n}/{len(exps)} sets, {time.time() - t0:.0f}s", flush=True)

    # gather
    cands = [c for r in results for c in r["cands"]]
    tracked = [t for r in results for t in r["tracked"]]
    competitors = {k: v for r in results for k, v in r["competitors"].items()}
    own_visible = sum(r["own"] for r in results)
    stats = {"date": today, "sets": len(results), "offers": sum(r["n_offers"] for r in results),
             "zero_offers": sum(r["n_zero"] for r in results), "items": sum(r["n_items"] for r in results),
             "candidates": len(cands), "my_offers_visible": own_visible}

    # 30-day median floor from history, where it exists
    with eng.connect() as conn:
        hist = defaultdict(list)
        for r in conn.execute(select(db.price_history).where(db.price_history.c.date >= today - dt.timedelta(days=30))):
            hist[(r.blueprint_id, r.condition, r.language, r.foil)].append(r.floor)
    for c in cands:
        h = hist.get((c["blueprint_id"], c["condition"], c["language"], c["foil"]))
        if h and len(h) >= 7:
            c["median_30d"] = statistics.median(h)

    exp_names = {e["id"]: e.get("name") for e in exps}
    shop_rows, alert_rows = shop_check(inventory, competitors, own_visible, today, exp_names)

    with eng.begin() as conn:
        conn.execute(db.market_stats.delete().where(db.market_stats.c.date == today))
        conn.execute(db.market_stats.insert(), [stats])
        db.replace_rows(conn, db.expansions, [{"id": e["id"], "code": e.get("code"), "name": e.get("name")} for e in exps])
        db.replace_rows(conn, db.candidates, [dict(c, date=today) for c in cands],
                        where=db.candidates.c.date == today)
        conn.execute(db.candidates.delete().where(db.candidates.c.date < today - dt.timedelta(days=30)))
        db.replace_rows(conn, db.price_history, [dict(t, date=today) for t in tracked],
                        where=db.price_history.c.date == today)
        conn.execute(db.price_history.delete().where(db.price_history.c.date < today - dt.timedelta(days=config.HISTORY_DAYS)))
        db.replace_rows(conn, db.shop_check, shop_rows)
        db.replace_rows(conn, db.alerts, alert_rows, where=db.alerts.c.date == today)

    # keep today's offers for tomorrow's sales estimate
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    for eid, snap in ctx["new_snapshots"].items():
        with gzip.open(SNAPSHOT_DIR / f"{eid}.json.gz", "wt") as f:
            json.dump(snap, f)

    stats.update(seconds=round(time.time() - t0), errors=len(errors), tracked=len(tracked))
    print(json.dumps({k: str(v) for k, v in stats.items()}), flush=True)
    for e in errors[:10]:
        print("error", e, file=sys.stderr)
    return stats


def shop_check(inventory: list, competitors: dict, own_visible: int, today: dt.date, exp_names: dict):
    """Your listings against your own rule, plus shop alerts."""
    rows, n_min, n_alone = [], 0, 0
    for p in inventory:
        k = item_key(p["blueprint_id"], p.get("properties_hash") or {})
        mine = p["price_cents"] / 100
        comp = sorted(competitors.get(k, []))
        rule = fees.autopricer_listing(comp[:3]) if comp else None
        if not comp:
            status, n_alone = "no competitor", n_alone + 1
        elif abs(mine - rule) <= 0.02:
            status = "at minimum" if mine <= fees.MIN_LISTING else "on rule"
        else:
            status = "below rule" if mine < rule else "above rule"
        if mine <= fees.MIN_LISTING:
            n_min += 1
        rows.append({"product_id": p["id"], "blueprint_id": p["blueprint_id"], "name": p.get("name_en"),
                     "set_name": exp_names.get((p.get("expansion") or {}).get("id"), ""),
                     "condition": k[1], "language": k[2], "foil": k[3], "qty": p.get("quantity"),
                     "my_price": mine, "rule_price": rule, "competitors": len(comp), "status": status,
                     "visible": None, "checked_on": today})
    alerts = []
    if inventory and own_visible == 0:
        alerts.append({"date": today, "kind": "hidden_shop", "level": "high",
                       "message": f"None of your {len(inventory)} listings appear in today's market data. "
                                  "Is vacation mode on?"})
    if n_min:
        net = fees.net_from_sale(fees.MIN_LISTING, config.DROP_OFF_PER_CARD)
        alerts.append({"date": today, "kind": "min_price", "level": "info",
                       "message": f"{n_min} listings sit at the EUR 0.02 minimum; each sale leaves you about "
                                  f"EUR {net:.3f} after the 1-cent fee and the drop-off share."})
    if n_alone:
        alerts.append({"date": today, "kind": "no_competitor", "level": "info",
                       "message": f"{n_alone} listings have no other Zero seller outside the US and Canada: "
                                  "your 3rd-cheapest rule has nothing to follow."})
    return rows, alerts
