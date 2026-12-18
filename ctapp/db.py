"""Database tables (Postgres in production, SQLite locally). SQLAlchemy Core only.

New columns on existing tables are added automatically at start-up (see _upgrade),
so a deploy never needs a manual migration."""
from __future__ import annotations

from sqlalchemy import (Boolean, Column, Date, DateTime, Float, Integer, LargeBinary, MetaData,
                        String, Table, Text, create_engine, delete, insert, inspect, text)

from . import config

meta = MetaData()

runs = Table("runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String(20)),                 # market | orders | all | digest
    Column("started_at", DateTime), Column("finished_at", DateTime),
    Column("status", String(20)), Column("info", Text))

settings = Table("settings", meta,
    Column("key", String(60), primary_key=True), Column("value", Text))

market_stats = Table("market_stats", meta,
    Column("date", Date, primary_key=True),
    Column("sets", Integer), Column("offers", Integer), Column("zero_offers", Integer),
    Column("items", Integer), Column("candidates", Integer), Column("my_offers_visible", Integer),
    Column("history_days", Integer), Column("signals", Integer))

expansions = Table("expansions", meta,
    Column("id", Integer, primary_key=True), Column("code", String(20)), Column("name", String(200)),
    Column("first_seen", Date),        # first scan that saw the set (empty for sets older than the app)
    Column("release_date", Date))      # typed on the Settings page, optional

# card catalog, for names and search
blueprints = Table("blueprints", meta,
    Column("id", Integer, primary_key=True), Column("name", String(200), index=True),
    Column("expansion_id", Integer), Column("category", String(60)),
    Column("collector_number", String(20)), Column("rarity", String(30)))

# Daily price history for every item, compressed per set and day (see history.py):
# kind 'K' = full day, 'D' = only the items that changed since the day before.
price_days = Table("price_days", meta,
    Column("date", Date, primary_key=True), Column("expansion_id", Integer, primary_key=True),
    Column("kind", String(1)), Column("items", Integer), Column("blob", LargeBinary))

# Buy and sell signals of each day (kept for the track record)
signals = Table("signals", meta,
    Column("date", Date, primary_key=True), Column("kind", String(30), primary_key=True),
    Column("blueprint_id", Integer, primary_key=True), Column("condition", String(30), primary_key=True),
    Column("language", String(10), primary_key=True), Column("foil", String(10), primary_key=True),
    Column("side", String(10)),                      # buy | sell | reprice
    Column("name", String(200)), Column("set_name", String(200)), Column("category", String(60)),
    Column("price", Float),                          # buy price (shown) or your current price
    Column("qty", Integer),                          # copies at that price
    Column("target", Float),                         # resale listing price or reference
    Column("profit", Float), Column("margin", Float), Column("cash", Float),
    Column("offers", Integer), Column("confidence", String(10)), Column("score", Integer),
    Column("seller_country", String(4)), Column("detail", Text),
    Column("sell_chance", Float),                    # chance a copy listed at target sells within the horizon
    Column("days_to_sell", Float), Column("exp_profit", Float), Column("ahead", Integer),
    # hourly live re-check of buy ideas: ok | changed | gone, when, and the buy price the scan found
    Column("live", String(10)), Column("checked_at", DateTime), Column("scan_price", Float),
    Column("seller", String(100)))                   # direct buys: the seller to buy from

# Sellers' shipping options to you (CardTrader /shipping_methods), kept a week
seller_shipping = Table("seller_shipping", meta,
    Column("username", String(100), primary_key=True), Column("fetched_at", DateTime), Column("methods", Text))

# New printings of existing cards, spotted in CardTrader's catalog
reprints = Table("reprints", meta,
    Column("blueprint_id", Integer, primary_key=True), Column("name", String(200), index=True),
    Column("expansion_id", Integer), Column("set_name", String(200)), Column("first_seen", Date),
    Column("older_sets", Integer))

# Daily 14-day projections for followed items, scored when they come due
forecasts = Table("forecasts", meta,
    Column("made_on", Date, primary_key=True), Column("blueprint_id", Integer, primary_key=True),
    Column("condition", String(30), primary_key=True), Column("language", String(10), primary_key=True),
    Column("foil", String(10), primary_key=True),
    Column("target_date", Date), Column("last_price", Float), Column("mid", Float), Column("low", Float),
    Column("high", Float), Column("actual", Float), Column("scored_on", Date))

# What happened after each buy signal (filled by the daily scan)
outcomes = Table("outcomes", meta,
    Column("date", Date, primary_key=True), Column("kind", String(30), primary_key=True),
    Column("blueprint_id", Integer, primary_key=True), Column("condition", String(30), primary_key=True),
    Column("language", String(10), primary_key=True), Column("foil", String(10), primary_key=True),
    Column("checked_on", Date), Column("floor_now", Float), Column("resale_now", Float),
    Column("profit_now", Float), Column("bought", Integer), Column("sold", Integer))

# old buy-ideas table (first version); kept so nothing is lost
candidates = Table("candidates", meta,
    Column("date", Date, primary_key=True), Column("blueprint_id", Integer, primary_key=True),
    Column("condition", String(30), primary_key=True), Column("language", String(10), primary_key=True),
    Column("foil", String(10), primary_key=True),
    Column("name", String(200)), Column("set_name", String(200)), Column("category", String(60)),
    Column("buy_price", Float), Column("buy_qty", Integer), Column("buy_country", String(4)),
    Column("next_price", Float), Column("third_price", Float), Column("sixth_price", Float),
    Column("offers", Integer), Column("resale_listing", Float), Column("profit", Float),
    Column("margin", Float), Column("variant_gap", Boolean), Column("median_30d", Float))

