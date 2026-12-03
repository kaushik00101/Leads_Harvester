import sqlite3, json, os, re, hashlib
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import urlparse
import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads(id INTEGER PRIMARY KEY AUTOINCREMENT,dedupe_key TEXT UNIQUE,first_name TEXT,last_name TEXT,full_name TEXT,job_title TEXT,company TEXT,company_website TEXT,company_domain TEXT,business_email TEXT,business_phone TEXT,location TEXT,industry TEXT,linkedin_url TEXT,source TEXT,collected_at TEXT,updated_at TEXT,raw_data TEXT);
CREATE TABLE IF NOT EXISTS collection_history(id INTEGER PRIMARY KEY AUTOINCREMENT,actor_id TEXT,run_id TEXT,started_at TEXT,completed_at TEXT,status TEXT,records_fetched INTEGER DEFAULT 0,records_saved INTEGER DEFAULT 0,error_message TEXT);
CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY AUTOINCREMENT,setting_name TEXT UNIQUE,setting_value TEXT);
CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT,ts TEXT,level TEXT,event TEXT,detail TEXT);
CREATE INDEX IF NOT EXISTS ix_company ON leads(company);
"""
FIELDS = ["first_name","last_name","full_name","job_title","company","company_website","company_domain",
          "business_email","business_phone","location","industry","linkedin_url"]
ALIAS = {
 "first_name":["firstname"], "last_name":["lastname"], "full_name":["fullname","name"],
 "job_title":["jobtitle","title","position","headline"],
 "company":["company","companyname","organizationname","organization"],
 "company_website":["companywebsite","website","websiteurl","organizationwebsiteurl","companywebsiteurl"],
 "company_domain":["companydomain","domain","organizationprimarydomain"],
 "business_email":["email","businessemail","workemail"],
 "business_phone":["phone","businessphone","phonenumber","mobilephone","organizationphone"],
 "location":["location","fulllocation","address"],
 "industry":["industry","organizationindustry","companyindustry"],
 "linkedin_url":["linkedinurl","linkedin","linkedinprofile","personlinkedinurl"],
}
def now(): return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

@contextmanager
def cx():
    os.makedirs(os.path.dirname(config.DB_PATH), exist_ok=True)
    c = sqlite3.connect(config.DB_PATH, timeout=30); c.row_factory = sqlite3.Row
    try: yield c; c.commit()
    finally: c.close()

def init():
    with cx() as c:
        c.executescript(SCHEMA)
        cols = [r[1] for r in c.execute("PRAGMA table_info(collection_history)")]
        if "segment" not in cols: c.execute("ALTER TABLE collection_history ADD COLUMN segment TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS ix_title ON leads(job_title)")

def _flat(r):
    out = {}
    for k, v in r.items():
        k0 = re.sub(r"[^a-z0-9]", "", str(k).lower())
        if isinstance(v, dict):
            for k2, v2 in v.items(): out.setdefault(k0 + re.sub(r"[^a-z0-9]", "", str(k2).lower()), v2)
        else: out.setdefault(k0, v)
    return out

def _val(v):
    if v in (None, "", [], {}): return None
    if isinstance(v, (list, tuple)): v = ", ".join(str(x) for x in v if x)
    elif isinstance(v, dict): v = json.dumps(v)
    v = str(v).strip()
    return v or None

def normalize(rec):
    f = _flat(rec); d = {}
    for k in FIELDS:
        d[k] = next((x for a in ALIAS[k] if (x := _val(f.get(a)))), None)
    if not d["location"]:
        d["location"] = ", ".join(x for x in (_val(f.get("city")), _val(f.get("state")), _val(f.get("country"))) if x) or None
    e = d["business_email"]   # never store masked/locked placeholders
    if e and ("@" not in e or re.search(r"not_unlocked|locked|\*{3}|example\.com", e, re.I)): d["business_email"] = None
    if d["business_email"]: d["business_email"] = d["business_email"].lower()
    if not d["full_name"] and (d["first_name"] or d["last_name"]):
        d["full_name"] = f"{d['first_name'] or ''} {d['last_name'] or ''}".strip()
    if d["full_name"] and not d["first_name"]:
        p = d["full_name"].split(" ", 1); d["first_name"] = p[0]; d["last_name"] = d["last_name"] or (p[1] if len(p) > 1 else None)
    if not d["company_domain"] and d["company_website"]:
        h = urlparse(d["company_website"] if "//" in d["company_website"] else "//" + d["company_website"]).netloc
        d["company_domain"] = h.replace("www.", "") or None
    return d

def upsert_lead(rec, source):
    """Returns True if a new lead was inserted, False if it was a duplicate (existing lead enriched)."""
    d = normalize(rec); t = now()
    key = (d["business_email"] or d["linkedin_url"] or f"{d['full_name'] or ''}|{d['company'] or ''}").lower()
    if key in ("", "|"): key = hashlib.sha1(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()
    raw = json.dumps(rec, default=str)
    with cx() as c:
        row = c.execute("SELECT id FROM leads WHERE dedupe_key=? OR (?<>'' AND linkedin_url=?)", (key, d["linkedin_url"] or "", d["linkedin_url"] or "")).fetchone()
        if row:
            sets = ",".join(f"{k}=COALESCE(NULLIF(?,''),{k})" for k in FIELDS)
            c.execute(f"UPDATE leads SET {sets},updated_at=?,raw_data=? WHERE id=?", [d[k] for k in FIELDS] + [t, raw, row["id"]])
            return False
        c.execute(f"INSERT INTO leads(dedupe_key,{','.join(FIELDS)},source,collected_at,updated_at,raw_data) VALUES(?,{','.join('?'*len(FIELDS))},?,?,?,?)",
                  [key] + [d[k] for k in FIELDS] + [source, t, t, raw])
        return True

SORTS = {"full_name","job_title","company","business_email","business_phone","location","industry","source","collected_at"}
def _where(q="", company="", industry="", ids=None):
    w, p = [], []
    if q: w.append("(full_name LIKE ? OR job_title LIKE ? OR company LIKE ? OR business_email LIKE ? OR location LIKE ?)"); p += [f"%{q}%"] * 5
    if company: w.append("company=?"); p.append(company)
    if industry: w.append("industry LIKE ?"); p.append(f"%{industry}%")
    if ids: w.append(f"id IN ({','.join('?'*len(ids))})"); p += ids
    return (" WHERE " + " AND ".join(w)) if w else "", p

def list_leads(q="", company="", industry="", sort="collected_at", order="desc", page=1, per=25, ids=None, everything=False):
    sort = sort if sort in SORTS else "collected_at"; order = "ASC" if order == "asc" else "DESC"
    w, p = _where(q, company, industry, ids)
    with cx() as c:
        total = c.execute(f"SELECT COUNT(*) FROM leads{w}", p).fetchone()[0]
        sql = f"SELECT id,{','.join(FIELDS)},source,collected_at,updated_at FROM leads{w} ORDER BY {sort} {order}, id DESC"
        if not everything: sql += f" LIMIT {int(per)} OFFSET {(max(int(page),1)-1)*int(per)}"
        return [dict(r) for r in c.execute(sql, p)], total

def get_lead(i):
    with cx() as c:
        r = c.execute("SELECT * FROM leads WHERE id=?", (i,)).fetchone()
    if not r: return None
    r = dict(r); r["raw_data"] = json.loads(r["raw_data"] or "{}"); return r

def companies(q=""):
    with cx() as c:
        return [dict(r) for r in c.execute("SELECT company,COUNT(*) leads,MAX(company_website) website,MAX(company_domain) domain,MAX(industry) industry,MAX(location) location FROM leads WHERE company IS NOT NULL AND company<>'' AND company LIKE ? GROUP BY company ORDER BY leads DESC,company LIMIT 1000", (f"%{q}%",))]

def stats():
    with cx() as c:
        g = lambda s, p=(): c.execute(s, p).fetchone()[0]
        today = datetime.now().strftime("%Y-%m-%d")
        return {
          "total_leads": g("SELECT COUNT(*) FROM leads"),
          "total_companies": g("SELECT COUNT(DISTINCT company) FROM leads WHERE company<>''"),
          "new_today": g("SELECT COUNT(*) FROM leads WHERE collected_at LIKE ?", (today + "%",)),
          "runs_ok": g("SELECT COUNT(*) FROM collection_history WHERE status='SUCCEEDED'"),
          "runs_failed": g("SELECT COUNT(*) FROM collection_history WHERE status='FAILED'"),
          "total_fetched": g("SELECT COALESCE(SUM(records_fetched),0) FROM collection_history"),
          "total_saved": g("SELECT COALESCE(SUM(records_saved),0) FROM collection_history"),
          "last_collection": g("SELECT MAX(completed_at) FROM collection_history WHERE status='SUCCEEDED'"),
          "leads_by_day": [dict(r) for r in c.execute("SELECT substr(collected_at,1,10) d,COUNT(*) n FROM leads GROUP BY d ORDER BY d")],
          "runs_by_day": [dict(r) for r in c.execute("SELECT substr(started_at,1,10) d,SUM(status='SUCCEEDED') ok,SUM(status='FAILED') fail FROM collection_history GROUP BY d ORDER BY d")],
          "top_titles": top_titles(), "top_companies": [dict(r) for r in c.execute("SELECT company,COUNT(*) n FROM leads WHERE company<>'' GROUP BY company ORDER BY n DESC LIMIT 8")],
        }

def get_setting(k, default=None):
    with cx() as c: r = c.execute("SELECT setting_value FROM settings WHERE setting_name=?", (k,)).fetchone()
    return r[0] if r and r[0] not in (None, "") else default
def set_setting(k, v):
    with cx() as c: c.execute("INSERT INTO settings(setting_name,setting_value) VALUES(?,?) ON CONFLICT(setting_name) DO UPDATE SET setting_value=excluded.setting_value", (k, str(v)))

def log(event, detail="", level="info"):
    import logging; logging.getLogger("app").log({"info":20,"warn":30,"error":40}.get(level, 20), "%s: %s", event, detail)
    with cx() as c: c.execute("INSERT INTO activity(ts,level,event,detail) VALUES(?,?,?,?)", (now(), level, event, str(detail)[:500]))
def activity(n=200):
    with cx() as c: return [dict(r) for r in c.execute("SELECT * FROM activity ORDER BY id DESC LIMIT ?", (n,))]
def history(n=100):
    with cx() as c: return [dict(r) for r in c.execute("SELECT * FROM collection_history ORDER BY id DESC LIMIT ?", (n,))]
def hist_start(actor, segment=""):
    with cx() as c: return c.execute("INSERT INTO collection_history(actor_id,started_at,status,segment) VALUES(?,?,'RUNNING',?)", (actor, now(), segment)).lastrowid
def hist_set_run(hid, rid):
    with cx() as c: c.execute("UPDATE collection_history SET run_id=? WHERE id=?", (rid, hid))
def hist_end(hid, status, fetched=0, saved=0, err=""):
    with cx() as c: c.execute("UPDATE collection_history SET completed_at=?,status=?,records_fetched=?,records_saved=?,error_message=? WHERE id=?", (now(), status, fetched, saved, err, hid))
def close_stale_runs():
    with cx() as c: c.execute("UPDATE collection_history SET status='FAILED',completed_at=?,error_message='Interrupted (app closed during run)' WHERE status='RUNNING'", (now(),))
def count_leads():
    with cx() as c: return c.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
def top_titles(n=12):
    with cx() as c: return [dict(r) for r in c.execute("SELECT LOWER(job_title) t,COUNT(*) n FROM leads WHERE job_title<>'' GROUP BY t ORDER BY n DESC LIMIT ?", (n,))]
def last_finished():
    with cx() as c: r = c.execute("SELECT MAX(completed_at) FROM collection_history").fetchone()[0]
    return datetime.strptime(r, "%Y-%m-%d %H:%M:%S") if r else None
