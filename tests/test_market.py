import datetime as dt
import gzip
import json

import pytest
from sqlalchemy import create_engine, select

from ctapp import db, history, market, portfolio, settings, signals

DAY = dt.date(2026, 12, 20)
KEY = (5, "Near Mint", "en", "nonfoil")


def offer(oid, price, qty=1, seller=10, country="IT", zero=True, cond="Near Mint", lang="en", foil=False):
    return {"id": oid, "quantity": qty, "price": {"cents": int(round(price * 100)), "currency": "EUR"},
            "properties_hash": {"condition": cond, "mtg_language": lang, "mtg_foil": foil},
            "user": {"id": seller, "country_code": country, "can_sell_via_hub": zero}}


@pytest.fixture
def eng(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    db.meta.create_all(e)
    return e


def OLD_SHIPPING(**kw):
    """Settings with €0.15 a card of Zero shipping (a €1.50 box for 10 cards), as these tests were written for."""
    return settings.derive(dict(settings.defaults(), zero_box_eur=1.5, cards_per_box=10, **kw))


def make_ctx(eng, day=DAY, inventory=(), book=None, tracked=()):
    inv_by_key = {}
    for p in inventory:
        inv_by_key.setdefault(market.item_key(p["blueprint_id"], p["properties_hash"]), []).append(p)
    return {"me": 999, "s": OLD_SHIPPING(), "day": day, "dry_run": False, "engine": eng,
            "cats": {1: "Single Card", 2: "Sealed"}, "inv_keys": set(inv_by_key),
            "inv_by_bp": signals.ByBlueprint(inv_by_key.items()), "book": book or portfolio.Book(),
            "past_by_bp": {}, "tracked_by_bp": signals.ByBlueprint((k, None) for k in tracked), "bp_counts": {},
            "recent_shocks": set(), "young_sets": {}, "young_text": {}, "known_bp_ids": set(), "names": {}}


EXP = {"id": 1, "name": "Test Set"}
BPS = [{"id": 5, "name": "Test Card", "category_id": 1}, {"id": 6, "name": "Test Box", "category_id": 2}]


def run_set(prods, ctx):
    return market.analyse_set(EXP, {"bps": BPS, "prods": prods}, ctx)


def kinds(r):
    return sorted({s["kind"] for s in r["signals"]})


def test_underpriced_found_and_us_sellers_ignored(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    prices = [14.00, 17.50, 17.80, 18.10, 18.20, 18.30, 18.40]
    prods = {"5": [offer(i, p, seller=100 + i) for i, p in enumerate(prices)]
             + [offer(50, 5.00, seller=200, country="US")]}          # cheap US copy: ignored
    r = run_set(prods, make_ctx(eng))
    sig = [s for s in r["signals"] if s["kind"] == "underpriced"]
    assert len(sig) == 1
    c = sig[0]
    assert c["price"] == 14.00 and c["target"] == 17.82 and c["profit"] >= 2.0
    assert c["confidence"] == "low"          # no history yet


def test_placeholder_wall_is_not_a_signal(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    prices = [8.72, 9703.59, 9703.60, 9800, 9900, 9950]               # real case: Archon of Emeria
    r = run_set({"5": [offer(i, p, seller=100 + i) for i, p in enumerate(prices)]}, make_ctx(eng))
    assert r["signals"] == []        # margin over 100%: probably another printing, never suggested


def test_sales_estimate_ignores_vanished_shops_and_is_saved(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    k = list(KEY)
    with gzip.open(tmp_path / "1.json.gz", "wt") as f:
        json.dump({"1": [k, 3, 100], "2": [k, 1, 101], "3": [k, 2, 102]}, f)
    # today: seller 100 has 1 left (2 sold), seller 101's offer is gone (1 sold), seller 102 vanished entirely
    prods = {"5": [offer(1, 1.0, qty=1, seller=100), offer(9, 1.2, qty=1, seller=101)]}
    r = run_set(prods, make_ctx(eng))
    assert r["sold_total"] == 3
    with eng.connect() as conn:
        s = history.series(conn, 1, KEY, DAY, DAY)
    assert s[0]["sold"] == 3 and s[0]["floor"] == 1.0 and s[0]["copies"] == 2


def test_history_full_day_then_changes_only(eng):
    a, b, c = (5, "Near Mint", "en", "nonfoil"), (5, "Slightly Played", "en", "nonfoil"), (6, "-", "en", "-")
    d1, d2, d3 = dt.date(2026, 12, 30), dt.date(2026, 12, 31), dt.date(2027, 1, 1)
    day1 = {history.code(a): (100, 120, 5, 7, 0), history.code(b): (80, 90, 3, 3, 0), history.code(c): (9000, 9500, 4, 4, 0)}
    day2 = {history.code(a): (100, 120, 5, 7, 0), history.code(b): (85, 90, 3, 3, 1)}       # b changed, c gone
    with eng.begin() as conn:
        assert history.store_day(conn, d1, 1, day1, None) == "K"
        assert history.store_day(conn, d2, 1, day2, day1) == "D"
        assert history.store_day(conn, d3, 1, day2, day2) == "K"                             # new month: full day
        rows = conn.execute(select(db.price_days).order_by(db.price_days.c.date)).fetchall()
        assert [r.items for r in rows] == [3, 2, 2]        # day 2 stored b and the tombstone of c only
        sa = history.series(conn, 1, a, d1, d3)
        sb = history.series(conn, 1, b, d1, d3)
        sc = history.series(conn, 1, c, d1, d3)
    assert [p["floor"] for p in sa] == [1.0, 1.0, 1.0]
    assert [p["floor"] for p in sb] == [0.8, 0.85, 0.85] and sb[1]["sold"] == 1
    assert [p["floor"] for p in sc] == [90.0, None, None]


def test_code_roundtrip():
    for k in [(299885, "Near Mint", "en", "nonfoil"), (295754, "-", "en", "-"), (1, "Poor", "zh-TW", "foil")]:
        assert history.key(history.code(k)) == k


def test_variant_gap(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    nm = [offer(1, 3.00, seller=1), offer(2, 9.00, seller=2), offer(3, 15.00, seller=3)]      # unsteady NM ladder
    sp = [offer(10 + i, p, seller=20 + i, cond="Slightly Played") for i, p in enumerate([6.50, 6.60, 6.70, 6.80])]
    r = run_set({"5": nm + sp}, make_ctx(eng))
    gaps = [s for s in r["signals"] if s["kind"] == "variant_gap"]
    assert len(gaps) == 1 and gaps[0]["condition"] == "Near Mint" and gaps[0]["price"] == 3.00
    assert "Slightly Played" in gaps[0]["detail"]


def _store_history(eng, eid, item, days_values, end):
    """days_values: list of (floor_c, p3_c, offers, copies, sold), oldest first, ending the day before `end`."""
    prev = None
    with eng.begin() as conn:
        for n, v in enumerate(days_values):
            d = end - dt.timedelta(days=len(days_values) - n)
            state = {history.code(item): v}
            history.store_day(conn, d, eid, state, prev)
            prev = state


def test_supply_drying_up_needs_history(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    # 9 days: copies 40 -> 24, floor 2.00 -> 2.18, sales picking up
    copies = [40, 38, 36, 34, 32, 30, 28, 26, 25]
    floors = [200, 200, 202, 204, 206, 208, 210, 214, 216]
    sold = [0, 1, 0, 1, 0, 1, 1, 2, 2]
    _store_history(eng, 1, KEY, [(f, f + 30, 8, c, s) for f, c, s in zip(floors, copies, sold)], DAY)
    lad = [offer(i, p, seller=100 + i, qty=q) for i, (p, q) in enumerate([(2.30, 4), (2.45, 4), (2.55, 4), (2.60, 4), (2.70, 4), (2.90, 2)])]
    with gzip.open(tmp_path / "1.json.gz", "wt") as f:      # yesterday's offers: 4 copies sold since
        json.dump({str(i): [list(KEY), (6 if i < 2 else 4) if i < 5 else 2, 100 + i] for i in range(6)}, f)
    r = run_set({"5": lad}, make_ctx(eng))
    assert "supply_drying" in kinds(r)
    sd = next(s for s in r["signals"] if s["kind"] == "supply_drying")
    assert sd["confidence"] in ("low", "medium") and "Speculative" in sd["detail"]


def test_spike_on_your_listing(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    _store_history(eng, 1, KEY, [(950, 1000, 8, 20, 0)] * 35, DAY)        # 35 days around €10
    lad = [offer(i, p, seller=100 + i, qty=4) for i, p in enumerate([13.5, 14.0, 14.2, 14.5, 15.0, 16.0])]
    inv = [{"id": 1, "blueprint_id": 5, "price_cents": 1400, "quantity": 2,
            "properties_hash": {"condition": "Near Mint", "mtg_language": "en", "mtg_foil": False}}]
    r = run_set({"5": lad}, make_ctx(eng, inventory=inv, tracked=[KEY]))
    assert "spike" in kinds(r)
    t = r["tracked"][0]
    assert t["history_days"] == 36 and t["median_90d"] == 10.0 and t["forecast_14d"]


def test_confidence_levels():
    assert signals.confidence(12, 20, 1000, 1000, 0.05) == ("high", 4)
    assert signals.confidence(12, 20, 1000, 1500, 0.05)[0] == "medium"   # far from its median
    assert signals.confidence(6, 1, 1000, float("nan"), float("nan"))[0] == "low"
    assert signals.confidence(12, 20, 1000, 1000, 0.05, cap="medium")[0] == "medium"


def test_tracked_item_on_the_first_day(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    lad = [offer(i, p, seller=100 + i) for i, p in enumerate([1.0, 1.1, 1.2])]
    r = run_set({"5": lad}, make_ctx(eng, tracked=[KEY, (5, "Played", "it", "foil")]))
    rows = {(t["condition"], t["language"]): t for t in r["tracked"]}
    assert rows[("Near Mint", "en")]["history_days"] == 1 and rows[("Near Mint", "en")]["sold_7d"] == 0
    assert rows[("Played", "it")]["floor"] is None          # tracked but nobody sells it today


def test_one_shop_ladder_is_not_underpriced(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    # real case: Flooded Strand, offers 2 to 7 all from one shop
    lad = [offer(0, 28.39, seller=1)] + [offer(i, p, seller=2) for i, p in enumerate([49.63, 50.63, 51.63, 53.63, 59.63, 68.63], 1)]
    r = run_set({"5": lad}, make_ctx(eng))
    assert not [s for s in r["signals"] if s["kind"] == "underpriced"]



def test_chance_of_selling():
    assert signals.sell_chance(0, 0.0) == 0.0
    # 2 copies ahead of you, about 1 sold a day: very likely within 14 days
    assert signals.sell_chance(2, 1.0) > 0.95
    # 20 copies ahead and one sale every 10 days: very unlikely
    assert signals.sell_chance(20, 0.1) < 0.01
    assert signals.days_to_sell(2, 1.0) == round(3 / 0.7, 1)
    lad = [(10.0, 1, 1, "IT"), (12.0, 2, 2, "IT"), (12.5, 1, 3, "IT"), (13.0, 1, 4, "IT")]
    # after buying the €10 copy you list 1 cent under the 3rd-cheapest offer (€13.00):
    # the 2 copies at €12.00 and the one at €12.50 are ahead of you
    from ctapp import fees
    assert signals.queue_ahead(lad, fees.autopricer_listing([12.0, 12.5, 13.0])) == 3


def test_ideas_get_chance_of_selling_from_sales(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    prices = [14.00, 17.50, 17.80, 18.10, 18.20, 18.30, 18.40]
    lad = [offer(i, p, seller=100 + i) for i, p in enumerate(prices)]
    with gzip.open(tmp_path / "1.json.gz", "wt") as f:       # yesterday two more copies were on sale
        json.dump({str(i): [list(KEY), 1, 100 + i] for i in range(7)} | {"50": [list(KEY), 1, 101], "51": [list(KEY), 1, 102]}, f)
    r = run_set({"5": lad}, make_ctx(eng))
    c = next(s for s in r["signals"] if s["kind"] == "underpriced")
    assert c["ahead"] == 2 and 0 < c["sell_chance"] <= 1 and c["exp_profit"] == round(c["profit"] * c["sell_chance"], 2)
    assert "chance to sell" in c["detail"]


def test_buyout_flagged_and_kept_out_of_ideas(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    _store_history(eng, 1, KEY, [(200, 230, 10, 20, 0)], DAY)       # yesterday: €2.00, 20 copies
    lad = [offer(i, p, seller=100 + i) for i, p in enumerate([3.50, 5.00, 5.10, 5.20, 5.30, 5.40, 5.50])]
    inv = [{"id": 1, "blueprint_id": 5, "price_cents": 300, "quantity": 1,
            "properties_hash": {"condition": "Near Mint", "mtg_language": "en", "mtg_foil": False}}]
    r = run_set({"5": lad}, make_ctx(eng, inventory=inv))
    assert {"buyout", "buyout_held"} <= set(kinds(r))
    assert not [s for s in r["signals"] if s["side"] == "buy"]       # never suggested while the ladder is pumped


def test_new_set_gives_no_buy_ideas_and_a_sell_hint(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    prices = [14.00, 17.50, 17.80, 18.10, 18.20, 18.30, 18.40]
    lad = [offer(i, p, seller=100 + i) for i, p in enumerate(prices)]
    inv = [{"id": 1, "blueprint_id": 5, "price_cents": 1800, "quantity": 1,
            "properties_hash": {"condition": "Near Mint", "mtg_language": "en", "mtg_foil": False}}]
    ctx = make_ctx(eng, inventory=inv)
    ctx["young_sets"], ctx["young_text"] = {1: 10}, {1: "appeared on CardTrader 10 days ago"}
    r = run_set({"5": lad}, ctx)
    assert kinds(r) == ["new_set"] and "10 days ago" in r["signals"][0]["detail"]


def test_reprints_spotted_hidden_from_ideas_and_flagged_on_listings():
    cats = {1: "Single Card"}
    names = {"Test Card": {1}, "Island": {1}}
    bps = [{"id": 900, "name": "Test Card", "category_id": 1}, {"id": 901, "name": "Island", "category_id": 1},
           {"id": 902, "name": "Brand New Card", "category_id": 1}]
    found = signals.find_reprints(bps, 2, "New Set", cats, {5, 6}, names, DAY)
    assert [x["name"] for x in found] == ["Test Card"]                  # basic lands and new cards are not reprints
    assert signals.find_reprints(bps, 2, "New Set", cats, set(), names, DAY) == []    # first run: nothing to compare
    reprinted = {"Test Card": {"set_name": "New Set", "first_seen": DAY, "new_ids": {900}}}
    idea = {"side": "buy", "name": "Test Card", "blueprint_id": 5}
    new_printing = {"side": "buy", "name": "Test Card", "blueprint_id": 900}
    kept, dropped = signals.drop_reprinted([idea, new_printing], reprinted)
    assert kept == [new_printing] and dropped == 1
    shop = [{"blueprint_id": 5, "condition": "Near Mint", "language": "en", "foil": "nonfoil", "name": "Test Card",
             "set_name": "Old Set", "my_price": 3.0, "qty": 1, "rule_price": 2.9, "competitors": 5}]
    rows = signals.reprint_rows(shop, reprinted)
    assert len(rows) == 1 and rows[0]["kind"] == "reprint" and "New Set" in rows[0]["detail"]


def test_forecasts_are_scored_against_no_change(eng):
    from ctapp import market as m
    k = dict(blueprint_id=5, condition="Near Mint", language="en", foil="nonfoil")
    d0 = DAY - dt.timedelta(days=14)
    with eng.begin() as conn:
        m.score_forecasts(conn, d0, [dict(k, floor=10.0, forecast_14d=12.0, forecast_low=9.0, forecast_high=14.0)])
        m.score_forecasts(conn, DAY, [dict(k, floor=11.5, forecast_14d=None, forecast_low=None, forecast_high=None)])
        rows = conn.execute(select(db.forecasts)).fetchall()
    assert len(rows) == 1 and rows[0].actual == 11.5 and rows[0].scored_on == DAY
