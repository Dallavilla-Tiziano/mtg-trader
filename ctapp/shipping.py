"""What a seller charges to send cards to you, from their own shipping options on CardTrader.

/shipping_methods?username= lists each seller's methods for your country, with prices by weight band, the
cart value some methods are limited to (an untracked letter only up to €25) and free-shipping thresholds.
Lookups are kept in the database for a week. No numpy: the hourly job uses this."""
from __future__ import annotations

import datetime as dt
import json

from sqlalchemy import select

from . import db

CACHE_DAYS = 7
EMPTY_GRAMS, CARD_GRAMS = 13, 2          # envelope and one card: about 12 cards = 37 g (CardTrader's table)


def grams(cards: int) -> int:
    return EMPTY_GRAMS + CARD_GRAMS * max(1, cards)


def cost_of(method: dict, cards: int, subtotal: float):
    """Price of one method for this many cards and this cart value; None when it can't be used."""
    cap = method.get("max_cart_subtotal_price")
    if cap and cap.get("cents") is not None and subtotal > cap["cents"] / 100 + 1e-9:
        return None
    free = method.get("free_shipping_threshold_price")
    if free and free.get("cents") is not None and subtotal >= free["cents"] / 100:
        return 0.0
    if method.get("free_shipping_threshold_quantity") and cards >= method["free_shipping_threshold_quantity"]:
        return 0.0
    costs = sorted(method.get("shipping_method_costs") or [], key=lambda c: c.get("from_grams") or 0)
    if not costs:
        return None
    g = grams(cards)
    if g < (costs[0].get("from_grams") or 0):
        return costs[0]["price"]["cents"] / 100
    for c in costs:
        if (c.get("from_grams") or 0) <= g <= (c.get("to_grams") or 10 ** 9):
            return c["price"]["cents"] / 100
    return None


def cheapest(methods, cards: int, subtotal: float):
    """(price, method name, tracked) of the cheapest method that can carry this cart, or None."""
    best = None
    for m in methods or []:
        c = cost_of(m, cards, subtotal)
        if c is not None and (best is None or c < best[0]):
            best = (c, m.get("name") or "", bool(m.get("tracked")))
    return best


def usual(s: dict, subtotal: float):
    """Your settings' usual Italian postage, when a seller's own prices are unknown."""
    if subtotal <= s["direct_letter_max"] + 1e-9:
        return (s["direct_letter_eur"], "usual letter", False)
    return (s["direct_tracked_eur"], "usual tracked", True)


class Lookup:
    """Sellers' shipping options: from the database when looked up in the last week, else from the API."""

    def __init__(self, engine, client):
        self.engine, self.ct, self.mem = engine, client, {}

    def methods(self, username: str):
        if not username:
            return None
        if username in self.mem:
            return self.mem[username]
        now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        with self.engine.connect() as conn:
            r = conn.execute(select(db.seller_shipping).where(db.seller_shipping.c.username == username)).first()
        if r is not None and r.fetched_at >= now - dt.timedelta(days=CACHE_DAYS):
            self.mem[username] = json.loads(r.methods)
            return self.mem[username]
        try:
            ms = self.ct.shipping_methods(username)
        except Exception:
            ms = json.loads(r.methods) if r is not None else None    # stale beats nothing
            self.mem[username] = ms
            return ms
        with self.engine.begin() as conn:
            conn.execute(db.seller_shipping.delete().where(db.seller_shipping.c.username == username))
            conn.execute(db.seller_shipping.insert(), [{"username": username, "fetched_at": now,
                                                        "methods": json.dumps(ms)}])
        self.mem[username] = ms
        return ms

    def postage(self, username: str, cards: int, subtotal: float, s: dict):
        """(price, method, tracked, from_seller): the seller's cheapest usable method, else your usual price."""
        best = cheapest(self.methods(username), cards, subtotal)
        if best:
            return (*best, True)
        return (*usual(s, subtotal), False)
