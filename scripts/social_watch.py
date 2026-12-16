#!/usr/bin/env python3
"""Fail if yesterday's social posts never went out.

The posting workflow skips, successfully, whenever GitHub starts it outside
the daytime window, so a day with no post looks identical to a good day. This
runs once a day from social-watch.yml; a non-zero exit is what makes GitHub
send the failure email. Stdlib only, reads social/posted.json and nothing else.

    python3 scripts/social_watch.py                # check yesterday in Dallas
    python3 scripts/social_watch.py 2026-12-14     # check a given day
"""
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

POSTED = Path(__file__).resolve().parent.parent / "social" / "posted.json"
# Friday's `free` post is not here: it skips on purpose when too little is free.
WEEKLY = {3: "weekend", 6: "week"}          # Thursday, Sunday


def expected(day: date) -> list:
    return ["afternoon"] + ([WEEKLY[day.weekday()]] if day.weekday() in WEEKLY else [])


def missing(posted: dict, day: date) -> list:
    """[(slot, platform)] that should have posted on `day` and did not."""
    slots = posted.get(day.isoformat(), {})
    return [(s, p) for s in expected(day) for p in ("facebook", "instagram")
            if not (slots.get(s) or {}).get(p)]


def main(argv):
    day = (date.fromisoformat(argv[0]) if argv
           else datetime.now(ZoneInfo("America/Chicago")).date() - timedelta(days=1))
    gone = missing(json.loads(POSTED.read_text()), day)
    if not gone:
        print(f"{day}: all expected posts went out")
        return 0
    for slot, platform in gone:
        print(f"MISSED: {day} {slot} post on {platform}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
