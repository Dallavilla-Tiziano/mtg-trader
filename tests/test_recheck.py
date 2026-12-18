"""Hourly live re-check of buy ideas, and the backup start of the daily scan."""
import datetime as dt
import json

import pytest

from ctapp import __main__ as cli, config, db, recheck, settings

TODAY = dt.date.today()


def offer(oid, price, qty=1, seller=None, country="IT", zero=True, cond="Near Mint", foil=False):
    return {"id": oid, "quantity": qty, "price": {"cents": round(price * 100)},
            "properties_hash": {"condition": cond, "mtg_language": "en", "mtg_foil": foil},
            "user": {"id": seller or 100 + oid, "country_code": country, "can_sell_via_hub": zero}}


LADDER = [10.0, 15.0, 15.2, 15.4, 15.6, 15.8, 16.0]       # cheapest copy far below a steady ladder


class FakeCT:
    def __init__(self, by_bp):
        self.by_bp, self.calls = by_bp, []

    def info(self):
        return {"user_id": 7}

    def blueprint_offers(self, bp):
        self.calls.append(bp)
        if self.by_bp.get(bp) == "error":
            raise RuntimeError("timeout")
        return self.by_bp.get(bp, [])


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", f"sqlite:///{tmp_path / 'r.db'}")
    monkeypatch.setattr(config, "MY_USER_ID", 0)
    monkeypatch.setattr(db, "_engine", None)
    e = db.engine()
    with e.begin() as c:
        settings.save(c, {"zero_box_eur": 1.5, "cards_per_box": 10})     # €0.15 a card, as the numbers below
        rows = []
        for bp in (1, 2, 3, 4):
            rows.append({"date": TODAY, "kind": "underpriced", "side": "buy", "blueprint_id": bp, "condition": "Near Mint",
                         "language": "en", "foil": "nonfoil", "name": f"Card {bp}", "set_name": "Set", "price": 10.0,
                         "qty": 1, "target": 15.12, "profit": 3.0, "margin": 0.3, "cash": 10.15, "offers": 7,
                         "confidence": "low", "score": 1, "seller_country": "IT",
                         "detail": "Next offers €15.00, €15.20; you would list at €15.12. Chance of selling unknown yet.", "sell_chance": 0.5,
                         "exp_profit": 1.5})
        # yesterday's idea is not re-checked
        rows.append(dict(rows[0], date=TODAY - dt.timedelta(days=1)))
        c.execute(db.signals.insert(), rows)
    return e


def test_recheck_marks_ok_changed_and_gone(eng):
    ct = FakeCT({
        1: [offer(i, p) for i, p in enumerate(LADDER)],                          # same deal still there
        2: [offer(i, p) for i, p in enumerate([11.0] + LADDER[1:])],             # cheap copy now €11: still a deal
        3: [offer(i, p) for i, p in enumerate(LADDER[1:])],                      # cheap copy sold: no deal left
        4: "error",                                                              # lookup failed: left as it was
    })
    out = recheck.run(client=ct)
    assert (out["checked"], out["ok"], out["changed"], out["gone"], out["lookup_errors"]) == (3, 1, 1, 1, 1)
    assert sorted(ct.calls) == [1, 2, 3, 4]
    with eng.connect() as c:
        r = {x.blueprint_id: x for x in c.execute(db.signals.select().where(db.signals.c.date == TODAY))}
    assert r[1].live == "ok" and r[1].price == 10.0 and r[1].checked_at is not None
    assert r[2].live == "changed" and r[2].price == 11.0 and r[2].scan_price == 10.0
    assert r[2].detail == "Next offers €15.00, €15.20; you would list at €15.12. Chance of selling unknown yet."
    assert r[2].profit == pytest.approx(r[1].profit - 1.0, abs=0.011)
    assert r[2].exp_profit == pytest.approx(r[2].profit * 0.5, abs=0.011)
    assert r[3].live == "gone" and r[3].price == 10.0 and r[3].scan_price == 10.0
    assert r[4].live is None and r[4].checked_at is None

    # next hour: gone ideas are not looked up again, scan price stays the first one
    ct2 = FakeCT({1: [offer(i, p) for i, p in enumerate(LADDER)], 2: [offer(i, p) for i, p in enumerate([11.5] + LADDER[1:])],
                  4: [offer(i, p) for i, p in enumerate(LADDER)]})
    recheck.run(client=ct2)
    assert 3 not in ct2.calls
    with eng.connect() as c:
        r2 = c.execute(db.signals.select().where(db.signals.c.date == TODAY, db.signals.c.blueprint_id == 2)).first()
    assert r2.price == 11.5 and r2.scan_price == 10.0


