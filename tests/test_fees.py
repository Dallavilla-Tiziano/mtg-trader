import datetime as dt
import math

from ctapp import fees


def test_safeguard_matches_real_listings():
    # (your listing price, price buyers saw) pairs taken from real CardTrader data
    for listing, shown in [(0.02, 0.11), (2.85, 2.95), (3.27, 3.38), (4.94, 5.05),
                           (9.99, 10.14), (13.98, 14.19), (27.99, 28.39)]:
        assert fees.shown_price(listing) == shown


def test_listing_from_shown_inverts():
    for listing in [0.02, 0.25, 0.26, 1.00, 3.27, 7.01, 17.82, 45.00]:
        assert fees.listing_from_shown(fees.shown_price(listing)) == listing


def test_zero_fee_with_vat_and_minimum():
    assert fees.zero_fee(17.82) == 1.52     # 7% + 22% VAT = 8.54%
    assert fees.zero_fee(0.02) == 0.01      # minimum 1 cent
    assert fees.zero_fee(0.04) == 0.01


def test_autopricer_sapling_nursery_example():
    # Zero sellers outside US/Canada, NM EN foil, 16 Dec 2026: you listed at 3.27
    assert fees.autopricer_listing([2.85, 3.10, 3.39, 3.45]) == 3.27


def test_autopricer_floor_at_minimum():
    assert fees.autopricer_listing([0.11, 0.11, 0.11, 0.12]) == 0.02


def test_autopricer_no_competitors():
    assert math.isnan(fees.autopricer_listing([]))


def test_worked_example_from_design_doc():
    listing = fees.autopricer_listing([17.50, 17.80, 18.10])
    assert listing == 17.82
    profit, margin = fees.flip_profit(14.00, listing, ship_in_per_card=0.15, drop_off_per_card=0.01)
    assert round(profit, 2) == 2.14
    assert round(margin, 3) == 0.151


def test_ship_by_counts_weekdays():
    closed = dt.datetime(2026, 12, 16, 0, 24)        # Wednesday
    assert fees.ship_by(closed) == dt.date(2026, 12, 22)
    assert fees.ship_by(dt.datetime(2026, 12, 18, 9)) == dt.date(2026, 12, 24)  # Friday -> Thursday
