"""Buy, sell and reprice signals, with a confidence level.

Buy
- underpriced: the cheapest copy can be resold at your autopricer's price with profit
  after every cost, on a steady ladder priced by at least 3 different sellers.
- variant_gap: a Near Mint copy cheaper than the cheapest Slightly Played one, or a foil
  cheaper than the non-foil, both with at least 3 offers.
- supply_drying: copies on sale falling for a week while the floor rises and estimated
  sales go up. Speculative.
- sealed_oop: a sealed product whose floor creeps up over 2 weeks while the number of
  copies on sale shrinks. Long hold.
Sell (your listings)
- spike: 30%+ above its 90-day median and other sellers adding copies.
- target_reached: selling now leaves your cost plus your target margin.
- dead_stock: no sale for 60 days while the floor drifts down.
- undercut: someone lists below your autopricer's rule (it should react by itself).

Confidence comes from four checks on the resale reference (the 3rd-cheapest price):
enough offers, two weeks of history, today within 20% of its 30-day median, and a steady
price over 14 days. 4 checks: high, 3: medium, fewer: low ("have a look" only)."""
from __future__ import annotations

import math
from collections import defaultdict

from . import fees, history


def _nan(x) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x))


def confidence(offers: int, days: int, ref_now_c, ref_med30_c, ref_cv14, cap: str | None = None):
    checks = [offers >= 10, days >= 14,
              (not _nan(ref_med30_c) and days >= 7 and ref_now_c and abs(ref_now_c - ref_med30_c) <= 0.2 * ref_med30_c),
              (not _nan(ref_cv14) and ref_cv14 <= 0.15)]
    score = int(sum(bool(c) for c in checks))
    label = "high" if score == 4 else "medium" if score == 3 else "low"
    if cap == "medium" and label == "high":
        label = "medium"
    return label, score


def _accepted(k, s) -> bool:
    if k[1] == "-":
        return True
    return k[1] in s["cond_ok"] and (not s["lang_ok"] or k[2] in s["lang_ok"])


def _version(k) -> str:
    if k[1] == "-":
        return "sealed"
    return f"{k[1]} · {k[2]}" + (" · foil" if k[3] == "foil" else "")


def _row(kind, side, k, meta, **kw):
    bp = meta["bp"].get(k[0], {})
    r = {"kind": kind, "side": side, "blueprint_id": k[0], "condition": k[1], "language": k[2], "foil": k[3],
         "name": bp.get("name"), "set_name": meta["set_name"],
         "category": meta["cats"].get(bp.get("category_id"), ""),
         "price": None, "qty": None, "target": None, "profit": None, "margin": None, "cash": None,
         "offers": None, "confidence": "low", "score": 0, "seller_country": None, "detail": ""}
    r.update(kw)
    for f in ("price", "target", "profit", "cash"):
        if r[f] is not None:
            r[f] = round(float(r[f]), 2)
    if r["margin"] is not None:
        r["margin"] = round(float(r["margin"]), 3)
    return r


def _f(feats, name, i):
    v = feats[name][i]
    return None if isinstance(v, float) and math.isnan(v) else float(v)


