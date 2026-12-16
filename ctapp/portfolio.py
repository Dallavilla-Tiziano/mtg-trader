"""What you bought, what you sold, and what each card still in stock cost you.

Purchases come from your CardTrader orders as buyer; sales from your orders as seller.
They are matched first-in, first-out per item (card + condition + language + foil).
Cards you list but never bought on CardTrader (opened from packs, bought elsewhere)
have no cost here."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict, deque
from dataclasses import dataclass, field

from sqlalchemy import select

from . import db

DEAD_STATES = {"canceled", "request_for_cancel"}


def line_key(r) -> tuple:
    """Item key of an order line, same shape as market.item_key."""
    cond = r.condition or "-"
    foil = "-" if r.foil is None or cond == "-" else ("foil" if r.foil else "nonfoil")
    return (r.blueprint_id, cond, r.language or "-", foil)


@dataclass
class Lot:
    qty: int = 0
    cost: float = 0.0           # total cost of the copies still held
    first_bought: dt.date | None = None

    @property
    def unit_cost(self) -> float:
        return self.cost / self.qty if self.qty else 0.0


@dataclass
class Book:
    lots: dict = field(default_factory=dict)          # key -> Lot (copies still held, with cost)
    last_sale: dict = field(default_factory=dict)     # key -> date
    first_sale: dt.date | None = None
    bought_on: dict = field(default_factory=lambda: defaultdict(list))   # key -> [date]
    sold_on: dict = field(default_factory=lambda: defaultdict(list))     # key -> [date]
    sales: list = field(default_factory=list)         # one dict per sale line, with fees and cost
    purchases: list = field(default_factory=list)     # one dict per purchase line
    charges: list = field(default_factory=list)       # missing cards: lost sale and repurchase surcharge


def _kept_qty(li) -> int:
    """Copies actually sold on a sale line (cancelled copies removed)."""
    qty = li.qty or 1
    lost = -(li.cancelled or 0.0)
    if lost > 0 and li.price:
        qty -= min(qty, round(lost / li.price))
    return qty


def load(conn, s: dict) -> Book:
    orders = {r.id: r for r in conn.execute(select(db.orders))}
    lines = defaultdict(list)
    for r in conn.execute(select(db.order_items)):
        lines[r.order_id].append(r)
    events = []      # (time, kind, order, line)
    for o in orders.values():
        if o.state in DEAD_STATES or o.paid_at is None:
            continue
        for li in lines.get(o.id, []):
            if li.removed:
                continue
            events.append((o.paid_at, 0 if o.role == "buyer" else 1, o, li))
    events.sort(key=lambda e: (e[0], e[1]))

    book = Book()
    queues = defaultdict(deque)       # key -> deque([qty, unit_cost, date])
    cards_in, value_in = defaultdict(int), defaultdict(float)
    for o in orders.values():
        for li in lines.get(o.id, []):
            if li.removed:
                continue
            sold_qty = _kept_qty(li)
            cards_in[o.id] += sold_qty
            value_in[o.id] += sold_qty * (li.price or 0.0)
    for when, kind, o, li in events:
        k = line_key(li)
        price = li.price or 0.0
        if kind == 0:   # purchase: real shipping of the order, split per card
            qty = li.qty or 1
            ship = (o.shipping or 0.0) / max(1, cards_in[o.id])
            unit = price + ship
            queues[k].append([qty, unit, when.date()])
            book.bought_on[k].append(when.date())
            book.purchases.append({"date": when.date(), "order_id": o.id, "code": o.code, "key": k,
                                   "name": li.name, "set_name": li.set_name, "qty": qty, "price": price,
                                   "shipping": round(ship, 3), "unit_cost": round(unit, 3), "zero": o.zero})
            continue
        # sale; cards marked missing were cancelled and may carry a repurchase surcharge
        qty = _kept_qty(li)
        surcharge = -(li.repurchase or 0.0)
        d = when.date()
        if qty == 0:
            book.charges.append({"date": d, "order_id": o.id, "code": o.code, "key": k, "name": li.name,
                                 "set_name": li.set_name, "qty": li.qty or 1, "lost_sale": price * (li.qty or 1),
                                 "surcharge": surcharge})
            continue
        value = price * qty
        vsum = value_in[o.id]
        fee = (o.fee or 0.0) * (value / vsum) if vsum else 0.0
        drop = s["drop_off_eur"] * qty / max(1, cards_in[o.id]) if o.zero else 0.0
        net = value - fee - drop - surcharge
        if surcharge:
            book.charges.append({"date": d, "order_id": o.id, "code": o.code, "key": k, "name": li.name,
                                 "set_name": li.set_name, "qty": (li.qty or 1) - qty,
                                 "lost_sale": price * ((li.qty or 1) - qty), "surcharge": surcharge})
        need, cost, matched = qty, 0.0, 0
        q = queues[k]
        while need and q:
            take = min(need, q[0][0])
            cost += take * q[0][1]
            matched += take
            q[0][0] -= take
            need -= take
            if q[0][0] == 0:
                q.popleft()
        book.last_sale[k] = max(book.last_sale.get(k, d), d)
        book.first_sale = min(book.first_sale or d, d)
        book.sold_on[k].append(d)
        book.sales.append({"date": d, "order_id": o.id, "code": o.code, "zero": o.zero, "state": o.state,
                           "key": k, "name": li.name, "set_name": li.set_name, "qty": qty,
                           "price": price, "value": value, "fee": round(fee, 4), "drop_off": round(drop, 4),
                           "net": round(net, 4),
                           "cost": round(cost, 4) if matched == qty else None,
                           "profit": round(net - cost, 4) if matched == qty else None})
    for k, q in queues.items():
        if q:
            lot = Lot()
            for qty, unit, d in q:
                lot.qty += qty
                lot.cost += qty * unit
                lot.first_bought = min(lot.first_bought or d, d)
            book.lots[k] = lot
    return book
