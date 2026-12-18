"""Settings you can change on the Settings page. Stored in the database; the defaults
below apply until you save a different value. Secrets never go here."""
from __future__ import annotations

import json

from sqlalchemy import select

from . import db

# key: (default, type, group, label, help)
FIELDS = {
    # costs
    "zero_fee_rate": (0.07, float, "Costs", "Zero seller fee (before VAT)",
                      "7% for accounts opened before March 2026 (yours), 7.3% after."),
    "direct_fee_rate": (0.05, float, "Costs", "Direct sale fee (before VAT)", "5% before March 2026, 5.3% after."),
    "vat": (0.22, float, "Costs", "VAT on fees", "Italian VAT, added on top of the fee."),
    "drop_off_eur": (2.50, float, "Costs", "Drop-off cost per weekly parcel (€)",
                     "What the local CardTrader point charges you."),
    "cards_per_parcel": (400, int, "Costs", "Typical cards per weekly parcel",
                         "Used to spread the drop-off cost over each card."),
    "zero_box_eur": (10.50, float, "Costs", "Zero box shipping to you (€)",
                     "One shipment from the CardTrader hub, whatever the number of cards. "
                     "Your 2026 boxes to a UPS pickup point: €10.50."),
    "cards_per_box": (10, int, "Costs", "Cards per Zero box, for buy ideas",
                      "Each buy idea carries the box price divided by this (€1.05 a card with the defaults). "
                      "The basket uses the real number of cards you buy."),
    "direct_letter_eur": (1.60, float, "Costs", "Direct buys: untracked letter (€)",
                          "What Italian sellers usually charge (Posta 4). Allowed only for carts up to the value below."),
    "direct_letter_max": (25.0, float, "Costs", "Direct buys: letter only up to a cart of (€)", ""),
    "direct_tracked_eur": (7.90, float, "Costs", "Direct buys: tracked postage (€)",
                           "What Italian sellers usually charge (Posta Raccomandata). Buy ideas use these three values; "
                           "the basket and the hourly check use each seller's own prices."),
    # buy ideas
    "min_profit": (1.0, float, "Buy ideas", "Minimum profit per card (€)", "After every fee and shipping."),
    "min_margin": (0.15, float, "Buy ideas", "Minimum margin", "Profit as a share of what you pay (0.15 = 15%)."),
    "max_margin": (1.0, float, "Buy ideas", "Maximum margin",
                   "Above this the cheap copy is often a different printing or a mistake in the listing."),
    "min_offers": (6, int, "Buy ideas", "Minimum offers on the ladder", "Fewer offers: the resale price is a guess."),
    "max_spread": (1.30, float, "Buy ideas", "Ladder steadiness (6th / 2nd price)",
                   "1.30 = the 6th-cheapest is at most 30% above the 2nd. Lower = stricter."),
    "max_buy": (50.0, float, "Buy ideas", "Highest buy price shown on Today (€)", ""),
    "conditions": ("Mint,Near Mint,Slightly Played,Moderately Played,Played,Poor", str, "Buy ideas",
                   "Conditions you accept", "Comma-separated. Sealed product is always included."),
    "languages": ("", str, "Buy ideas", "Languages you accept",
                  "Comma-separated codes (en, it, de, fr, es, pt, jp…). Empty = all."),
    "slow_countries": ("US,CA", str, "Buy ideas", "Seller countries to ignore",
                       "Zero from these countries takes weeks; your autopricer ignores them too."),
    "direct_countries": ("IT", str, "Buy ideas", "Seller countries for direct buy ideas",
                         "Comma-separated; empty = no direct ideas. Copies from sellers outside Zero, bought direct and "
                         "paying their own postage. Sellers abroad charge more (other EU countries: about €2.60 by "
                         "letter, €16 tracked); the hourly check uses each seller's real prices."),
    "cash_budget": (300.0, float, "Buy ideas", "Cash you can keep in stock (€)",
                    "The digest and Today only suggest ideas that fit in it."),
    "sell_horizon_days": (14, int, "Buy ideas", "Selling horizon (days)",
                          "The chance of selling is the chance your copy sells within this many days."),
    "min_sell_chance": (0.25, float, "Buy ideas", "Lowest chance of selling for Today and the digest",
                        "0.25 = 25%. Ideas below it stay on the Buy page only."),
    "new_set_weeks": (8, int, "Buy ideas", "No buy ideas from a set for this many weeks",
                      "Counted from the release date you type below, or else from the day the set first "
                      "appeared on CardTrader (usually during previews, a few weeks before release)."),
    "reprint_days": (60, int, "Buy ideas", "Days to avoid a card after a reprint is spotted",
                     "Buy ideas for the card are hidden and your listings get a sell alert."),
    "recheck_ideas": (300, int, "Buy ideas", "Buy ideas re-checked live every hour",
                      "The best ideas by expected profit, one CardTrader lookup per card. Gone ones are hidden."),
    # sell signals
    "target_margin": (0.30, float, "Sell signals", "Target margin on cards you bought",
                      "Target reached when the net sale value is your cost plus this share."),
    "spike_pct": (0.30, float, "Sell signals", "Spike: price above its 90-day median by",
                  "0.30 = 30%."),
    "dead_days": (60, int, "Sell signals", "Dead stock after this many days without a sale", ""),
    # orders and digest
    "pick_sort": ("expansion,collector_number", str, "Orders", "Pick list order",
                  "Same as on CardTrader: any of expansion, set_name, collector_number, rarity, comma-separated."),
    "digest_items": (10, int, "Digest", "Ideas in the morning digest", ""),
}


