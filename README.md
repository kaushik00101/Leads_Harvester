# LeadIntel – Apify lead harvester (local, Windows)
1. Install Python 3.11+.
2. Edit `.env`: set `APIFY_API_TOKEN` and `APIFY_ACTOR_ID`.
3. Double-click `start.bat` → dashboard at http://127.0.0.1:5000. Keep the window open while harvesting.

## How the harvester works
- Automation starts harvesting immediately and **keeps running Actor after Actor** (≈1k leads each) with a short delay between runs (default 15 s). No more 6-hour / 30-minute waits.
- Each run uses the **next job-title group** (round-robin) from `segments.json` / Settings → Founders, CEO, CTO, CFO, COO, CMO, sales, marketing, engineering, HR, IT, procurement, managers, etc. Edit them on the Settings page. Optionally cycle several **countries** too.
- A title group is marked **exhausted** after N consecutive runs with (almost) no new leads (default 2) and skipped; when every group is exhausted the harvester ends and re-checks at the next restart interval.
- **HTTP 429 / rate limits** → waits (honours Retry-After / exponential backoff) and continues.
- **Credits / usage limit reached** (HTTP 402, "not enough usage", etc.) → harvest pauses with a clear reason. Top up or wait for reset, then click **Resume**.
- 401/403, captcha-style restrictions or bad config → pause until you fix it and Resume.
- Optional lead cap (`Max total leads`), Pause/Stop abort the current Actor run and still save what it produced.
- Buttons: **Harvest Now** (continuous), **Run Once**, Pause/Resume/Stop, **Reset title-group progress**.
- Duplicates are matched by email → LinkedIn URL → name+company. Masked/locked emails are not stored.

Data: `data/leads.db`; logs: `logs/app.log`. `APIFY_MOCK=1` uses fake data for testing only.
