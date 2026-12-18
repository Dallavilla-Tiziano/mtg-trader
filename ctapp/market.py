"""Daily market job. For every Magic set on CardTrader:

1. build a price ladder per comparable item (card + condition + language + foil) from
   CardTrader Zero offers of sellers outside the countries you ignore;
2. estimate sales from copies that disappeared since yesterday;
3. save the day's numbers of every item to the price history (history.py);
4. compute trends from that history and produce buy and sell signals (signals.py);
5. check your own listings against your autopricer's rule.

Nothing here buys anything or changes a price: the CardTrader client only reads.
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
from sqlalchemy import and_, distinct, func, select

from . import db, fees, history, portfolio, settings as settings_mod, signals
from .cardtrader import CardTrader
from .recheck import item_key, usable as _usable   # same offer filter as the hourly re-check
from .trends import SetHistory

SNAPSHOT_DIR = Path(os.environ.get("SNAPSHOT_DIR", "data/offers"))   # yesterday's offers, for sales


# ---------- where the data comes from ----------
class LiveSource:
    """CardTrader API (read only)."""

    def __init__(self, workers: int = 4):
        self.ct = CardTrader()
        self.clients = [CardTrader(min_gap_s=0.5) for _ in range(workers)]

    def me(self):
        from . import config
        return config.MY_USER_ID or self.ct.info().get("user_id")

    def catalog(self):
        gid = self.ct.magic_game_id()
        return self.ct.categories(gid), self.ct.expansions(gid)

    def inventory(self):
        return self.ct.inventory()

    def set_data(self, i, exp):
        c = self.clients[i % len(self.clients)]
        return c.blueprints(exp["id"]), c.marketplace(exp["id"])


class ReplaySource:
    """Files saved earlier ({eid}_marketplace.json.gz, {eid}_blueprints.json.gz), for tests."""

    def __init__(self, folder, catalog_file, inventory_file=None, me=0, blueprints_fallback=None):
        self.folder, self.me_id = Path(folder), me
        self.cat = json.load(open(catalog_file))
        self.inv = json.load(gzip.open(inventory_file, "rt")) if inventory_file else []
        self.bp_fallback = Path(blueprints_fallback) if blueprints_fallback else None

    def me(self):
        return self.me_id

    def catalog(self):
        gid = next(g["id"] for g in self.cat["games"] if g["name"] == "Magic")
        return ([c for c in self.cat["categories"] if c.get("game_id") == gid],
                [e for e in self.cat["expansions"] if e.get("game_id") == gid])

    def inventory(self):
        return self.inv

    def set_data(self, i, exp):
        mk = self.folder / f"{exp['id']}_marketplace.json.gz"
        if not mk.exists():
            return None, None
        bp = self.folder / f"{exp['id']}_blueprints.json.gz"
        if not bp.exists() and self.bp_fallback:
            bp = self.bp_fallback / bp.name
        return json.load(gzip.open(bp, "rt")), json.load(gzip.open(mk, "rt"))


# ---------- one set ----------
def build_ladders(prods: dict, ctx: dict):
    me, inv_keys, slow = ctx["me"], ctx["inv_keys"], ctx["s"]["slow"]
    ladders = defaultdict(list)       # key -> [(shown, qty, seller, country)]
    competitors = defaultdict(list)   # your listing key -> other sellers' shown prices
    today_offers = {}                 # offer id -> (key, qty, seller)
    direct = defaultdict(list)        # key -> [(shown, qty, seller, country, username)]: sellers outside Zero
    direct_set = ctx["s"].get("direct_set") or set()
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
            if not u.get("can_sell_via_hub"):
                if u.get("country_code") in direct_set:
                    direct[k].append((o["price"]["cents"] / 100, qty, u.get("id"), u.get("country_code"),
                                      u.get("username") or ""))
                continue
            if u.get("country_code") in slow:
                continue
            n_zero += 1
            today_offers[o["id"]] = (k, qty, u.get("id"))
            shown = o["price"]["cents"] / 100
            ladders[k].append((shown, qty, u.get("id"), u.get("country_code")))
            if k in inv_keys:
                competitors[k].append(shown)
    for lad in ladders.values():
        lad.sort(key=lambda x: x[0])
    for lad in direct.values():
        lad.sort(key=lambda x: x[0])
    return ladders, competitors, today_offers, n_offers, n_zero, own, direct


def estimate_sales(eid: int, today_offers: dict, me) -> dict:
    """Copies gone since yesterday's snapshot; sellers who vanished entirely are ignored
    (vacation mode looks like a sell-out)."""
    sold = defaultdict(int)
    prev_path = SNAPSHOT_DIR / f"{eid}.json.gz"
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
    return sold


def _write_snapshot(eid: int, today_offers: dict):
    """Today's offers, for tomorrow's sales estimate (only this set reads this file).
    Written piece by piece to keep memory low on big sets."""
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SNAPSHOT_DIR / f"{eid}.json.gz.tmp"
    with gzip.open(tmp, "wt") as fh:
        fh.write("{")
        for n, (oid, (k, qty, seller)) in enumerate(today_offers.items()):
            fh.write(("," if n else "") + json.dumps(str(oid)) + ":" + json.dumps([list(k), qty, seller]))
        fh.write("}")
    tmp.replace(SNAPSHOT_DIR / f"{eid}.json.gz")


def analyse_set(exp: dict, data: dict, ctx: dict) -> dict:
    """data = {'bps': [...], 'prods': {...}}; the raw offers are dropped as soon as the
    ladders are built (big sets take gigabytes as Python objects)."""
    eid, day, s = exp["id"], ctx["day"], ctx["s"]
    bps = data.pop("bps")
    ladders, competitors, today_offers, n_offers, n_zero, own, direct = build_ladders(data.pop("prods"), ctx)
    sold = estimate_sales(eid, today_offers, ctx["me"])
    if not ctx["dry_run"]:
        _write_snapshot(eid, today_offers)
    del today_offers

    keys = sorted(ladders, key=history.code)
    codes = np.array([history.code(k) for k in keys], dtype=np.int64)
    vals = {"floor": np.array([round(ladders[k][0][0] * 100) for k in keys], dtype=np.int64),
            "p3": np.array([round(ladders[k][2][0] * 100) if len(ladders[k]) > 2 else 0 for k in keys], dtype=np.int64),
            "offers": np.array([len(ladders[k]) for k in keys], dtype=np.int64),
            "copies": np.array([sum(x[1] for x in ladders[k]) for k in keys], dtype=np.int64),
            "sold": np.array([sold.get(k, 0) for k in keys], dtype=np.int64)}
    today_state = {int(c): (int(vals["floor"][i]), int(vals["p3"][i]), int(vals["offers"][i]),
                            int(vals["copies"][i]), int(vals["sold"][i])) for i, c in enumerate(codes)}

    eng = ctx["engine"]
    with eng.connect() as conn:
        hist = SetHistory.load(conn, eid, day, days=90)
    feats = hist.features(codes, vals, day)
    index = {k: i for i, k in enumerate(keys)}

    bp_by_id = {b["id"]: b for b in bps}
    meta = {"set_name": exp.get("name") or "", "eid": eid, "bp": bp_by_id, "cats": ctx["cats"],
            "young_days": ctx["young_sets"].get(eid), "young_text": ctx["young_text"].get(eid), "direct": direct}
    sigs = signals.for_set(ladders, index, feats, competitors, meta, ctx)
    reprints = (signals.find_reprints(bps, eid, meta["set_name"], ctx["cats"], ctx["known_bp_ids"],
                                      ctx["names"], day) if ctx["bp_counts"].get(eid) != len(bps) else [])
    tracked = signals.tracked_rows(ladders, index, feats, hist, meta, ctx)
    outcomes = signals.outcomes_for_set(ladders, bp_by_id, ctx)

    if not ctx["dry_run"]:
        with eng.begin() as conn:
            history.store_day(conn, day, eid, today_state, hist.prev_state)
            if ctx["bp_counts"].get(eid) != len(bps):
                cats = ctx["cats"]
                db.replace_rows(conn, db.blueprints, [
                    {"id": b["id"], "name": b.get("name"), "expansion_id": eid,
                     "category": cats.get(b.get("category_id"), ""),
                     "collector_number": str((b.get("fixed_properties") or {}).get("collector_number") or "")[:20],
                     "rarity": str((b.get("fixed_properties") or {}).get("mtg_rarity") or "")[:30]}
                    for b in bps], where=db.blueprints.c.expansion_id == eid)
    return {"eid": eid, "signals": sigs, "tracked": tracked, "outcomes": outcomes, "reprints": reprints,
            "competitors": dict(competitors),
            "n_offers": n_offers, "n_zero": n_zero, "own": own, "n_items": len(ladders),
            "sold_total": int(sum(sold.values()))}


# ---------- the whole run ----------
def run(limit_sets: int | None = None, workers: int = 4, source=None, day: dt.date | None = None,
        dry_run: bool = False) -> dict:
    t0 = time.time()
    day = day or dt.date.today()
    eng = db.engine()
    src = source or LiveSource(workers)
    with eng.connect() as conn:
        s = settings_mod.load(conn)
        book = portfolio.load(conn, s)
        watch = {(r.blueprint_id, r.condition, r.language, r.foil) for r in conn.execute(select(db.watchlist))}
        bask = {(r.blueprint_id, r.condition, r.language, r.foil) for r in conn.execute(select(db.basket))}
        past = conn.execute(select(db.signals).where(and_(
            db.signals.c.side == "buy", db.signals.c.date >= day - dt.timedelta(days=90),
            db.signals.c.date < day))).fetchall()
        recent_sig = {(r.blueprint_id, r.condition, r.language, r.foil) for r in past
                      if r.date >= day - dt.timedelta(days=30)}
        bp_counts = dict(conn.execute(select(db.blueprints.c.expansion_id, func.count())
                                      .group_by(db.blueprints.c.expansion_id)).fetchall())
        recent_shocks = {(r.blueprint_id, r.condition, r.language, r.foil) for r in conn.execute(
            select(db.signals).where(db.signals.c.kind == "buyout", db.signals.c.date >= day - dt.timedelta(days=14),
                                     db.signals.c.date < day))}
        known_exps = {r.id: r for r in conn.execute(select(db.expansions))}
        # card name -> older sets that have it, to spot reprints. Older = before the app or seen 90+ days ago,
        # so companion products of the same release (collector editions, welcome decks) don't count
        old_sets = {e.id for e in known_exps.values()
                    if (e.first_seen is None or (day - e.first_seen).days >= 90) and not signals.is_minor_product(e.name)}
        names = defaultdict(set)
        known_bp_ids = set()
        for bid, name, eid_, cat in conn.execute(select(db.blueprints.c.id, db.blueprints.c.name,
                                                        db.blueprints.c.expansion_id, db.blueprints.c.category)):
            known_bp_ids.add(bid)
            if cat == "Single Card" and name and eid_ in old_sets:
                names[name].add(eid_)
        rp_rows = conn.execute(select(db.reprints).where(
            db.reprints.c.first_seen >= day - dt.timedelta(days=s["reprint_days"]))).fetchall()

    me = src.me()
    cat_list, exps = src.catalog()
    cats = {c["id"]: c["name"].replace("Magic ", "").strip() for c in cat_list}
    exps = sorted(exps, key=lambda e: -e["id"])
    if limit_sets:
        exps = exps[:limit_sets]
    inventory = src.inventory()
    inv_keys = {item_key(p["blueprint_id"], p.get("properties_hash") or {}) for p in inventory}
    inv_by_key = defaultdict(list)
    for p in inventory:
        inv_by_key[item_key(p["blueprint_id"], p.get("properties_hash") or {})].append(p)
    past_by_bp = defaultdict(list)
    for r in past:
        past_by_bp[r.blueprint_id].append(r)

    # young sets: no buy ideas until their prices settle
    young, young_text = {}, {}
    for e in exps:
        k = known_exps.get(e["id"])
        if k is not None:
            start, typed = (k.release_date, True) if k.release_date else (k.first_seen, False)
        else:
            start, typed = (None if not known_exps else day), False      # empty table: first run, sets are old
        if start is None:
            continue
        age = (day - start).days
        if age < s["new_set_weeks"] * 7:
            young[e["id"]] = age
            if typed:
                young_text[e["id"]] = (f"comes out in {-age} days" if age < 0 else f"came out {age} days ago")
            else:
                young_text[e["id"]] = "appeared on CardTrader today" if age == 0 else f"appeared on CardTrader {age} days ago"

    tracked_keys = inv_keys | watch | bask | recent_sig | set(book.lots)
    ctx = {"me": me, "s": s, "day": day, "dry_run": dry_run, "engine": eng, "cats": cats,
           "inv_keys": inv_keys, "inv_by_bp": signals.ByBlueprint(inv_by_key.items()), "book": book,
           "past_by_bp": past_by_bp, "tracked_by_bp": signals.ByBlueprint((k, None) for k in tracked_keys),
           "bp_counts": bp_counts, "recent_shocks": recent_shocks, "young_sets": young, "young_text": young_text,
           "known_bp_ids": known_bp_ids, "names": names}

    lock = threading.Lock()
    results, errors = [], []

    def one(i, exp):
        data = dict(zip(("bps", "prods"), src.set_data(i, exp)))
        if data["prods"] is None:
            return None
        r = analyse_set(exp, data, ctx)
        with lock:
            results.append(r)
        return r

    with ThreadPoolExecutor(workers) as pool:
        futs = {pool.submit(one, i, e): e for i, e in enumerate(exps)}
        for n, fut in enumerate(as_completed(futs), 1):
            try:
                fut.result()
            except Exception as ex:  # one bad set must not stop the run
                errors.append((futs[fut]["id"], f"{type(ex).__name__}: {str(ex)[:200]}"))
            if n % 100 == 0:
                import resource
                peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
                print(f"{n}/{len(exps)} sets, {time.time() - t0:.0f}s, peak memory {peak:.0f} MB", flush=True)

    sigs = [x for r in results for x in r["signals"]]
    tracked_rows = [x for r in results for x in r["tracked"]]
    outcome_rows = [x for r in results for x in r["outcomes"]]
    competitors = {k: v for r in results for k, v in r["competitors"].items()}
    own_visible = sum(r["own"] for r in results)
    exp_names = {e["id"]: e.get("name") for e in exps}
    shop_rows, alert_rows = shop_check(inventory, competitors, own_visible, day, exp_names, s, book)
    sigs += signals.undercut_rows(shop_rows, day)

    # reprints: recent ones from the database plus today's
    new_reprints = [x for r in results for x in r["reprints"]]
    reprinted = {}
    for r in [x._mapping for x in rp_rows] + new_reprints:
        d = reprinted.setdefault(r["name"], {"set_name": r["set_name"], "first_seen": r["first_seen"], "new_ids": set()})
        d["new_ids"].add(r["blueprint_id"])
        if r["first_seen"] < d["first_seen"]:
            d["first_seen"], d["set_name"] = r["first_seen"], r["set_name"]
    sigs, n_reprint_dropped = signals.drop_reprinted(sigs, reprinted)
    sigs += signals.reprint_rows(shop_rows, reprinted)

    with eng.begin() as conn:
        hist_days = conn.execute(select(func.count(distinct(db.price_days.c.date)))).scalar() or 0
        stats = {"date": day, "sets": len(results), "offers": sum(r["n_offers"] for r in results),
                 "zero_offers": sum(r["n_zero"] for r in results), "items": sum(r["n_items"] for r in results),
                 "candidates": sum(1 for x in sigs if x["side"] == "buy"), "my_offers_visible": own_visible,
                 "history_days": hist_days, "signals": len(sigs)}
        alert_rows += housekeeping_alerts(conn, day, hist_days, s)
        if not dry_run:
            conn.execute(db.market_stats.delete().where(db.market_stats.c.date == day))
            conn.execute(db.market_stats.insert(), [stats])
            for e in exps:              # keep first_seen and typed release dates
                k = known_exps.get(e["id"])
                if k is None:
                    conn.execute(db.expansions.insert(), [{"id": e["id"], "code": e.get("code"), "name": e.get("name"),
                                                           "first_seen": day if known_exps else None}])
                elif (k.code, k.name) != (e.get("code"), e.get("name")):
                    conn.execute(db.expansions.update().where(db.expansions.c.id == e["id"])
                                 .values(code=e.get("code"), name=e.get("name")))
            for x in new_reprints:
                conn.execute(db.reprints.delete().where(db.reprints.c.blueprint_id == x["blueprint_id"]))
                conn.execute(db.reprints.insert(), [x])
            db.replace_rows(conn, db.signals, [dict(x, date=day) for x in sigs], where=db.signals.c.date == day)
            conn.execute(db.signals.delete().where(db.signals.c.date < day - dt.timedelta(days=180)))
            db.replace_rows(conn, db.outcomes, [dict(x, checked_on=day) for x in outcome_rows])
            db.replace_rows(conn, db.tracked, [dict(x, date=day) for x in tracked_rows])
            score_forecasts(conn, day, tracked_rows)
            conn.execute(db.price_history.delete())           # replaced by price_days
            db.replace_rows(conn, db.shop_check, shop_rows)
            db.replace_rows(conn, db.alerts, alert_rows, where=db.alerts.c.date == day)

    stats.update(seconds=round(time.time() - t0), errors=len(errors), tracked=len(tracked_rows),
                 reprints_new=len(new_reprints), reprint_ideas_hidden=n_reprint_dropped,
                 buyouts=sum(1 for x in sigs if x["kind"] == "buyout"), young_sets=len(young))
    print(json.dumps({k: str(v) for k, v in stats.items()}), flush=True)
    for e in errors[:10]:
        print("error", e, file=sys.stderr)
    if errors and len(errors) > max(5, len(exps) // 10):
        raise RuntimeError(f"{len(errors)} sets failed, e.g. {errors[0]}")
    return stats


def score_forecasts(conn, day, tracked_rows):
    """Compare projections that came due with today's price, then save today's projections."""
    from sqlalchemy import bindparam
    f = db.forecasts.c
    now = {(t["blueprint_id"], t["condition"], t["language"], t["foil"]): t["floor"] for t in tracked_rows}
    due = conn.execute(select(db.forecasts).where(f.target_date <= day, f.scored_on.is_(None))).fetchall()
    upd = [{"m": r.made_on, "b": r.blueprint_id, "c": r.condition, "l": r.language, "fo": r.foil,
            "a": now[(r.blueprint_id, r.condition, r.language, r.foil)]}
           for r in due if now.get((r.blueprint_id, r.condition, r.language, r.foil))]
    if upd:
        conn.execute(db.forecasts.update().where(and_(
            f.made_on == bindparam("m"), f.blueprint_id == bindparam("b"), f.condition == bindparam("c"),
            f.language == bindparam("l"), f.foil == bindparam("fo"))).values(actual=bindparam("a"), scored_on=day), upd)
    rows = [{"made_on": day, "blueprint_id": t["blueprint_id"], "condition": t["condition"], "language": t["language"],
             "foil": t["foil"], "target_date": day + dt.timedelta(days=14), "last_price": t["floor"],
             "mid": t["forecast_14d"], "low": t["forecast_low"], "high": t["forecast_high"]}
            for t in tracked_rows if t.get("forecast_14d") and t.get("floor")]
    db.replace_rows(conn, db.forecasts, rows, where=f.made_on == day)
    conn.execute(db.forecasts.delete().where(f.made_on < day - dt.timedelta(days=60)))


def housekeeping_alerts(conn, day, hist_days, s=None):
    out = []
    if s and dt.date(2027, 1, 1) <= day < dt.date(2027, 2, 1) and abs(s["zero_fee_rate"] - 0.07) < 1e-9:
        out.append({"date": day, "kind": "fee_check", "level": "info",
                    "message": "Your 7% Zero fee was guaranteed until 31 December 2026. Check the fee page on CardTrader "
                               "and, if it changed (for example to 7.3%), update it in Settings."})
    size = db.size_mb(conn)
    if size is not None and size > 400:
        out.append({"date": day, "kind": "db_size", "level": "high" if size > 470 else "info",
                    "message": f"The database uses {size:.0f} MB of the free plan's 512 MB. "
                               "Price history will need trimming or a bigger plan soon."})
    if hist_days < 14:
        out.append({"date": day, "kind": "history", "level": "info",
                    "message": f"Price history: {hist_days} day{'s' if hist_days != 1 else ''} so far. "
                               "Confidence levels and trend signals need about 2 weeks; forecasts 3 weeks."})
    return out


def shop_check(inventory: list, competitors: dict, own_visible: int, today: dt.date, exp_names: dict,
               s: dict | None = None, book=None):
    """Your listings against your own rule, plus shop alerts."""
    s = s or settings_mod.derive(settings_mod.defaults())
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
        lot = book.lots.get(k) if book else None
        rows.append({"product_id": p["id"], "blueprint_id": p["blueprint_id"], "name": p.get("name_en"),
                     "set_name": exp_names.get((p.get("expansion") or {}).get("id"), ""),
                     "condition": k[1], "language": k[2], "foil": k[3], "qty": p.get("quantity"),
                     "my_price": mine, "rule_price": rule, "competitors": len(comp), "status": status,
                     "visible": None, "checked_on": today,
                     "location": (p.get("user_data_field") or "")[:200] or None,
                     "unit_cost": round(lot.unit_cost, 2) if lot else None,
                     "last_sale": book.last_sale.get(k) if book else None})
    alerts = []
    if inventory and own_visible == 0:
        alerts.append({"date": today, "kind": "hidden_shop", "level": "high",
                       "message": f"None of your {len(inventory)} listings appear in today's market data. "
                                  "Is vacation mode on?"})
    if n_min:
        net = fees.net_from_sale(fees.MIN_LISTING, s["drop_off_per_card"], s["zero_fee_rate"], s["vat"])
        alerts.append({"date": today, "kind": "min_price", "level": "info",
                       "message": f"{n_min} listings sit at the EUR 0.02 minimum; each sale leaves you about "
                                  f"EUR {net:.3f} after the 1-cent fee and the drop-off share."})
    if n_alone:
        alerts.append({"date": today, "kind": "no_competitor", "level": "info",
                       "message": f"{n_alone} listings have no other Zero seller outside the countries you ignore: "
                                  "your 3rd-cheapest rule has nothing to follow."})
    return rows, alerts
