# mtg-trader

Personal CardTrader assistant for one Zero seller: market analysis for Magic singles and
sealed product (main part), the Zero orders to prepare, and sales history. CardTrader only.
Design notes: the "MTG trading assistant on CardTrader: app design" doc.

It reads; it never buys and never changes your prices.

## How it runs

| Part | Where | When |
| --- | --- | --- |
| Market scan (all Magic sets, ~25 min) + orders | GitHub Actions, `.github/workflows/daily.yml` | every morning, or "Run workflow" |
| Website (Today, Buy, Orders, Shop, History) | Vercel, `app.py` | always; password protected |
| Orders refresh | Vercel cron `/api/cron/orders` + the button on the Orders page | daily, and on demand |
| Data | Postgres (Neon, from Vercel's Storage tab) | |

Yesterday's offers are kept in the GitHub Actions cache (`data/offers`) to estimate what sold.

## Rules built in (`ctapp/fees.py`, checked 16 Dec 2026)

- Zero seller fee 7% + 22% VAT = 8.54%, minimum EUR 0.01 per card (accounts opened before March 2026).
- Buyers pay a Safeguard fee on top: EUR 0.09 (up to 0.25) ... EUR 0.64 (over 40). Market prices from the API include it.
- Your autopricer: 1 cent under the 3rd-cheapest Zero seller outside the US and Canada, never below EUR 0.02.
- Weekly Zero order: ship within 4 weekdays of closing.
- Drop-off EUR 2.50 per weekly parcel; incoming Zero shipping assumed EUR 0.15 per card (`SHIP_IN_PER_CARD`).

## Settings (environment variables)

| Name | Where | What |
| --- | --- | --- |
| `CARDTRADER_TOKEN` | GitHub secret + Vercel | your CardTrader API token |
| `DATABASE_URL` | GitHub secret + Vercel (added by the Neon integration) | Postgres connection string |
| `APP_PASSWORD` | Vercel | password for the website |
| `APP_SECRET` | Vercel | any long random string; signs the login cookie |
| `CRON_SECRET` | Vercel | any long random string; protects the cron route |
| `SHIP_IN_PER_CARD`, `MIN_PROFIT`, `MIN_MARGIN`, `PICK_SORT` | optional | model settings, see `ctapp/config.py` |

## Run locally

```bash
pip install -r requirements.txt
export CARDTRADER_TOKEN=...            # never commit it
python -m ctapp orders                 # sync orders into ./local.db
python -m ctapp market --sets 20       # scan the 20 newest sets
APP_PASSWORD=test uvicorn app:app      # website on http://127.0.0.1:8000
python -m pytest
```