# first version's per-item history for tracked items; replaced by price_days
price_history = Table("price_history", meta,
    Column("date", Date, primary_key=True), Column("blueprint_id", Integer, primary_key=True),
    Column("condition", String(30), primary_key=True), Column("language", String(10), primary_key=True),
    Column("foil", String(10), primary_key=True),
    Column("floor", Float), Column("next_price", Float), Column("third_price", Float),
    Column("offers", Integer), Column("copies", Integer), Column("depth", Integer),
    Column("sold_est", Integer))

# latest numbers for items you follow (listings, purchases, watchlist, basket, signals)
tracked = Table("tracked", meta,
    Column("blueprint_id", Integer, primary_key=True), Column("condition", String(30), primary_key=True),
    Column("language", String(10), primary_key=True), Column("foil", String(10), primary_key=True),
    Column("date", Date), Column("expansion_id", Integer), Column("name", String(200)),
    Column("set_name", String(200)), Column("floor", Float), Column("third_price", Float),
    Column("offers", Integer), Column("copies", Integer), Column("sold_7d", Integer),
    Column("change_7d", Float), Column("change_30d", Float), Column("median_30d", Float),
    Column("median_90d", Float), Column("history_days", Integer), Column("forecast_14d", Float),
    Column("forecast_low", Float), Column("forecast_high", Float))

watchlist = Table("watchlist", meta,
    Column("blueprint_id", Integer, primary_key=True), Column("condition", String(30), primary_key=True),
    Column("language", String(10), primary_key=True), Column("foil", String(10), primary_key=True),
    Column("note", Text), Column("added_on", Date))

basket = Table("basket", meta,
    Column("blueprint_id", Integer, primary_key=True), Column("condition", String(30), primary_key=True),
    Column("language", String(10), primary_key=True), Column("foil", String(10), primary_key=True),
    Column("qty", Integer), Column("max_price", Float), Column("added_on", Date), Column("note", Text))

# your listings checked against the market (latest run only)
shop_check = Table("shop_check", meta,
    Column("product_id", Integer, primary_key=True),
    Column("blueprint_id", Integer), Column("name", String(200)), Column("set_name", String(200)),
    Column("condition", String(30)), Column("language", String(10)), Column("foil", String(10)),
    Column("qty", Integer), Column("my_price", Float), Column("rule_price", Float),
    Column("competitors", Integer), Column("status", String(30)), Column("visible", Boolean),
    Column("checked_on", Date), Column("location", String(200)), Column("unit_cost", Float),
    Column("last_sale", Date))

alerts = Table("alerts", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("date", Date), Column("kind", String(40)), Column("level", String(10)), Column("message", Text))

# your orders, as seller and as buyer (no names or addresses are stored)
orders = Table("orders", meta,
    Column("id", Integer, primary_key=True), Column("code", String(40)), Column("state", String(30)),
    Column("zero", Boolean), Column("paid_at", DateTime), Column("sent_at", DateTime),
    Column("credit_at", DateTime), Column("cards", Integer), Column("subtotal", Float),
    Column("fee", Float), Column("total", Float), Column("ship_by", Date), Column("synced_at", DateTime),
    Column("role", String(10)),                     # seller | buyer (empty = seller, first version)
    Column("shipping", Float), Column("cancelled_at", DateTime))

order_items = Table("order_items", meta,
    Column("order_id", Integer, primary_key=True), Column("line", Integer, primary_key=True),
    Column("blueprint_id", Integer), Column("name", String(200)), Column("set_name", String(200)),
    Column("collector_number", String(20)), Column("rarity", String(30)), Column("condition", String(30)),
    Column("language", String(10)), Column("foil", Boolean), Column("qty", Integer), Column("price", Float),
    Column("product_id", Integer), Column("repurchase", Float), Column("cancelled", Float),
    Column("removed", Boolean), Column("location", String(200)), Column("category_id", Integer))

_engine = None


def _upgrade(eng):
    """Add columns that newer code expects to tables created by older code."""
    insp = inspect(eng)
    with eng.begin() as conn:
        for t in meta.sorted_tables:
            if not insp.has_table(t.name):
                continue
            have = {c["name"] for c in insp.get_columns(t.name)}
            for c in t.columns:
                if c.name not in have:
                    typ = c.type.compile(dialect=eng.dialect)
                    exists = "IF NOT EXISTS " if eng.dialect.name == "postgresql" else ""
                    conn.execute(text(f'ALTER TABLE {t.name} ADD COLUMN {exists}"{c.name}" {typ}'))


def url_for_sqlalchemy(url: str) -> str:
    if url.startswith("postgres://"):            # some hosts still hand out the old scheme
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def engine():
    global _engine
    if _engine is None:
        _engine = create_engine(url_for_sqlalchemy(config.DATABASE_URL), pool_pre_ping=True)
        meta.create_all(_engine)
        _upgrade(_engine)
    return _engine


def replace_rows(conn, table, rows, where=None, chunk=2000):
    """Delete rows matching `where` (all rows if None), then insert `rows` in chunks."""
    conn.execute(delete(table).where(where) if where is not None else delete(table))
    keys = set().union(*rows) if rows else set()          # rows built in different places may miss a column
    rows = [r if len(r) == len(keys) else {k: r.get(k) for k in keys} for r in rows]
    for i in range(0, len(rows), chunk):
        if rows[i:i + chunk]:
            conn.execute(insert(table), rows[i:i + chunk])


def size_mb(conn) -> float | None:
    """Database size in MB (Postgres only)."""
    if conn.dialect.name != "postgresql":
        return None
    return conn.execute(text("select pg_database_size(current_database())")).scalar() / 1e6
