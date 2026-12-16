import gzip
import json

from ctapp import market


def offer(oid, price, qty=1, seller=10, country="IT", zero=True, cond="Near Mint", lang="en", foil=False):
    return {"id": oid, "quantity": qty, "price": {"cents": int(round(price * 100)), "currency": "EUR"},
            "properties_hash": {"condition": cond, "mtg_language": lang, "mtg_foil": foil},
            "user": {"id": seller, "country_code": country, "can_sell_via_hub": zero}}


CTX = {"me": 999, "inv_keys": set(), "tracked_keys": set(), "cats": {1: "Single Card"}}
EXP = {"id": 1, "name": "Test Set"}
BPS = [{"id": 5, "name": "Test Card", "category_id": 1}]


def test_candidate_found_and_us_sellers_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    prices = [14.00, 17.50, 17.80, 18.10, 18.20, 18.30, 18.40]
    prods = {"5": [offer(i, p, seller=100 + i) for i, p in enumerate(prices)]
             + [offer(50, 5.00, seller=200, country="US")]}          # cheap US copy: ignored
    r = market.process_set(EXP, BPS, prods, dict(CTX, new_snapshots={}))
    assert len(r["cands"]) == 1
    c = r["cands"][0]
    assert c["buy_price"] == 14.00 and c["resale_listing"] == 17.82 and round(c["profit"], 2) >= 2.0


def test_placeholder_wall_is_not_a_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    prices = [8.72, 9703.59, 9703.60, 9800, 9900, 9950]               # real case: Archon of Emeria
    prods = {"5": [offer(i, p, seller=100 + i) for i, p in enumerate(prices)]}
    r = market.process_set(EXP, BPS, prods, dict(CTX, new_snapshots={}))
    assert r["cands"] == []        # margin over 100%: probably another printing, never suggested


def test_sales_estimate_ignores_vanished_shops(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "SNAPSHOT_DIR", tmp_path)
    k = [5, "Near Mint", "en", "nonfoil"]
    # yesterday: seller 100 had 3 copies, seller 101 had 1, seller 102 had 2
    with gzip.open(tmp_path / "1.json.gz", "wt") as f:
        json.dump({"1": [k, 3, 100], "2": [k, 1, 101], "3": [k, 2, 102]}, f)
    # today: seller 100 has 1 left (2 sold), seller 101's offer is gone (1 sold), seller 102 vanished entirely
    prods = {"5": [offer(1, 1.0, qty=1, seller=100), offer(9, 1.2, qty=1, seller=101)]}
    ctx = dict(CTX, tracked_keys={(5, "Near Mint", "en", "nonfoil")}, new_snapshots={})
    r = market.process_set(EXP, BPS, prods, ctx)
    assert r["sold_total"] == 3
    assert r["tracked"][0]["sold_est"] == 3
