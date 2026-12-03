import json, os, threading, time
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler
import config, database as db, apify_service as svc

def _cfg_int(key, default, lo=0):
    try: return max(lo, int(db.get_setting(key, default)))
    except Exception: return default

class Automation:
    """Harvester: runs the Actor back-to-back, rotating through job-title segments, until credits / limits
    run out, the segments are exhausted, a lead cap is reached, or the user pauses/stops it."""
    def __init__(self):
        self.lock = threading.Lock(); self.sched = BackgroundScheduler(); self.state = "stopped"
        self.stop_evt = threading.Event()
        self.reason = ""; self.current = "idle"; self.last_run = None
        self.segment = ""; self.session = {"runs": 0, "new": 0, "fetched": 0, "started": None}

    # ---------- settings ----------
    def interval(self): return max(5, int(db.get_setting("interval_minutes", config.COLLECTION_INTERVAL_MINUTES)))
    def cfg(self):
        return dict(delay=_cfg_int("h_delay", config.HARVEST_DELAY_SECONDS), empty_runs=_cfg_int("h_empty_runs", config.HARVEST_EMPTY_RUNS, 1),
                    max_leads=_cfg_int("h_max_leads", config.HARVEST_MAX_LEADS), max_fail=_cfg_int("h_max_failures", config.HARVEST_MAX_FAILURES, 1))
    def base_input(self):
        raw, src = db.get_setting("actor_input"), "Settings page"
        if not raw and os.path.exists(config.ACTOR_INPUT_FILE): raw, src = open(config.ACTOR_INPUT_FILE, encoding="utf-8-sig").read(), "actor_input.json"
        if not raw: raw, src = config.ACTOR_INPUT_JSON, ".env"
        try: d = json.loads((raw or "").strip().strip("'") or "{}"); assert isinstance(d, dict); return d
        except Exception: raise svc.ConfigError(f"Actor input is not valid JSON (source: {src}, starts with: {(raw or '').strip()[:40]!r})")
    def segments(self):
        raw = db.get_setting("segments")
        if not raw and os.path.exists(config.SEGMENTS_FILE): raw = open(config.SEGMENTS_FILE, encoding="utf-8-sig").read()
        try: segs = json.loads(raw or "[]"); assert isinstance(segs, list)
        except Exception: raise svc.ConfigError("Segments setting is not a valid JSON list")
        segs = [s for s in segs if isinstance(s, dict) and s.get("name")]
        countries = [c.strip() for c in (db.get_setting("countries", "") or "").split(",") if c.strip()]
        if not segs: return [{"name": "default"}]
        if not countries: return segs
        out = []                                                   # every title group x every country
        for s in segs:
            for c in countries: out.append({**s, "name": f"{s['name']} · {c}", "personLocationCountryIncludes": [c]})
        return out
    def seg_state(self):
        try: return json.loads(db.get_setting("seg_state", "{}"))
        except Exception: return {}
    def save_seg_state(self, st): db.set_setting("seg_state", json.dumps(st))

    # ---------- scheduler control ----------
    def start(self):
        if not self.sched.running: self.sched.start()
        db.close_stale_runs()
        self.reason = db.get_setting("pause_reason", "") or ""      # stay paused across restarts after an access issue
        if self.reason.startswith("Configuration error"): self.reason = ""; db.set_setting("pause_reason", "")
        self.state = "paused" if self.reason else "running"
        self.sched.add_job(self.job, "interval", minutes=self.interval(), id="collect", replace_existing=True,
                           max_instances=1, coalesce=True, next_run_time=datetime.now() if self.state == "running" else None)
        if self.state == "paused": self.sched.pause_job("collect")
        db.log("automation_started", f"state={self.state} kick-interval={self.interval()}min")

    def reschedule(self):
        if self.sched.get_job("collect"): self.sched.reschedule_job("collect", trigger="interval", minutes=self.interval())

    def pause(self, reason="Paused manually"):
        self.state, self.reason = "paused", reason; self.stop_evt.set()
        db.set_setting("pause_reason", "" if reason.startswith("Configuration error") else reason)
        if self.sched.get_job("collect"): self.sched.pause_job("collect")
        db.log("automation_paused", reason, "warn")

    def resume(self):
        self.reason = ""; db.set_setting("pause_reason", "")
        if not self.sched.get_job("collect"): return self.start()
        self.state = "running"; self.sched.resume_job("collect")
        self.sched.modify_job("collect", next_run_time=datetime.now())     # start harvesting immediately
        db.log("automation_resumed", "Resumed by user")

    def stop(self):
        self.state = "stopped"; self.stop_evt.set()
        if self.sched.get_job("collect"): self.sched.remove_job("collect")
        db.log("automation_stopped", "Stopped by user")

    def run_once(self):                       # exactly one Actor run (one segment), then stop
        threading.Thread(target=self.job, kwargs={"force": True, "single": True}, daemon=True).start()
    def harvest_now(self):                    # continuous harvest right now, even if automation is stopped/paused
        threading.Thread(target=self.job, kwargs={"force": True}, daemon=True).start()
    def reset_progress(self):
        self.save_seg_state({}); db.log("segments_reset", "Segment progress cleared - all title groups will be harvested again")

    # ---------- job ----------
    def job(self, force=False, single=False):
        if self.state != "running" and not force: return
        if not self.lock.acquire(blocking=False):                   # max 1 concurrent Actor execution
            db.log("job_skipped", "Harvest already running", "warn"); return
        try:
            self.stop_evt.clear()
            self.session = {"runs": 0, "new": 0, "fetched": 0, "started": db.now()}
            self._harvest(single)
        except Exception as e:
            db.log("unexpected_error", repr(e), "error")
        finally:
            self.current = "idle"; self.segment = ""; self.last_run = db.now(); self.lock.release()

    def _sleep(self, s):                     # interruptible
        return self.stop_evt.wait(s)

    def _stopped(self): return self.stop_evt.is_set()

    def _harvest(self, single=False):
        cfg = self.cfg(); segs = self.segments(); st = self.seg_state()
        names = [s["name"] for s in segs]
        if all(st.get(n, {}).get("done") for n in names):             # everything exhausted earlier -> look again for fresh data
            for n in names: st[n]["done"] = False; st[n]["empty"] = 0
            self.save_seg_state(st); db.log("segments_recheck", "All segments were exhausted; re-checking them for new data")
        db.log("harvest_started", f"{len(names)} segments, delay={cfg['delay']}s, empty_runs={cfg['empty_runs']}, max_leads={cfg['max_leads'] or 'unlimited'}")
        i, fails = 0, 0
        while not self._stopped():
            if cfg["max_leads"] and db.count_leads() >= cfg["max_leads"]:
                db.log("harvest_finished", f"Lead cap reached ({cfg['max_leads']})"); return
            live = [s for s in segs if not st.get(s["name"], {}).get("done")]
            if not live:
                db.log("harvest_finished", "All title groups exhausted (no new leads available). Will re-check at the next scheduled kick."); return
            seg = live[i % len(live)]; i += 1
            s = st.setdefault(seg["name"], {"runs": 0, "new": 0, "empty": 0, "done": False})
            hid = db.hist_start(config.APIFY_ACTOR_ID or "mock", seg["name"]); self.current = "running"; self.segment = seg["name"]
            try:
                fetched, saved, dups, run = self._collect(hid, seg)
                db.hist_end(hid, "SUCCEEDED", fetched, saved); fails = 0
                self.session["runs"] += 1; self.session["new"] += saved; self.session["fetched"] += fetched
                s["runs"] += 1; s["new"] += saved; s["empty"] = 0 if saved * 100 >= max(fetched, 1) else s["empty"] + 1   # <1% new = effectively exhausted
                if s["empty"] >= cfg["empty_runs"]: s["done"] = True; db.log("segment_exhausted", f"'{seg['name']}' gave no new leads {s['empty']}x - skipping it from now on")
                self.save_seg_state(st)
                db.log("run_completed", f"[{seg['name']}] fetched={fetched} new={saved} duplicates={dups} | session new={self.session['new']}")
                if run.get("_budget_hit"): self.pause("Apify usage/credit limit reached (run was aborted). Top up or wait for reset, then Resume."); return
                if single: return
                if self._sleep(cfg["delay"]): break
            except svc.BudgetExhausted as e:
                db.hist_end(hid, "FAILED", 0, 0, str(e)); db.log("credits_exhausted", str(e), "error")
                self.pause("Apify credits / usage limit reached: " + str(e)[:180] + " - top up or wait for reset, then Resume."); return
            except (svc.AccessDenied, svc.ConfigError) as e:
                db.hist_end(hid, "FAILED", 0, 0, str(e)); db.log("api_error", str(e), "error")
                self.pause(("Access restricted: " if isinstance(e, svc.AccessDenied) else "Configuration error: ") + str(e)); return
            except svc.TempError as e:
                db.hist_end(hid, "FAILED", 0, 0, str(e)); fails += 1
                wait = min(config.BACKOFF_BASE_SECONDS * 2 ** (fails - 1), 900)
                if isinstance(e, svc.RateLimited):
                    wait = e.retry_after or wait; db.log("rate_limit", f"{e} - waiting {wait}s then continuing (Retry-After={e.retry_after})", "warn")
                else: db.log("api_error", str(e), "error")
                if single: return
                if fails >= cfg["max_fail"]: db.log("harvest_gave_up", f"{fails} consecutive failures - stopping until next scheduled kick", "error"); return
                db.log("retry_scheduled", f"Failure {fails}/{cfg['max_fail']}; retrying in {wait}s", "warn")
                if self._sleep(wait): break
                i -= 1                                                  # retry the same segment
            except Exception as e:                                   # never crash the app
                db.hist_end(hid, "FAILED", 0, 0, repr(e)); db.log("unexpected_error", repr(e), "error"); return
        db.log("harvest_stopped", f"Stopped by user after {self.session['runs']} runs, {self.session['new']} new leads")

    def _collect(self, hid, seg):
        info = svc.inspect_actor()
        user_inp = {**self.base_input(), **{k: v for k, v in seg.items() if k != "name"}}
        inp, warns = svc.build_input(info["schema"], user_inp)
        for w in warns:
            if w not in getattr(self, "_warned", set()): db.log("input_warning", w, "warn"); self._warned = getattr(self, "_warned", set()) | {w}
        db.log("run_started", f"[{seg['name']}] titles={user_inp.get('personTitleIncludes', 'actor default')}")
        run, items = svc.run_actor(inp, on_start=lambda rid: db.hist_set_run(hid, rid), should_stop=self._stopped)
        saved = dups = n = 0
        for it in items:
            if not isinstance(it, dict): continue
            if str(it.get("rowType", "lead")).lower() != "lead": continue          # skip summary/progress rows
            n += 1
            if db.upsert_lead(it, "apify:" + (config.APIFY_ACTOR_ID or "mock")): saved += 1
            else: dups += 1
        if not n: db.log("empty_dataset", f"[{seg['name']}] Actor returned no lead rows", "warn")
        return n, saved, dups, run

    def status(self):
        j = self.sched.get_job("collect") if self.sched.running else None
        s = db.stats(); st = self.seg_state()
        try: names = [x["name"] for x in self.segments()]
        except Exception: names = []
        done = sum(1 for n in names if st.get(n, {}).get("done"))
        return {"state": self.state, "pause_reason": self.reason, "actor_status": self.current, "segment": self.segment,
                "last_run": self.last_run or s["last_collection"],
                "next_run": j.next_run_time.strftime("%Y-%m-%d %H:%M:%S") if j and j.next_run_time else None, "interval_minutes": self.interval(),
                "runs_ok": s["runs_ok"], "runs_failed": s["runs_failed"], "total_fetched": s["total_fetched"], "total_saved": s["total_saved"],
                "total_leads": s["total_leads"], "session": self.session, "segments_total": len(names), "segments_done": done,
                "segment_rows": [{"name": n, **{"runs": 0, "new": 0, "empty": 0, "done": False, **st.get(n, {})}} for n in names]}

auto = Automation()
