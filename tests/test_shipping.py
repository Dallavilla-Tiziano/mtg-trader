"""Incoming shipping: the Zero box share, sellers' postage, direct-buy ideas and the basket plan."""
import datetime as dt
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from ctapp import basket, db, market, settings, shipping, signals
from tests.test_market import EXP, BPS, DAY, OLD_SHIPPING, make_ctx, offer

# what Italian sellers usually offer (seen on CardTrader, December 2026)
LETTER = {"name": "Posta 4", "tracked": False, "max_cart_subtotal_price": {"cents": 2500},
          "shipping_method_costs": [{"from_grams": 14, "to_grams": 100, "price": {"cents": 160}}]}
TRACKED = {"name": "Posta Raccomandata", "tracked": True,
           "shipping_method_costs": [{"from_grams": 14, "to_grams": 100, "price": {"cents": 790}},
                                     {"from_grams": 101, "to_grams": 2000, "price": {"cents": 850}}]}


def test_box_share_comes_from_box_price_and_cards():
    s = settings.derive(settings.defaults())
    assert (s["zero_box_eur"], s["cards_per_box"], s["ship_in_per_card"]) == (10.50, 10, 1.05)
    assert settings.derive(dict(settings.defaults(), cards_per_box=30))["ship_in_per_card"] == 0.35
    assert s["direct_set"] == {"IT"}


def test_cheapest_postage_follows_cart_value_and_weight():
    ms = [LETTER, TRACKED]
    assert shipping.cheapest(ms, 1, 12.0) == (1.60, "Posta 4", False)
    assert shipping.cheapest(ms, 1, 30.0) == (7.90, "Posta Raccomandata", True)     # letter only up to €25
    assert shipping.cheapest(ms, 60, 80.0)[0] == 8.50                                 # heavier band
    free = dict(TRACKED, free_shipping_threshold_price={"cents": 10000})
    assert shipping.cheapest([free], 3, 120.0)[0] == 0.0
    s = settings.derive(settings.defaults())
    assert shipping.usual(s, 20.0)[0] == 1.60 and shipping.usual(s, 26.0)[0] == 7.90


def test_seller_lookup_is_kept_a_week(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 's.db'}")
    db.meta.create_all(eng)

    class CT:
        calls = 0

        def shipping_methods(self, username):
            CT.calls += 1
            return [LETTER, TRACKED]
    s = settings.derive(settings.defaults())
    assert shipping.Lookup(eng, CT()).postage("shop1", 1, 10.0, s) == (1.60, "Posta 4", False, True)
    assert shipping.Lookup(eng, CT()).postage("shop1", 1, 40.0, s)[0] == 7.90     # from the database
    assert CT.calls == 1

    class Down:
        def shipping_methods(self, username):
            raise RuntimeError("timeout")
    assert shipping.Lookup(eng, Down()).postage("shop2", 1, 40.0, s) == (7.90, "usual tracked", True, False)


@pytest.fixture
def eng(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    db.meta.create_all(e)
    return e


ZERO_LADDER = [17.50, 17.80, 18.10, 18.20, 18.30, 18.40, 18.50]


def direct_offer(oid, price, seller=300, country="IT"):
    o = offer(oid, price, seller=seller, country=country, zero=False)
    o["user"]["username"] = f"shop{seller}"
    return o


def test_direct_buy_idea_from_seller_outside_zero(tmp_path, monkeypatch, eng):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    prods = {"5": [offer(i, p, seller=100 + i) for i, p in enumerate(ZERO_LADDER)]
             + [direct_offer(50, 12.00), direct_offer(51, 9.00, seller=301, country="DE")]}   # DE: not a direct country
    ctx = make_ctx(eng)
    ctx["s"] = settings.derive(settings.defaults())           # €1.05 a card for Zero buys
    r = market.analyse_set(EXP, {"bps": BPS, "prods": prods}, ctx)
    d = [x for x in r["signals"] if x["kind"] == "direct_buy"]
    assert len(d) == 1
    d = d[0]
    assert (d["price"], d["seller"], d["seller_country"], d["cash"]) == (12.00, "shop300", "IT", 13.60)
    # resold at the autopricer's price on the Zero ladder: 1 cent under €18.10 as buyers see it
    net = 17.82 - signals.fees.zero_fee(17.82) - ctx["s"]["drop_off_per_card"]
    assert d["profit"] == pytest.approx(net - 13.60, abs=0.011)
    assert "a seller outside Zero" in d["detail"] and "€1.60 postage" in d["detail"]


def test_no_direct_idea_when_zero_is_as_cheap_or_postage_too_high():
    s = settings.derive(settings.defaults())
    zlad = [(p, 1, 100 + i, "IT") for i, p in enumerate(ZERO_LADDER)]
    assert signals.direct_rule([(17.0, 1, 300, "IT", "shop")], zlad, s) is None          # 17 + 1.60 > 17.50 + 1.05
    assert signals.direct_rule([(26.0, 1, 300, "IT", "shop")],
                               [(p + 20, 1, 100 + i, "IT") for i, p in enumerate(ZERO_LADDER)], s) is None  # tracked €7.90
    assert signals.direct_rule([(12.0, 1, 300, "IT", "shop")], zlad, s) is not None


def line(bp, qty=1):
    return SimpleNamespace(blueprint_id=bp, condition="Near Mint", language="en", foil="nonfoil", qty=qty, max_price=None)


def postage_it(user, cards, subtotal):
    return (*shipping.cheapest([LETTER, TRACKED], cards, subtotal), True)


def test_basket_picks_direct_letter_over_a_whole_box():
    s = settings.derive(settings.defaults())
    offers = {5: [offer(1, 15.00, seller=100)] + [direct_offer(2, 12.00)]}
    res = basket.plan([line(5)], offers, s, me=999, postage=postage_it)
    assert res["box"] == 0 and res["postage"] == 1.60 and res["total"] == pytest.approx(13.60)
    assert [g["zero"] for g in res["groups"]] == [False]


def test_basket_keeps_zero_when_postage_costs_more():
    s = settings.derive(settings.defaults())
    offers = {bp: [offer(bp * 10, 30.00, seller=100 + bp)] for bp in range(5, 15)}
    offers[5].append(direct_offer(999, 29.00))                 # €1 cheaper, but €7.90 tracked
    res = basket.plan([line(bp) for bp in range(5, 15)], offers, s, me=999, postage=postage_it)
    assert res["zero_cards"] == 10 and res["postage"] == 0 and res["box"] == 10.50
    assert res["total"] == pytest.approx(300 + 10.50)


def test_basket_one_postage_per_seller_and_profit_after_shipping():
    s = settings.derive(settings.defaults())
    offers = {5: [direct_offer(1, 8.00)] + [offer(10 + i, p, seller=100 + i) for i, p in enumerate([11.0, 11.5, 12.0])],
              6: [direct_offer(2, 9.00)] + [offer(20 + i, p, seller=110 + i) for i, p in enumerate([12.0, 12.5, 13.0])]}
    res = basket.plan([line(5), line(6)], offers, s, me=999, postage=postage_it)
    direct = [g for g in res["groups"] if not g["zero"]]
    assert len(direct) == 1 and direct[0]["cards"] == 2 and res["postage"] == 1.60 and res["box"] == 0
    assert res["total"] == pytest.approx(8.00 + 9.00 + 1.60)
    assert res["profit"] == pytest.approx(res["net"] - res["total"])
    assert res["lines"][0]["resale"] is not None
