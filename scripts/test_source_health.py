#!/usr/bin/env python3
"""Tests for the source-health checks in fetch_events.py.

    python3 scripts/test_source_health.py

Stdlib only and no network, like everything else the nightly run depends on.
Exits non-zero on the first failing assertion set, so CI could run it, but it
is hand-run today.

Covers the two checks that decide whether the nightly job goes red:

  check_source_health()  -- did a source's YIELD collapse against its rolling
                            baseline (see _source_baseline for why a median
                            and not the previous run)
  report_parse_health()  -- did a source's PAGES stop parsing, which a yield
                            cannot see

Both exist because an aggregate number is blind to a component failing, and
both have already been fooled once: COLLAPSE_GUARD_RATIO watched the total
while all six Prekindle pages 404'd, and the previous-run comparison turned a
Sunday morning into a red build.
"""

import json
import pathlib
import re
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_events as F                                        # noqa: E402

FAILURES = []
_real_http_text = F.http_text


def check(label, got, want):
    if got == want:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}\n          got:  {got!r}\n          want: {want!r}")
        FAILURES.append(label)


def reset():
    """Fresh counts file and no carried-over parse faults."""
    if F.SOURCE_COUNTS_FILE.exists():
        F.SOURCE_COUNTS_FILE.unlink()
    F._SOURCE_FAULTS.clear()
    F._SUB_YIELDS.clear()
    F._BLOCKED.clear()


def run(**counts):
    return F.check_source_health(dict(counts))


# --------------------------------------------------------------- yield checks
def test_sunday_false_alarm():
    """The 2026-09-13 red build: Saturday's peak is not a baseline.

    dallasites101 publishes a fixed ~30-item rolling window, so seven of its
    eleven rows on Saturday 2026-09-12 were that same Saturday's markets.
    Sunday dropped all seven as past-dated and yielded 4.
    """
    print("the 2026-09-13 Sunday false alarm")
    reset()
    for n in [8, 6, 5, 11, 11, 11]:            # a real week, Saturday peaks
        run(dallasites101=n, ticketmaster=500)
    check("Sunday's 11 -> 4 does not alarm", run(dallasites101=4, ticketmaster=538), [])
    check("the old previous-run rule provably would have",
          11 >= 10 and 4 < 11 * 0.5, True)

    print("worst case: history is nothing but Saturday peaks")
    reset()
    for _ in range(F.SOURCE_HISTORY_RUNS):
        run(dallasites101=11)
    check("11 -> 4 still quiet, on the raised floor alone",
          run(dallasites101=4), [])
    check("but 11 -> 0 still alarms", len(run(dallasites101=0)), 1)


def test_zero_rule():
    print("a source going dark")
    reset()
    for n in [11, 8, 11, 9]:
        run(dallasites101=n)
    check("zero alarms", len(run(dallasites101=0)), 1)
    check("and KEEPS alarming on run 2 (the self-silencing bug)",
          len(run(dallasites101=0)), 1)
    check("and on run 3", len(run(dallasites101=0)), 1)
    check("the old rule went silent on run 2", 0 >= F.SOURCE_ZERO_FLOOR, False)

    print("the founding 2026-09-11 Prekindle incident")
    reset()
    for n in [68, 63, 70, 65, 63]:
        run(prekindle=n, ticketmaster=538)
    # All six Prekindle pages 404'd; the TOTAL stayed at 97% of the previous
    # night, so COLLAPSE_GUARD_RATIO saw nothing.
    check("prekindle -> 0 alarms", len(run(prekindle=0, ticketmaster=538)), 1)


def test_drop_rule():
    print("partial drops")
    reset()
    for n in [538, 520, 545, 530]:
        run(ticketmaster=n)
    check("a big source halving alarms", len(run(ticketmaster=120)), 1)

    reset()
    for n in [1, 0, 1, 1]:
        run(seated=n)
    check("seated at 0-1 never alarms (below the zero floor)", run(seated=0), [])


def test_bookkeeping():
    print("history bookkeeping")
    reset()
    F.SOURCE_COUNTS_FILE.write_text(json.dumps({
        "date": "2026-09-13",
        "counts": {"dallasites101": 4, "ticketmaster": 538},
        "alarms": ["dallasites101: 11 -> 4 (below 50% of the previous run)"],
    }, indent=1) + "\n")
    hist = F._load_source_history()
    check("the pre-history file shape migrates to one entry", len(hist), 1)
    check("its counts survive", hist[0]["counts"]["dallasites101"], 4)
    check("first run after migrating is clean",
          run(dallasites101=8, ticketmaster=540), [])
    check("history now holds 2 runs",
          len(json.loads(F.SOURCE_COUNTS_FILE.read_text())["history"]), 2)

    reset()
    for _ in range(F.SOURCE_HISTORY_RUNS * 2):
        run(ticketmaster=500)
    check(f"history caps at SOURCE_HISTORY_RUNS ({F.SOURCE_HISTORY_RUNS})",
          len(json.loads(F.SOURCE_COUNTS_FILE.read_text())["history"]),
          F.SOURCE_HISTORY_RUNS)
    check("a new source never alarms on its first run",
          run(ticketmaster=500, brandnew=0), [])

    reset()
    F.SOURCE_COUNTS_FILE.write_text("{ this is not json")
    check("a corrupt file degrades to an empty history", F._load_source_history(), [])
    check("and the run still completes", run(ticketmaster=500), [])


# ---------------------------------------------------------- parse-rate checks
def _rss(n):
    items = "".join(f"<item><link>https://www.dallasites101.com/event/e{i}/</link></item>"
                    for i in range(n))
    return f"<rss><channel>{items}</channel></rss>"


def _page(name, date, city="Dallas", region="TX", jsonld=True, good_json=True,
          typ="Event"):
    if not jsonld:                      # what a redesign looks like
        return "<html><body>no structured data here</body></html>"
    body = json.dumps({
        "@type": typ, "name": name, "startDate": f"{date}T19:00:00",
        "location": {"name": "Test Venue",
                     "address": {"addressLocality": city, "addressRegion": region}},
        "url": "https://www.dallasites101.com/event/x/",
    })
    if not good_json:
        body = body[:-5]                # truncated, json.loads raises
    return ('<html><script type="application/ld+json">' + body + "</script>"
            '<script>var time = "7:00 PM to 10:00 PM";</script></html>')


