#!/usr/bin/env python
"""Campus job tracker: fetch company career pages into SQLite, remember history, report.

  python tracker.py fetch [--only nice,nomura]   pull every source, record new/closed jobs
  python tracker.py new --days 7 [--india] [--early]   jobs posted / first seen in last N days
  python tracker.py list [--company X] [--search sde] [--india] [--early] [--closed]
  python tracker.py status                       per-source health and counts
  python tracker.py report [--open]              write report.html (filterable portal)
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path

import sources
from links import LINKS

HERE = Path(__file__).resolve().parent
DB = Path(os.environ.get("JOBS_DB", HERE / "jobs.db"))  # on Render this points at the persistent disk
REPORT = HERE / "report.html"

EARLY_RE = re.compile(
    r"\b(intern(ship)?s?|trainee|graduate|fresher|entry[- ]level|campus|early[- ]career|junior|"
    r"apprentice|new[- ]grad|university|associate|analyst|sde[- ]?(1|i)\b|software engineer (1|i)\b|"
    r"engineer (1|i)\b|grad)\b", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  uid TEXT PRIMARY KEY, source TEXT, company TEXT, title TEXT, location TEXT, url TEXT,
  posted_at TEXT, extra TEXT, first_seen TEXT, last_seen TEXT, closed_at TEXT, baseline INTEGER);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY, source TEXT, started_at TEXT, ok INTEGER, fetched INTEGER,
  new INTEGER, closed INTEGER, note TEXT);
CREATE INDEX IF NOT EXISTS jobs_source ON jobs(source, closed_at);
"""


def now():
    return datetime.now().isoformat(timespec="seconds")


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)  # the web server reads while the fetcher writes
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def company_name(key, default, job):
    """Deloitte's portal mixes several firms; split them the way the campus list does."""
    if key != "deloitte":
        return default
    ent = (job.get("extra") or "").lower()
    if "tax" in ent:
        return "Deloitte Tax"
    if "assurance" in ent or "touche" in ent:
        return "Deloitte Audit"
    if "consulting" in ent:
        return "Deloitte USI Consulting"
    return "Deloitte (other)"


def is_india(loc):
    return bool(sources.INDIA_RE.search(loc or ""))


def is_early(title):
    return bool(EARLY_RE.search(title or ""))


