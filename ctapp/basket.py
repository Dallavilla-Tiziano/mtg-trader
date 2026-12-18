"""Plan a basket: which copies to buy from whom, with the real shipping.

Zero copies travel in one box from the hub (one price, whatever the number of cards). Copies from sellers
outside Zero (in your direct-buy countries) pay that seller's own postage, once per seller. The plan starts
from a few simple choices (Zero first, direct first, cheapest copy first) and then moves cards between the
two ways one card at a time while the total landed cost goes down. Nothing is bought here."""
from __future__ import annotations

from collections import defaultdict

from . import fees
from .recheck import item_key, usable


def offers_for(entry, offers: list, s: dict, me) -> tuple[list, list]:
    """Live offers for one basket line: (zero, direct), each [(price, qty, username, country, offer_id)] by price."""
    k = (entry.blueprint_id, entry.condition, entry.language, entry.foil)
    zero, direct = [], []
    for o in offers:
        if not usable(o) or item_key(entry.blueprint_id, o.get("properties_hash") or {}) != k:
            continue
        u = o.get("user") or {}
        if u.get("id") == me:
            continue
        p = o["price"]["cents"] / 100
        if entry.max_price and p > entry.max_price:
            continue
        row = (p, o.get("quantity") or 1, u.get("username") or "?", u.get("country_code") or "", o.get("id"))
        if u.get("can_sell_via_hub"):
            if row[3] not in s["slow"]:
                zero.append(row)
        elif row[3] in s["direct_set"]:
            direct.append(row)
    return sorted(zero), sorted(direct)


def _fill(need: int, pools: list) -> list:
    """Take copies from the pools in order: [(is_zero, row, take)]."""
    got = []
    for is_zero, rows in pools:
        for row in rows:
            if need <= 0:
                return got
            take = min(need, row[1])
            got.append((is_zero, row, take))
            need -= take
    return got


class Planner:
    def __init__(self, lines: list, s: dict, postage):
        """lines: [{'qty', 'zero', 'direct'}]; postage(username, cards, subtotal) -> (price, method, tracked, real)."""
        self.lines, self.s, self.postage = lines, s, postage

    def cost(self, alloc: list) -> float:
        total, zero_cards, by_seller = 0.0, 0, defaultdict(lambda: [0, 0.0])
        for got in alloc:
            for is_zero, row, take in got:
                total += row[0] * take
                if is_zero:
                    zero_cards += take
                else:
                    by_seller[row[2]][0] += take
                    by_seller[row[2]][1] += row[0] * take
        if zero_cards:
            total += self.s["zero_box_eur"]
        for user, (cards, sub) in by_seller.items():
            total += self.postage(user, cards, sub)[0]
        return total

    def start(self, mode: str) -> list:
        out = []
        for ln in self.lines:
            if mode == "zero":
                pools = [(True, ln["zero"]), (False, ln["direct"])]
            elif mode == "direct":
                pools = [(False, ln["direct"]), (True, ln["zero"])]
            else:   # cheapest copy first, whichever way
                rows = sorted([(r, True) for r in ln["zero"]] + [(r, False) for r in ln["direct"]], key=lambda x: x[0][0])
                pools = [(z, [r]) for r, z in rows]
            out.append(_fill(ln["qty"], pools))
        return out

    def best(self, rounds: int = 40) -> list:
        plans = [self.start(m) for m in ("zero", "direct", "cheapest")]
        alloc = min(plans, key=self.cost)
        cur = self.cost(alloc)
        for _ in range(rounds):          # move one line at a time to one direct seller, or back to Zero
            best_move, best_cost = None, cur
            for i, ln in enumerate(self.lines):
                options = [[(True, ln["zero"]), (False, ln["direct"])]]
                for user in dict.fromkeys(r[2] for r in ln["direct"]):
                    mine = [r for r in ln["direct"] if r[2] == user]
                    rest = [r for r in ln["direct"] if r[2] != user]
                    options.append([(False, mine), (True, ln["zero"]), (False, rest)])
                for pools in options:
                    trial = alloc[:i] + [_fill(ln["qty"], pools)] + alloc[i + 1:]
                    c = self.cost(trial)
                    if c < best_cost - 1e-9:
                        best_move, best_cost = trial, c
            if best_move is None:
                break
            alloc, cur = best_move, best_cost
        return alloc


def plan(entries: list, offers_by_bp: dict, s: dict, me, postage) -> dict:
    """The basket page's numbers. `postage(username, cards, subtotal)` -> (price, method, tracked, real)."""
    lines = []
    for e in entries:
        zero, direct = offers_for(e, offers_by_bp.get(e.blueprint_id, []), s, me)
        lines.append({"e": e, "k": (e.blueprint_id, e.condition, e.language, e.foil), "qty": e.qty,
                      "zero": zero, "direct": direct})
    planner = Planner(lines, s, postage)
    alloc = planner.best() if lines else []
    groups, zero_cards, zero_sub = {}, 0, 0.0
    for ln, got in zip(lines, alloc):
        taken = defaultdict(int)
        for is_zero, row, take in got:
            taken[row[4]] += take
            g = groups.setdefault((row[2], is_zero), {"user": row[2], "country": row[3], "zero": is_zero,
                                                       "items": [], "subtotal": 0.0, "cards": 0, "net": 0.0})
            g["items"].append({"k": ln["k"], "price": row[0], "qty": take})
            g["subtotal"] += row[0] * take
            g["cards"] += take
        found = sum(t for _, _, t in got)
        # your resale: your autopricer's price on the Zero ladder left after your purchase
        left = [r[0] for r in ln["zero"] if r[1] - taken.get(r[4], 0) > 0][:3]
        resale = fees.autopricer_listing(left) if left else None
        net = (fees.net_from_sale(resale, s["drop_off_per_card"], s["zero_fee_rate"], s["vat"])
               if resale else None)
        cost = sum(row[0] * take for _, row, take in got)
        ln.update({"found": found, "missing": max(0, ln["qty"] - found), "best": ln["zero"][0][0] if ln["zero"] else None,
                   "resale": resale, "net": net, "cost": cost,
                   "profit": (net * found - cost) if net is not None and found else None})
        for is_zero, row, take in got:
            if net is not None:
                groups[(row[2], is_zero)]["net"] += net * take
    for g in groups.values():
        if g["zero"]:
            zero_cards += g["cards"]
            zero_sub += g["subtotal"]
            g["postage"] = None
        else:
            g["postage"] = postage(g["user"], g["cards"], g["subtotal"])
            g["profit"] = g["net"] - g["subtotal"] - g["postage"][0]
    box = s["zero_box_eur"] if zero_cards else 0.0
    direct = [g for g in groups.values() if not g["zero"]]
    direct_sub = sum(g["subtotal"] for g in direct)
    postage_total = sum(g["postage"][0] for g in direct)
    total = zero_sub + box + direct_sub + postage_total
    bought = [ln for ln in lines if ln["found"]]
    known = bought and all(ln["net"] is not None for ln in bought)
    net = sum(ln["net"] * ln["found"] for ln in bought) if known else None
    return {"lines": lines, "groups": sorted(groups.values(), key=lambda g: (not g["zero"], -g["subtotal"])),
            "zero_sub": zero_sub, "zero_cards": zero_cards, "box": box, "direct_sub": direct_sub,
            "postage": postage_total, "total": total, "net": net,
            "profit": (net - total) if net is not None else None}