def _fetch_with(pages):
    """Run fetch_dallasites101 against a fixture, with no network and no sleep."""
    rss = _rss(len(pages))
    urls = [f"https://www.dallasites101.com/event/e{i}/" for i in range(len(pages))]
    served = dict(zip(urls, pages))

    def fake(url, *a, **k):
        if url == F.DALLASITES101_RSS:
            return rss
        return served[url]

    real_sleep = F.time.sleep
    F.http_text, F.time.sleep = fake, lambda *_: None
    try:
        start = datetime(2026, 9, 13)
        return F.fetch_dallasites101(start, datetime(2026, 10, 13))
    finally:
        F.http_text, F.time.sleep = _real_http_text, real_sleep


def test_parse_health():
    print("parse-failure rate (what a yield cannot see)")

    reset()
    rows = _fetch_with([_page(f"Show {i}", "2026-09-20") for i in range(10)])
    check("ten healthy pages -> ten rows", len(rows), 10)
    check("and no fault", F._SOURCE_FAULTS, [])

    print("  the real Sunday shape: pages parse, events are simply past")
    reset()
    rows = _fetch_with([_page(f"Sat {i}", "2026-09-12") for i in range(26)]
                       + [_page(f"Up {i}", "2026-09-20") for i in range(4)])
    check("only the 4 upcoming are kept", len(rows), 4)
    check("a past-dated event is a FILTER, not a fault", F._SOURCE_FAULTS, [])

    print("  the break a yield hides: template changed, nothing parses")
    reset()
    rows = _fetch_with([_page(f"Show {i}", "2026-09-20", jsonld=False)
                        for i in range(30)])
    check("no rows", len(rows), 0)
    check("and a fault IS raised", len(F._SOURCE_FAULTS), 1)
    print(f"        -> {F._SOURCE_FAULTS[0]}")
    check("it reaches the alarms that turn the job red",
          len(F.check_source_health({"dallasites101": 0})) >= 1, True)

    print("  a partial break still faults, while the yield looks plausible")
    reset()
    rows = _fetch_with([_page(f"Show {i}", "2026-09-20", jsonld=False)
                        for i in range(22)]
                       + [_page(f"Ok {i}", "2026-09-20") for i in range(8)])
    check("yield of 8 looks like an ordinary night", len(rows), 8)
    check("but the parse rate gives it away", len(F._SOURCE_FAULTS), 1)

    print("  malformed JSON and non-Event pages count as faults")
    reset()
    _fetch_with([_page(f"Show {i}", "2026-09-20", good_json=False) for i in range(6)])
    check("bad JSON faults", len(F._SOURCE_FAULTS), 1)
    reset()
    _fetch_with([_page(f"Show {i}", "2026-09-20", typ="Article") for i in range(6)])
    check("wrong @type faults", len(F._SOURCE_FAULTS), 1)

    print("  filters and small samples never fault")
    reset()
    rows = _fetch_with([_page(f"Show {i}", "2026-09-20", city="Austin")
                        for i in range(20)])
    check("off-area is a filter, not a fault", (len(rows), F._SOURCE_FAULTS), (0, []))
    reset()
    _fetch_with([_page(f"Show {i}", "2026-09-20", jsonld=False) for i in range(3)])
    check(f"under SOURCE_UNPARSED_MIN ({F.SOURCE_UNPARSED_MIN}) never faults",
          F._SOURCE_FAULTS, [])


# ------------------------------------------- the other scrapers (2026-10-02)
WINDOW = (datetime(2026, 10, 1), datetime(2026, 10, 31))


def _with_feeds(cfg, served, fn):
    """Run fetcher `fn` against a temp feeds.json and canned HTTP responses.
    A URL missing from `served` raises, which is what a failed fetch is."""
    real_feeds, real_sleep = F.FEEDS_FILE, F.time.sleep
    path = pathlib.Path(tempfile.mkdtemp()) / "feeds.json"
    path.write_text(json.dumps(cfg))

    def fake(url, *a, **k):
        if url not in served:
            raise OSError("HTTP Error 404: Not Found")
        return served[url]

    F.FEEDS_FILE, F.http_text, F.time.sleep = path, fake, lambda *_: None
    try:
        return fn(*WINDOW)
    finally:
        F.FEEDS_FILE, F.http_text, F.time.sleep = real_feeds, _real_http_text, real_sleep


CP_CITIES = ["Garland", "Cedar Hill", "Grapevine", "McKinney", "Frisco", "Lancaster"]


def _cp_feed(n, date="October 12, 2026", title="Story Time", moved=False):
    label = "When:" if moved else "Event date:"       # what a template change looks like
    item = ("<item><title>{t} {i}</title><link>https://x.test/{i}</link><description>"
            "<strong>{label}</strong> {d}<br><strong>Event Time:</strong> 10:00 AM"
            "<br><strong>Location:</strong> 100 Main St<br>Garland, TX 75040"
            "<strong>Description:</strong> fun</description></item>")
    return "<rss>" + "".join(item.format(t=title, i=i, label=label, d=date)
                             for i in range(n)) + "</rss>"


def _cp(feeds):
    cfg = {"civicplus_sites": [{"site": f"https://{c.replace(' ', '')}.test", "city": c}
                               for c in CP_CITIES],
           "civicplus_skip": ["council"]}
    served = {f"https://{c.replace(' ', '')}.test{F.CIVICPLUS_PATH}": body
              for c, body in zip(CP_CITIES, feeds) if body is not None}
    return _with_feeds(cfg, served, F.fetch_civicplus)


def test_civicplus_health():
    print("civicplus: per-city template faults, and the feeds as a whole")
    reset()
    rows = _cp([_cp_feed(8)] * 6)
    check("six healthy feeds -> rows, no fault", (len(rows), F._SOURCE_FAULTS), (48, []))
    reset()
    _cp([_cp_feed(8, date="September 1, 2026")] * 3 + [_cp_feed(8, title="City Council")] * 3)
    check("past and municipal items are filters", F._SOURCE_FAULTS, [])
    reset()
    rows = _cp([_cp_feed(8, moved=True)] + [_cp_feed(8)] * 5)
    check("one city's template moved -> 40 rows still look fine", len(rows), 40)
    check("but that city faults", [f.split(":")[0] for f in F._SOURCE_FAULTS],
          ["civicplus (Garland)"])
    print(f"        -> {F._SOURCE_FAULTS[0]}")
    reset()
    _cp([None] + [_cp_feed(8)] * 5)
    check("one city feed failing to fetch is a blip", F._SOURCE_FAULTS, [])
    reset()
    _cp([None] * 4 + [_cp_feed(8)] * 2)
    check("four of six failing faults", [f.split(":")[0] for f in F._SOURCE_FAULTS],
          ["civicplus"])