def for_set(ladders: dict, index: dict, feats: dict, competitors: dict, meta: dict, ctx: dict) -> list:
    s, out = ctx["s"], []
    rate, vat, ship_in, dop = s["zero_fee_rate"], s["vat"], s["ship_in_per_card"], s["drop_off_per_card"]

    def flip(buy, resale):
        return fees.flip_profit(buy, resale, ship_in, dop, rate, vat)

    def conf(k, cap=None):
        i, lad = index[k], ladders[k]
        ref_now = round(lad[2][0] * 100) if len(lad) > 2 else None
        return confidence(len(lad), int(feats["days"][i]), ref_now,
                          _f(feats, "p3_med30", i), _f(feats, "p3_cv14", i), cap)

    def ok_profit(p, m):
        return p >= s["min_profit"] and s["min_margin"] <= m <= s["max_margin"]

    underpriced = set()
    for k, lad in ladders.items():
        if not _accepted(k, s):
            continue
        prices = [x[0] for x in lad]
        floor, fq = lad[0][0], lad[0][1]
        # underpriced: buy the floor, resell at your autopricer's price
        sellers_next = len({x[2] for x in lad[1:6]})
        if len(prices) >= s["min_offers"] and prices[5] / prices[1] <= s["max_spread"] and sellers_next >= 3:
            remaining = ([floor] if fq > 1 else []) + prices[1:]
            resale = fees.autopricer_listing(remaining[:3])
            p, m = flip(floor, resale)
            if ok_profit(p, m):
                c, sc = conf(k)
                underpriced.add(k)
                out.append(_row("underpriced", "buy", k, meta, price=floor, qty=fq, target=resale, profit=p,
                                margin=m, cash=floor + ship_in, offers=len(prices), confidence=c, score=sc,
                                seller_country=lad[0][3],
                                detail=f"Next offers €{prices[1]:.2f}, €{prices[2]:.2f}; you would list at €{resale:.2f}."))

    # variant gaps
    for k, lad in ladders.items():
        if not _accepted(k, s) or k in underpriced or len(lad) < 3:
            continue
        other, why = None, ""
        if k[1] == "Near Mint":
            other, why = ladders.get((k[0], "Slightly Played", k[2], k[3])), "Slightly Played"
        if (other is None or len(other) < 3) and k[3] == "foil":
            other, why = ladders.get((k[0], k[1], k[2], "nonfoil")), "non-foil"
        if other is None or len(other) < 3 or lad[0][0] >= other[0][0]:
            continue
        # conservative resale: just under the cheapest copy of the other version, and never above
        # what your autopricer would ask on this version's own ladder
        own = ([lad[0][0]] if lad[0][1] > 1 else []) + [x[0] for x in lad[1:]]
        resale = fees.autopricer_listing([other[0][0]])
        if own:
            resale = min(resale, fees.autopricer_listing(own[:3]))
        p, m = flip(lad[0][0], resale)
        if ok_profit(p, m):
            c, sc = conf(k)
            out.append(_row("variant_gap", "buy", k, meta, price=lad[0][0], qty=lad[0][1], target=resale, profit=p,
                            margin=m, cash=lad[0][0] + ship_in, offers=len(lad), confidence=c, score=sc,
                            seller_country=lad[0][3],
                            detail=f"Cheapest {why} copy costs €{other[0][0]:.2f}; this one €{lad[0][0]:.2f}. "
                                   f"Resale counted just under the {why} price: €{resale:.2f}."))

    # trends: need history
    for k, lad in ladders.items():
        i = index[k]
        days = int(feats["days"][i])
        if days < 8 or not _accepted(k, s) or len(lad) < 3:
            continue
        f_now, c_now = lad[0][0] * 100, sum(x[1] for x in lad)
        prices = [x[0] for x in lad]
        f7, c7 = _f(feats, "floor_7", i), _f(feats, "copies_7", i)
        sold7, sold3, sold47 = feats["sold_7"][i], feats["sold_3"][i], feats["sold_4to7"][i]
        steps = feats["copies_down_steps"][i]
        remaining = ([prices[0]] if lad[0][1] > 1 else []) + prices[1:]
        resale = fees.autopricer_listing(remaining[:3])
        p, m = flip(prices[0], resale)
        if (k[1] != "-" and f_now >= 100 and f7 and c7 and c_now <= 0.8 * c7 and f_now >= 1.10 * f7
                and sold7 >= 3 and sold3 / 3 > sold47 / 4 and steps >= 4):
            sc = sum([len(lad) >= 10, days >= 14, sold7 >= 5, steps >= 5])
            out.append(_row("supply_drying", "buy", k, meta, price=prices[0], qty=lad[0][1], target=resale,
                            profit=p, margin=m, cash=prices[0] + ship_in, offers=len(lad),
                            confidence="medium" if sc >= 3 else "low", score=int(sc), seller_country=lad[0][3],
                            detail=f"Copies on sale {int(c7)} a week ago, {c_now} now; floor "
                                   f"{(f_now / f7 - 1) * 100:+.0f}% in 7 days; about {int(sold7)} sold this week. "
                                   "Speculative: keep the stake small."))
        f14, c14 = _f(feats, "floor_14", i), _f(feats, "copies_14", i)
        if k[1] == "-" and days >= 15 and f14 and c14 and f_now >= 1.10 * f14 and c_now <= 0.8 * c14:
            sc = sum([len(lad) >= 5, days >= 30, sold7 >= 1, steps >= 3])
            out.append(_row("sealed_oop", "buy", k, meta, price=prices[0], qty=lad[0][1], target=resale,
                            profit=p, margin=m, cash=prices[0] + ship_in, offers=len(lad),
                            confidence="medium" if sc >= 3 else "low", score=int(sc), seller_country=lad[0][3],
                            detail=f"Floor {(f_now / f14 - 1) * 100:+.0f}% in 14 days while copies on sale went "
                                   f"from {int(c14)} to {c_now}. Long hold: cash stays locked for months."))

    out += sell_side(ladders, index, feats, competitors, meta, ctx)
    return out


