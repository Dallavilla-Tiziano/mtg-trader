"""Every page renders with data in the database, and the buttons work."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

import app as webapp
from ctapp import config, db, history

TODAY = dt.date.today()


def offer(oid, price, qty=1, seller=10, zero=True, cond="Near Mint"):
    return {"id": oid, "quantity": qty, "price": {"cents": int(price * 100)}, "name_en": "Test Card",
            "expansion": {"id": 1}, "properties_hash": {"condition": cond, "mtg_language": "en", "mtg_foil": False},
            "user": {"id": seller, "username": f"shop{seller}", "country_code": "IT", "can_sell_via_hub": zero}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", f"sqlite:///{tmp_path / 'w.db'}")
    monkeypatch.setattr(config, "APP_PASSWORD", "pw")
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(webapp, "_live_offers", lambda bp: ([offer(i, p, seller=20 + i) for i, p in enumerate([2.0, 2.5, 2.6, 2.7])]
                                                             + [offer(99, 2.9, seller=7)], 7))

    class FakeCT:
        def blueprint_offers(self, bp):
            return [offer(i, p, qty=2, seller=20 + i) for i, p in enumerate([2.0, 2.5])] + [offer(9, 3.0, seller=30, zero=False)]

        def info(self):
            return {"user_id": 7}
    monkeypatch.setattr(webapp, "CardTrader", FakeCT)
    eng = db.engine()
    k = (5, "Near Mint", "en", "nonfoil")
    with eng.begin() as c:
        c.execute(db.expansions.insert(), [{"id": 1, "code": "tst", "name": "Test Set"}])
        c.execute(db.blueprints.insert(), [{"id": 5, "name": "Test Card", "expansion_id": 1, "category": "Single Card"}])
        c.execute(db.market_stats.insert(), [{"date": TODAY, "sets": 1, "offers": 10, "zero_offers": 8, "items": 3,
                                              "candidates": 1, "my_offers_visible": 0, "history_days": 2, "signals": 2}])
        base = {"blueprint_id": 5, "condition": "Near Mint", "language": "en", "foil": "nonfoil", "name": "Test Card",
                "set_name": "Test Set", "category": "Single Card", "qty": 1, "offers": 6, "seller_country": "IT"}
        c.execute(db.signals.insert(), [dict(base, date=TODAY, kind="underpriced", side="buy", price=2.0, target=2.59,
                                             profit=0.4, margin=0.2, cash=2.15, confidence="medium", score=3, detail="x")])
        c.execute(db.signals.insert(), [dict(base, date=TODAY, kind="dead_stock", side="reprice", price=1.0,
                                             confidence="low", score=1, detail="y")])
        c.execute(db.tracked.insert(), [{"blueprint_id": 5, "condition": "Near Mint", "language": "en", "foil": "nonfoil",
                                         "date": TODAY, "expansion_id": 1, "name": "Test Card", "set_name": "Test Set",
                                         "floor": 2.0, "third_price": 2.6, "offers": 4, "copies": 4, "sold_7d": 1,
                                         "change_7d": 0.1, "history_days": 2}])
        c.execute(db.shop_check.insert(), [{"product_id": 1, "blueprint_id": 5, "name": "Test Card", "set_name": "Test Set",
                                            "condition": "Near Mint", "language": "en", "foil": "nonfoil", "qty": 1,
                                            "my_price": 2.9, "rule_price": 2.59, "competitors": 4, "status": "above rule",
                                            "checked_on": TODAY, "unit_cost": 1.5}])
        c.execute(db.orders.insert(), [{"id": 1, "code": "A1", "state": "paid", "zero": True, "role": "seller",
                                        "paid_at": dt.datetime.now(), "cards": 1, "subtotal": 2.9, "fee": 0.25,
                                        "total": 2.65, "ship_by": TODAY + dt.timedelta(days=3)}])
        c.execute(db.order_items.insert(), [{"order_id": 1, "line": 0, "blueprint_id": 5, "name": "Test Card",
                                             "set_name": "Test Set", "condition": "Near Mint", "language": "en",
                                             "foil": False, "qty": 1, "price": 2.9}])
        c.execute(db.signals.insert(), [dict(base, date=TODAY, kind="buyout", side="avoid", price=9.0, target=4.0,
                                             confidence="medium", score=3, detail="jumped")])
        c.execute(db.reprints.insert(), [{"blueprint_id": 999, "name": "Test Card", "expansion_id": 2,
                                          "set_name": "Newer Set", "first_seen": TODAY, "older_sets": 1}])
        c.execute(db.forecasts.insert(), [{"made_on": TODAY - dt.timedelta(days=14), "blueprint_id": 5,
                                           "condition": "Near Mint", "language": "en", "foil": "nonfoil",
                                           "target_date": TODAY, "last_price": 2.0, "mid": 2.2, "low": 1.8,
                                           "high": 2.6, "actual": 2.1, "scored_on": TODAY}])
        for n, d in enumerate([TODAY - dt.timedelta(days=1), TODAY]):
            history.store_day(c, d, 1, {history.code(k): (200 + n * 10, 260, 4, 4, n)}, None if n == 0 else
                              {history.code(k): (200, 260, 4, 4, 0)})
    cl = TestClient(webapp.app, base_url="https://testserver")
    assert cl.post("/login", data={"password": "pw"}, follow_redirects=False).status_code == 303
    return cl


PAGES = ["/", "/buy", "/basket", "/watchlist", "/orders", "/shop", "/history", "/settings",
         "/card/5", "/card/5?c=Near Mint&l=en&f=nonfoil", "/search?q=test"]


@pytest.mark.parametrize("path", PAGES)
def test_pages_render(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text[:500]
    assert "Traceback" not in r.text


def test_login_required(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD", "pw")
    cl = TestClient(webapp.app, base_url="https://testserver")
    assert cl.get("/buy", follow_redirects=False).status_code == 303
    assert cl.post("/basket/add", data={}).status_code == 401


def test_card_page_shows_history_and_profit(client):
    r = client.get("/card/5?c=Near Mint&l=en&f=nonfoil")
    assert "2 days saved" in r.text and "Profit per card" in r.text and "Price ladder" in r.text


def test_basket_and_watchlist_buttons(client):
    form = {"blueprint_id": "5", "condition": "Near Mint", "language": "en", "foil": "nonfoil"}
    assert client.post("/basket/add", data=dict(form, qty="3")).json()["qty"] == 3
    r = client.get("/basket")
    assert "shop20" in r.text and "shop21" in r.text and "3 of 3" in r.text     # 2 + 1 copies from two Zero sellers
    client.post("/basket/set", data=dict(form, qty="0"))
    assert "Your basket is empty" in client.get("/basket").text
    client.post("/watchlist/add", data=form)
    assert "Test Card" in client.get("/watchlist").text
    client.post("/watchlist/remove", data=form)
    assert "Your watchlist is empty" in client.get("/watchlist").text


def test_settings_save(client):
    r = client.post("/settings", data={"min_profit": "2", "cash_budget": "500"}, follow_redirects=True)
    assert "Saved" in r.text and 'value="500.0"' in r.text


def test_buyouts_reprints_and_scoreboard_shown(client):
    buy = client.get("/buy").text
    assert "Possible buyouts today (1)" in buy and "Reprints spotted (1)" in buy and "Newer Set" in buy
    assert "Reprint spotted" in client.get("/card/5?c=Near Mint&l=en&f=nonfoil").text
    st = client.get("/settings").text
    assert "1 projections checked" in st and "Set release dates" in st
    r = client.post("/settings/sets", data={"rel_1": "2026-12-01"}, follow_redirects=True)
    assert 'value="2026-12-01"' in r.text


def test_gone_ideas_hidden_and_live_check_shown(client):
    import json
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    with db.engine().begin() as c:
        base = {"blueprint_id": 6, "condition": "Near Mint", "language": "en", "foil": "nonfoil", "name": "Sold Card",
                "set_name": "Test Set", "category": "Single Card", "qty": 1, "offers": 6, "seller_country": "IT",
                "date": TODAY, "kind": "underpriced", "side": "buy", "price": 3.0, "target": 4.5, "profit": 0.8,
                "margin": 0.25, "cash": 3.15, "confidence": "medium", "score": 3, "detail": "z",
                "live": "gone", "checked_at": now, "scan_price": 3.0}
        c.execute(db.signals.insert(), [base])
        c.execute(db.signals.update().where(db.signals.c.blueprint_id == 5, db.signals.c.side == "buy")
                  .values(live="changed", checked_at=now, scan_price=1.8))
        c.execute(db.runs.insert(), [{"kind": "recheck", "started_at": now, "finished_at": now, "status": "ok",
                                      "info": json.dumps({"recheck": {"ideas_date": str(TODAY), "checked": 2, "ok": 0,
                                                                      "changed": 1, "gone": 1}})}])
    page = client.get("/buy").text
    assert "Checked live at" in page and "Gone since the scan (1)" in page and "was €1.80" in page
    main_table = page.split('id="t"')[1].split("</table>")[0]
    assert "Sold Card" not in main_table and "Test Card" in main_table
    today = client.get("/").text
    assert "Buy ideas checked live" in today and "1 gone since the scan" in today


def test_basket_page_counts_the_box_once(client):
    client.post("/basket/add", data={"blueprint_id": 5, "condition": "Near Mint", "language": "en", "foil": "nonfoil",
                                     "qty": 2})
    page = client.get("/basket").text
    assert "Zero box" in page and "+ €10.50 box shipping" in page and "Profit after all shipping" in page

