#!/usr/bin/env python3
"""Tests for the ended-event rules in write_events() (fetch_events.py).

    python3 scripts/test_events.py

Stdlib only, no network. Everything is written into a temp directory standing
in for the repo root, so the real event/ pages are never touched.
"""

import pathlib
import re
import sys
from pathlib import Path
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_events as F                                        # noqa: E402

FAILURES = []
TODAY = F._now()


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


def test_dallas_today():
    day = lambda *a: F._now(datetime(*a, tzinfo=timezone.utc)).strftime("%Y-%m-%d")
    checks = [
        ("6:45 PM CST Saturday is still Saturday", day(2026, 12, 13, 0, 45), "2026-12-12"),
        ("11:59 PM CST is still today", day(2026, 12, 16, 5, 59), "2026-12-15"),
        ("midnight CST is the new day", day(2026, 12, 16, 6, 0), "2026-12-16"),
        ("8 PM CDT in summer is still today", day(2026, 7, 2, 1, 0), "2026-07-01"),
    ]
    for label, got, want in checks:
        assert got == want, f"{label}: {got} != {want}"
    src = open(F.__file__).read()
    assert src.count("datetime.now(timezone.utc)") == 1, "use _now() for today, not the UTC clock"


def test_event_actions():
    e = {"name": "Actions & Co", "date": "2030-06-01", "time": "8:00 PM",
         "area": "Kessler Theater, Dallas", "url": "https://example.com/x",
         "category": "music", "description": "", "cost": None}
    page = F._event_html("actions-co-kessler-theater", [e])
    assert f'data-save="{F._event_uid(e)}"' in page, "save button uses the app's uid"
    assert "data-ics=" in page and "BEGIN:VCALENDAR" in page
    ended = F._mark_ended(page, "2030-06-01")
    assert "data-save" not in ended and "data-ics" not in ended, "ended pages offer neither"
    assert '<p class="share-top">' in ended, "share links stay"


def test_stale_month():
    w = lambda date, text: F.season_warnings([{"name": "x", "date": date, "description": text}])
    assert w("2026-12-16", "Bins will be out through the end of September.")
    assert w("2026-12-16", "Open until November")
    assert not w("2026-12-16", "Lights are up through January")
    assert not w("2026-09-10", "Bins will be out through the end of September.")
    assert not w("2026-12-16", "Walk through the March of the Toys")


def test_blocked_one_night():
    """A dated block takes one wrong row and nothing else by that name."""
    def r(name, date, time, area):
        return {"name": name, "date": date, "time": time, "area": area, "url": "", "description": ""}
    game = "Allen Americans vs. Savannah Ghost Pirates"
    rows = [r(game, "2026-12-31", "6:20 PM", "Credit Union of Texas Event Center, Allen"),
            r("Allen Americans vs Savannah Ghost Pirates - NYE", "2026-12-31", "3:00 PM", "Credit Union of Texas Event Center, Allen"),
            r(game, "2027-02-06", "6:20 PM", "Credit Union of Texas Event Center, Allen"),
            r("Kevin Russell", "2026-12-16", "8:00 PM", "The Kessler Theater, Dallas"),
            r("Kevin Russell", "2027-03-01", "8:00 PM", "The Kessler Theater, Dallas"),
            r("Kevin Russell", "2026-12-16", "8:00 PM", "Poor David's Pub, Dallas")]
    kept = F.drop_misfiled(rows)
    assert kept == [rows[1], rows[2], rows[4], rows[5]], kept
    for t in ("LIBRARY closes early Dec. 31st - No Programs December 30th & 31st",
              "City Hall closing early for staff training"):
        assert F.is_not_event({"name": t}), t
    assert not F.is_not_event({"name": "Library closes out summer reading party"})
    print("  one-night blocks and early-closing notices")


def test_split_titles():
    """One show listed under two titles becomes one title, only at its venue."""
    r = lambda name, area: {"name": name, "area": area}
    out = [x["name"] for x in F.rename_split_shows([
        r("The Nutcracker", "Bass Performance Hall, Fort Worth"),
        r("Texas Ballet Theater: The Nutcracker", "Bass Performance Hall, Fort Worth"),
        r("The Nutcracker", "Coppell Arts Center, Coppell"),
        r("Matinee: Shrek Experience in Shared Reality", "Cosm Dallas, The Colony"),
        r("Matinee: Cabaret", "Theatre Three, Dallas")])]
    assert out == ["Texas Ballet Theater: The Nutcracker", "Texas Ballet Theater: The Nutcracker",
                   "The Nutcracker", "Shrek Experience in Shared Reality", "Matinee: Cabaret"], out
    u = F._undated_title
    assert u("Legacy of the Longhorn 12/23", "2026-12-23") == "Legacy of the Longhorn"
    assert u("Stockyards Championship Rodeo 1/2 Matinee", "2027-01-02") == "Stockyards Championship Rodeo"
    assert u("Legacy of the Longhorn 12/23", "2026-12-24") == "Legacy of the Longhorn 12/23", "not its date"
    assert u("Studio 54", "2026-05-04") == "Studio 54"
    assert u("12/23", "2026-12-23") == "12/23"
    saved = dict(F._EVENT_PAGES)
    try:
        F._EVENT_PAGES.clear()
        F._EVENT_PAGES["legacy-hall"] = [r("Legacy", "Hall, Dallas")]
        old = {"name": "Legacy 12/21", "last": "2026-12-21"}
        assert F._undated_slug("legacy-12-21-hall", old) == "legacy-hall"
        assert F._undated_slug("legacy-12-21-barn", old) is None, "another venue"
        assert F._undated_slug("legacy-hall-2", {"name": "Legacy", "last": "2026-12-21"}) is None
    finally:
        F._EVENT_PAGES.clear()
        F._EVENT_PAGES.update(saved)
    print("  split show titles")


