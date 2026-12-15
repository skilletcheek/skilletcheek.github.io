#!/usr/bin/env python3
"""Tests for the ended-event rules in write_events() (fetch_events.py).

    python3 scripts/test_events.py

Stdlib only, no network. Everything is written into a temp directory standing
in for the repo root, so the real event/ pages are never touched.
"""

import pathlib
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_events as F                                        # noqa: E402

FAILURES = []
TODAY = datetime.now(timezone.utc)


def day(offset):
    return (TODAY + timedelta(days=offset)).strftime("%Y-%m-%d")


def check(label, got, want):
    if got == want:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}\n          got:  {got!r}\n          want: {want!r}")
        FAILURES.append(label)


def row(name, offset):
    return {"name": name, "date": day(offset), "time": "7:00 PM",
            "area": "Test Hall, Dallas", "url": "https://www.ticketmaster.com/tix",
            "category": "music", "source": "test", "cost": None}


def run(rows):
    """Publish `rows` as today's event pages; return {slug: html}."""
    F._EVENT_PAGES.clear()
    for r in rows:
        F._EVENT_PAGES.setdefault(F._event_slug(r), []).append(r)
    F._PAGE_CHANGED.clear()
    F.write_events()
    return {p.parent.name: p.read_text() for p in (F.ROOT / "event").glob("*/index.html")}


def publish(name, offsets):
    """Render a page as it looked while upcoming and register it."""
    rows = [row(name, o) for o in offsets]
    slug = F._event_slug(rows[0])
    F._write_page(f"event/{slug}", F._event_html(slug, rows))
    return slug, {"name": name, "last": rows[-1]["date"]}


def meta(rows):
    return F._event_meta_description(rows, "Test Hall, Dallas")


def test_descriptions():
    print("search descriptions are built from the listing")
    base = row("Story Time", 3)
    city = dict(base, cost=0, description="Rhymes, songs and movement for little ones. "
                "December 8, 2026 11:30 AM - 12:30 PM Lancaster, TX 75146 "
                "https://www.example.gov/Calendar.aspx?EID=1/2")
    d = meta([city])
    check("leads with day, time and place",
          d.startswith(f"{F._date_span([city])}, 7 PM at Test Hall, Dallas."), True)
    check("says free, keeps the words, drops the city-calendar trailer",
          (" Free. Rhymes, songs" in d, "75146" in d or "http" in d), (True, False))
    d = meta([dict(base, description="concert event via SeatGeek.")])
    check("filler is not quoted, price is not invented, no ticket promise",
          ("via SeatGeek" in d, "Free." in d, "ticket" in d), (False, False, False))
    d = meta([dict(base, description="11:00 a.m.; " + "A long evening of music. " * 20)])
    check("strips a leading time and stays snippet-sized",
          ("a.m.;" in d, len(d) <= 158, d.endswith("…")), (False, True, True))
    d = meta([dict(base, time="11:59 PM", description="Event Details")])
    check("a placeholder time and a bare label are left out",
          ("11:59" in d, "Event Details" in d), (False, False))
    d = meta([row("Run", 3), dict(row("Run", 4), time="2:00 PM")])
    check("a run with differing times gives the count, not a time",
          ("(2 dates)" in d, " PM" in d), (True, False))
    print()


def test_polish():
    print("times, cut-off descriptions and repeated dates")
    check("no leading zero", F._fmt_time("04:00 PM"), "4:00 PM")
    check("10 o'clock keeps its digits", F._fmt_time("10:00 AM"), "10:00 AM")
    check("one dash style", F._fmt_time("2:00 PM–04:00 PM"), "2:00 PM – 4:00 PM")
    first = "An evening of carols with the full choir and a visiting brass ensemble."
    check("cut at the last whole sentence",
          F._end_cleanly(first + " Vote for your favorite, voting closes Dec"), first)
    check("an abbreviation is not the end of a sentence",
          F._end_cleanly(first + " Screenings run Dec. 11-17 and tickets are"), first)
    check("no sentence worth keeping: end on a word, with an ellipsis",
          F._end_cleanly("A self-guided audio tour down bustling sidewalks and"),
          "A self-guided audio tour down bustling sidewalks…")
    check("text that already ends is untouched", F._end_cleanly(first), first)
    capped = (first + " " + "word " * 60)[:280]
    check("only applied to descriptions long enough to have been capped",
          (F._event_about([{"description": capped}]), F._event_about([{"description": "Doors at seven"}])),
          (first, "Doors at seven"))

    def dated(n, time="See details", url=lambda n: f"https://city.example/e{n}"):
        return {"date": f"2026-12-{n:02d}", "time": time, "cost": None, "url": url(n)}
    rows = [dated(n) for n in range(15, 25)]
    runs = F._date_runs(rows)
    check("ten consecutive untimed days are one line", [len(r) for r in runs], [10])
    check("and it says the span",
          "<strong>Daily, Dec 15 – Dec 24</strong>" in F._event_date_line(runs[0], rows[0]), True)
    check("two days are not a run", [len(r) for r in F._date_runs(rows[:2])], [1, 1])
    check("a gap breaks the run", [len(r) for r in F._date_runs(rows[:4] + rows[5:])], [4, 5])
    check("a different time breaks the run",
          [len(r) for r in F._date_runs(rows[:3] + [dated(18, "7:00 PM")])], [3, 1])
    tix = [dated(n, "8:00 PM", lambda n: f"https://www.ticketmaster.com/e{n}") for n in range(15, 20)]
    check("nights with their own ticket links stay separate", len(F._date_runs(tix)), 5)


