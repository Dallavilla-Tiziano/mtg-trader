"""Daily price history for every item on the market, kept compact enough to last
more than a year in a small database.

One row per set and day in `price_days`:
- 'K' (full day): every item of the set. Written on the first scan of each month.
- 'D' (changes): only items whose numbers changed since the previous stored day,
  plus items that disappeared (floor = -1). About 9% of items change on a normal day.

For each item (card + condition + language + foil) a day holds, from CardTrader Zero
offers outside the countries you ignore: floor (cheapest price), 3rd-cheapest price
(what your autopricer follows), number of offers, copies on sale, and copies that
probably sold since the day before. Prices are in cents.

This module uses only the standard library, so the website can read it too; the
daily scan uses numpy on top of it (see history_np)."""
from __future__ import annotations

import array
import bisect
import datetime as dt
import itertools
import math
import statistics
import struct
import zlib

from sqlalchemy import and_, select

from . import db

FIELDS = ("floor", "p3", "offers", "copies", "sold")
MAGIC = b"PH1"

# append-only code tables (never reorder: stored history depends on them)
CONDITIONS = ["-", "Mint", "Near Mint", "Slightly Played", "Moderately Played", "Played", "Poor"]
LANGUAGES = ["-", "en", "it", "de", "fr", "es", "pt", "jp", "kr", "ru", "zh-CN", "zh-TW", "ph",
             "he", "la", "grc", "ar", "sa", "qya"]
FOILS = ["-", "nonfoil", "foil"]
_C = {c: i for i, c in enumerate(CONDITIONS)}
_L = {c: i for i, c in enumerate(LANGUAGES)}
_F = {c: i for i, c in enumerate(FOILS)}
OTHER_C, OTHER_L = 15, 63


def code(key: tuple) -> int:
    """(blueprint_id, condition, language, foil) -> one integer, sortable."""
    bp, c, l, f = key
    return ((int(bp) * 16 + _C.get(c, OTHER_C)) * 64 + _L.get(l, OTHER_L)) * 4 + _F.get(f, 0)


def key(code_: int) -> tuple:
    f = code_ % 4
    rest = code_ // 4
    l = rest % 64
    rest //= 64
    c = rest % 16
    bp = rest // 16
    return (bp, CONDITIONS[c] if c < len(CONDITIONS) else "?",
            LANGUAGES[l] if l < len(LANGUAGES) else "?", FOILS[f] if f < len(FOILS) else "-")


# ---------- one set and day <-> bytes ----------
def encode(kind: str, codes: list[int], cols: dict) -> bytes:
    """codes sorted ascending; cols[field] = list of ints, same length."""
    n = len(codes)
    diffs = array.array("q", (b - a for a, b in zip(itertools.chain([0], codes), codes)))
    parts = [struct.pack("<3scI", MAGIC, kind.encode(), n), diffs.tobytes()]
    for f in FIELDS:
        parts.append(array.array("i", (int(v) for v in cols[f])).tobytes())
    return zlib.compress(b"".join(parts), 9)


def decode(blob: bytes):
    """-> (kind, codes list, {field: list})"""
    raw = zlib.decompress(blob)
    magic, kind, n = struct.unpack_from("<3scI", raw, 0)
    if magic != MAGIC:
        raise ValueError("not a price history blob")
    off = struct.calcsize("<3scI")
    d = array.array("q")
    d.frombytes(raw[off:off + 8 * n])
    off += 8 * n
    codes = list(itertools.accumulate(d))
    cols = {}
    for f in FIELDS:
        a = array.array("i")
        a.frombytes(raw[off:off + 4 * n])
        off += 4 * n
        cols[f] = a
    return kind.decode(), codes, cols


# ---------- database ----------
def blobs_for_set(conn, eid: int, since: dt.date, until: dt.date):
    """Rows needed to know every day from `since` to `until` (inclusive): the last full
    day at or before `since`, then everything after it. Ordered by date."""
    start = conn.execute(select(db.price_days.c.date).where(and_(
        db.price_days.c.expansion_id == eid, db.price_days.c.kind == "K",
        db.price_days.c.date <= since)).order_by(db.price_days.c.date.desc()).limit(1)).scalar()
    q = select(db.price_days).where(db.price_days.c.expansion_id == eid, db.price_days.c.date <= until)
    if start is not None:
        q = q.where(db.price_days.c.date >= start)
    return conn.execute(q.order_by(db.price_days.c.date)).fetchall()