def test_holidays():
    def r(name, date, city=True):
        out = {"name": name, "date": date, "area": "Somewhere, Lancaster",
               "url": "https://example.com/x"}
        if city:
            out["organizer"] = {"name": "City of Lancaster", "url": "https://lancaster-tx.com/"}
        return out
    kept = lambda rows: [x["name"] for x in F.holiday_rules(rows)]
    check("story time on Christmas", kept([r("Toddler Story Time", "2026-12-25")]), [])
    check("story time on Dec 23", kept([r("Toddler Story Time", "2026-12-23")]), ["Toddler Story Time"])
    check("holiday event on Christmas", kept([r("Christmas Lights Walk", "2026-12-25")]), ["Christmas Lights Walk"])
    check("first day hike", kept([r("First Day Hike", "2027-01-01")]), ["First Day Hike"])
    check("bare holiday name", kept([r("Christmas Day", "2026-12-25"), r("New Year's Day Holiday", "2027-01-01"),
                                     r("Christmas Eve (Observed)", "2026-12-24")]), [])
    check("ticketed show on Christmas", kept([r("Lincoln Jesser", "2026-12-25", False)]), ["Lincoln Jesser"])
    check("non-city bare name", kept([r("New Year's Eve", "2026-12-31", False)]), ["New Year's Eve"])
    run_ = F.holiday_rules([r("Forces at Play", f"2026-12-{d}", False) for d in (22, 23, 25, 26)])
    check("repeating listing flagged on the holiday only",
          [x["date"] for x in run_ if x.get("checkHours")], ["2026-12-25"])


def test_misfiled():
    def r(name, area, time, url="https://seatgeek.com/x"):
        return {"name": name, "area": area, "date": "2026-12-20", "time": time, "url": url}
    H = "Hyena's Comedy Nightclub - Dallas, Dallas"
    A = "Addison Improv, Addison"
    tw = "https://www.ticketweb.com/x"
    keep = lambda *rows: [x["name"] + " @ " + x["area"] for x in F.drop_misfiled(list(rows))]
    assert keep(r("Fiona Cauley", A, "7:30 PM", tw), r("Fiona Cauley", H, "7:30 PM")) == ["Fiona Cauley @ " + A]
    assert keep(r("Fresh Faces Fest", A, "7:00 PM", tw), r("Fresh Fest", H, "7:00 PM")) == ["Fresh Faces Fest @ " + A]
    assert len(keep(r("Coldplay 2", A, "7:00 PM", tw), r("Ehsan Ahmad", H, "7:00 PM"))) == 2, "same minute, different show"
    assert len(keep(r("Fiona Cauley", A, "7:30 PM", tw), r("Fiona Cauley", H, "9:30 PM"))) == 2, "different time"
    assert len(keep(r("Steve-O", H, "7:00 PM"))) == 1, "no twin"
    assert keep(r("Phenomenomaly at Meow Wolf", "Meow Wolf, Grapevine", "8:00 AM")) == []
    d = lambda date, text: F.season_warnings([{"name": "X", "date": date, "description": text}])
    assert d("2026-12-18", "This summer, we bring back") == {"X": "summer"}
    assert d("2026-07-18", "This summer, we bring back") == {}
    assert d("2026-12-18", "A winter show") == {}


def test_successor():
    saved = dict(F._EVENT_PAGES)
    def e(name, time="7:00 PM", area="American Airlines Center, Dallas"):
        return {"name": name, "category": "sports", "area": area, "date": "2099-01-02",
                "time": time, "cost": None, "description": None,
                "url": "https://example.com/t", "image": None}
    page = lambda r: '<script type="application/ld+json">' + F._jsonld([r]) + "</script>"
    try:
        F._EVENT_PAGES.clear()
        F._EVENT_PAGES["new"] = [e("Dallas Stars vs. Chicago Blackhawks")]
        old = page(e("Stars vs. Blackhawks"))
        assert F._successor_slug(old, "2099-01-01") == "new", "a reworded title"
        assert F._successor_slug(old, "2099-01-03") is None, "that date has passed"
        assert F._successor_slug(page(e("Stars vs. Blackhawks", "8:00 PM")), "2099-01-01") is None
        assert F._successor_slug(page(e("Pentatonix")), "2099-01-01") is None
        F._EVENT_PAGES["other"] = [e("Blackhawks Watch Party")]
        assert F._successor_slug(old, "2099-01-01") is None, "two candidates: don't guess"
    finally:
        F._EVENT_PAGES.clear()
        F._EVENT_PAGES.update(saved)