def test_location_line_and_photo():
    e = {"name": "The Nutcracker", "area": "Bass Performance Hall, Fort Worth", "date": "2026-12-17",
         "time": "7:00 PM", "category": "arts", "cost": None, "description": "",
         "url": "https://example.com/n", "image": "https://example.com/n.jpg"}
    body = F._event_html("x", [e]).split("</head>", 1)[1]
    line = body.split("</h1>", 1)[1].split("</p>", 1)[0]
    assert line.count("Fort Worth") == 1, line
    assert 'class="ev-photo" src="https://example.com/n.jpg"' in body
    bare = F._event_html("x", [dict(e, image=None)]).split("</head>", 1)[1]
    assert "ev-photo" not in bare, "no listing art, no photo"
    print("  ok  location line and photo")


def main():
    test_descriptions()
    test_polish()
    test_location_line_and_photo()
    saved = (F.ROOT, F.EVENT_REGISTRY)
    F.ROOT = pathlib.Path(tempfile.mkdtemp())
    F.EVENT_REGISTRY = F.ROOT / "event" / "pages.json"
    try:
        links = publish("Link Check", [3])
        page = (F.ROOT / "event" / links[0] / "index.html").read_text()
        print("links to the homepage's filtered views")
        check("are nofollow", re.findall(r'<a\b[^>]*href="/\?[^>]*>', page)
              and all('rel="nofollow"' in a for a in re.findall(r'<a\b[^>]*href="/\?[^>]*>', page)),
              True)
        check("ordinary internal links are left alone",
              'href="/event/" rel="nofollow"' in page or 'href="/tonight/" rel="nofollow"' in page,
              False)
        (F.ROOT / "event" / links[0] / "index.html").unlink()
        (F.ROOT / "event" / links[0]).rmdir()
        print()

        past = publish("Past & Gone", [-9, -8])
        old = publish("Long Ago", [-(F.EVENT_GRACE_DAYS + 1)])
        dropped = publish("Cancelled Show", [6])
        before = (F.ROOT / "event" / dropped[0] / "index.html").read_text()
        F.EVENT_REGISTRY.write_text(F.json.dumps({"events": dict([past, old, dropped])}))
        live = [row(f"Upcoming {n}", 3) for n in range(3)]
        pages = run(live)

        print("a show whose last date has passed")
        h = pages.get(past[0], "")
        head, _, body = h.partition("</head>")
        check("is still published, past the old 7 days", bool(h), True)
        check("says the date has passed", "This date has passed." in body, True)
        check("description says so too", "the last date we listed was" in head, True)
        check("no longer offers tickets", ("TICKETS" in body, "tickets ↗" in body), (False, False))
        check("keeps the details link", "( EVENT DETAILS ↗ )" in body, True)
        check("points at this weekend, not the past day",
              ("/?date=" in body, 'href="/this-weekend/">( SEE' in body), (False, True))
        check("keeps the escaped name", "<h1>Past &amp; Gone</h1>" in body, True)
        check("is linked from /event/",
              f'/event/{past[0]}/' in (F.ROOT / "event" / "index.html").read_text(), True)

        print("\nthe rest of the lifecycle")
        check("past the grace period it is deleted", old[0] in pages, False)
        check("dropped from the feed with a date still ahead: left alone",
              pages.get(dropped[0]), before)
        again = run(live)
        check("a second run changes nothing", again.get(past[0]), h)
        back = run(live + [row("Past & Gone", 4)])
        check("a show that books again gets a normal page",
              ("This date has passed" in back[past[0]], "TICKETS" in back[past[0]]),
              (False, True))
    finally:
        F.ROOT, F.EVENT_REGISTRY = saved
    print(f"\n{len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