def sell_side(ladders, index, feats, competitors, meta, ctx) -> list:
    s, day, book, out = ctx["s"], ctx["day"], ctx["book"], []
    rate, vat, dop = s["zero_fee_rate"], s["vat"], s["drop_off_per_card"]
    for k, prods in ctx["inv_by_bp"].get_items(meta["bp"]):
        my_price = min(p["price_cents"] for p in prods) / 100
        qty = sum(p.get("quantity") or 0 for p in prods)
        comp = sorted(competitors.get(k, []))
        rule = fees.autopricer_listing(comp[:3]) if comp else None
        i = index.get(k)
        days = int(feats["days"][i]) if i is not None else 0
        lad = ladders.get(k)
        if i is not None and days >= 30 and lad and len(lad) > 2:
            med90 = _f(feats, "p3_med90", i)
            c7 = _f(feats, "copies_7", i)
            p3 = lad[2][0] * 100
            c_now = sum(x[1] for x in lad)
            if med90 and c7 and p3 >= (1 + s["spike_pct"]) * med90 and c_now > c7:
                out.append(_row("spike", "sell", k, meta, price=my_price, qty=qty, target=rule, offers=len(lad),
                                confidence="medium", score=3,
                                detail=f"Market price €{p3 / 100:.2f} is {(p3 / med90 - 1) * 100:.0f}% above its "
                                       f"90-day median (€{med90 / 100:.2f}) and sellers are adding copies "
                                       f"({int(c7)} → {c_now}). Sell what you hold before the floor drops."))
        lot = book.lots.get(k)
        if lot and lot.qty:
            at = rule if rule and not math.isnan(rule) else my_price
            net = fees.net_from_sale(at, dop, rate, vat)
            if net >= lot.unit_cost * (1 + s["target_margin"]):
                out.append(_row("target_reached", "sell", k, meta, price=my_price, qty=qty, target=at,
                                profit=net - lot.unit_cost, margin=(net - lot.unit_cost) / lot.unit_cost if lot.unit_cost else None,
                                confidence="high", score=4,
                                detail=f"You paid €{lot.unit_cost:.2f} a copy (with shipping); selling at €{at:.2f} "
                                       f"leaves €{net:.2f}. {lot.qty} bought copies still in stock."))
        if my_price >= 0.25 and book.first_sale and (day - book.first_sale).days >= s["dead_days"]:
            last = book.last_sale.get(k)
            if last is None or (day - last).days >= s["dead_days"]:
                f30 = _f(feats, "floor_30", i) if i is not None else None
                known = i is not None and days >= 30 and f30
                drifting = bool(known and lad and lad[0][0] * 100 < f30)
                if known and not drifting:
                    continue
                since = f"since {last}" if last else "since you started selling"
                out.append(_row("dead_stock", "reprice", k, meta, price=my_price, qty=qty, target=rule,
                                confidence="medium" if drifting else "low", score=3 if drifting else 1,
                                detail=f"No sale {since}." + (f" Floor down from €{f30 / 100:.2f} a month ago."
                                                             if drifting else " Price trend not known yet.")
                                       + " Worth pulling, bundling or pricing lower."))
    return out


