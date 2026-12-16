import datetime as dt

from sqlalchemy import create_engine, select

from ctapp import db, fees, history, portfolio, settings


def eng(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path / 'b.db'}")
    db.meta.create_all(e)
    return e


def test_purchases_matched_to_sales_and_missing_cards(tmp_path):
    e = eng(tmp_path)
    t = dt.datetime(2026, 11, 1, 12)
    with e.begin() as c:
        # bought 2 copies at €1.00 + a 1-card filler, €3.00 shipping for the 3 cards -> €1 per card
        for row in [
            {"id": 1, "role": "buyer", "state": "done", "zero": True, "paid_at": t, "shipping": 3.0, "subtotal": 2.5},
            {"id": 2, "role": "seller", "state": "done", "zero": True, "paid_at": t + dt.timedelta(days=10),
             "subtotal": 13.0, "fee": 0.40},
        ]:
            c.execute(db.orders.insert(), [row])
        for row in [
            {"order_id": 1, "line": 0, "blueprint_id": 5, "condition": "Near Mint", "language": "en", "foil": False, "qty": 2, "price": 1.0},
            {"order_id": 1, "line": 1, "blueprint_id": 7, "condition": "Near Mint", "language": "en", "foil": False, "qty": 1, "price": 0.5},
            # sold one copy at €3 ...
            {"order_id": 2, "line": 0, "blueprint_id": 5, "condition": "Near Mint", "language": "en", "foil": False, "qty": 1, "price": 3.0},
            # ... a €10 card the buyer paid for, plus one that was missing (cancelled, with a 20-cent surcharge)
            {"order_id": 2, "line": 1, "blueprint_id": 8, "condition": "Near Mint", "language": "en", "foil": False, "qty": 1, "price": 10.0},
            {"order_id": 2, "line": 2, "blueprint_id": 9, "condition": "Near Mint", "language": "en", "foil": False, "qty": 1, "price": 4.0,
             "cancelled": -4.0, "repurchase": -0.20},
        ]:
            c.execute(db.order_items.insert(), [row])
    s = settings.derive(settings.defaults())
    with e.connect() as c:
        b = portfolio.load(c, s)
    k5 = (5, "Near Mint", "en", "nonfoil")
    assert b.lots[k5].qty == 1 and round(b.lots[k5].unit_cost, 2) == 2.0       # €1 + €1 shipping
    sale = next(x for x in b.sales if x["key"] == k5)
    assert sale["cost"] == 2.0 and sale["fee"] == round(0.40 * 3 / 13, 4)        # fee split by value over sold lines
    assert round(sale["drop_off"], 4) == round(2.5 / 2, 4)                       # drop-off over the 2 cards that shipped
    assert len(b.charges) == 1 and b.charges[0]["lost_sale"] == 4.0 and round(b.charges[0]["surcharge"], 2) == 0.20
    assert b.last_sale[k5] == (t + dt.timedelta(days=10)).date()


def test_repurchase_ceiling():
    assert fees.repurchase_ceiling(1.0) == 10.0
    assert fees.repurchase_ceiling(6.0) == 15.0
    assert fees.repurchase_ceiling(15.0) == 25.0
    assert fees.repurchase_ceiling(50.0) == 70.5
    assert fees.repurchase_ceiling(200.0) == 263.0
    assert fees.repurchase_ceiling(6.0, marked=False) == 30.0


def test_settings_saved_and_validated(tmp_path, monkeypatch):
    e = eng(tmp_path)
    with e.begin() as c:
        errors = settings.save(c, {"min_profit": "2,5", "cards_per_parcel": "abc", "slow_countries": "US, CA, JP"})
    assert len(errors) == 1
    with e.connect() as c:
        s = settings.load(c)
    assert s["min_profit"] == 2.5 and s["cards_per_parcel"] == 400 and s["slow"] == {"US", "CA", "JP"}


def test_forecast():
    rising = [(i, 10 * 1.01 ** i) for i in range(30)]
    mid, lo, hi = history.forecast(rising)
    assert mid > rising[-1][1] and lo <= mid <= hi
    assert history.forecast(rising[:10]) is None


def test_profit_lines_add_up():
    s = settings.derive(settings.defaults())
    lines = fees.profit_lines(14.00, 17.82, s)
    parts = [v for label, v in lines[:-1] if not label.startswith("  ")]
    assert round(sum(parts), 2) == round(lines[-1][1], 2)
    p, _ = fees.flip_profit(14.00, 17.82, s["ship_in_per_card"], s["drop_off_per_card"])
    assert round(p, 2) == round(lines[-1][1], 2)
