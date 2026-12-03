import os
from dotenv import load_dotenv
BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env"))
def _i(k, d): return int(os.getenv(k, d))
APIFY_API_TOKEN = os.getenv("APIFY_API_TOKEN", "").strip()
APIFY_ACTOR_ID = os.getenv("APIFY_ACTOR_ID", "").strip()
APIFY_MOCK = os.getenv("APIFY_MOCK", "0") == "1"
ACTOR_INPUT_JSON = os.getenv("ACTOR_INPUT_JSON", "").strip()
COLLECTION_INTERVAL_MINUTES = _i("COLLECTION_INTERVAL_MINUTES", 360)
MIN_DELAY_MINUTES = _i("MIN_DELAY_MINUTES", 30)   # minimum gap between Actor executions
MAX_RETRIES = _i("MAX_RETRIES", 3)
BACKOFF_BASE_SECONDS = 30                          # exponential: 30s, 60s, 120s... (cap 15 min)
POLL_SECONDS = 5
RUN_TIMEOUT_SECONDS = 1800
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE, "data", "leads.db"))
LOG_PATH = os.path.join(BASE, "logs", "app.log")
PORT = _i("PORT", 5000)
ACTOR_INPUT_FILE = os.path.join(BASE, "actor_input.json")

# ---- harvester defaults (all overridable on the Settings page) ----
HARVEST_DELAY_SECONDS = _i("HARVEST_DELAY_SECONDS", 15)   # pause between back-to-back runs
HARVEST_EMPTY_RUNS = _i("HARVEST_EMPTY_RUNS", 2)          # consecutive runs with no new leads => segment exhausted
HARVEST_MAX_LEADS = _i("HARVEST_MAX_LEADS", 0)            # 0 = unlimited (total leads in DB)
HARVEST_MAX_FAILURES = _i("HARVEST_MAX_FAILURES", 10)     # consecutive failed runs before the loop gives up
SEGMENTS_FILE = os.path.join(BASE, "segments.json")