def series(conn, eid: int, item: tuple, since: dt.date, until: dt.date) -> list[dict]:
    """Day-by-day numbers of one item: [{'date', 'floor', 'p3', 'offers', 'copies', 'sold'}]
    with prices in euro. Days without Zero offers have floor None."""
    target = code(item)
    cur = None
    out = []
    started = False
    for r in blobs_for_set(conn, eid, since, until):
        kind, codes, cols = decode(r.blob)
        i = bisect.bisect_left(codes, target)
        hit = i < len(codes) and codes[i] == target
        if kind == "K":
            started = True
            cur = {f: cols[f][i] for f in FIELDS} if hit else None
        elif hit:
            cur = {f: cols[f][i] for f in FIELDS}
        if not started or r.date < since:
            continue
        if cur is None or cur["floor"] < 0:
            out.append({"date": r.date, "floor": None, "p3": None, "offers": 0, "copies": 0, "sold": 0})
        else:
            out.append({"date": r.date, "floor": cur["floor"] / 100, "p3": (cur["p3"] / 100) or None,
                        "offers": cur["offers"], "copies": cur["copies"], "sold": cur["sold"]})
    return out


def store_day(conn, day: dt.date, eid: int, today: dict, prev: dict | None, force_full: bool = False) -> str:
    """Write one set's day. today/prev: {code: (floor, p3, offers, copies, sold)} in cents.
    prev = the full state of the previous stored day (None if there is none).
    Returns the kind written."""
    month_start = day.replace(day=1)
    has_full = conn.execute(select(db.price_days.c.date).where(and_(
        db.price_days.c.expansion_id == eid, db.price_days.c.kind == "K",
        db.price_days.c.date >= month_start, db.price_days.c.date < day)).limit(1)).first()
    full = force_full or prev is None or has_full is None
    if full:
        rows = today
    else:
        rows = {c: v for c, v in today.items() if prev.get(c) != v}
        for c, v in prev.items():
            if c not in today and v[0] >= 0:
                rows[c] = (-1, 0, 0, 0, 0)          # gone: no Zero offers today
    codes = sorted(rows)
    cols = {f: [rows[c][j] for c in codes] for j, f in enumerate(FIELDS)}
    kind = "K" if full else "D"
    conn.execute(db.price_days.delete().where(and_(db.price_days.c.date == day,
                                                   db.price_days.c.expansion_id == eid)))
    conn.execute(db.price_days.insert(), [{"date": day, "expansion_id": eid, "kind": kind,
                                           "items": len(codes), "blob": encode(kind, codes, cols)}])
    return kind


# ---------- simple statistics (pure Python, shared by the scan and the website) ----------
def median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def steadiness(xs):
    """Coefficient of variation (spread / mean); None with fewer than 5 values."""
    xs = [x for x in xs if x is not None]
    if len(xs) < 5:
        return None
    m = statistics.fmean(xs)
    return statistics.pstdev(xs) / m if m else None


def forecast(points: list[tuple[int, float]], horizon: int = 14, min_days: int = 21):
    """Trend projection of a price `horizon` days after the last point.
    points: (day number, price) with price > 0. Fits a straight line to log(price) over
    the last 30 days, damps the slope (prices rarely keep trending), and gives an 80%
    band from the day-to-day noise. Returns (mid, low, high) or None if too little data."""
    pts = [(t, math.log(p)) for t, p in points if p and p > 0][-30:]
    if len(pts) < min_days:
        return None
    n = len(pts)
    mt = sum(t for t, _ in pts) / n
    my = sum(y for _, y in pts) / n
    sxx = sum((t - mt) ** 2 for t, _ in pts)
    if sxx == 0:
        return None
    slope = sum((t - mt) * (y - my) for t, y in pts) / sxx
    resid = [y - (my + slope * (t - mt)) for t, y in pts]
    sd = math.sqrt(sum(r * r for r in resid) / max(1, n - 2))
    last_t = pts[-1][0]
    level = my + slope * (last_t - mt)
    damped = slope * sum(0.9 ** k for k in range(1, horizon + 1))   # damped trend
    mid = level + damped
    spread = 1.28 * sd * math.sqrt(1 + horizon / n)
    return (round(math.exp(mid), 2), round(math.exp(mid - spread), 2), round(math.exp(mid + spread), 2))