def test_recheck_ignores_slow_countries_non_zero_and_own_offers(eng):
    cheap = [offer(50, 9.0, country="US"), offer(51, 9.0, zero=False), offer(52, 9.0, seller=7)]
    ct = FakeCT({1: cheap + [offer(i, p) for i, p in enumerate(LADDER)]})
    recheck.run(limit=1, client=ct)
    with eng.connect() as c:
        r = c.execute(db.signals.select().where(db.signals.c.date == TODAY, db.signals.c.blueprint_id == 1)).first()
    assert r.live == "ok" and r.price == 10.0


def test_recheck_limits_to_best_ideas(eng):
    with eng.begin() as c:
        c.execute(db.signals.update().where(db.signals.c.blueprint_id == 4).values(exp_profit=9.0))
    ct = FakeCT({})
    recheck.run(limit=1, client=ct)
    assert ct.calls == [4]


def test_scanned_today_writes_github_output(eng, tmp_path, monkeypatch, capsys):
    out = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    cli.scanned_today()
    assert out.read_text().strip() == "skip=false"
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    with eng.begin() as c:
        c.execute(db.runs.insert(), [{"kind": "all", "started_at": now - dt.timedelta(seconds=5), "finished_at": now,
                                      "status": "failed", "info": "{}"}])
    out.write_text("")
    cli.scanned_today()
    assert out.read_text().strip() == "skip=false"           # a failed scan doesn't count
    with eng.begin() as c:
        c.execute(db.runs.insert(), [{"kind": "all", "started_at": now, "finished_at": now, "status": "ok",
                                      "info": json.dumps({})}])
    out.write_text("")
    cli.scanned_today()
    assert out.read_text().strip() == "skip=true"
    assert "already ran" in capsys.readouterr().out


def test_recheck_direct_buy_uses_the_sellers_real_postage(eng):
    from tests.test_shipping import LETTER, TRACKED, ZERO_LADDER
    with eng.begin() as c:
        c.execute(db.signals.delete())
        c.execute(db.signals.insert(), [{
            "date": TODAY, "kind": "direct_buy", "side": "buy", "blueprint_id": 9, "condition": "Near Mint",
            "language": "en", "foil": "nonfoil", "name": "Card 9", "set_name": "Set", "price": 12.0, "qty": 1,
            "target": 17.82, "profit": 2.0, "margin": 0.15, "cash": 13.6, "offers": 7, "confidence": "low",
            "score": 1, "seller_country": "IT", "seller": "shop300", "sell_chance": None,
            "detail": "Cheapest copy is from shop300 (IT), a seller outside Zero: €12.00 + €1.60 postage "
                      "(the usual Italian untracked price). Zero sellers start at €17.50; you would list at €17.82."}])

    def direct(oid, price, seller, name):
        o = offer(oid, price, seller=seller, zero=False)
        o["user"]["username"] = name
        return o

    class CT(FakeCT):
        def shipping_methods(self, username):
            return [LETTER, TRACKED] if username == "shop301" else [TRACKED]
    zero = [offer(i, p) for i, p in enumerate(ZERO_LADDER)]
    recheck.run(client=CT({9: zero + [direct(60, 11.0, 301, "shop301")]}))       # a cheaper seller with a letter
    with eng.connect() as c:
        r = c.execute(db.signals.select().where(db.signals.c.blueprint_id == 9)).first()
    assert (r.live, r.price, r.seller, r.cash, r.scan_price) == ("changed", 11.0, "shop301", 12.6, 12.0)
    assert r.detail.startswith("Cheapest copy is from shop301 (IT), a seller outside Zero: €11.00 + €1.60 postage (Posta 4, untracked)")

    recheck.run(client=CT({9: zero + [direct(61, 16.5, 302, "shop302")]}))       # only tracked now: not worth it
    with eng.connect() as c:
        assert c.execute(db.signals.select().where(db.signals.c.blueprint_id == 9)).first().live == "gone"
