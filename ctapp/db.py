"""Database tables (Postgres in production, SQLite locally). SQLAlchemy Core only."""
from __future__ import annotations

from sqlalchemy import (Boolean, Column, Date, DateTime, Float, Integer, MetaData, String,
                        Table, Text, create_engine, delete, insert)

from . import config

meta = MetaData()

runs = Table("runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String(20)),                 # market | orders
    Column("started_at", DateTime), Column("finished_at", DateTime),
    Column("status", String(20)), Column("info", Text))

market_stats = Table("market_stats", meta,
    Column("date", Date, primary_key=True),
    Column("sets", Integer), Column("offers", Integer), Column("zero_offers", Integer),
    Column("items", Integer), Column("candidates", Integer), Column("my_offers_visible", Integer))

expansions = Table("expansions", meta,
    Column("id", Integer, primary_key=True), Column("code", String(20)), Column("name", String(200)))

# today's buy ideas (kept 30 days for the track record)
candidates = Table("candidates", meta,
    Column("date", Date, primary_key=True), Column("blueprint_id", Integer, primary_key=True),
    Column("condition", String(30), primary_key=True), Column("language", String(10), primary_key=True),
    Column("foil", String(10), primary_key=True),
    Column("name", String(200)), Column("set_name", String(200)), Column("category", String(60)),
    Column("buy_price", Float), Column("buy_qty", Integer), Column("buy_country", String(4)),
    Column("next_price", Float), Column("third_price", Float), Column("sixth_price", Float),
    Column("offers", Integer), Column("resale_listing", Float), Column("profit", Float),
    Column("margin", Float), Column("variant_gap", Boolean), Column("median_30d", Float))

# daily summary for items you own, buy candidates and your watchlist
price_history = Table("price_history", meta,
    Column("date", Date, primary_key=True), Column("blueprint_id", Integer, primary_key=True),
    Column("condition", String(30), primary_key=True), Column("language", String(10), primary_key=True),
    Column("foil", String(10), primary_key=True),
    Column("floor", Float), Column("next_price", Float), Column("third_price", Float),
    Column("offers", Integer), Column("copies", Integer), Column("depth", Integer),
    Column("sold_est", Integer))

watchlist = Table("watchlist", meta,
    Column("blueprint_id", Integer, primary_key=True), Column("condition", String(30), primary_key=True),
    Column("language", String(10), primary_key=True), Column("foil", String(10), primary_key=True),
    Column("note", Text))

# your listings checked against the market (latest run only)
shop_check = Table("shop_check", meta,
    Column("product_id", Integer, primary_key=True),
    Column("blueprint_id", Integer), Column("name", String(200)), Column("set_name", String(200)),
    Column("condition", String(30)), Column("language", String(10)), Column("foil", String(10)),
    Column("qty", Integer), Column("my_price", Float), Column("rule_price", Float),
    Column("competitors", Integer), Column("status", String(30)), Column("visible", Boolean),
    Column("checked_on", Date))

alerts = Table("alerts", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("date", Date), Column("kind", String(40)), Column("level", String(10)), Column("message", Text))

orders = Table("orders", meta,
    Column("id", Integer, primary_key=True), Column("code", String(40)), Column("state", String(30)),
    Column("zero", Boolean), Column("paid_at", DateTime), Column("sent_at", DateTime),
    Column("credit_at", DateTime), Column("cards", Integer), Column("subtotal", Float),
    Column("fee", Float), Column("total", Float), Column("ship_by", Date), Column("synced_at", DateTime))

order_items = Table("order_items", meta,
    Column("order_id", Integer, primary_key=True), Column("line", Integer, primary_key=True),
    Column("blueprint_id", Integer), Column("name", String(200)), Column("set_name", String(200)),
    Column("collector_number", String(20)), Column("rarity", String(30)), Column("condition", String(30)),
    Column("language", String(10)), Column("foil", Boolean), Column("qty", Integer), Column("price", Float))

_engine = None


def engine():
    global _engine
    if _engine is None:
        url = config.DATABASE_URL
        if url.startswith("postgres://"):            # some hosts still hand out the old scheme
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        _engine = create_engine(url, pool_pre_ping=True)
        meta.create_all(_engine)
    return _engine


def replace_rows(conn, table, rows, where=None, chunk=2000):
    """Delete rows matching `where` (all rows if None), then insert `rows` in chunks."""
    conn.execute(delete(table).where(where) if where is not None else delete(table))
    for i in range(0, len(rows), chunk):
        if rows[i:i + chunk]:
            conn.execute(insert(table), rows[i:i + chunk])
