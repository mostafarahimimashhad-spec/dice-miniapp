"""Configuration for the football points bot.

Secrets are read from environment variables or from local_config.py.
Never write a token or an API key in this file.
"""
import os

try:
    import local_config
except ImportError:
    local_config = None


def _setting(name, default=""):
    return str(os.getenv(name) or getattr(local_config, name, default)).strip()


BOT_TOKEN = _setting("BOT_TOKEN")
API_FOOTBALL_KEY = _setting("API_FOOTBALL_KEY")
ADMIN_ID = int(_setting("ADMIN_ID", "6399605648"))
BOT_TIMEZONE = _setting("BOT_TIMEZONE", "Asia/Tehran")
STARTING_POINTS = 2_000_000
DAILY_BONUS_POINTS = 10_000
SYNC_INTERVAL_SECONDS = int(_setting("SYNC_INTERVAL_SECONDS", "21600"))
DAYS_AHEAD = 7
DB_PATH = _setting("DB_PATH", "bot.sqlite3")
SUPPORT_USERNAME = _setting("SUPPORT_USERNAME")
# Address shown in "get more points", without @.
POINTS_CONTACT = _setting("POINTS_CONTACT", "mostafarahimibot").lstrip("@")
# Optional, e.g. "http://127.0.0.1:10809" when Telegram or the API need a proxy.
PROXY_URL = _setting("PROXY_URL")

# Public HTTPS URL of the hosted Telegram Mini App.
WEBAPP_URL = _setting("WEBAPP_URL")
