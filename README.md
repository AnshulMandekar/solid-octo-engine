# Campus job tracker

Pulls job postings from company career sites into `jobs.db` (SQLite) and remembers history:
when each job was first seen, and when it disappeared. Needs Python 3.9+ and `pip install requests`.

```
python tracker.py fetch                  # pull every source (or --only nice,nomura)
python tracker.py new --days 7 --india   # jobs posted / first seen in the last 7 days
python tracker.py list --company deloitte --search analyst
python tracker.py status                 # per-source health and counts
python tracker.py report --open          # rebuild report.html and open it
update.bat                               # fetch + report (use this for scheduling)
```

## Hosting on Render
`server.py` serves the portal at `/` and refreshes all sources every 6 hours (`FETCH_EVERY_HOURS`) in a
background thread, so one web service is enough. `render.yaml` is a Blueprint: a Starter web service plus a
1 GB persistent disk mounted at `/data`, where `jobs.db` lives. The disk matters: without it every restart or
deploy would wipe the history. Free instances have no disk and sleep when idle, so they don't suit this.
Deploy: push this folder to a Git repo, then in the Render dashboard choose New > Blueprint and pick the repo.
A new deployment starts with an empty database (a fresh baseline); it does not copy a local `jobs.db`.
Test locally with `python server.py` (use `PORT=8765` to pick a port).

## How "new" works
- Greenhouse, Ashby and Michelin give a real posted date, so `new --days 7` is right from day one.
- Nomura, Nutanix and Deloitte give no date. Their first fetch is stored as a *baseline*; a job only
  counts as new if it shows up in a later fetch. So fetch regularly - daily is ideal.
- A job missing from a successful fetch is marked closed. If a fetch returns under half of the
  previously open jobs it is treated as broken and nothing is closed (see the WARNING in the output).
- A failing source never wipes data; it logs the error and shows in `status` and the report footer.

## Sources
Live: Nice, MIQ, Thoughtworks, Nutanix, Nomura, Deloitte (Tax / Audit / USI Consulting), Michelin India.
Built but blocked from the machine this was developed on (Workday rate-limits it, HTTP 429): Amgen, Workday.
Every other company has a clickable careers-page link at the top of `report.html`. Those links live in
`links.py`; entries starting with "CHECK:" are guesses to confirm.
Add a company: write or reuse a fetcher in `sources.py`, then add a line to `SOURCES`.
