#!/usr/bin/env python3
"""Start today's social posts on time. Hand-run, or from a scheduled task on the Mac.

GitHub starts this repo's scheduled runs hours late, often after the posting
window has closed. A workflow_dispatch starts at once, so this sends one for
each post that is due today and not yet in social/posted.json. The workflow
still applies its own window and double-post rules.

    python3 scripts/social_trigger.py            # dispatch what is due
    python3 scripts/social_trigger.py --dry-run  # say what it would dispatch

Uses the GitHub token git already has (git credential fill). Stores nothing.
"""
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

REPO = "skilletcheek/skilletcheek.github.io"
WF = f"https://api.github.com/repos/{REPO}/actions/workflows/social-post.yml"
BY_WEEKDAY = {3: "weekend", 4: "free", 6: "week"}


def token():
    out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                         capture_output=True, text=True, check=True).stdout
    return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)["password"]


def api(url, tok, body=None):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {tok}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
    return json.loads(raw, strict=False) if raw else None


def run(slot, tok):
    since = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    api(f"{WF}/dispatches", tok, {"ref": "main", "inputs": {"slot": slot}})
    # One at a time: the workflow's concurrency group keeps a single pending
    # run, so firing several at once would cancel some of them.
    for _ in range(60):
        time.sleep(15)
        runs = api(f"{WF}/runs?event=workflow_dispatch&created=%3E%3D{since}", tok)["workflow_runs"]
        if runs and runs[0]["status"] == "completed":
            print(f"{slot}: {runs[0]['conclusion']}  {runs[0]['html_url']}")
            return runs[0]["conclusion"] == "success"
    print(f"{slot}: still running after 15 minutes")
    return False


def main(argv):
    now = datetime.now(ZoneInfo("America/Chicago"))
    if not 7 <= now.hour < 18:
        print(f"It is {now:%-I:%M %p} in Dallas, outside the 7 AM-6 PM posting window. Nothing to do.")
        return 0
    url = f"https://raw.githubusercontent.com/{REPO}/main/social/posted.json"
    with urllib.request.urlopen(url, timeout=30) as r:
        today = json.loads(r.read()).get(now.date().isoformat(), {})
    due = ["afternoon"] + ([BY_WEEKDAY[now.weekday()]] if now.weekday() in BY_WEEKDAY else [])
    due = [s for s in due if not all((today.get(s) or {}).get(p) for p in ("facebook", "instagram"))]
    if not due:
        print("Everything due today has already posted.")
        return 0
    if "--dry-run" in argv:
        print("Would dispatch:", ", ".join(due))
        return 0
    tok = token()
    ok = [run(s, tok) for s in due]
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
