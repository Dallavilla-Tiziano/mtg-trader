# mtg-trader

Personal CardTrader assistant for one Zero seller: market analysis for Magic singles and
sealed product (main part), the Zero orders to prepare, and the record of what you bought,
sold and earned. CardTrader only. Design notes: the "MTG trading assistant on CardTrader:
app design" doc.

It reads; it never buys and never changes your prices.

## How it runs

| Part | Where | When |
| --- | --- | --- |
| Market scan of every Magic set, price history, signals, then the morning digest | GitHub Actions, `.github/workflows/daily.yml` | 01:23 Italian time, backup start at 05:23 (skipped if done), or "Run workflow" |
| Orders as seller and buyer | GitHub Actions, `.github/workflows/orders.yml`; Vercel cron; the Refresh button | every hour, daily, on demand |
| Live re-check of the best buy ideas (gone ones hidden) | GitHub Actions, `.github/workflows/orders.yml` | every hour |
| Website | Vercel, `app.py`, password protected | always |
| Data | Postgres (Neon, from Vercel's Storage tab) | |

Pages: Today, Buy, Basket, Watchlist, Orders, Shop, History, Settings, a page per card (live
ladder, price history, trend projection, profit step by step) and card search.

## Price history

CardTrader's API only shows today's offers and never publishes sold prices, so the scan saves a
summary of every item (card + condition + language + foil) every day: cheapest and
3rd-cheapest Zero price, offers, copies on sale and copies that probably sold since the day
before (`ctapp/history.py`). It is stored compressed per set: a full day on the first scan of
each month, then only the items that changed (about 10% a day). That is about 35 MB a month,
so the free 512 MB database holds about a year; an alert appears at 400 MB.

Trends, confidence levels and forecasts are computed from it (`ctapp/trends.py`,
`ctapp/signals.py`). They need time: confidence about 2 weeks, forecasts 3 weeks, the
spike signal a month.

Yesterday's individual offers (needed to estimate sales) are kept in the GitHub Actions
cache (`data/offers`). If that cache is lost, the sales estimate restarts the next day; the
price history in the database is not affected.

## Signals (`ctapp/signals.py`)

Buy: underpriced, variant gap (Near Mint under Slightly Played, foil under non-foil), supply
drying up, sealed going out of print. Sell, on your listings: spike, target reached (needs
what you paid, from your purchases), dead stock, undercut. Confidence: high, medium or low
from four checks on the resale price; low-confidence ideas never reach the digest.

## Rules built in (`ctapp/fees.py`, checked 16 Dec 2026)

- Zero seller fee 7% + 22% VAT = 8.54%, minimum EUR 0.01 per card (accounts opened before March 2026).
- Buyers pay a Safeguard fee on top: EUR 0.09 (up to 0.25) ... EUR 0.64 (over 40). Market prices from the API include it.
- Your autopricer: 1 cent under the 3rd-cheapest Zero seller outside the US and Canada, never below EUR 0.02.
- Weekly Zero order: ship within 4 weekdays of closing. Missing card: repurchased at your cost up to a
  ceiling by price, doubled if not marked missing.

Costs, thresholds and filters are on the Settings page (stored in the database).

## Secrets and environment variables

| Name | Where | What |
| --- | --- | --- |
| `CARDTRADER_TOKEN` | GitHub secret + Vercel | your CardTrader API token |
| `DATABASE_URL` | GitHub secret + Vercel (added by the Neon integration) | Postgres connection string |
| `APP_PASSWORD` | Vercel | password for the website |
| `APP_SECRET` | Vercel, optional | signs the login cookie |
| `CRON_SECRET` | Vercel | protects the cron route; letters and digits only |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | GitHub secrets, optional | turn on the morning digest |

## Run locally

```bash
pip install -r requirements-scan.txt   # the website alone needs requirements.txt
export CARDTRADER_TOKEN=...            # never commit it
python -m ctapp orders                 # sync orders into ./local.db
python -m ctapp market --sets 20       # scan the 20 newest sets
python -m ctapp digest                 # print the morning digest
APP_PASSWORD=test uvicorn app:app      # website on http://127.0.0.1:8000
python -m pytest
```
