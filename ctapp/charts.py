"""Small SVG charts drawn on the server (no JavaScript library needed)."""
from __future__ import annotations

import html

W, H, L, R, T, B = 720, 240, 52, 12, 12, 28


def _ticks(lo, hi, n=4):
    if hi <= lo:
        hi = lo + 1
    step = (hi - lo) / n
    return [lo + step * i for i in range(n + 1)]


def _money(v):
    return f"€{v:,.2f}" if v < 100 else f"€{v:,.0f}"


def ladder(offers: list[tuple[float, int]], mark: float | None = None) -> str:
    """Staircase: price (y) against copies on sale up to that price (x).
    offers: [(shown price, qty)] sorted by price. mark: a price to draw as a line."""
    if not offers:
        return ""
    xs, cum = [], 0
    for p, q in offers:
        xs.append((cum, cum + q, p))
        cum += q
    pmax = max(p for _, _, p in xs + [(0, 0, mark or 0)]) * 1.05
    pmin = 0
    sx = lambda c: L + (W - L - R) * c / max(1, cum)
    sy = lambda p: T + (H - T - B) * (1 - (p - pmin) / (pmax - pmin))
    d = f"M{sx(0):.1f},{sy(xs[0][2]):.1f} " + " ".join(
        f"L{sx(a):.1f},{sy(p):.1f} L{sx(b):.1f},{sy(p):.1f}" for a, b, p in xs)
    grid = "".join(f'<line x1="{L}" x2="{W - R}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" class="g"/>'
                   f'<text x="{L - 6}" y="{sy(v) + 4:.1f}" text-anchor="end">{_money(v)}</text>'
                   for v in _ticks(pmin, pmax))
    m = (f'<line x1="{L}" x2="{W - R}" y1="{sy(mark):.1f}" y2="{sy(mark):.1f}" class="mk"/>'
         f'<text x="{W - R}" y="{sy(mark) - 4:.1f}" text-anchor="end" class="mkt">your price {_money(mark)}</text>'
         if mark else "")
    return (f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="Price ladder">{grid}'
            f'<path d="{d}" class="l1"/>{m}'
            f'<text x="{(W + L) / 2}" y="{H - 6}" text-anchor="middle">copies on sale up to that price ({cum} in all)</text></svg>')


def history(points: list[dict], forecast=None) -> str:
    """Floor and 3rd-cheapest price per day, with copies on sale as light bars.
    points: [{'date', 'floor', 'p3', 'copies'}]; forecast: (date, mid, low, high)."""
    pts = [p for p in points if p["floor"]]
    if len(pts) < 2:
        return ""
    d0, d1 = pts[0]["date"], (forecast[0] if forecast else pts[-1]["date"])
    span = max(1, (d1 - d0).days)
    vals = [p["floor"] for p in pts] + [p["p3"] for p in pts if p["p3"]]
    if forecast:
        vals += [forecast[2], forecast[3]]
    pmax, pmin = max(vals) * 1.08, min(vals) * 0.9
    cmax = max((p["copies"] or 0) for p in pts) or 1
    sx = lambda d: L + (W - L - R) * (d - d0).days / span
    sy = lambda v: T + (H - T - B) * (1 - (v - pmin) / (pmax - pmin))
    bars = "".join(f'<rect x="{sx(p["date"]) - 1.5:.1f}" y="{H - B - (H - T - B) * 0.35 * (p["copies"] or 0) / cmax:.1f}" '
                   f'width="3" height="{(H - T - B) * 0.35 * (p["copies"] or 0) / cmax:.1f}" class="bar"/>' for p in pts)
    line = lambda key: " ".join(f'{"M" if i == 0 else "L"}{sx(p["date"]):.1f},{sy(p[key]):.1f}'
                                for i, p in enumerate(q for q in pts if q[key]))
    grid = "".join(f'<line x1="{L}" x2="{W - R}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" class="g"/>'
                   f'<text x="{L - 6}" y="{sy(v) + 4:.1f}" text-anchor="end">{_money(v)}</text>'
                   for v in _ticks(pmin, pmax))
    fc = ""
    if forecast:
        fd, mid, lo, hi = forecast
        x0, y0 = sx(pts[-1]["date"]), sy(pts[-1]["floor"])
        fc = (f'<path d="M{x0:.1f},{y0:.1f} L{sx(fd):.1f},{sy(hi):.1f} L{sx(fd):.1f},{sy(lo):.1f} Z" class="band"/>'
              f'<path d="M{x0:.1f},{y0:.1f} L{sx(fd):.1f},{sy(mid):.1f}" class="fc"/>')
    labels = (f'<text x="{L}" y="{H - 6}">{d0:%d %b}</text>'
              f'<text x="{W - R}" y="{H - 6}" text-anchor="end">{d1:%d %b}</text>')
    return (f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="Price history">{grid}{bars}'
            f'<path d="{line("p3")}" class="l2"/><path d="{line("floor")}" class="l1"/>{fc}{labels}</svg>')


def esc(s) -> str:
    return html.escape(str(s or ""))
