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
- buyout_held: a card you list just had a buyout-like spike: sell into it.
- reprint: a new printing of a card you list appeared in CardTrader's catalog.
- new_set: a card you list belongs to a set that appeared recently (prices usually keep falling).
Avoid (market-wide)
- buyout: cheapest price up 50%+ in a day while copies on sale vanished. Kept out of buy
  ideas for 14 days.

Every buy idea also gets the chance that a copy listed at your autopricer's price sells
within the horizon (14 days by default), from the copies priced below yours and the
item's estimated sales, and the expected profit = profit x that chance.

Confidence comes from four checks on the resale reference (the 3rd-cheapest price):
enough offers, two weeks of history, today within 20% of its 30-day median, and a steady
price over 14 days. 4 checks: high, 3: medium, fewer: low ("have a look" only)."""
from __future__ import annotations

import math
from collections import defaultdict

from . import fees, history, shipping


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


def sell_chance(ahead: int, rate: float, horizon: int = 14, drag: float = 0.7) -> float:
    """Chance that at least ahead+1 copies sell within `horizon` days when about `rate`
    copies sell a day (Poisson). `drag` discounts for new sellers listing below you."""
    lam = max(0.0, rate) * horizon * drag
    if lam <= 0:
        return 0.0
    term = math.exp(-lam)
    cdf = term
    for i in range(1, max(0, ahead) + 1):
        term *= lam / i
        cdf += term
    return max(0.0, min(1.0, 1 - cdf))


def days_to_sell(ahead: int, rate: float, drag: float = 0.7):
    r = max(0.0, rate) * drag
    return None if r <= 0 else round(min(365.0, (max(0, ahead) + 1) / r), 1)


def queue_ahead(lad, resale_listing: float, bought: int = 1) -> int:
    """Copies priced below where you would list, after you buy `bought` of the cheapest."""
    mine = fees.shown_price(resale_listing)
    return max(0, sum(q for p, q, *_ in lad if p < mine - 1e-9) - bought)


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
         "offers": None, "confidence": "low", "score": 0, "seller_country": None, "detail": "",
         "sell_chance": None, "days_to_sell": None, "exp_profit": None, "ahead": None, "seller": None}
    r.update(kw)
    for f in ("price", "target", "profit", "cash"):
        if r[f] is not None:
            r[f] = round(float(r[f]), 2)
    if r["margin"] is not None:
        r["margin"] = round(float(r["margin"]), 3)
    if r["sell_chance"] is not None:
        r["sell_chance"] = round(float(r["sell_chance"]), 3)
        if r["profit"] is not None:
            r["exp_profit"] = round(r["profit"] * r["sell_chance"], 2)
    return r


def _f(feats, name, i):
    v = feats[name][i]
    return None if isinstance(v, float) and math.isnan(v) else float(v)


def flip_for(s: dict):
    """Profit and margin of buying at `buy` (shown price) and reselling at `resale` (listing), with your costs."""
    def flip(buy, resale):
        return fees.flip_profit(buy, resale, s["ship_in_per_card"], s["drop_off_per_card"], s["zero_fee_rate"], s["vat"])
    return flip


def profit_ok(p: float, m: float, s: dict) -> bool:
    return p >= s["min_profit"] and s["min_margin"] <= m <= s["max_margin"]


def underpriced_rule(lad: list, s: dict):
    """The cheapest copy can be resold at your autopricer's price for a profit, on a steady ladder priced
    by at least 3 sellers. `lad` = [(shown, qty, seller, country), ...] sorted by price.
    Returns (floor, qty, resale, profit, margin) or None."""
    prices = [x[0] for x in lad]
    if len(prices) < s["min_offers"] or prices[5] / prices[1] > s["max_spread"]:
        return None
    if len({x[2] for x in lad[1:6]}) < 3:
        return None
    floor, fq = lad[0][0], lad[0][1]
    remaining = ([floor] if fq > 1 else []) + prices[1:]
    resale = fees.autopricer_listing(remaining[:3])
    p, m = flip_for(s)(floor, resale)
    return (floor, fq, resale, p, m) if profit_ok(p, m, s) else None


def direct_rule(dlad: list, zlad: list, s: dict, postage=None):
    """The cheapest copy from a seller outside Zero, bought direct with its own postage, costs less than the
    cheapest Zero copy with its share of a box, and resells through Zero at your autopricer's price on a steady
    ladder priced by at least 3 sellers. `dlad` = [(shown, qty, seller, country, username), ...] by price;
    `postage` = (price, method, tracked) for one card, or None for your usual postage.
    Returns (price, qty, resale, profit, margin, postage, username, country) or None."""
    if not dlad or len(zlad) < s["min_offers"]:
        return None
    prices = [x[0] for x in zlad]
    if prices[4] / prices[0] > s["max_spread"] or len({x[2] for x in zlad[:5]}) < 3:
        return None
    price, qty, _, country, user = dlad[0][:5]
    post = postage or shipping.usual(s, price)
    if price + post[0] >= prices[0] + s["ship_in_per_card"]:
        return None                       # buying through Zero is as cheap: the other ideas cover it
    resale = fees.autopricer_listing(prices[:3])
    landed = price + post[0]
    p = fees.net_from_sale(resale, s["drop_off_per_card"], s["zero_fee_rate"], s["vat"]) - landed
    m = p / landed
    return (price, qty, resale, p, m, post, user, country) if profit_ok(p, m, s) else None


def postage_text(post) -> str:
    price, name, tracked = post[:3]
    kind = "tracked" if tracked else "untracked"
    if name.startswith("usual"):
        return f"€{price:.2f} postage (the usual Italian {kind} price)"
    return f"€{price:.2f} postage ({name.strip()}, {kind})"


def direct_text(r, zlad) -> str:
    price, _, resale, _, _, post, user, country = r
    return (f"Cheapest copy is from {user} ({country}), a seller outside Zero: €{price:.2f} + {postage_text(post)}. "
            f"Zero sellers start at €{zlad[0][0]:.2f}; you would list at €{resale:.2f}.")


def variant_other(k, ladders: dict):
    """The version a variant gap compares with: Slightly Played for Near Mint, else non-foil for foil."""
    other, why = None, ""
    if k[1] == "Near Mint":
        other, why = ladders.get((k[0], "Slightly Played", k[2], k[3])), "Slightly Played"
    if (other is None or len(other) < 3) and k[3] == "foil":
        other, why = ladders.get((k[0], k[1], k[2], "nonfoil")), "non-foil"
    return other, why


def variant_gap_rule(k, lad: list, ladders: dict, s: dict):
    """This version costs less than the cheapest copy of a version that should cost less.
    Returns (price, qty, resale, profit, margin, other_floor, why) or None."""
    if len(lad) < 3:
        return None
    other, why = variant_other(k, ladders)
    if other is None or len(other) < 3 or lad[0][0] >= other[0][0]:
        return None
    # conservative resale: just under the cheapest copy of the other version, and never above
    # what your autopricer would ask on this version's own ladder
    own = ([lad[0][0]] if lad[0][1] > 1 else []) + [x[0] for x in lad[1:]]
    resale = fees.autopricer_listing([other[0][0]])
    if own:
        resale = min(resale, fees.autopricer_listing(own[:3]))
    p, m = flip_for(s)(lad[0][0], resale)
    return (lad[0][0], lad[0][1], resale, p, m, other[0][0], why) if profit_ok(p, m, s) else None


def for_set(ladders: dict, index: dict, feats: dict, competitors: dict, meta: dict, ctx: dict) -> list:
    s, out = ctx["s"], []
    rate, vat, ship_in, dop = s["zero_fee_rate"], s["vat"], s["ship_in_per_card"], s["drop_off_per_card"]
    horizon = s["sell_horizon_days"]

    def flip(buy, resale):
        return fees.flip_profit(buy, resale, ship_in, dop, rate, vat)

    def conf(k, cap=None):
        i, lad = index[k], ladders[k]
        ref_now = round(lad[2][0] * 100) if len(lad) > 2 else None
        return confidence(len(lad), int(feats["days"][i]), ref_now,
                          _f(feats, "p3_med30", i), _f(feats, "p3_cv14", i), cap)

    def ok_profit(p, m):
        return p >= s["min_profit"] and s["min_margin"] <= m <= s["max_margin"]

    # how fast items of this set sell: copies sold a day per copy on sale (7-day estimate)
    tot_sold = float(sum(feats["sold_7"])) if len(index) else 0.0
    sale_days = int(feats.get("set_sold_days", 0))       # days with a sales estimate in the last week
    tot_copies = sum(sum(x[1] for x in lad) for lad in ladders.values()) or 1
    turnover = tot_sold / (tot_copies * sale_days) if sale_days and tot_sold else None

    def selling(k, lad, resale):
        """chance of selling, days to sell and copies ahead, for a copy listed at `resale`"""
        if turnover is None:
            return {}
        i = index[k]
        copies = sum(x[1] for x in lad)
        r = (float(feats["sold_7"][i]) + 7 * turnover * copies) / (sale_days + 7)
        ahead = queue_ahead(lad, resale)
        return {"sell_chance": sell_chance(ahead, r, horizon), "days_to_sell": days_to_sell(ahead, r), "ahead": ahead,
                "_rate": r}

    def sell_note(x):
        if not x:
            return " Chance of selling unknown yet (no sales estimate for this set)."
        sold = "under 0.1" if x["_rate"] < 0.1 else f"about {x['_rate']:.1f}"
        rough = (f" Rough: only {sale_days} day{'s' if sale_days != 1 else ''} of sales data so far."
                 if sale_days < 7 else "")
        return (f" {x['ahead']} cop{'y' if x['ahead'] == 1 else 'ies'} below your price, {sold} sold a day: "
                f"{x['sell_chance'] * 100:.0f}% chance to sell within {horizon} days.{rough}")

    def strip(x):
        return {k: v for k, v in x.items() if not k.startswith("_")}

    # buyouts: cheapest price up 50%+ in a day while copies on sale vanished
    shocked = set()
    for k, lad in ladders.items():
        i = index[k]
        f1, c1 = _f(feats, "floor_1", i), _f(feats, "copies_1", i)
        f_now, c_now = lad[0][0] * 100, sum(x[1] for x in lad)
        if f1 and c1 and f1 >= 100 and f_now >= 1.5 * f1 and (c1 - c_now) >= max(3, 0.3 * c1):
            shocked.add(k)
            why = (f"Cheapest price went from €{f1 / 100:.2f} to €{lad[0][0]:.2f} in a day while copies on sale "
                   f"fell from {int(c1)} to {c_now}. Looks like a buyout: these often give back about half within a week.")
            out.append(_row("buyout", "avoid", k, meta, price=lad[0][0], target=f1 / 100, offers=len(lad),
                            confidence="medium", score=3, detail=why + " Don't chase it."))
            if k in ctx["inv_keys"]:
                out.append(_row("buyout_held", "sell", k, meta, price=lad[0][0], target=lad[0][0], offers=len(lad),
                                confidence="medium", score=3,
                                detail=why + " You list this card: selling into the spike usually beats waiting. "
                                             "Your autopricer follows the new prices, so check your copies still sell."))
    blocked = shocked | ctx["recent_shocks"]

    if meta.get("young_days") is not None:        # new set: no buy ideas until prices settle
        out += sell_side(ladders, index, feats, competitors, meta, ctx)
        return out

    underpriced = set()
    for k, lad in ladders.items():
        if not _accepted(k, s) or k in blocked:
            continue
        u = underpriced_rule(lad, s)
        if u:
            floor, fq, resale, p, m = u
            prices = [x[0] for x in lad]
            c, sc = conf(k)
            x = selling(k, lad, resale)
            underpriced.add(k)
            out.append(_row("underpriced", "buy", k, meta, price=floor, qty=fq, target=resale, profit=p,
                            margin=m, cash=floor + ship_in, offers=len(prices), confidence=c, score=sc,
                            seller_country=lad[0][3], **strip(x),
                            detail=f"Next offers €{prices[1]:.2f}, €{prices[2]:.2f}; you would list at €{resale:.2f}."
                                   + sell_note(x)))

    # variant gaps
    for k, lad in ladders.items():
        if not _accepted(k, s) or k in underpriced or k in blocked:
            continue
        v = variant_gap_rule(k, lad, ladders, s)
        if v:
            price, qty, resale, p, m, other_floor, why = v
            c, sc = conf(k)
            x = selling(k, lad, resale)
            out.append(_row("variant_gap", "buy", k, meta, price=price, qty=qty, target=resale, profit=p,
                            margin=m, cash=price + ship_in, offers=len(lad), confidence=c, score=sc,
                            seller_country=lad[0][3], **strip(x),
                            detail=f"Cheapest {why} copy costs €{other_floor:.2f}; this one €{price:.2f}. "
                                   f"Resale counted just under the {why} price: €{resale:.2f}." + sell_note(x)))

    # direct buys: a seller outside Zero, with its own postage
    taken = {(r["blueprint_id"], r["condition"], r["language"], r["foil"]) for r in out if r["side"] == "buy"}
    for k, dlad in (meta.get("direct") or {}).items():
        zlad = ladders.get(k)
        if not zlad or k in taken or k in blocked or not _accepted(k, s):
            continue
        d = direct_rule(dlad, zlad, s)
        if d:
            price, qty, resale, p, m, post, user, country = d
            c, sc = conf(k)
            x = selling(k, zlad, resale)
            out.append(_row("direct_buy", "buy", k, meta, price=price, qty=qty, target=resale, profit=p, margin=m,
                            cash=price + post[0], offers=len(zlad), confidence=c, score=sc, seller_country=country,
                            seller=user, **strip(x), detail=direct_text(d, zlad) + sell_note(x)))

    # trends: need history
    for k, lad in ladders.items():
        i = index[k]
        days = int(feats["days"][i])
        if days < 8 or not _accepted(k, s) or len(lad) < 3 or k in blocked:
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
            x = selling(k, lad, resale)
            out.append(_row("supply_drying", "buy", k, meta, price=prices[0], qty=lad[0][1], target=resale,
                            profit=p, margin=m, cash=prices[0] + ship_in, offers=len(lad),
                            confidence="medium" if sc >= 3 else "low", score=int(sc), seller_country=lad[0][3],
                            **strip(x),
                            detail=f"Copies on sale {int(c7)} a week ago, {c_now} now; floor "
                                   f"{(f_now / f7 - 1) * 100:+.0f}% in 7 days; about {int(sold7)} sold this week. "
                                   "Speculative: keep the stake small."))
        f14, c14 = _f(feats, "floor_14", i), _f(feats, "copies_14", i)
        if k[1] == "-" and days >= 15 and f14 and c14 and f_now >= 1.10 * f14 and c_now <= 0.8 * c14:
            sc = sum([len(lad) >= 5, days >= 30, sold7 >= 1, steps >= 3])
            x = selling(k, lad, resale)
            out.append(_row("sealed_oop", "buy", k, meta, price=prices[0], qty=lad[0][1], target=resale,
                            profit=p, margin=m, cash=prices[0] + ship_in, offers=len(lad),
                            confidence="medium" if sc >= 3 else "low", score=int(sc), seller_country=lad[0][3],
                            **strip(x),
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
        young = meta.get("young_days")
        if young is not None and my_price >= 1.0:
            out.append(_row("new_set", "sell", k, meta, price=my_price, qty=qty, target=rule, offers=len(lad) if lad else 0,
                            confidence="medium", score=3,
                            detail=f"{meta['set_name']} is a new set ({meta.get('young_text') or 'recent'}). "
                                   "Singles from new sets usually keep falling for 3 to 12 weeks after release: "
                                   "selling early tends to pay more than waiting."))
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


BASIC_LANDS = {"Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes", "Snow-Covered Plains",
               "Snow-Covered Island", "Snow-Covered Swamp", "Snow-Covered Mountain", "Snow-Covered Forest",
               "Snow-Covered Wastes"}


# small premium or promo products: almost all reprints, printed in too few copies to move prices much
MINOR_PRODUCTS = ("Secret Lair", "The List", "Promos", "Promo Pack", "Art Series", "Tokens", "Oversized", "Box Toppers",
                  "Judge Gift", "Prerelease", "Playtest")


def is_minor_product(set_name: str) -> bool:
    return any(m.lower() in (set_name or "").lower() for m in MINOR_PRODUCTS)


def find_reprints(bps: list, eid: int, set_name: str, cats: dict, known_ids: set, names: dict, day) -> list:
    """Cards new in CardTrader's catalog whose name already exists in an older set.
    `names` must only hold sets that are clearly older (not companion products of the same release)."""
    if not known_ids or is_minor_product(set_name):     # first run, or a small premium/promo product
        return []
    out = []
    for b in bps:
        if b["id"] in known_ids or cats.get(b.get("category_id")) != "Single Card":
            continue
        name = b.get("name")
        if not name or name in BASIC_LANDS:
            continue
        others = names.get(name, set()) - {eid}
        if others:
            out.append({"blueprint_id": b["id"], "name": name, "expansion_id": eid, "set_name": set_name,
                        "first_seen": day, "older_sets": len(others)})
    return out


def drop_reprinted(sigs: list, reprinted: dict) -> tuple[list, int]:
    """Buy ideas for cards with a reprint spotted recently are removed (reprints usually fall)."""
    keep, dropped = [], 0
    for r in sigs:
        rp = reprinted.get(r["name"])
        if r["side"] == "buy" and rp and r["blueprint_id"] not in rp["new_ids"]:
            dropped += 1
            continue
        keep.append(r)
    return keep, dropped


def reprint_rows(shop_rows: list, reprinted: dict) -> list:
    """Sell alerts for your listings of cards that just got a new printing."""
    out, seen = [], set()
    for r in shop_rows:
        rp = reprinted.get(r["name"])
        k = (r["blueprint_id"], r["condition"], r["language"], r["foil"])
        if not rp or r["blueprint_id"] in rp["new_ids"] or k in seen or r["my_price"] < 0.5:
            continue
        seen.add(k)
        out.append({"kind": "reprint", "side": "sell", "blueprint_id": r["blueprint_id"], "condition": r["condition"],
                    "language": r["language"], "foil": r["foil"], "name": r["name"], "set_name": r["set_name"],
                    "category": "", "price": r["my_price"], "qty": r["qty"], "target": r["rule_price"],
                    "profit": None, "margin": None, "cash": None, "offers": r["competitors"], "confidence": "high",
                    "score": 4, "seller_country": None, "sell_chance": None, "days_to_sell": None,
                    "exp_profit": None, "ahead": None,
                    "detail": f"New printing spotted in {rp['set_name']} on {rp['first_seen']:%d %b}. Reprinted cards "
                              "usually lose about 15% within days of the announcement and up to 40% by a month "
                              "after release: sell now, or at least don't hold above the market."})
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
                    "sell_chance": None, "days_to_sell": None, "exp_profit": None, "ahead": None,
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
