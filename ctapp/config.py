"""Settings. Secrets come from environment variables, never from files in the repo."""
import os

CARDTRADER_TOKEN = os.environ.get("CARDTRADER_TOKEN", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///local.db")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
APP_SECRET = os.environ.get("APP_SECRET", "")      # signs the login cookie
CRON_SECRET = os.environ.get("CRON_SECRET", "")    # Vercel sends it to cron routes

MY_USER_ID = int(os.environ.get("CT_USER_ID", "0") or 0)  # filled from /info if 0

# Market model
SLOW_COUNTRIES = {"US", "CA"}      # Zero from here takes 3+ weeks; your autopricer ignores them
SHIP_IN_PER_CARD = float(os.environ.get("SHIP_IN_PER_CARD", "0.15"))   # assumption
DROP_OFF_EUR = float(os.environ.get("DROP_OFF_EUR", "2.50"))
CARDS_PER_PARCEL = int(os.environ.get("CARDS_PER_PARCEL", "400"))
DROP_OFF_PER_CARD = DROP_OFF_EUR / CARDS_PER_PARCEL

# Buy candidate filter
MIN_PROFIT = float(os.environ.get("MIN_PROFIT", "1.0"))
MIN_MARGIN = float(os.environ.get("MIN_MARGIN", "0.15"))
MAX_MARGIN = 1.0           # above this the cheap copy is probably a different printing
MIN_OFFERS = 6             # offers on the ladder
MAX_SPREAD = 1.30          # 6th offer / 2nd offer: the market agrees on the resale price

# Pick list order on CardTrader (expansion, set name, collector number, rarity)
PICK_SORT = os.environ.get("PICK_SORT", "expansion,collector_number").split(",")

HISTORY_DAYS = 120         # price history kept for tracked items