def test_runs():
    lo, hi = "2026-12-15", "2027-01-14"
    def days(rec, text, first, last):
        return F._run_days(rec, text, first, last, lo, hi)
    daily = "Recurring daily"
    print("which days a run is on")
    d = days(daily, "Lights, illuminated nightly from 5 to 11 p.m.", "2026-11-28", "2027-01-03")
    check("a nightly run is every day to its end", (d[0], d[-1], len(d)), ("2026-12-15", "2027-01-03", 20))
    d = days(daily, "A winter wonderland of ice sculptures.", "2026-11-13", "2027-01-03")
    check("a daily one that doesn't say nightly skips Christmas Day", "2026-12-25" in d, False)
    check("the description's weekday beats the daily label",
          days(daily, "Join us on Wednesdays, Nov. 18-Dec. 23 from 6 p.m.", "2026-11-18", "2026-12-23"),
          ["2026-12-16", "2026-12-23"])
    check("a weekly label gives its weekday",
          days("Recurring weekly on Tuesday", "A live podcast.", "2026-09-15", "2026-12-31"),
          ["2026-12-15", "2026-12-22", "2026-12-29"])
    check("closed Mondays is taken out",
          [x for x in days(daily, "An exhibit. Closed Mondays.", "2026-12-15", "2026-12-23")],
          ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20", "2026-12-22", "2026-12-23"])
    one = "Returns to the Winspear on Friday, December 11. For one night only."
    check("one night only, already past", days(daily, one, "2026-12-02", "2026-12-21"), [])
    check("one night only, still ahead",
          days(daily, one.replace("11", "19"), "2026-12-02", "2026-12-21"), ["2026-12-19"])
    check("a series of four is not daily",
          days(daily, "Hosting four themed Holiday High Tea experiences.", "2026-12-05", "2026-12-27"), None)
    d = days(daily, "More than two million pounds of ice, two-story slides, and holiday experiences.", "2026-11-13", "2027-01-03")
    check("a number in the sales copy is not a series", len(d), 19)
    check("no label, no guess", days("", "A circus.", "2026-12-10", "2027-01-03"), None)


def test_price_and_directions():
    print("price and directions on an event page")
    check("free", F._price_text({"cost": 0}), "Free")
    check("a feed price is a floor", F._price_text({"cost": 34.0}), "$34+")
    check("a small one is as is", F._price_text({"cost": 20.0}), "$20")
    check("cents survive", F._price_text({"cost": 4.99}), "$4.99")
    check("a typed price is exact", F._price_text({"cost": 50, "_exact": True}), "$50")
    check("unknown says nothing", F._price_text({"cost": None}), "")
    href = F._directions_href({}, "American Airlines Center", True, "", "Dallas")
    check("a venue gets a map search", href.endswith("American+Airlines+Center%2C+Dallas%2C+TX"), True)
    href = F._directions_href({"place": "TUPPS Brewery"}, "McKinney", False, "", "")
    check("so does a place read from the listing", href.endswith("TUPPS+Brewery%2C+McKinney%2C+TX"), True)
    check("a bare city gets none", F._directions_href({}, "McKinney", False, "", "McKinney"), None)


def main():
    test_dallas_today()
    test_misfiled()
    test_blocked_one_night()
    test_split_titles()
    test_holidays()
    test_event_actions()
    test_stale_month()
    test_successor()
    test_runs()
    test_price_and_directions()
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

        print("\na title that tries to close the script block")
        evil = 'Bad </script><script>alert(1)</script><!-- Show'
        r = {**row(evil, 3), "description": evil}
        shown = run([r])
        page = next(h for h in shown.values() if "Bad " in h)
        check("never reaches the page as markup",
              ("<script>alert" in page, "<!-- Show" in page), (False, False))
        blocks = F.re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, F.re.S)
        items = [F.json.loads(b) for b in blocks]
        check("and reads back unchanged from the JSON-LD",
              items[0]["itemListElement"][0]["item"]["name"], evil)
        crumbs = F._breadcrumb_jsonld([("Home", "/"), (evil, None)])
        check("breadcrumbs too", ("<" in crumbs, F.json.loads(crumbs)["itemListElement"][1]["name"]),
              (False, evil))
        src = (Path(F.__file__)).read_text()
        check("no template puts json.dumps() in a script tag",
              F.re.findall(r"<script[^>]*>\{json\.dumps", src), [])
    finally:
        F.ROOT, F.EVENT_REGISTRY = saved
    print(f"\n{len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