def undercut_rows(shop_rows: list, day) -> list:
    out = []
    for r in shop_rows:
        if r["status"] != "above rule":
            continue
        out.append({"kind": "undercut", "side": "reprice", "blueprint_id": r["blueprint_id"],
                    "condition": r["condition"], "language": r["language"], "foil": r["foil"],
                    "name": r["name"], "set_name": r["set_name"], "category": "", "price": r["my_price"],
                    "qty": r["qty"], "target": r["rule_price"], "profit": None, "margin": None, "cash": None,
                    "offers": r["competitors"], "confidence": "high", "score": 4, "seller_country": None,
                    "detail": f"Others list below you: your rule says €{r['rule_price']:.2f}, you are at "
                              f"€{r['my_price']:.2f}. Your autopricer should follow on its next pass."})
    # one row per key
    seen, uniq = set(), []
    for r in out:
        k = (r["blueprint_id"], r["condition"], r["language"], r["foil"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def tracked_rows(ladders, index, feats, hist, meta, ctx) -> list:
    out, day = [], ctx["day"]
    for k in ctx["tracked_by_bp"].get_keys(meta["bp"]):
        i, lad = index.get(k), ladders.get(k)
        bp = meta["bp"].get(k[0], {})
        row = {"blueprint_id": k[0], "condition": k[1], "language": k[2], "foil": k[3],
               "expansion_id": meta["eid"], "name": bp.get("name"), "set_name": meta["set_name"],
               "floor": None, "third_price": None, "offers": 0, "copies": 0, "sold_7d": 0,
               "change_7d": None, "change_30d": None, "median_30d": None, "median_90d": None,
               "history_days": 0, "forecast_14d": None, "forecast_low": None, "forecast_high": None}
        if lad:
            floor = lad[0][0]
            row.update(floor=floor, third_price=lad[2][0] if len(lad) > 2 else None, offers=len(lad),
                       copies=sum(x[1] for x in lad))
        if i is not None:
            f7, f30 = _f(feats, "floor_7", i), _f(feats, "floor_30", i)
            m30, m90 = _f(feats, "p3_med30", i), _f(feats, "p3_med90", i)
            row.update(sold_7d=int(feats["sold_7"][i]), history_days=int(feats["days"][i]),
                       change_7d=round(row["floor"] * 100 / f7 - 1, 4) if (f7 and row["floor"]) else None,
                       change_30d=round(row["floor"] * 100 / f30 - 1, 4) if (f30 and row["floor"]) else None,
                       median_30d=m30 / 100 if m30 else None, median_90d=m90 / 100 if m90 else None)
            pts = hist.item_points(history.code(k)) + ([(day.toordinal(), row["floor"])] if row["floor"] else [])
            fc = history.forecast(pts)
            if fc:
                row.update(forecast_14d=fc[0], forecast_low=fc[1], forecast_high=fc[2])
        out.append(row)
    return out


def outcomes_for_set(ladders, bp_by_id, ctx) -> list:
    s, book, out = ctx["s"], ctx["book"], []
    for bpid in bp_by_id:
        for r in ctx["past_by_bp"].get(bpid, []):
            k = (r.blueprint_id, r.condition, r.language, r.foil)
            lad = ladders.get(k)
            floor_now = lad[0][0] if lad else None
            resale_now = fees.autopricer_listing([x[0] for x in lad[:3]]) if lad else None
            profit_now = None
            if resale_now and r.price:
                profit_now = round(fees.flip_profit(r.price, resale_now, s["ship_in_per_card"], s["drop_off_per_card"],
                                                    s["zero_fee_rate"], s["vat"])[0], 2)
            bought_dates = [d for d in book.bought_on.get(k, []) if 0 <= (d - r.date).days <= 14]
            sold = bool(bought_dates) and any(d >= min(bought_dates) for d in book.sold_on.get(k, []))
            out.append({"date": r.date, "kind": r.kind, "blueprint_id": r.blueprint_id, "condition": r.condition,
                        "language": r.language, "foil": r.foil, "floor_now": floor_now, "resale_now": resale_now,
                        "profit_now": profit_now, "bought": int(bool(bought_dates)), "sold": int(sold)})
    return out


class ByBlueprint:
    """Keys (and optional values) grouped by blueprint id, for quick per-set lookups."""

    def __init__(self, items):
        self.d = defaultdict(list)
        for k, v in items:
            self.d[k[0]].append((k, v))

    def get_items(self, bp_by_id):
        for bpid in bp_by_id:
            yield from self.d.get(bpid, [])

    def get_keys(self, bp_by_id):
        for k, _ in self.get_items(bp_by_id):
            yield k
