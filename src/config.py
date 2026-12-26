from pathlib import Path
import os
from dotenv import load_dotenv

if __package__:
    from .history_settings import MIN_HISTORY_DATE, expected_sessions
else:
    from history_settings import MIN_HISTORY_DATE, expected_sessions

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
STATE_DIR = ROOT_DIR / "state"
CHECKPOINT_DB = STATE_DIR / "checkpoint.sqlite"
MISSING_CSV = STATE_DIR / "missing_data.csv"

# Fyers credentials
CLIENT_ID = os.getenv("FYERS_CLIENT_ID", "")
SECRET_KEY = os.getenv("FYERS_SECRET_KEY", "")
REDIRECT_URI = os.getenv("FYERS_REDIRECT_URI", "http://127.0.0.1:8080/callback")
ACCESS_TOKEN = os.getenv("FYERS_ACCESS_TOKEN", "")

FYERS_PLAN = os.getenv("FYERS_PLAN", "").strip().lower()
RATE_BUFFER = float(os.getenv("FYERS_RATE_BUFFER", "0.9"))

# History settings
YEARS_BACK = 5
CHUNK_DAYS = 90   # Safely under Fyers' 100-day intraday cap
MONTHLY_LOOKBACK_DAYS = 45  # Calendar days before expiry, including roll overlap
WEEKLY_LOOKBACK_DAYS = 16
REFERENCE_DIR = ROOT_DIR / "reference"
