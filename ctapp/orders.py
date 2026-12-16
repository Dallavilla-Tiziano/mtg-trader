"""Sync your CardTrader orders, as seller and as buyer, into the database.
Names and addresses of buyers and sellers are never stored: only what you need to
prepare orders and track money."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import delete, insert, select

from . import db, fees, settings as settings_mod
from .cardtrader import CardTrader


def _ts(s):
    if not s:
        return None
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)


def _eur(m):
    return (m or {}).get("cents", 0) / 100 if isinstance(m, dict) else None


def _charges(x) -> float:
    """repurchase_price / cancelled_price: money, a list of money, or nothing."""
    if isinstance(x, dict):
        return (x.get("cents") or 0) / 100
    if isinstance(x, list):
        return sum(_charges(e) for e in x)
    return 0.0


def order_row(o: dict, role: str, now: dt.datetime) -> dict:
    items = o.get("order_items") or []
    paid = _ts(o.get("paid_at"))
    zero = bool(o.get("via_cardtrader_zero"))
    ship = (o.get("order_shipping_method") or {}).get("buyer_price") if role == "buyer" else None
    if role == "buyer":
        sub, total = _eur(o.get("buyer_subtotal")), _eur(o.get("buyer_total"))
        fee = None
    else:
        sub, total, fee = _eur(o.get("seller_subtotal")), _eur(o.get("seller_total")), _eur(o.get("seller_fee_amount"))
    return {"id": o["id"], "code": o.get("code"), "state": o.get("state"), "zero": zero, "role": role,
            "paid_at": paid, "sent_at": _ts(o.get("sent_at")), "credit_at": _ts(o.get("credit_added_to_seller_at")),
            "cancelled_at": _ts(o.get("cancelled_at")),
            "cards": sum(i.get("quantity") or 0 for i in items if not i.get("deleted_at")),
            "subtotal": sub, "fee": fee, "total": total, "shipping": _eur(ship) if ship else (0.0 if role == "buyer" else None),
            "ship_by": fees.ship_by(paid) if (role == "seller" and zero and paid and o.get("state") == "paid") else None,
            "synced_at": now}


def item_rows(o: dict, role: str) -> list[dict]:
    lines = []
    for n, i in enumerate(o.get("order_items") or []):
        p = i.get("properties") or i.get("properties_hash") or {}
        price = i.get("buyer_price") if role == "buyer" else i.get("seller_price")
        lines.append({"order_id": o["id"], "line": n, "blueprint_id": i.get("blueprint_id"),
                      "product_id": i.get("product_id"), "category_id": i.get("category_id"),
                      "name": i.get("name"),
                      "set_name": i["expansion"] if isinstance(i.get("expansion"), str)
                      else (i.get("expansion") or {}).get("name", ""),
                      "collector_number": p.get("collector_number"), "rarity": p.get("mtg_rarity"),
                      "condition": p.get("condition"), "language": p.get("mtg_language"),
                      "foil": None if p.get("mtg_foil") is None else bool(p.get("mtg_foil")),
                      "qty": i.get("quantity") or 1, "price": _eur(price),
                      "repurchase": _charges(i.get("repurchase_price")), "cancelled": _charges(i.get("cancelled_price")),
                      "removed": bool(i.get("deleted_at")),
                      "location": (i.get("user_data_field") or "")[:200] or None})
    return lines


def sync(max_pages: int = 60, client: CardTrader | None = None, roles=("seller", "buyer")) -> dict:
    ct = client or CardTrader()
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    counts = {}
    eng = db.engine()
    for role in roles:
        raw = ct.orders(role, max_pages=max_pages)
        counts[role] = len(raw)
        with eng.begin() as conn:
            for o in raw:
                conn.execute(delete(db.orders).where(db.orders.c.id == o["id"]))
                conn.execute(insert(db.orders), [order_row(o, role, now)])
                conn.execute(delete(db.order_items).where(db.order_items.c.order_id == o["id"]))
                lines = item_rows(o, role)
                if lines:
                    conn.execute(insert(db.order_items), lines)
    return {"orders": counts, "synced_at": now.isoformat(timespec="seconds")}


def _num(s):
    try:
        return (0, int("".join(ch for ch in (s or "") if ch.isdigit()) or 0), s or "")
    except ValueError:
        return (1, 0, s or "")


RARITY_ORDER = {"Mythic": 0, "Rare": 1, "Uncommon": 2, "Common": 3}


def pick_list(conn, order_id: int, sort=None):
    """Lines of one order in the sort order you set on CardTrader, with what a missing
    card could cost you."""
    sort = sort or settings_mod.load(conn)["pick_sort_list"]
    rows = [dict(r._mapping) for r in conn.execute(
        select(db.order_items).where(db.order_items.c.order_id == order_id))]
    keys = {"expansion": lambda r: r["set_name"] or "", "set_name": lambda r: r["set_name"] or "",
            "collector_number": lambda r: _num(r["collector_number"]),
            "rarity": lambda r: RARITY_ORDER.get(r["rarity"], 9)}
    rows.sort(key=lambda r: tuple(keys[k](r) for k in sort if k in keys) + (r["name"] or "",))
    for r in rows:
        price = r["price"] or 0
        r["if_missing"] = fees.repurchase_ceiling(price, marked=True)
        r["if_unmarked"] = fees.repurchase_ceiling(price, marked=False)
    return rows


if __name__ == "__main__":
    print(sync())