def defaults() -> dict:
    return {k: v[0] for k, v in FIELDS.items()}


def parse(key: str, raw):
    typ = FIELDS[key][1]
    if typ is str:
        return str(raw).strip()
    return typ(str(raw).replace(",", ".").strip())


def load(conn=None) -> dict:
    s = defaults()
    try:
        if conn is None:
            with db.engine().connect() as c:
                rows = c.execute(select(db.settings)).fetchall()
        else:
            rows = conn.execute(select(db.settings)).fetchall()
    except Exception:          # database not reachable: defaults are still usable
        rows = []
    for r in rows:
        if r.key in FIELDS:
            try:
                s[r.key] = parse(r.key, json.loads(r.value))
            except (ValueError, TypeError):
                pass
    return derive(s)


def derive(s: dict) -> dict:
    """Values computed from the editable ones."""
    s = dict(s)
    s["drop_off_per_card"] = s["drop_off_eur"] / max(1, s["cards_per_parcel"])
    s["slow"] = {c.strip().upper() for c in s["slow_countries"].split(",") if c.strip()}
    s["direct_set"] = {c.strip().upper() for c in s["direct_countries"].split(",") if c.strip()} - s["slow"]
    s["ship_in_per_card"] = round(s["zero_box_eur"] / max(1, s["cards_per_box"]), 2)   # box share per idea
    s["cond_ok"] = {c.strip() for c in s["conditions"].split(",") if c.strip()} | {"-"}
    s["lang_ok"] = {c.strip() for c in s["languages"].split(",") if c.strip()}
    s["pick_sort_list"] = [k.strip() for k in s["pick_sort"].split(",") if k.strip()]
    return s


def save(conn, values: dict) -> list[str]:
    """Validate and store; returns error messages for values that were not saved."""
    errors = []
    for k, raw in values.items():
        if k not in FIELDS:
            continue
        try:
            v = parse(k, raw)
        except (ValueError, TypeError):
            errors.append(f"{FIELDS[k][3]}: '{raw}' is not a valid value")
            continue
        conn.execute(db.settings.delete().where(db.settings.c.key == k))
        if v != FIELDS[k][0]:
            conn.execute(db.settings.insert(), [{"key": k, "value": json.dumps(v)}])
    return errors
