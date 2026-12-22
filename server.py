#!/usr/bin/env python
"""Hosting entry point: serves the portal page and refreshes the jobs on a schedule.

One process does both, so a single Render web service with one persistent disk is enough.
Env vars: PORT (set by Render), JOBS_DB (database path), FETCH_EVERY_HOURS (default 6),
          FETCH_ONLY (optional comma list of source keys, for debugging).
"""
import os
import threading
import time
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sources
import tracker

EVERY = timedelta(hours=float(os.environ.get("FETCH_EVERY_HOURS", "6")))
KEYS = [k for k in os.environ.get("FETCH_ONLY", "").split(",") if k] or list(sources.SOURCES)
_busy = threading.Lock()


def refresh():
    """Fetch every source once. Skipped if a refresh is already running."""
    if not _busy.acquire(blocking=False):
        return
    try:
        con = tracker.connect()
        for key in KEYS:
            try:
                r = tracker.run_source(con, key)
            except Exception:
                traceback.print_exc()
                continue
            print(f"[{tracker.now()}] {key}: " + (
                f"{r['fetched']} jobs, {r['n_new']} new, {r['closed']} closed" if r["ok"] else f"FAILED {r['note']}"),
                flush=True)
        con.close()
    finally:
        _busy.release()


def last_success():
    con = tracker.connect()
    ts = con.execute("SELECT MAX(started_at) FROM runs WHERE ok=1").fetchone()[0]
    con.close()
    return datetime.fromisoformat(ts) if ts else None


def scheduler():
    time.sleep(5)
    while True:
        try:
            last = last_success()
            if last is None or datetime.now() - last >= EVERY:
                refresh()
        except Exception:
            traceback.print_exc()
        time.sleep(300)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype, head=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _route(self, head):
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self._send(200, b"ok", "text/plain", head)
        if path in ("/", "/index.html"):
            page, _ = tracker.build_report()
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8", head)
        self._send(404, b"not found", "text/plain", head)

    def do_GET(self):
        self._route(False)

    def do_HEAD(self):
        self._route(True)

    def log_message(self, *args):  # keep Render logs for fetch results, not page hits
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    threading.Thread(target=scheduler, daemon=True).start()
    print(f"serving on 0.0.0.0:{port}, refreshing every {EVERY}, db={tracker.DB}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