# ------------------------------------------------------------------- fetching
def run_source(con, key):
    default_company, fn, kw = sources.SOURCES[key]
    t = now()
    try:
        jobs = fn(**kw)
    except Exception as e:  # network error, layout change, rate limit...
        msg = f"{type(e).__name__}: {str(e)[:200]}"
        con.execute("INSERT INTO runs(source,started_at,ok,fetched,new,closed,note) VALUES(?,?,0,0,0,0,?)",
                    (key, t, msg))
        con.commit()
        return {"key": key, "ok": False, "note": msg}

    baseline = con.execute("SELECT 1 FROM runs WHERE source=? AND ok=1 LIMIT 1", (key,)).fetchone() is None
    existing = {r["uid"]: r["closed_at"] for r in
                con.execute("SELECT uid, closed_at FROM jobs WHERE source=?", (key,))}
    prev_open = sum(1 for c in existing.values() if c is None)

    seen, new_jobs, reopened = set(), [], 0
    for j in jobs:
        uid = f"{key}:{j['id']}"
        if uid in seen:
            continue
        seen.add(uid)
        company = company_name(key, default_company, j)
        if uid in existing:
            if existing[uid] is not None:
                reopened += 1
            con.execute("""UPDATE jobs SET company=?, title=?, location=?, url=?, extra=?,
                           posted_at=COALESCE(?, posted_at), last_seen=?, closed_at=NULL WHERE uid=?""",
                        (company, j["title"], j["location"], j["url"], j.get("extra"),
                         j.get("posted_at"), t, uid))
        else:
            con.execute("""INSERT INTO jobs(uid,source,company,title,location,url,posted_at,extra,
                           first_seen,last_seen,baseline) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (uid, key, company, j["title"], j["location"], j["url"], j.get("posted_at"),
                         j.get("extra"), t, t, 1 if baseline else 0))
            new_jobs.append({**j, "company": company})

    # Anything open before but absent now is closed - unless the fetch looks truncated.
    gone = [u for u, c in existing.items() if c is None and u not in seen]
    note = "baseline run" if baseline else ""
    if prev_open >= 20 and len(seen) < 0.5 * prev_open:
        note = f"WARNING: only {len(seen)} of {prev_open} open jobs returned - not closing any"
        gone = []
    con.executemany("UPDATE jobs SET closed_at=? WHERE uid=?", [(t, u) for u in gone])
    con.execute("INSERT INTO runs(source,started_at,ok,fetched,new,closed,note) VALUES(?,?,1,?,?,?,?)",
                (key, t, len(seen), len(new_jobs), len(gone), note))
    con.commit()
    return {"key": key, "ok": True, "fetched": len(seen), "new": new_jobs if not baseline else [],
            "n_new": len(new_jobs), "closed": len(gone), "reopened": reopened, "baseline": baseline,
            "note": note}


def cmd_fetch(a):
    keys = [k.strip() for k in a.only.split(",")] if a.only else list(sources.SOURCES)
    bad = [k for k in keys if k not in sources.SOURCES]
    if bad:
        sys.exit(f"unknown source(s): {', '.join(bad)}. Known: {', '.join(sources.SOURCES)}")
    con = connect()
    new_all = []
    for k in keys:
        print(f"fetching {k} ...", end=" ", flush=True)
        r = run_source(con, k)
        if not r["ok"]:
            print("FAILED -", r["note"])
            continue
        tag = " (first run: stored as baseline, not counted as new)" if r["baseline"] else ""
        print(f"{r['fetched']} jobs, {r['n_new']} new, {r['closed']} closed{tag}"
              + (f"  [{r['note']}]" if r["note"] and not r["baseline"] else ""))
        new_all += r["new"]
    if new_all:
        print(f"\n=== {len(new_all)} NEW JOBS ===")
        for j in new_all[:60]:
            print(f"  {j['company']:<18} {j['title'][:60]:<60} {j['location'][:28]:<28} {j['url']}")
        if len(new_all) > 60:
            print(f"  ... and {len(new_all) - 60} more (run: python tracker.py new --days 1)")
    con.close()


# -------------------------------------------------------------------- queries
def effective_date(r):
    """Date a job counts as 'posted': the feed's own date, else when we first saw it
    (unless that was the baseline run, when everything looked 'new' at once)."""
    if r["posted_at"]:
        return r["posted_at"][:10]
    return None if r["baseline"] else r["first_seen"][:10]


def select(a, recent_days=None, closed=False):
    con = connect()
    rows = con.execute("SELECT * FROM jobs WHERE " + ("closed_at IS NOT NULL" if closed else "closed_at IS NULL")).fetchall()
    con.close()
    out = []
    cutoff = (datetime.now() - timedelta(days=recent_days)).date().isoformat() if recent_days else None
    for r in rows:
        if a.company and a.company.lower() not in r["company"].lower():
            continue
        if a.india and not is_india(r["location"]):
            continue
        if a.early and not is_early(r["title"]):
            continue
        if getattr(a, "search", None) and a.search.lower() not in (r["title"] + " " + r["location"]).lower():
            continue
        d = effective_date(r)
        if cutoff and (d is None or d < cutoff):
            continue
        out.append((d, r))
    out.sort(key=lambda x: (x[0] or "", x[1]["first_seen"]), reverse=True)
    return out


def show(rows, limit):
    for d, r in rows[:limit]:
        print(f"{d or '    -     '}  {r['company']:<18} {r['title'][:62]:<62} {r['location'][:26]:<26} {r['url']}")
    print(f"\n{len(rows)} job(s)" + (f" (showing {limit}; use --limit)" if len(rows) > limit else ""))


def cmd_new(a):
    rows = select(a, recent_days=a.days)
    show(rows, a.limit)
    if not rows:
        print("Nothing in that window. Jobs with no posted date only count once they appear AFTER the "
              "first fetch, so run `fetch` regularly.")


def cmd_list(a):
    show(select(a, closed=a.closed), a.limit)


def cmd_status(a):
    con = connect()
    print(f"{'source':<14}{'open':>6}{'closed':>8}{'total':>7}  last run")
    for key in sources.SOURCES:
        o, c = con.execute("SELECT SUM(closed_at IS NULL), SUM(closed_at IS NOT NULL) FROM jobs WHERE source=?",
                           (key,)).fetchone()
        run = con.execute("SELECT * FROM runs WHERE source=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        last = "never run" if not run else (
            f"{run['started_at']}  OK ({run['fetched']} fetched)" if run["ok"]
            else f"{run['started_at']}  FAILED: {run['note']}")
        print(f"{key:<14}{o or 0:>6}{c or 0:>8}{(o or 0) + (c or 0):>7}  {last}")
    con.close()


# --------------------------------------------------------------------- report
def build_report():
    """Return (html, number_of_jobs) for the portal page from the current database."""
    con = connect()
    jobs = []
    for r in con.execute("SELECT * FROM jobs"):
        jobs.append({"c": r["company"], "t": r["title"], "l": r["location"], "u": r["url"],
                     "p": (r["posted_at"] or "")[:10], "f": r["first_seen"][:10], "b": r["baseline"],
                     "x": (r["closed_at"] or "")[:10], "i": int(is_india(r["location"])),
                     "e": int(is_early(r["title"]))})
    st = []
    for key in sources.SOURCES:
        run = con.execute("SELECT * FROM runs WHERE source=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        st.append({"s": sources.SOURCES[key][0], "when": run["started_at"] if run else "",
                   "ok": int(bool(run and run["ok"])), "note": (run["note"] if run else "never run") or ""})
    con.close()
    links = [{"c": c, "u": u, "n": n, "a": a} for c, u, n, a in LINKS]
    page = TEMPLATE.replace("__DATA__", json.dumps({"jobs": jobs, "status": st, "links": links,
                                                    "gen": now()}).replace("</", "<\\/"))
    return page, len(jobs)


def cmd_report(a):
    page, n = build_report()
    REPORT.write_text(page, encoding="utf-8")
    print(f"wrote {REPORT} ({n} jobs)")
    if a.open:
        webbrowser.open(REPORT.as_uri())


TEMPLATE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Campus job tracker</title>
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--mut:#6b6b66;--line:#e4e4df;--acc:#1b5e9b;--new:#0a7d3c;--bad:#b3261e}
@media(prefers-color-scheme:dark){:root{--bg:#161615;--card:#1f1f1e;--ink:#ecece8;--mut:#9a9a94;--line:#333330;--acc:#6db3f2;--new:#5fd38b;--bad:#f2867f}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,Segoe UI,sans-serif}
main{max-width:1180px;margin:0 auto;padding:20px 16px 60px}h1{font-size:20px;margin:0 0 2px}
.sub{color:var(--mut);margin-bottom:14px}
.bar{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:center;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-bottom:12px}
.bar input[type=search],.bar select{padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit}
.bar input[type=search]{min-width:220px}.bar label{display:flex;gap:5px;align-items:center;color:var(--mut)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--mut);font-weight:600;background:var(--bg)}tr:last-child td{border-bottom:0}
td.d{white-space:nowrap;color:var(--mut);font-variant-numeric:tabular-nums}a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
.tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:99px;border:1px solid currentColor;margin-left:6px;vertical-align:1px}
.tag.new{color:var(--new)}.tag.closed{color:var(--bad)}.count{color:var(--mut);margin:0 0 8px}
details{margin-top:18px;color:var(--mut)}.bad{color:var(--bad)}
details.lk{margin:0 0 14px;color:var(--ink)}details.lk>summary{cursor:pointer;font-weight:600}
.lg{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:8px;margin-top:10px}
.lc{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.lc b a{font-weight:600}.lc .n{font-size:12px;color:var(--mut);margin-top:2px}.lc .n.w{color:var(--bad)}
.lc .x{font-size:12px;margin-top:3px}
@media(max-width:700px){th:nth-child(4),td:nth-child(4){display:none}}
</style></head><body><main>
<h1>Campus job tracker</h1><div class="sub" id="sub"></div>
<details class="lk" open><summary id="lksum"></summary><div class="lg" id="lg"></div></details>
<div class="bar">
 <input type="search" id="q" placeholder="Search title or location...">
 <select id="co"></select>
 <select id="win"><option value="0">Any date</option><option value="1">Last 1 day</option><option value="3">Last 3 days</option>
  <option value="7">Last 7 days</option><option value="14">Last 14 days</option><option value="30">Last 30 days</option></select>
 <label><input type="checkbox" id="in" checked> India only</label>
 <label><input type="checkbox" id="ea"> Early-career titles</label>
 <label><input type="checkbox" id="cl"> Include closed</label>
</div>
<div class="count" id="count"></div>
<table><thead><tr><th>Posted / first seen</th><th>Company</th><th>Role</th><th>Location</th></tr></thead><tbody id="rows"></tbody></table>
<details><summary>Source health</summary><div id="health"></div></details>
<script>
const D=__DATA__, $=id=>document.getElementById(id);
const eff=j=>j.p||(j.b?'':j.f);
const esc=s=>s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const cos=[...new Set(D.jobs.map(j=>j.c))].sort();
$('co').innerHTML='<option value="">All companies</option>'+cos.map(c=>`<option>${esc(c)}</option>`).join('');
$('lksum').textContent='Other companies - open their careers page ('+D.links.length+')';
$('lg').innerHTML=D.links.map(l=>{const chk=l.n.startsWith('CHECK:');
  return `<div class="lc"><b><a href="${esc(l.u)}" target="_blank" rel="noopener">${esc(l.c)} &#8599;</a></b>`
  +(l.n?`<div class="n${chk?' w':''}">${esc(l.n)}</div>`:'')
  +(l.a.length?`<div class="x">${l.a.map(a=>`<a href="${esc(a[1])}" target="_blank" rel="noopener">${esc(a[0])}</a>`).join(' · ')}</div>`:'')
  +`</div>`}).join('');
$('sub').textContent='Updated '+D.gen.replace('T',' ')+' · '+D.jobs.filter(j=>!j.x).length+' open jobs tracked';
function draw(){
  const q=$('q').value.toLowerCase(),co=$('co').value,win=+$('win').value;
  const cut=win?new Date(Date.now()-win*864e5).toISOString().slice(0,10):'';
  const week=new Date(Date.now()-7*864e5).toISOString().slice(0,10);
  let r=D.jobs.filter(j=>(!j.x||$('cl').checked)&&(!co||j.c===co)&&(!$('in').checked||j.i)&&(!$('ea').checked||j.e)
    &&(!q||(j.t+' '+j.l).toLowerCase().includes(q))&&(!cut||(eff(j)&&eff(j)>=cut)));
  r.sort((a,b)=>(eff(b)||'').localeCompare(eff(a)||'')||b.f.localeCompare(a.f));
  $('count').textContent=r.length+' job'+(r.length==1?'':'s');
  $('rows').innerHTML=r.slice(0,500).map(j=>{const e=eff(j);
    const tag=(!j.b&&j.f>=week?'<span class="tag new">new</span>':'')+(j.x?'<span class="tag closed">closed '+j.x+'</span>':'');
    return `<tr><td class="d" title="first seen ${j.f}${j.b?' (baseline run)':''}">${e||'—'}</td><td>${esc(j.c)}</td>
    <td><a href="${esc(j.u)}" target="_blank" rel="noopener">${esc(j.t)}</a>${tag}</td><td>${esc(j.l)}</td></tr>`}).join('');
  if(r.length>500)$('count').textContent+=' (showing newest 500 - narrow the filters)';
}
['q','co','win','in','ea','cl'].forEach(i=>$(i).addEventListener('input',draw));
$('health').innerHTML=D.status.map(s=>`<div class="${s.ok?'':'bad'}">${esc(s.s)}: ${s.ok?'OK':'FAILED'} · ${s.when.replace('T',' ')} ${esc(s.note)}</div>`).join('');
draw();
</script></main></body></html>"""


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch"); f.add_argument("--only", help="comma-separated source keys")
    f.set_defaults(fn=cmd_fetch)

    def filters(sp, search=True):
        sp.add_argument("--company"); sp.add_argument("--india", action="store_true")
        sp.add_argument("--early", action="store_true"); sp.add_argument("--limit", type=int, default=100)
        if search:
            sp.add_argument("--search")

    n = sub.add_parser("new"); n.add_argument("--days", type=int, default=7); filters(n)
    n.set_defaults(fn=cmd_new)
    l = sub.add_parser("list"); l.add_argument("--closed", action="store_true"); filters(l)
    l.set_defaults(fn=cmd_list)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    r = sub.add_parser("report"); r.add_argument("--open", action="store_true"); r.set_defaults(fn=cmd_report)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
