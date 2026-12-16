"""Secrets and machine settings, from environment variables (never from files in the repo).
Costs, thresholds and filters live in the database: see settings.py and the Settings page."""
import os

CARDTRADER_TOKEN = os.environ.get("CARDTRADER_TOKEN", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///local.db")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
APP_SECRET = os.environ.get("APP_SECRET", "")      # signs the login cookie
CRON_SECRET = os.environ.get("CRON_SECRET", "")    # Vercel sends it to cron routes

MY_USER_ID = int(os.environ.get("CT_USER_ID", "0") or 0)  # filled from /info if 0
