"""CardTrader money rules: seller fee, buyer Safeguard fee, your autopricer's
price, profit, and the Zero shipping deadline.

Sources (checked 16 Dec 2026):
- Payments, fees and refunds: https://static.cardtrader.com/en/pages/payments-fees-and-refunds.html
- CardTrader Zero terms:      https://static.cardtrader.com/en/pages/ct-zero-terms-of-service.html
"""
from __future__ import annotations

import datetime as dt
import math

# Seller commission on a Zero sale, accounts opened before March 2026 (7.3% after),
# plus Italian VAT 22%. Minimum 1 cent per item. Matches 163 of 169 real Zero orders.
ZERO_FEE_RATE = 0.07
VAT = 0.22
MIN_FEE = 0.01

# Buyer "Safeguard" fee per item, VAT included: (upper bound of the item price, fee).
SAFEGUARD_BANDS = [
    (0.25, 0.09), (3.00, 0.10), (5.00, 0.11), (7.00, 0.14), (10.00, 0.15),
    (15.00, 0.21), (20.00, 0.27), (30.00, 0.40), (40.00, 0.52), (math.inf, 0.64),
]

MIN_LISTING = 0.02          # lowest price the autopricer goes to
UNDERCUT = 0.01             # autopricer: 1 cent under the 3rd-cheapest
ZERO_DEADLINE_WEEKDAYS = 4  # ship the weekly Zero order within 4 weekdays


def cents(x: float) -> float:
    """Round to whole cents (half up), the way prices are shown."""
    return math.floor(x * 100 + 0.5 + 1e-9) / 100


def safeguard(listing_price: float) -> float:
    """Buyer fee CardTrader adds on top of a seller's listing price."""
    for upper, fee in SAFEGUARD_BANDS:
        if listing_price <= upper + 1e-9:
            return fee
    return SAFEGUARD_BANDS[-1][1]


def shown_price(listing_price: float) -> float:
    """What buyers see (and what the API's marketplace returns)."""
    return cents(listing_price + safeguard(listing_price))


def listing_from_shown(shown: float) -> float | None:
    """Invert shown_price: the seller's listing price behind a shown price.
    Returns None if no listing price produces exactly this shown price."""
    for lower, (upper, fee) in zip([0.0] + [b[0] for b in SAFEGUARD_BANDS[:-1]], SAFEGUARD_BANDS):
        s = cents(shown - fee)
        if s > 0 and lower + 1e-9 < s <= upper + 1e-9:
            return s
    return None


def zero_fee(listing_price: float, rate: float = ZERO_FEE_RATE, vat: float = VAT) -> float:
    """Seller fee on one Zero sale: rate + VAT, at least 1 cent."""
    return max(MIN_FEE, cents(listing_price * rate * (1 + vat)))


def net_from_sale(listing_price: float, drop_off_per_card: float,
                  rate: float = ZERO_FEE_RATE, vat: float = VAT) -> float:
    """What you keep from one Zero sale at this listing price."""
    return cents(listing_price - zero_fee(listing_price, rate, vat)) - drop_off_per_card


def autopricer_listing(competitor_shown_prices: list[float]) -> float:
    """Your autopricer's listing price: 1 cent under the 3rd-cheapest competing
    shown price (Zero sellers outside US/Canada), never below MIN_LISTING.
    With fewer than 3 competitors it follows the most expensive one."""
    if not competitor_shown_prices:
        return math.nan
    p = sorted(competitor_shown_prices)
    target_shown = cents(p[min(2, len(p) - 1)] - UNDERCUT)
    if target_shown < shown_price(MIN_LISTING):
        return MIN_LISTING
    s = listing_from_shown(target_shown)
    if s is None:  # target falls in a gap between fee bands: go 1 cent lower
        s = listing_from_shown(cents(target_shown - 0.01)) or MIN_LISTING
    return max(MIN_LISTING, s)


def flip_profit(buy_shown: float, resale_listing: float, ship_in_per_card: float,
                drop_off_per_card: float, rate: float = ZERO_FEE_RATE,
                vat: float = VAT) -> tuple[float, float]:
    """Profit (EUR) and margin of buying one copy at buy_shown and reselling it at
    resale_listing through Zero."""
    landed = buy_shown + ship_in_per_card
    profit = net_from_sale(resale_listing, drop_off_per_card, rate, vat) - landed
    return profit, profit / landed if landed > 0 else math.nan


def ship_by(closed_at: dt.datetime, weekdays: int = ZERO_DEADLINE_WEEKDAYS) -> dt.date:
    """Last day to ship a weekly Zero order: `weekdays` Monday-Friday days after it
    closed. Holidays count as weekdays (CardTrader does not exclude them)."""
    d = closed_at.date()
    left = weekdays
    while left > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d


def repurchase_ceiling(price: float, marked: bool = True) -> float:
    """Most a missing card can cost you: CardTrader buys it again from another Zero
    seller at your cost, up to this ceiling (Zero terms). Doubled if you did not
    mark the card as missing before shipping."""
    p = price
    if p <= 2:
        c = 10.0
    elif p <= 10:
        c = 10 + 1.25 * (p - 2)
    elif p <= 20:
        c = 10 + p
    elif p <= 100:
        c = 3 + 1.35 * p
    else:
        c = 13 + 1.25 * p
    return round(c * (1 if marked else 2), 2)


def profit_lines(buy_shown: float, resale_listing: float, s: dict) -> list[tuple[str, float]]:
    """The profit sum step by step, for the card page."""
    sg = safeguard(listing_from_shown(buy_shown) or buy_shown)
    fee = zero_fee(resale_listing, s["zero_fee_rate"], s["vat"])
    lines = [("You pay the seller's price plus the Safeguard fee", -buy_shown),
             (f"  of which Safeguard fee (buyer side)", -sg),
             (f"Share of the €{s['zero_box_eur']:.2f} Zero box ({s['cards_per_box']} cards a box)", -s["ship_in_per_card"]),
             ("You resell at (your autopricer's price)", resale_listing),
             (f"Zero fee {s['zero_fee_rate']*100:.1f}% + VAT {s['vat']*100:.0f}%, at least €0.01", -fee),
             ("Share of the drop-off cost", -s["drop_off_per_card"])]
    profit = -buy_shown - s["ship_in_per_card"] + resale_listing - fee - s["drop_off_per_card"]
    lines.append(("Profit per card", profit))
    return lines