def _cp_item(title, dates, time="08:00 AM - 05:00 PM"):
    """One CivicPlus item. `dates` is "October 12, 2026" (single day) or a
    "start - end" range, which CivicPlus labels "Event dates:" (plural)."""
    label = "Event dates:" if " - " in dates else "Event date:"
    return (f"<item><title>{title}</title><link>https://x.test/{title}</link><description>"
            f"<strong>{label}</strong> {dates}<br><strong>Event Time:</strong> {time}"
            "<br><strong>Location:</strong> 100 Main St<br>Garland, TX 75040"
            "<strong>Description:</strong> fun</description></item>")


def test_civicplus_multiday():
    print("civicplus: multi-day runs ('Event dates: X - Y')")

    def one_city(*items):
        reset()
        return _cp(["<rss>" + "".join(items) + "</rss>"] + [_cp_feed(0)] * 5)

    rows = one_city(_cp_item("Kids Camp", "October 12, 2026 - October 16, 2026"))
    check("a 5-day camp is one row per day", [r["date"] for r in rows],
          ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16"])
    check("each says it is a run", rows[0]["description"].startswith("Runs Oct 12 – Oct 16."), True)
    check("and none of it is a fault", F._SOURCE_FAULTS, [])

    rows = one_city(_cp_item("Fair", "September 28, 2026 - October 3, 2026"))
    check("a run already under way lists only its in-window days",
          [r["date"] for r in rows], ["2026-10-01", "2026-10-02", "2026-10-03"])

    rows = one_city(*[_cp_item(f"Course {i}", "September 14, 2026 - March 12, 2027")
                      for i in range(6)])
    check(f"a run over {F.CP_MAX_RUN_DAYS} days is skipped as a FILTER",
          (len(rows), F._SOURCE_FAULTS), (0, []))

    rows = one_city(_cp_item("Musical", "October 8, 2026 - October 9, 2026",
                             time="12:00 AM - 11:59 PM"))
    check("a run's 12:00 AM - 11:59 PM placeholder becomes no time",
          {r["time"] for r in rows}, {"See details"})
    rows = one_city(_cp_item("Night Out", "October 6, 2026", time="12:00 AM - 11:59 PM"))
    check("so does a single day's", [r["time"] for r in rows], ["See details"])

    rows = one_city(*[_cp_item(f"Backwards {i}", "October 16, 2026 - October 12, 2026")
                      for i in range(6)])
    check("a range that ends before it starts is a fault", len(F._SOURCE_FAULTS), 1)


def test_civicplus_retry():
    """2026-11-12: four cities timed out back to back, a platform blip."""
    print("civicplus: a city that fails once is retried after the others")
    cfg = {"civicplus_sites": [{"site": f"https://{c.replace(' ', '')}.test", "city": c}
                               for c in CP_CITIES], "civicplus_skip": []}
    feed = _cp_feed(8)
    calls = {}

    def flaky(url, *a, **k):
        calls[url] = calls.get(url, 0) + 1
        if calls[url] == 1 and not url.startswith(("https://McKinney", "https://Frisco")):
            raise OSError("<urlopen error timed out>")
        return feed

    real_feeds, real_sleep = F.FEEDS_FILE, F.time.sleep
    path = pathlib.Path(tempfile.mkdtemp()) / "feeds.json"
    path.write_text(json.dumps(cfg))
    F.FEEDS_FILE, F.http_text, F.time.sleep = path, flaky, lambda *_: None
    try:
        reset()
        rows = F.fetch_civicplus(*WINDOW)
    finally:
        F.FEEDS_FILE, F.http_text, F.time.sleep = real_feeds, _real_http_text, real_sleep
    check("all six cities' rows arrive", len(rows), 48)
    check("each failing city was asked exactly twice",
          sorted(n for n in calls.values()), [1, 1, 2, 2, 2, 2])
    check("and nothing faults", F._SOURCE_FAULTS, [])

    reset()
    _cp([None] * 4 + [_cp_feed(8)] * 2)
    check("cities that fail twice name the real cause, not a template change",
          "did not answer" in F._SOURCE_FAULTS[0] and "template" not in F._SOURCE_FAULTS[0], True)
    print(f"        -> {F._SOURCE_FAULTS[0]}")


def test_civicplus_skip_locations():
    """Bedford: ~95% of its feed is senior-center classes at one address."""
    print("civicplus: per-city skip_locations drops a location, nothing else")

    def item(title, street):
        return (f"<item><title>{title}</title><link>https://x.test/{title}</link><description>"
                "<strong>Event date:</strong> October 12, 2026<br><strong>Event Time:</strong> 10:00 AM"
                f"<br><strong>Location:</strong> {street}<br>Bedford, TX 76022"
                "<strong>Description:</strong> x</description></item>")

    feed = "<rss>" + "".join([item(f"Euchre {i}", "3524 Central Drive") for i in range(5)]
                             + [item("Senior Billiards", "3524 Central Dr")]
                             + [item(f"Fall Sweep {i}", "2000 Forest Ridge Drive") for i in range(3)]) + "</rss>"
    cfg = {"civicplus_sites": [{"site": "https://bedford.test", "city": "Bedford",
                                "skip_locations": ["3524 central dr"]}],
           "civicplus_skip": []}
    reset()
    rows = _with_feeds(cfg, {f"https://bedford.test{F.CIVICPLUS_PATH}": feed}, F.fetch_civicplus)
    check("both spellings of the senior center are dropped; the rest stays",
          sorted(r["name"] for r in rows), [f"Fall Sweep {i}" for i in range(3)])
    check("and skipping is a filter, not a fault", F._SOURCE_FAULTS, [])
    cfg["civicplus_sites"][0].pop("skip_locations")
    reset()
    rows = _with_feeds(cfg, {f"https://bedford.test{F.CIVICPLUS_PATH}": feed}, F.fetch_civicplus)
    check("without the setting nothing is dropped", len(rows), 9)


def _pk_page(n, date="2026-10-12T20:00:00", jsonld=True):
    if not jsonld:
        return "<html>redesigned</html>"
    evs = [{"name": f"Band {i}", "url": "https://p.test/e", **({"startDate": date} if date else {})}
           for i in range(n)]
    return '<script type="application/ld+json">' + json.dumps(evs) + "</script>"


def _pk(pages):
    cfg = {"prekindle_pages": [{"slug": f"v{i}", "venue": f"Venue {i}", "area": f"Venue {i}, Dallas"}
                               for i in range(len(pages))]}
    served = {f"https://www.prekindle.com/events/v{i}": p for i, p in enumerate(pages)
              if p is not None}
    return _with_feeds(cfg, served, F.fetch_prekindle)


def test_prekindle_health():
    print("prekindle: venue pages and the events listed on them")
    reset()
    rows = _pk([_pk_page(5)] * 6)
    check("healthy -> 30 rows, no fault", (len(rows), F._SOURCE_FAULTS), (30, []))
    reset()
    _pk([_pk_page(5, date="2026-09-01T20:00:00")] * 6)
    check("past events are a filter", F._SOURCE_FAULTS, [])
    reset()
    _pk([_pk_page(5, jsonld=False)] * 4 + [_pk_page(5)] * 2)
    check("pages without JSON-LD fault", F._SOURCE_FAULTS[0].startswith(
        "prekindle: 4 of 6 venue pages"), True)
    reset()
    rows = _pk([_pk_page(5, date=None)] * 6)
    check("events that lost startDate fault", (len(rows), len(F._SOURCE_FAULTS)), (0, 1))
    print(f"        -> {F._SOURCE_FAULTS[0]}")


def test_prekindle_per_venue_yield():
    """Three Links and Sundown went to 0 in Oct 2026 while the other venues
    kept the prekindle total up; nothing alarmed until per-venue yields."""
    print("prekindle: each venue's yield has its own baseline")

    def night(pages):
        F._SUB_YIELDS.clear(); F._SOURCE_FAULTS.clear()
        rows = _pk(pages)
        counts = {"prekindle": len(rows)}
        counts.update(F._SUB_YIELDS)
        return counts, F.check_source_health(counts)

    reset()
    for _ in range(3):
        counts, alarms = night([_pk_page(5)] * 6)
    check("healthy nights: one key per venue, no alarm",
          (len([k for k in counts if k.startswith("prekindle (")]), alarms), (6, []))
    counts, alarms = night([_pk_page(5)] * 5 + [_pk_page(0)])
    check("one venue going empty alarms by name while the total (30 -> 25) does not",
          [a.split(":")[0] for a in alarms], ["prekindle (Venue 5)"])
    counts, alarms = night([_pk_page(5)] * 5 + [None])
    check("a venue page that fails to fetch reads 0 and alarms too",
          (counts["prekindle (Venue 5)"], [a.split(":")[0] for a in alarms]),
          (0, ["prekindle (Venue 5)"]))


def _club_page(n, when="October 10, 2026 10:00 PM", city="Dallas", name=True):
    """The Webflow/microdata template CTRL Room and Candleroom share."""
    ev = lambda i: (
        '<div itemtype="https://schema.org/Event" itemscope="">'
        '<a href="https://tix.test/e%d" itemprop="offers" itemscope="">'
        '<meta itemprop="url" content="https://tix.test/e%d"/></a>'
        '<img itemprop="image" src="https://img.test/%d.png"/>'
        '<p class="event-date"><time itemprop="startDate" data-raw="x">%s</time></p>'
        % (i, i, i, when)
        + ('<p itemprop="name" class="event-name">DJ &amp; Friends %d</p>' % i if name else "")
        + '<div itemprop="location" itemscope><meta itemprop="name" content="Club Dallas" />'
        '<meta itemprop="addressLocality" content="%s" />'
        '<meta itemprop="addressRegion" content="TX" /></div>'
        '<meta itemprop="typicalAgeRange" content="18-" />'
        '<div itemprop="organizer" itemscope><meta itemprop="name" content="Club Dallas" />'
        '<link itemprop="url" href="https://club.test/" /></div>'
        '<meta itemprop="description" content="Party event" /></div>' % city)
    return "<html>" + "".join(ev(i) for i in range(n)) + "</html>"


def _club(page):
    served = {} if page is None else {"https://club.test/": page}
    return _with_feeds({"club_pages": [{"url": "https://club.test/", "venue": "Club"}]},
                       served, F.fetch_club_pages)


def test_club_pages():
    print("club pages: Event microdata on a club's own listing")
    reset(); F._SUB_YIELDS.clear()
    rows = _club(_club_page(6))
    r = rows[0] if rows else {}
    check("healthy: every block is a row, no fault", (len(rows), F._SOURCE_FAULTS), (6, []))
    check("date and time come from the <time> element's visible text",
          (r.get("date"), r.get("time")), ("2026-10-10", "10:00 PM"))
    check("config venue names the place; title is unescaped; nightlife",
          (r.get("area"), r.get("name"), r.get("category")),
          ("Club, Dallas", "DJ & Friends 0", "nightlife"))
    check("placeholder description dropped, age kept; ticket link and organizer carried",
          (r.get("description"), r.get("url"), r.get("organizer")),
          ("Ages 18+.", "https://tix.test/e0", {"name": "Club", "url": "https://club.test/"}))
    check("per-club yield recorded", F._SUB_YIELDS.get("club_pages (Club)"), 6)
    reset()
    rows = _with_feeds({"club_pages": [{"url": "https://club.test/", "venue": "Club",
                                        "ignore_age": True}]},
                       {"https://club.test/": _club_page(2)}, F.fetch_club_pages)
    check("ignore_age: the markup's 18+ default is not published",
          [bool(r.get("description")) for r in rows], [False, False])
    reset()
    rows = _with_feeds({"club_pages": [{"url": "https://club.test/", "venue": "Club",
                                        "ignore_age": True, "age": 21,
                                        "age_skip_titles": ["friends 1"]}]},
                       {"https://club.test/": _club_page(2)}, F.fetch_club_pages)
    check("age: the hand-set age is published, except for age_skip_titles",
          [r.get("description") or None for r in rows], ["Ages 21+.", None])
    reset()
    rows = _club(_club_page(6, when="2026-10-10 22:00"))
    check("a start the parser cannot read is a fault and alarms",
          (len(rows), len(F._SOURCE_FAULTS)), (0, 1))
    reset()
    rows = _club(_club_page(6, name=False))
    check("blocks with no name alarm too", (len(rows), len(F._SOURCE_FAULTS)), (0, 1))
    reset()
    rows = _club(_club_page(6, city="Austin"))
    check("off-area is a filter, not a fault", (len(rows), F._SOURCE_FAULTS), (0, []))
    reset()
    rows = _club(_club_page(6, when="January 10, 2027 10:00 PM"))
    check("beyond the window is a filter, not a fault", (len(rows), F._SOURCE_FAULTS), (0, []))
    reset(); F._SUB_YIELDS.clear()
    rows = _club(None)
    check("a page that fails to fetch still records a 0 for its club",
          (rows, F._SUB_YIELDS.get("club_pages (Club)")), ([], 0))


def _singles_page(n, date="2026-10-04T16:00:00-06:00", city="Dallas"):
    org = '<script type="application/ld+json">{"@type": "Organization", "name": "x"}</script>'
    ev = lambda i: json.dumps({
        "@type": "Event", "name": f"Speed Dating {i}",
        **({"startDate": date} if date else {}),
        "location": {"name": "Bar", "address": {"addressLocality": city, "addressRegion": "TX"}}})
    return org + "".join(f'<script type="application/ld+json">{ev(i)}</script>' for i in range(n))


def _singles(page):
    return _with_feeds({"singles_pages": [{"url": "https://s.test/", "source": "S"}]},
                       {"https://s.test/": page}, F.fetch_singles_pages)


def test_singles_health():
    print("singles: the Event objects on one page")
    reset()
    rows = _singles(_singles_page(6))
    check("healthy, and the Organization block is not counted",
          (len(rows), F._SOURCE_FAULTS), (6, []))
    reset()
    rows = _singles(_singles_page(6, date="2026-10-4T16:00:00-06:00"))
    check("the 2026-10-02 unpadded date parses", [r["date"] for r in rows][:1], ["2026-10-04"])
    reset()
    _singles(_singles_page(6, city="Austin"))
    check("off-area is a filter", F._SOURCE_FAULTS, [])
    reset()
    _singles(_singles_page(6, date="soon"))
    check("unparseable startDate faults", len(F._SOURCE_FAULTS), 1)


def _ics(n, dtstart="DTSTART:20261012T190000", summary=True):
    ev = ("BEGIN:VEVENT\r\n" + (dtstart + "\r\n" if dtstart else "")
          + ("SUMMARY:Show\r\n" if summary else "") + "END:VEVENT\r\n")
    return "BEGIN:VCALENDAR\r\n" + ev * n + "END:VCALENDAR\r\n"


def _ics_run(body):
    return _with_feeds({"ics_feeds": [{"url": "https://c.test/x.ics", "area": "Dallas"}]},
                       {"https://c.test/x.ics": body}, F.fetch_ics_feeds)


def test_ics_health():
    print("ics_feeds: VEVENTs per feed")
    reset()
    check("healthy -> rows, no fault", (len(_ics_run(_ics(6))), F._SOURCE_FAULTS), (6, []))
    reset()
    _ics_run(_ics(6, dtstart="DTSTART:20250101T190000"))
    check("out of window is a filter", F._SOURCE_FAULTS, [])
    reset()
    _ics_run(_ics(6, dtstart=None))
    check("no DTSTART faults", [f.split(":")[0] for f in F._SOURCE_FAULTS], ["ics_feeds (c.test)"])
    reset()
    _ics_run(_ics(6, summary=False))
    check("no SUMMARY faults", len(F._SOURCE_FAULTS), 1)


def test_ics_cache_bust():
    """whatsupfortworth.com's proxy cache kept serving a month-old export.
    cache_bust must change only the URL fetched, never the yield key."""
    print("ics_feeds: cache_bust fetches a per-day URL")
    day = WINDOW[0].strftime("%Y%m%d")
    cfg = {"ics_feeds": [{"url": "https://a.test/events/?ical=1", "area": "Fort Worth",
                          "cache_bust": True},
                         {"url": "https://b.test/y.ics", "area": "Denton", "cache_bust": True}]}
    served = {f"https://a.test/events/?ical=1&ldd={day}": _ics(4),
              f"https://b.test/y.ics?ldd={day}": _ics(3)}
    F._SUB_YIELDS.clear()
    F._SOURCE_FAULTS.clear()
    rows = _with_feeds(cfg, served, F.fetch_ics_feeds)
    check("both busted URLs fetched", len(rows), 7)
    check("yield keys keep the bare host", sorted(F._SUB_YIELDS),
          ["ics_feeds (a.test)", "ics_feeds (b.test)"])
    cfg["ics_feeds"][1].pop("cache_bust")
    F._SUB_YIELDS.clear()
    rows = _with_feeds(cfg, {**served, "https://b.test/y.ics": _ics(3)}, F.fetch_ics_feeds)
    check("a feed without it fetches the plain URL", len(rows), 7)


def test_ics_timeout_and_short_body():
    print("ics_feeds: per-feed timeout, and a short non-calendar body is logged whole")
    seen = []
    real = F.http_text

    def spy(url, timeout=30):
        seen.append(timeout)
        return "<html><head><link rel=\"icon\" href=\"data:,\"></head></html>"

    cfg = {"ics_feeds": [{"url": "https://slow.test/x.ics", "timeout": 120},
                         {"url": "https://fast.test/y.ics"}]}
    real_feeds = F.FEEDS_FILE
    path = pathlib.Path(tempfile.mkdtemp()) / "feeds.json"
    path.write_text(json.dumps(cfg))
    import io, contextlib
    buf = io.StringIO()
    F.FEEDS_FILE, F.http_text = path, spy
    try:
        reset()
        with contextlib.redirect_stdout(buf):
            F.fetch_ics_feeds(*WINDOW)
    finally:
        F.FEEDS_FILE, F.http_text = real_feeds, real
    check("timeout from feeds.json reaches http_text, default otherwise", seen, [120, 30])
    check("the whole short page is in the log (as a BLOCKED line)",
          '<html><head><link rel="icon" href="data:,"></head></html>' in buf.getvalue()
          and "BLOCKED" in buf.getvalue(), True)


def test_ics_per_feed_yield():
    """The blind spot two feeds created: UNT kept the ics_feeds TOTAL up, so
    What's Up Fort Worth could go dark without the total ever reaching zero."""
    print("ics_feeds: each feed's yield has its own baseline")
    cfg = {"ics_feeds": [{"url": "https://a.test/x.ics", "area": "Fort Worth"},
                         {"url": "https://b.test/y.ics", "area": "Denton"}]}

    def night(served):
        F._SUB_YIELDS.clear()
        F._SOURCE_FAULTS.clear()
        rows = _with_feeds(cfg, served, F.fetch_ics_feeds)
        counts = {"ics_feeds": len(rows)}
        counts.update(F._SUB_YIELDS)            # exactly what main() does
        return counts, F.check_source_health(counts)

    reset()
    both = {"https://a.test/x.ics": _ics(25), "https://b.test/y.ics": _ics(30)}
    for _ in range(3):
        counts, alarms = night(both)
    check("healthy nights record the total and each feed",
          counts, {"ics_feeds": 55, "ics_feeds (a.test)": 25, "ics_feeds (b.test)": 30})
    check("and raise nothing", alarms, [])

    counts, alarms = night({"https://b.test/y.ics": _ics(30)})
    check("a feed that never answers records 0, not a missing key",
          counts.get("ics_feeds (a.test)"), 0)
    check("the dead feed alarms", [a.split(":")[0] for a in alarms], ["ics_feeds (a.test)"])
    print(f"        -> {alarms[0]}")
    check("while the total (55 -> 30) does not", any(a.startswith("ics_feeds:") for a in alarms),
          False)

    counts, alarms = night({"https://b.test/y.ics": _ics(30)})
    check("and it stays red the next night", [a.split(":")[0] for a in alarms],
          ["ics_feeds (a.test)"])


def test_ics_blocked_carry_forward():
    """whatsupfortworth.com answering the runner with a bot-challenge page:
    carry last night's rows, note it, alarm only if it persists."""
    print("ics_feeds: a host that answers with a challenge page instead of the feed")
    challenge = '<html><head><link rel="icon" href="data:,"></head></html>'
    cfg = {"ics_feeds": [{"url": "https://a.test/x.ics", "area": "Fort Worth"},
                         {"url": "https://b.test/y.ics", "area": "Denton"}]}
    last_night = ([{"name": f"Show {i}", "area": "Fort Worth", "date": "2026-10-12",
                    "time": "7:00 PM", "url": f"https://a.test/e/{i}"} for i in range(25)]
                  + [{"name": "Gone", "area": "Fort Worth", "date": "2026-09-30",
                      "time": "7:00 PM", "url": "https://a.test/e/old"},
                     {"name": "Other", "area": "Dallas", "date": "2026-10-12",
                      "time": "7:00 PM", "url": "https://elsewhere.test/1"}])
    real_out = F.OUT_FILE
    F.OUT_FILE = pathlib.Path(tempfile.mkdtemp()) / "live-events.json"
    F.OUT_FILE.write_text(json.dumps(last_night))

    def night(a_body):
        F._SUB_YIELDS.clear(); F._SOURCE_FAULTS.clear(); F._BLOCKED.clear()
        served = {"https://b.test/y.ics": _ics(30)}
        if a_body is not None:
            served["https://a.test/x.ics"] = a_body
        rows = _with_feeds(cfg, served, F.fetch_ics_feeds)
        counts = {"ics_feeds": len(rows)}
        counts.update(F._SUB_YIELDS)
        return rows, counts, F.check_source_health(counts)

    try:
        reset()
        for _ in range(3):
            night(_ics(25))
        rows, counts, alarms = night(challenge)
        carried = [r for r in rows if "a.test" in r["url"]]
        check("blocked: last night's in-window rows on that host are carried",
              sorted(r["name"] for r in carried), sorted(f"Show {i}" for i in range(25)))
        check("past rows and other hosts' rows are not", any(r["name"] in ("Gone", "Other")
                                                           for r in rows), False)
        check("the feed's own yield still reads 0", counts["ics_feeds (a.test)"], 0)
        check("and it is a note, not an alarm", alarms, [])
        hist = json.loads(F.SOURCE_COUNTS_FILE.read_text())["history"][-1]
        check("the blocked 0 stays out of the baseline history",
              ("ics_feeds (a.test)" in hist["counts"], hist.get("blocked")),
              (False, ["ics_feeds (a.test)"]))

        rows, counts, alarms = night(challenge)
        check("second blocked run in a row: still a note", alarms, [])
        rows, counts, alarms = night(challenge)
        check(f"run {F.BLOCKED_ALARM_RUNS} in a row alarms", [a.split(":")[0] for a in alarms],
              ["ics_feeds (a.test)"])
        print(f"        -> {alarms[0]}")
        rows, _, _ = night(challenge)
        check(f"run {F.BLOCKED_CARRY_RUNS} still carries", len([r for r in rows if "a.test" in r["url"]]), 25)
        rows, _, alarms = night(challenge)
        check(f"after {F.BLOCKED_CARRY_RUNS} runs it stops carrying (no stale listings)",
              len([r for r in rows if "a.test" in r["url"]]), 0)

        rows, counts, alarms = night(_ics(25))
        check("the feed coming back clears it", (counts["ics_feeds (a.test)"], alarms), (25, []))

        reset()
        for _ in range(3):
            night(_ics(25))
        rows, counts, alarms = night(None)
        check("a fetch that FAILS (timeout, 404) is not a block: it still alarms",
              ([a.split(":")[0] for a in alarms], "ics_feeds (a.test)" in F._BLOCKED),
              (["ics_feeds (a.test)"], False))
    finally:
        F.OUT_FILE = real_out


def test_ics_rate_limit_pause():
    print("ics: a rate limit waits out the host's rebuild, a blip does not")
    import email.message
    import urllib.error

    def http_err(code, retry_after=None):
        h = email.message.Message()
        if retry_after is not None:
            h["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://r.test/c.ics", code, "x", h, None)

    check("429 with no header waits ICS_RATE_LIMIT_PAUSE",
          F._ics_pause(http_err(429)), F.ICS_RATE_LIMIT_PAUSE)
    check("503 is treated the same", F._ics_pause(http_err(503)), F.ICS_RATE_LIMIT_PAUSE)
    check("a Retry-After above the floor is honoured",
          F._ics_pause(http_err(429, "70")), 70)
    check("a Retry-After below the floor never shortens it",
          F._ics_pause(http_err(429, "5")), F.ICS_RATE_LIMIT_PAUSE)
    check("a huge Retry-After is capped",
          F._ics_pause(http_err(429, "86400")), F.ICS_PAUSE_MAX)
    check("an HTTP-date Retry-After is ignored, not a crash",
          F._ics_pause(http_err(429, "Wed, 21 Oct 2026 07:28:00 GMT")), F.ICS_RATE_LIMIT_PAUSE)
    check("a 404 keeps the short pause", F._ics_pause(http_err(404)), F.ICS_RETRY_PAUSE)
    check("a timeout keeps the short pause", F._ics_pause(OSError("timed out")), F.ICS_RETRY_PAUSE)

    # End to end: UNT's 2026-11-27 pattern -- three 429s in a row -- must wait
    # between attempts by the long pause, and a feed that recovers on attempt 2
    # must have waited once.
    feeds = {"ics_feeds": [{"url": "https://r.test/c.ics", "category": "music",
                            "area": "Hall, Denton"}]}
    for label, fail_n, want in (("recovers on attempt 2", 1, [F.ICS_RATE_LIMIT_PAUSE]),
                                ("fails all three", 3, [F.ICS_RATE_LIMIT_PAUSE] * 2)):
        reset()
        calls, sleeps = [], []
        path = pathlib.Path(tempfile.mkdtemp()) / "feeds.json"
        path.write_text(json.dumps(feeds))

        def fake(url, *a, **k):
            calls.append(url)
            if len(calls) <= fail_n:
                raise http_err(429)
            return "BEGIN:VCALENDAR\nEND:VCALENDAR\n"

        real = (F.FEEDS_FILE, F.http_text, F.time.sleep)
        F.FEEDS_FILE, F.http_text, F.time.sleep = path, fake, sleeps.append
        try:
            F.fetch_ics_feeds(*WINDOW)
        finally:
            F.FEEDS_FILE, F.http_text, F.time.sleep = real[0], _real_http_text, real[2]
        check(f"UNT-style 429s, {label}: pauses between attempts", sleeps, want)


def _tribe_event(i, start="2026-10-10 19:00:00", title=None, city="Fort Worth", cost="",
                 cats=("Live Music",), all_day=False, venue=True):
    return {"title": title if title is not None else f"Show {i}", "start_date": start,
            "all_day": all_day, "cost": cost, "url": f"https://r.test/event/show-{i}/",
            "description": "<p>A &amp; B night</p>", "image": {"url": f"https://r.test/i{i}.jpg"},
            "categories": [{"name": c} for c in cats],
            "venue": ({"venue": "The Hall", "address": "1 Main St", "city": city, "zip": "76102"}
                      if venue else [])}


def _tribe(pages, cfg_extra=None):
    """Run fetch_tribe_rest() against canned pages: {page_no: body | Exception}."""
    cfg = {"tribe_rest": [{"url": "https://r.test/wp-json/tribe/events/v1/events",
                           "source": "R", "area": "Fort Worth", "category": "festival",
                           "fallback_url": "https://r.test/events/", **(cfg_extra or {})}]}
    path = pathlib.Path(tempfile.mkdtemp()) / "feeds.json"
    path.write_text(json.dumps(cfg))

    def fake(url, *a, **k):
        n = int(re.search(r"[?&]page=(\d+)", url).group(1))
        got = pages.get(n)
        if got is None or isinstance(got, Exception):
            raise got or OSError("HTTP Error 404: Not Found")
        return got if isinstance(got, str) else json.dumps(got)

    real = (F.FEEDS_FILE, F.http_text, F.time.sleep)
    F.FEEDS_FILE, F.http_text, F.time.sleep = path, fake, lambda *_: None
    F._SUB_YIELDS.clear(); F._SOURCE_FAULTS.clear(); F._BLOCKED.clear()
    try:
        return F.fetch_tribe_rest(*WINDOW)
    finally:
        F.FEEDS_FILE, F.http_text, F.time.sleep = real[0], _real_http_text, real[2]


def test_tribe_rest():
    print("tribe_rest: The Events Calendar's REST API")
    page = lambda evs, total_pages=1: {"events": evs, "total": len(evs), "total_pages": total_pages}
    K = "tribe_rest (r.test)"

    reset()
    rows = _tribe({1: page([_tribe_event(i) for i in range(3)], 2),
                   2: page([_tribe_event(i) for i in range(3, 5)], 2)})
    check("healthy: every page is read and every event is a row",
          (len(rows), F._SOURCE_FAULTS, F._SUB_YIELDS.get(K)), (5, [], 5))
    r = rows[0]
    check("fields: date, time, area, category, link, image, entity-decoded text",
          (r["date"], r["time"], r["area"], r["category"], r["url"], r["image"], r["description"]),
          ("2026-10-10", "7:00 PM", "The Hall, 1 Main St, Fort Worth, 76102", "music",
           "https://r.test/event/show-0/", "https://r.test/i0.jpg", "A & B night"))
    check("fresh rows mark the host", F._REST_FRESH, {"r.test"})

    check("cost: '' none, free 0, '$25' 25, '$20 - $40' 20, 'From $12.50' 12.5, words none",
          [F._rest_cost(x) for x in ("", "Free", "$25", "$20 - $40", "From $12.50", "Donation")],
          [None, 0, 25, 20, 12.5, None])
    rows = _tribe({1: page([_tribe_event(1, all_day=True, start="2026-10-10 00:00:00",
                                         title="Tea Around Town&#174; &amp; Co",
                                         cats=("Festivals &amp; Events",))])})
    check("all-day, entity title, 'Festivals & Events' maps to festival",
          (rows[0]["time"], rows[0]["name"], rows[0]["category"]),
          ("All day", "Tea Around Town® & Co", "festival"))
    rows = _tribe({1: page([_tribe_event(1, cats=("Unheard Of",))])})
    check("an unrecognised category falls back to the site's", rows[0]["category"], "festival")
    rows = _tribe({1: page([_tribe_event(1, city="Fort Worth Tx")])})
    check("'Fort Worth Tx' (a real typo on the site) is Fort Worth, not off-area",
          (len(rows), rows[0]["area"]), (1, "The Hall, 1 Main St, Fort Worth, 76102"))
    rows = _tribe({1: page([_tribe_event(1, venue=False)])})
    check("an event with no venue uses the site's area", rows[0]["area"], "Fort Worth")

    # Lost Oak: venue records are a bare name ("Burleson", "Boerne") with no
    # city, so `venues` supplies the area and anything unmapped is off-area.
    def bare(i, name, title=None):
        ev = _tribe_event(i, title=title)
        ev["venue"] = {"venue": name}
        return ev
    lost_oak = {"venues": {"Burleson": "Lost Oak Winery, 8101 County Road 802, Burleson"},
                "skip_titles": ["case sale", "closed"]}
    reset()
    rows = _tribe({1: page([bare(0, "Burleson"), bare(1, "Boerne"), bare(2, "burleson"),
                            bare(3, "Burleson", "Case Sale – FINAL DAY!"),
                            bare(4, "Burleson", "Closed Christmas Day")])}, lost_oak)
    check("venues: a mapped bare venue takes its area; unmapped (Boerne) is off-area;"
          " skip_titles drop; none of it is a fault",
          ([r["area"] for r in rows], F._SOURCE_FAULTS, F._SUB_YIELDS.get(K)),
          (["Lost Oak Winery, 8101 County Road 802, Burleson"] * 2, [], 2))
    rows = _tribe({1: page([bare(0, "Boerne")])})
    check("without `venues`, a city-less venue still passes as before",
          (len(rows), rows[0]["area"]), (1, "Boerne"))
    rows = _tribe({1: page([_tribe_event(0)])}, lost_oak)
    check("with `venues`, a venue that HAS a city is untouched",
          rows[0]["area"], "The Hall, 1 Main St, Fort Worth, 76102")

    reset()
    rows = _tribe({1: page([_tribe_event(0), _tribe_event(1, city="Austin"),
                            _tribe_event(2, start="2026-09-20 19:00:00"),
                            _tribe_event(3, start="2026-12-20 19:00:00"),
                            _tribe_event(4, title="CANCELLED: Show 4")])})
    check("off-area, before/after the window and canceled are filters, not faults",
          (len(rows), F._SOURCE_FAULTS), (1, []))

    reset()
    rows = _tribe({1: page([_tribe_event(i, title="") for i in range(6)])})
    check("events with no title are faults and alarm", (len(rows), len(F._SOURCE_FAULTS)), (0, 1))
    reset()
    rows = _tribe({1: page([_tribe_event(i, start="soon") for i in range(6)])})
    check("an unreadable start is a fault too", (len(rows), len(F._SOURCE_FAULTS)), (0, 1))

    reset()
    rows = _tribe({1: "{not json"})
    check("a body that is not JSON yields nothing and is not a challenge",
          (rows, F._BLOCKED, F._SUB_YIELDS.get(K)), ([], {}, 0))
    rows = _tribe({})
    check("page 1 failing (404) records a 0 and does not crash",
          (rows, F._SUB_YIELDS.get(K), F._BLOCKED), ([], 0, {}))
    rows = _tribe({1: page([_tribe_event(i) for i in range(3)], 2)})
    check("page 2 failing keeps page 1's rows", (len(rows), F._SUB_YIELDS.get(K)), (3, 3))
    check("max_pages bounds the walk",
          len(_tribe({1: page([_tribe_event(1)], 9), 2: page([_tribe_event(2)], 9),
                      3: page([_tribe_event(3)], 9)}, {"max_pages": 2})), 2)

    # The bot-challenge page: carried forward like a blocked ICS feed.
    print("\ntribe_rest: a host that answers with a challenge page instead of JSON")
    challenge = '<html><head><meta http-equiv="refresh" content="0;/.well-known/sgcaptcha/"></head></html>'
    last_night = [{"name": f"Show {i}", "area": "Fort Worth", "date": "2026-10-12",
                   "time": "7:00 PM", "url": f"https://r.test/event/show-{i}/"} for i in range(25)] + [
                  {"name": "Gone", "area": "Fort Worth", "date": "2026-09-30", "time": "7:00 PM",
                   "url": "https://r.test/event/old/"},
                  {"name": "Other", "area": "Dallas", "date": "2026-10-12", "time": "7:00 PM",
                   "url": "https://elsewhere.test/1"}]
    real_out = F.OUT_FILE
    F.OUT_FILE = pathlib.Path(tempfile.mkdtemp()) / "live-events.json"
    F.OUT_FILE.write_text(json.dumps(last_night))
    try:
        reset()
        for _ in range(3):
            rows = _tribe({1: page([_tribe_event(i) for i in range(25)])})
            F.check_source_health({"tribe_rest": len(rows), **F._SUB_YIELDS})
        rows = _tribe({1: challenge})
        counts = {"tribe_rest": len(rows), **F._SUB_YIELDS}
        alarms = F.check_source_health(counts)
        check("blocked: last night's in-window rows on that host are carried",
              sorted(r["name"] for r in rows), sorted(f"Show {i}" for i in range(25)))
        check("the host's own yield reads 0, and it is a note, not an alarm",
              (counts[K], alarms), (0, []))
        check("the host is not marked fresh", F._REST_FRESH, set())
    finally:
        F.OUT_FILE = real_out

    print("\ntribe_rest: _prefer_rest() drops only the STALE ICS rows")
    ics = [{"name": "A", "url": "https://r.test/event/a/"}, {"name": "B", "url": "https://x.test/b"}]
    srcs = [("tribe_rest", [{"name": "A2", "url": "https://r.test/event/a/"}]), ("ics_feeds", ics)]
    F._REST_FRESH.clear(); F._BLOCKED.clear()
    check("ICS answered normally: its rows are kept (REST wins dedupe by order)",
          _names(F._prefer_rest(srcs)), {"tribe_rest": ["A2"], "ics_feeds": ["A", "B"]})
    F._REST_FRESH.add("r.test"); F._BLOCKED["ics_feeds (r.test)"] = 1
    check("ICS blocked and REST fresh: that host's carried rows go, other hosts stay",
          _names(F._prefer_rest(srcs)), {"tribe_rest": ["A2"], "ics_feeds": ["B"]})
    F._REST_FRESH.clear()
    check("ICS blocked and REST NOT fresh: the carried rows are all there is",
          _names(F._prefer_rest(srcs)), {"tribe_rest": ["A2"], "ics_feeds": ["A", "B"]})
    F._BLOCKED.clear()


def _names(sources):
    return {n: [r["name"] for r in got] for n, got in sources}


def main():
    F.SOURCE_COUNTS_FILE = pathlib.Path(tempfile.mkdtemp()) / "source-counts.json"
    for t in (test_sunday_false_alarm, test_zero_rule, test_drop_rule,
              test_bookkeeping, test_parse_health, test_civicplus_health,
              test_civicplus_multiday, test_civicplus_retry, test_civicplus_skip_locations,
              test_prekindle_health, test_prekindle_per_venue_yield,
              test_singles_health, test_club_pages, test_ics_health,
              test_ics_cache_bust, test_ics_per_feed_yield,
              test_ics_timeout_and_short_body, test_ics_blocked_carry_forward,
              test_ics_rate_limit_pause, test_tribe_rest):
        t()
        print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
