"""Sync your CardTrader orders (as seller) into the database. Buyer names and
addresses are never stored: only what you need to prepare orders and track money."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import delete, insert, select

from . import config, db, fees
from .cardtrader import CardTrader


def _ts(s):
    if not s:
        return None
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)


def _eur(m):
    return (m or {}).get("cents", 0) / 100 if isinstance(m, dict) else None


def sync(max_pages: int = 60, client: CardTrader | None = None) -> dict:
    ct = client or CardTrader()
    raw = ct.seller_orders(max_pages=max_pages)
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    eng = db.engine()
    with eng.begin() as conn:
        for o in raw:
            items = o.get("order_items") or []
            paid = _ts(o.get("paid_at"))
            zero = bool(o.get("via_cardtrader_zero"))
            row = {"id": o["id"], "code": o.get("code"), "state": o.get("state"), "zero": zero,
                   "paid_at": paid, "sent_at": _ts(o.get("sent_at")),
                   "credit_at": _ts(o.get("credit_added_to_seller_at")),
                   "cards": sum(i.get("quantity") or 0 for i in items),
                   "subtotal": _eur(o.get("seller_subtotal")), "fee": _eur(o.get("seller_fee_amount")),
                   "total": _eur(o.get("seller_total")),
                   "ship_by": fees.ship_by(paid) if (zero and paid and o.get("state") == "paid") else None,
                   "synced_at": now}
            conn.execute(delete(db.orders).where(db.orders.c.id == o["id"]))
            conn.execute(insert(db.orders), [row])
            conn.execute(delete(db.order_items).where(db.order_items.c.order_id == o["id"]))
            lines = []
            for n, i in enumerate(items):
                p = i.get("properties") or i.get("properties_hash") or {}
                lines.append({"order_id": o["id"], "line": n, "blueprint_id": i.get("blueprint_id"),
                              "name": i.get("name"),
                              "set_name": i["expansion"] if isinstance(i.get("expansion"), str)
                              else (i.get("expansion") or {}).get("name", ""),
                              "collector_number": p.get("collector_number"), "rarity": p.get("mtg_rarity"),
                              "condition": p.get("condition"), "language": p.get("mtg_language"),
                              "foil": bool(p.get("mtg_foil")), "qty": i.get("quantity") or 1,
                              "price": _eur(i.get("seller_price"))})
            if lines:
                conn.execute(insert(db.order_items), lines)
    return {"orders": len(raw), "synced_at": now.isoformat(timespec="seconds")}


def _num(s):
    try:
        return (0, int("".join(ch for ch in (s or "") if ch.isdigit()) or 0), s or "")
    except ValueError:
        return (1, 0, s or "")


RARITY_ORDER = {"Mythic": 0, "Rare": 1, "Uncommon": 2, "Common": 3}


def pick_list(conn, order_id: int, sort=None):
    """Lines of one order in the sort order you set on CardTrader."""
    sort = sort or config.PICK_SORT
    rows = [dict(r._mapping) for r in conn.execute(
        select(db.order_items).where(db.order_items.c.order_id == order_id))]
    keys = {"expansion": lambda r: r["set_name"] or "", "set_name": lambda r: r["set_name"] or "",
            "collector_number": lambda r: _num(r["collector_number"]),
            "rarity": lambda r: RARITY_ORDER.get(r["rarity"], 9)}
    rows.sort(key=lambda r: tuple(keys[k](r) for k in sort if k in keys) + (r["name"] or "",))
    return rows


if __name__ == "__main__":
    print(sync())
