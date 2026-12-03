"""Apify REST integration. Token is sent in a header only (never in URLs/logs)."""
import re, time, random, requests
import config
BASE = "https://api.apify.com/v2"

class ApifyError(Exception): pass
class ConfigError(ApifyError): pass            # needs user action -> pause
class AccessDenied(ApifyError): pass           # 401/403/restriction -> pause
class TempError(ApifyError): pass              # retry with backoff
class BudgetExhausted(ApifyError): pass        # credits / usage limit reached -> stop harvesting
class RateLimited(TempError):
    def __init__(self, msg, retry_after=None): super().__init__(msg); self.retry_after = retry_after

RESTRICT = re.compile(r"captcha|blocked|forbidden|access denied|login required|restricted|not allowed", re.I)
BUDGET = re.compile(r"not.?enough|insufficient|usage.?limit|credit|billing|payment|quota|exceed|max.{0,12}charge|spending limit|out of (funds|credit)", re.I)
RATE = re.compile(r"rate.?limit|too many requests|\b429\b", re.I)
def _aid(): return config.APIFY_ACTOR_ID.replace("/", "~")

def check_config():
    if config.APIFY_MOCK: return
    if not config.APIFY_API_TOKEN or "YOUR_" in config.APIFY_API_TOKEN: raise ConfigError("APIFY_API_TOKEN is missing in .env")
    if not config.APIFY_ACTOR_ID or "YOUR_" in config.APIFY_ACTOR_ID: raise ConfigError("APIFY_ACTOR_ID is missing in .env")

def _req(method, path, **kw):
    try: r = requests.request(method, BASE + path, headers={"Authorization": "Bearer " + config.APIFY_API_TOKEN}, timeout=30, **kw)
    except requests.RequestException as e: raise TempError("Network error: " + type(e).__name__)
    c = r.status_code
    if c == 429:
        ra = r.headers.get("Retry-After"); raise RateLimited("HTTP 429: rate limited by Apify", min(int(ra), 3600) if ra and ra.isdigit() else None)
    if c == 402 or (c in (400, 403) and BUDGET.search(r.text or "")): raise BudgetExhausted(f"HTTP {c}: Apify credits / usage limit reached - {r.text[:200]}")
    if c in (401, 403): raise AccessDenied(f"HTTP {c}: access denied - check API token/permissions")
    if c == 404: raise ConfigError("HTTP 404: resource not found - check APIFY_ACTOR_ID")
    if c >= 500: raise TempError(f"HTTP {c} from Apify")
    if c >= 400: raise ConfigError(f"HTTP {c}: {r.text[:200]}")
    return r.json() if r.content else {}

def inspect_actor():
    """Validate token + actor, return metadata and the Actor's real input schema."""
    check_config()
    if config.APIFY_MOCK: return {"user": "mock-user", "actor": "mock/apollo-actor", "schema": {}}
    me = _req("GET", "/users/me")["data"]
    act = _req("GET", f"/acts/{_aid()}")["data"]
    schema = {}
    bid = ((act.get("taggedBuilds") or {}).get("latest") or {}).get("buildId")
    if bid: schema = ((_req("GET", f"/actor-builds/{bid}")["data"].get("actorDefinition") or {}).get("input")) or {}
    return {"user": me.get("username", "?"), "actor": act.get("name", config.APIFY_ACTOR_ID), "schema": schema}

def build_input(schema, user_input):
    """Use only parameters the Actor schema supports; fill required ones from schema prefill; else raise ConfigError."""
    props = (schema or {}).get("properties") or {}; req = (schema or {}).get("required") or []
    inp, warn = {}, []
    for k, v in (user_input or {}).items():
        if props and k not in props: warn.append(f"Ignored unsupported input '{k}'")
        else: inp[k] = v
    missing = []
    for k in req:
        if k in inp: continue
        p = props.get(k, {})
        if "default" in p: continue                      # Apify applies defaults itself
        if p.get("prefill") not in (None, "", [], {}): inp[k] = p["prefill"]
        else: missing.append(k)
    if missing: raise ConfigError("Actor requires input not configured: " + ", ".join(missing) + ". Set it as JSON in Settings > Actor input.")
    return inp, warn

def run_actor(inp, on_start=None, should_stop=None):
    """Start the Actor, wait for it, return (run, items). If should_stop() turns true the run is aborted
    and whatever it already produced is still collected (you are charged for it anyway)."""
    if config.APIFY_MOCK: return {"id": "mock-run"}, _mock_items()
    run = _req("POST", f"/acts/{_aid()}/runs", json=inp)["data"]
    if on_start: on_start(run["id"])
    t0 = time.time(); aborted = False
    while run["status"] in ("READY", "RUNNING", "TIMING-OUT", "ABORTING"):
        if not aborted and should_stop and should_stop():
            _req("POST", f"/actor-runs/{run['id']}/abort"); aborted = True
        if time.time() - t0 > config.RUN_TIMEOUT_SECONDS:
            _req("POST", f"/actor-runs/{run['id']}/abort"); raise TempError("Actor run exceeded local timeout; aborted")
        time.sleep(config.POLL_SECONDS); run = _req("GET", f"/actor-runs/{run['id']}")["data"]
    msg = run.get("statusMessage") or run["status"]
    if run["status"] not in ("SUCCEEDED", "ABORTED"):
        if BUDGET.search(msg): raise BudgetExhausted("Actor stopped: " + msg)
        if RATE.search(msg): raise RateLimited("Actor reported rate limit: " + msg)
        if RESTRICT.search(msg): raise AccessDenied("Actor reported a restriction: " + msg)
        raise TempError(f"Actor run {run['status']}: {msg}")
    run["_budget_hit"] = bool(BUDGET.search(msg)) and run["status"] == "ABORTED"
    items, off = [], 0
    while True:
        page = _req("GET", f"/datasets/{run['defaultDatasetId']}/items", params={"format": "json", "clean": "true", "offset": off, "limit": 1000})
        if not isinstance(page, list): raise TempError("Unexpected dataset format")
        items += page
        if len(page) < 1000: break
        off += 1000
    return run, items

# ---- mock data (testing only; enabled with APIFY_MOCK=1) ----
_CO = ["Acme Corp", "Globex", "Initech", "Umbrella Ltd", "Hooli", "Stark Industries", "Wayne Enterprises", "Soylent"]
_IND = ["Software", "Manufacturing", "Finance", "Healthcare"]
def _mock_items():
    items = []
    for i in range(20):
        co = _CO[i % len(_CO)]; dom = co.split()[0].lower() + ".com"
        items.append({"first_name": f"Test{i}", "last_name": "Person", "title": "VP Sales", "email": f"test{i}@{dom}" if i % 5 else None,
                      "organization": {"name": co, "website_url": "https://www." + dom, "industry": _IND[i % 4]},
                      "city": "Austin", "country": "US", "linkedin_url": f"https://linkedin.com/in/test{i}"})
    for _ in range(3):
        n = random.randint(1000, 99999); items.append({"name": f"Rand {n}", "title": "CTO", "email": f"rand{n}@globex.com", "company": "Globex"})
    items.append({"name": "Locked Contact", "email": "email_not_unlocked@domain.com", "company": "Initech"})
    return items
