"""Read-only CardTrader API client (GET only; never cart or purchase).
API reference: https://www.cardtrader.com/en/docs/api/full
Limits: 200 requests / 10 s overall, 10 / s on /marketplace/products."""
from __future__ import annotations

import gzip
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

API = "https://api.cardtrader.com/api/v2"


class CardTrader:
    def __init__(self, token: str | None = None, min_gap_s: float = 0.15):
        self._token = token or config.CARDTRADER_TOKEN
        if not self._token:
            raise RuntimeError("CARDTRADER_TOKEN is not set")
        self.min_gap_s = min_gap_s
        self._last = 0.0

    def get(self, path: str, params: dict | None = None, timeout: int = 60, tries: int = 6):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(1, tries + 1):
            wait = self.min_gap_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            req = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
                "User-Agent": "mtg-trader/0.1",
            })
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    raw = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    data = json.loads(raw.decode("utf-8"))
                    return data["array"] if isinstance(data, dict) and "array" in data else data
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:300]
                if e.code in (429, 503) or "Too many requests" in body:
                    try:
                        pause = int(e.headers.get("Retry-After") or 0)
                    except ValueError:
                        pause = 0
                    time.sleep(pause or min(5 * attempt, 30))
                    continue
                raise RuntimeError(f"CardTrader {e.code} on {path}: {body}") from None
            except (urllib.error.URLError, TimeoutError):
                if attempt == tries:
                    raise
                time.sleep(3 * attempt)
        raise RuntimeError(f"gave up on {path}")

    # convenience
    def info(self):
        return self.get("/info")

    def magic_game_id(self) -> int:
        return next(g["id"] for g in self.get("/games") if g.get("name") == "Magic")

    def expansions(self, game_id: int):
        return [e for e in self.get("/expansions") if e.get("game_id") == game_id]

    def categories(self, game_id: int):
        return self.get("/categories", {"game_id": game_id})

    def blueprints(self, expansion_id: int):
        return self.get("/blueprints/export", {"expansion_id": expansion_id}, timeout=120)

    def marketplace(self, expansion_id: int):
        return self.get("/marketplace/products", {"expansion_id": expansion_id}, timeout=180)

    def inventory(self):
        return self.get("/products/export", timeout=180)

    def seller_orders(self, max_pages: int = 60, page_size: int = 100):
        return self.orders("seller", max_pages, page_size)

    def blueprint_offers(self, blueprint_id: int):
        """Today's offers for one card (all conditions, languages and sellers)."""
        data = self.get("/marketplace/products", {"blueprint_id": blueprint_id}, timeout=30)
        return data.get(str(blueprint_id), []) if isinstance(data, dict) else data

    def shipping_methods(self, username: str):
        """A seller's shipping options to your country, with prices by weight."""
        return self.get("/shipping_methods", {"username": username}, timeout=30)

    def orders(self, role: str = "seller", max_pages: int = 60, page_size: int = 100):
        """Your orders as 'seller' or 'buyer', newest first."""
        out = []
        for page in range(1, max_pages + 1):
            batch = self.get("/orders", {"limit": page_size, "page": page, "order_as": role})
            if not batch:
                break
            out += batch
            if len(batch) < page_size:
                break
        return out
