"""Small SVG charts drawn on the server (no JavaScript library needed).
Each chart is drawn twice: a wide one for computers and a narrow one for phones
(the page shows one or the other), so the labels stay readable on both."""
from __future__ import annotations

import datetime as dt
import html
import math

# viewBox sizes close to the space each chart gets, so labels keep about the same size
LADDER = {"lg": (580, 250), "sm": (360, 230)}      # half the page on a computer
HISTORY = {"lg": (1120, 300), "sm": (360, 230)}    # full width


def nice_ticks(lo: float, hi: float, n: int = 4) -> list[float]:
    """Round tick values covering lo..hi (steps of 1, 2, 2.5 or 5 times a power of ten)."""
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v <= hi + step * 0.001:
        ticks.append(round(v, 6))
        v += step
    if ticks[-1] < hi:
        ticks.append(round(ticks[-1] + step, 6))
    return ticks


def _money(v: float, step: float) -> str:
    if step >= 1:
        return f"€{v:,.0f}"
    return f"€{v:,.2f}" if step < 0.1 else f"€{v:,.1f}"


def _frame(W, R, L, ticks, sy, step):
    return "".join(f'<line x1="{L}" x2="{W - R}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" class="g"/>'
                   f'<text x="{L - 6}" y="{sy(v) + 4:.1f}" text-anchor="end">{_money(v, step)}</text>' for v in ticks)


def ladder(offers: list[tuple[float, int]], mark: float | None = None) -> str:
    """Staircase: price (y) against copies on sale up to that price (x).
    offers: [(shown price, qty)] sorted by price. mark: your own price, drawn as a line."""
    if not offers:
        return ""
    return "".join(_ladder(offers, mark, k) for k in LADDER)


def _ladder(offers, mark, size):
    W, H = LADDER[size]
    L, R, T, B = (58, 12, 14, 30) if size == "lg" else (48, 8, 12, 28)
    steps, cum = [], 0
    for p, q in offers:
        steps.append((cum, cum + q, p))
        cum += q
    prices = [p for _, _, p in steps] + ([mark] if mark else [])
    lo, hi = min(prices), max(prices)
    pad = (hi - lo) * 0.08 or hi * 0.05 or 1
    ticks = nice_ticks(max(0, lo - pad), hi + pad, 4 if size == "lg" else 3)
    y0, y1 = ticks[0], ticks[-1]
    step = ticks[1] - ticks[0] if len(ticks) > 1 else 1
    sx = lambda c: L + (W - L - R) * c / max(1, cum)
    sy = lambda p: T + (H - T - B) * (1 - (p - y0) / (y1 - y0))
    d = " ".join(f"{'M' if i == 0 else 'L'}{sx(a):.1f},{sy(p):.1f} L{sx(b):.1f},{sy(p):.1f}"
                 for i, (a, b, p) in enumerate(steps))
    m = ""
    if mark:
        m = (f'<line x1="{L}" x2="{W - R}" y1="{sy(mark):.1f}" y2="{sy(mark):.1f}" class="mk"/>'
             f'<text x="{W - R}" y="{sy(mark) - 5:.1f}" text-anchor="end" class="mkt">your price {_money(mark, 0.01)}</text>')
    return (f'<svg viewBox="0 0 {W} {H}" class="chart {size}" role="img" aria-label="Price ladder">'
            f'{_frame(W, R, L, ticks, sy, step)}<path d="{d}" class="l1"/>{m}'
            f'<text x="{(W + L) / 2:.0f}" y="{H - 8}" text-anchor="middle">copies on sale up to each price ({cum} in all)</text></svg>')


def history(points: list[dict], forecast=None) -> str:
    """Cheapest and 3rd-cheapest price per day, copies on sale as light bars at the bottom.
    points: [{'date', 'floor', 'p3', 'copies'}]; forecast: (date, mid, low, high)."""
    pts = [p for p in points if p["floor"]]
    if len(pts) < 2:
        return ""
    return "".join(_history(pts, forecast, k) for k in HISTORY)


def _history(pts, forecast, size):
    W, H = HISTORY[size]
    L, R, T, B = (58, 16, 14, 30) if size == "lg" else (48, 10, 12, 28)
    d0, d1 = pts[0]["date"], (forecast[0] if forecast else pts[-1]["date"])
    span = max(1, (d1 - d0).days)
    vals = [p["floor"] for p in pts] + [p["p3"] for p in pts if p["p3"]]
    if forecast:
        vals += [forecast[2], forecast[3]]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.1 or hi * 0.05 or 1
    ticks = nice_ticks(max(0, lo - pad), hi + pad, 4 if size == "lg" else 3)
    y0, y1 = ticks[0], ticks[-1]
    step = ticks[1] - ticks[0] if len(ticks) > 1 else 1
    plot_w = W - L - R
    bw = max(3.0, min(10.0, plot_w / (span + 1) * 0.6))
    inset = bw / 2 + 2
    sx = lambda d: L + inset + (plot_w - 2 * inset) * (d - d0).days / span
    sy = lambda v: T + (H - T - B) * (1 - (v - y0) / (y1 - y0))
    base = H - B
    cmax = max((p["copies"] or 0) for p in pts) or 1
    bars = "".join(f'<rect x="{sx(p["date"]) - bw / 2:.1f}" y="{base - (H - T - B) * 0.22 * (p["copies"] or 0) / cmax:.1f}" '
                   f'width="{bw:.1f}" height="{(H - T - B) * 0.22 * (p["copies"] or 0) / cmax:.1f}" class="bar">'
                   f'<title>{p["date"]:%d %b}: {p["copies"]} copies on sale</title></rect>' for p in pts)

    def line(key):
        q = [p for p in pts if p[key]]
        return " ".join(f'{"M" if i == 0 else "L"}{sx(p["date"]):.1f},{sy(p[key]):.1f}' for i, p in enumerate(q))

    dots = "".join(f'<circle cx="{sx(p["date"]):.1f}" cy="{sy(p["floor"]):.1f}" r="2.6" class="dot">'
                   f'<title>{p["date"]:%d %b}: cheapest €{p["floor"]:.2f}</title></circle>' for p in pts) if len(pts) <= 45 else ""
    fc = ""
    if forecast:
        fd, mid, flo, fhi = forecast
        x0, y0_ = sx(pts[-1]["date"]), sy(pts[-1]["floor"])
        fc = (f'<path d="M{x0:.1f},{y0_:.1f} L{sx(fd):.1f},{sy(fhi):.1f} L{sx(fd):.1f},{sy(flo):.1f} Z" class="band"/>'
              f'<path d="M{x0:.1f},{y0_:.1f} L{sx(fd):.1f},{sy(mid):.1f}" class="fc"/>')
    n_lab = 5 if size == "lg" else 3
    labels = []
    for i in range(n_lab):
        d = d0 + dt.timedelta(days=round(span * i / (n_lab - 1)))
        if labels and d == labels[-1][0]:
            continue
        labels.append((d, "start" if i == 0 else ("end" if i == n_lab - 1 else "middle")))
    xl = "".join(f'<text x="{sx(d):.1f}" y="{H - 8}" text-anchor="{a}">{d:%d %b}</text>' for d, a in labels)
    return (f'<svg viewBox="0 0 {W} {H}" class="chart {size}" role="img" aria-label="Price history">'
            f'{_frame(W, R, L, ticks, sy, step)}{bars}<path d="{line("p3")}" class="l2"/>'
            f'<path d="{line("floor")}" class="l1"/>{dots}{fc}{xl}</svg>')


def esc(s) -> str:
    return html.escape(str(s or ""))
