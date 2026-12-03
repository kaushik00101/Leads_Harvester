import csv, io, json, logging, os
from logging.handlers import RotatingFileHandler
from flask import Flask, render_template, jsonify, request, Response
import config, database as db
from automation import auto

os.makedirs(os.path.dirname(config.LOG_PATH), exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[RotatingFileHandler(config.LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8"), logging.StreamHandler()])
logging.getLogger("werkzeug").setLevel(logging.WARNING); logging.getLogger("apscheduler").setLevel(logging.WARNING)
app = Flask(__name__)
NAV = [("dashboard","Dashboard","/"),("leads","All Leads","/leads"),("companies","Companies","/companies"),("activity","Collection Activity","/activity"),
       ("automation","Automation","/automation"),("export","Export Data","/export.csv"),("settings","Settings","/settings")]
TITLES = {"dashboard":"Dashboard","leads":"All Leads","companies":"Companies","activity":"Collection Activity","automation":"Automation","settings":"Settings"}

def page(name): return render_template(f"{name}.html", page=name, title=TITLES[name], nav=NAV)
for n, u in [("dashboard","/"),("leads","/leads"),("companies","/companies"),("activity","/activity"),("automation","/automation"),("settings","/settings")]:
    app.add_url_rule(u, n, (lambda n=n: page(n)))

def _filters():
    a = request.args
    return dict(q=a.get("q",""), company=a.get("company",""), industry=a.get("industry",""), sort=a.get("sort","collected_at"), order=a.get("order","desc"))
@app.get("/api/stats")
def api_stats(): return jsonify(db.stats() | {"automation": auto.state})
@app.get("/api/leads")
def api_leads():
    rows, total = db.list_leads(**_filters(), page=request.args.get("page", 1), per=min(int(request.args.get("per", 25)), 200))
    return jsonify(rows=rows, total=total)
@app.get("/api/leads/<int:i>")
def api_lead(i):
    r = db.get_lead(i); return (jsonify(r) if r else (jsonify(error="Not found"), 404))
@app.get("/api/companies")
def api_companies(): return jsonify(rows=db.companies(request.args.get("q","")))
@app.get("/api/activity")
def api_activity(): return jsonify(activity=db.activity(), history=db.history())
@app.get("/api/automation")
def api_auto(): return jsonify(auto.status())
@app.post("/api/automation/<action>")
def api_auto_action(action):
    acts = {"start": auto.start, "pause": auto.pause, "resume": auto.resume, "stop": auto.stop, "run": auto.run_once, "harvest": auto.harvest_now, "reset": auto.reset_progress}
    if action not in acts: return jsonify(error="Unknown action"), 400
    if action in ("start", "resume") and auto.state == "running": return jsonify(auto.status())
    acts[action](); return jsonify(auto.status())
@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "POST":
        d = request.get_json(force=True)
        try:
            iv = int(d.get("interval_minutes", 0)); assert iv >= 5
            inp = (d.get("actor_input") or "").strip()
            if inp: assert isinstance(json.loads(inp), dict)
            seg = (d.get("segments") or "").strip()
            if seg: assert isinstance(json.loads(seg), list) and all(isinstance(x, dict) and x.get("name") for x in json.loads(seg))
            nums = {k: int(d.get(k) or 0) for k in ("h_delay", "h_empty_runs", "h_max_leads", "h_max_failures")}
            assert nums["h_delay"] >= 0 and nums["h_empty_runs"] >= 1 and nums["h_max_leads"] >= 0 and nums["h_max_failures"] >= 1
        except Exception: return jsonify(error="Check values: interval >= 5, Actor input = JSON object, Segments = JSON list of {name, personTitleIncludes}, numbers valid"), 400
        db.set_setting("interval_minutes", iv); db.set_setting("actor_input", inp); db.set_setting("segments", seg)
        db.set_setting("countries", (d.get("countries") or "").strip())
        for k, v in nums.items(): db.set_setting(k, v)
        auto.reschedule()
    c = auto.cfg()
    return jsonify(interval_minutes=auto.interval(), actor_input=db.get_setting("actor_input", config.ACTOR_INPUT_JSON) or "",
                   segments=db.get_setting("segments", "") or "", countries=db.get_setting("countries", "") or "",
                   h_delay=c["delay"], h_empty_runs=c["empty_runs"], h_max_leads=c["max_leads"], h_max_failures=c["max_fail"],
                   token_configured=bool(config.APIFY_API_TOKEN) and "YOUR_" not in config.APIFY_API_TOKEN, actor_id=config.APIFY_ACTOR_ID, mock=config.APIFY_MOCK)

COLS = [("full_name","Name"),("job_title","Job Title"),("company","Company"),("company_website","Company Website"),("business_email","Business Email"),
        ("business_phone","Business Phone"),("location","Location"),("industry","Industry"),("linkedin_url","LinkedIn URL"),("source","Source"),("collected_at","Date Collected")]
@app.get("/export.csv")
def export():
    ids = [int(x) for x in request.args.get("ids", "").split(",") if x.strip().isdigit()]
    rows, _ = db.list_leads(**_filters(), ids=ids or None, everything=True)
    buf = io.StringIO(); w = csv.writer(buf); w.writerow([h for _, h in COLS])
    for r in rows: w.writerow([r.get(k) or "" for k, _ in COLS])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=leads.csv"})

def boot():
    db.init(); auto.start()
if __name__ == "__main__":
    boot(); app.run(host="127.0.0.1", port=config.PORT, debug=False, threaded=True)
