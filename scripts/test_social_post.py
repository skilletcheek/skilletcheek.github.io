#!/usr/bin/env python3
"""Tests for the social poster's same-day rules (scripts/social_post.py).

    python3 scripts/test_social_post.py

No network. Needs Pillow, because social_post imports social_card -- the
same requirement as the workflow that runs it.

Covers the two rules that decide WHAT gets posted, both fixed 2026-11-04
after the same three picks went out twice a day on Nov 2, 3 and 4:

  _entries_before() / already_posted_today()  -- a slot excludes every OTHER
      slot already posted today, whatever order GitHub actually ran them in
  _outside_window()  -- a run that lands outside 7 AM-6 PM Dallas, or
      after the UTC date has rolled over, skips

and the caption rules added 2026-12-11: five hashtags at most, comedy labelled
as comedy, and a hook as the first line.
"""

import argparse
import json
import pathlib
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import social_post as SP                                        # noqa: E402

FAILURES = []


def _fixture_events():
    """Six events a day, Fri Dec 11 - Sun Dec 20 2026, each at its own venue.

    Never live-events.json: the nightly run drops past dates, so a test that
    picks from it on a fixed date starts failing days after it was written.
    """
    cats = ["music", "arts", "food", "sports", "family", "market"]
    words = ["Alder", "Birch", "Cedar", "Dogwood", "Elm", "Fir",
             "Ginkgo", "Hazel", "Ironwood", "Juniper"]
    return [{"name": f"{word} {cat.title()} Night",
             "date": f"2026-12-{11 + d}", "time": "7:00 PM",
             "area": f"{word} {cat.title()} Theater, Dallas",
             "category": cat, "cost": 0 if i < 3 else 20,
             "url": "https://example.com/"}
            for d, word in enumerate(words) for i, cat in enumerate(cats)]


EVENTS = _fixture_events()
TODAY = "2026-12-11"


def check(label, got, want):
    if got == want:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}\n          got:  {got!r}\n          want: {want!r}")
        FAILURES.append(label)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_out_of_order_slots():
    print("same-day exclusion does not assume slots run in order")
    # Nov 4 as it happened: afternoon (a late catch-up) logged first, then
    # morning built and re-picked the same three.
    log = {"2026-11-04": {"afternoon": {
        "picks": ["All Get Out", "Tea Around Town® Dallas", "Crochet Corner In-Person (Ages 13+)"],
        "venues": ["Club Dada"]}}}
    ex = SP.already_posted_today(log, "2026-11-04", "morning")
    check("morning sees the afternoon slot that already posted",
          ex, frozenset(SP.F._norm_name(n) for n in log["2026-11-04"]["afternoon"]["picks"]))
    check("and its venues count toward the repeat penalty",
          SP.recent_venues(log, "2026-11-04", "morning"), {"club dada"})

    check("a slot never excludes its own entry (retry after a partial post)",
          SP.already_posted_today(log, "2026-11-04", "afternoon"), frozenset())
    check("yesterday's picks are not a same-day exclusion",
          SP.already_posted_today(log, "2026-11-05", "morning"), frozenset())

    print("  the second slot of the day picks different events")
    events, today = EVENTS, TODAY
    first = SP.select_picks(events, today, set())
    names = [p["event"]["name"] for p in first]
    check(f"the first slot on {today} picks {SP.PICKS}", len(names), SP.PICKS)
    log = {today: {"afternoon": {"picks": names, "venues": [p["venue"] for p in first if p["venue"]]}}}
    second = SP.select_picks(events, today, SP.recent_venues(log, today, "morning"),
                             exclude_names=SP.already_posted_today(log, today, "morning"))
    check(f"morning after afternoon on {today} shares no picks with it",
          set(names) & {p["event"]["name"] for p in second}, set())


def test_dallas_date_guard():
    print("a run that lands after the UTC date rolls over skips")
    check("Nov 4 00:57 UTC (6:57 PM Nov 3 CST) building 'Nov 4' -> skip",
          SP._outside_window("2026-11-04", utc(2026, 11, 4, 0, 57)) is not None, True)
    check("Nov 4 16:43 UTC (10:43 AM CST) -> post",
          SP._outside_window("2026-11-04", utc(2026, 11, 4, 16, 43)), None)
    check("Nov 4 05:59 UTC (11:59 PM Nov 3 CST) -> skip",
          SP._outside_window("2026-11-04", utc(2026, 11, 4, 5, 59)) is not None, True)
    check("Nov 4 06:00 UTC (midnight CST) -> skip",
          SP._outside_window("2026-11-04", utc(2026, 11, 4, 6, 0)) is not None, True)
    check("CDT: Oct 15 22:30 UTC (5:30 PM CDT) -> post",
          SP._outside_window("2026-10-15", utc(2026, 10, 15, 22, 30)), None)
    check("CDT: Oct 15 23:30 UTC (6:30 PM CDT) -> skip",
          SP._outside_window("2026-10-15", utc(2026, 10, 15, 23, 30)) is not None, True)
    check("Dec 11 07:54 UTC (1:54 AM CST) -> skip",
          SP._outside_window("2026-12-11", utc(2026, 12, 11, 7, 54)) is not None, True)
    check("Dec 11 12:59 UTC (6:59 AM CST) -> skip",
          SP._outside_window("2026-12-11", utc(2026, 12, 11, 12, 59)) is not None, True)
    check("Dec 11 13:00 UTC (7:00 AM CST) -> post",
          SP._outside_window("2026-12-11", utc(2026, 12, 11, 13, 0)), None)
    check("CDT: Oct 16 00:30 UTC (7:30 PM Oct 15 CDT) -> skip",
          SP._outside_window("2026-10-16", utc(2026, 10, 16, 0, 30)) is not None, True)


def test_build_skips_when_late():
    print("cmd_build writes a skip plan and renders nothing when it is too late")
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (SP._creds, SP._outside_window, SP.POSTED_FILE, SP.CARD_DIR)
    SP._creds = lambda allow_unconfigured=False: ("token", "page")
    SP._outside_window = lambda today, now=None: "it is tomorrow in UTC"
    SP.POSTED_FILE, SP.CARD_DIR = tmp / "posted.json", tmp / "cards"
    try:
        plan = tmp / "plan.json"
        rc = SP.cmd_build(argparse.Namespace(slot="afternoon", plan=str(plan),
                                             any_time=False,
                                             font_cache=str(tmp / "fonts")))
        check("exit 0 (a skip, not a failure)", rc, 0)
        check("plan says skip", json.loads(plan.read_text()), {"skip": "outside posting window"})
        check("no card rendered", (tmp / "cards").exists(), False)
    finally:
        SP._creds, SP._outside_window, SP.POSTED_FILE, SP.CARD_DIR = real


def test_format_split():
    print("instagram format alternates in weekly blocks from SPLIT_START")
    real = SP.IG_FORMAT
    SP.IG_FORMAT = "split"
    try:
        f = SP.ig_format_for
        check("before the test starts -> reel", f("2026-12-11"), "reel")
        check("first day -> carousel", f("2026-12-12"), "carousel")
        check("day 7 of block one -> carousel", f("2026-12-18"), "carousel")
        check("first day of block two -> reel", f("2026-12-19"), "reel")
        check("last day of block two -> reel", f("2026-12-25"), "reel")
        check("block three -> carousel", f("2026-12-26"), "carousel")
        SP.IG_FORMAT = "reel"
        check("a fixed setting wins", f("2026-12-12"), "reel")
    finally:
        SP.IG_FORMAT = real


def test_carousel_renders():
    print("the carousel path still renders and verifies")
    import social_card
    tmp = pathlib.Path(tempfile.mkdtemp())
    events, today = EVENTS, TODAY
    picks = SP.select_picks(events, today, set())
    text = SP.compose(picks, today, "afternoon")
    real = SP.CARD_DIR
    SP.CARD_DIR = tmp
    try:
        out = SP._render_instagram(text, picks, today, "afternoon", tmp / "fonts", "carousel")
        check("a cover plus one slide per pick", len(out), len(picks) + 1)
        for path in out:
            social_card.verify_card(path)
    finally:
        SP.CARD_DIR = real


def test_weekend():
    print("the Thursday weekend post")
    wd = SP._weekend_dates
    check("Thursday -> next Saturday and Sunday", wd("2026-12-17"), ["2026-12-19", "2026-12-20"])
    check("Friday -> the same weekend", wd("2026-12-18"), ["2026-12-19", "2026-12-20"])
    check("Saturday -> Saturday and Sunday", wd("2026-12-19"), ["2026-12-19", "2026-12-20"])
    check("Sunday -> that day alone", wd("2026-12-20"), ["2026-12-20"])
    check("Monday -> the coming weekend", wd("2026-12-14"), ["2026-12-19", "2026-12-20"])

    events = EVENTS
    dates = wd("2026-12-17")
    picks = SP.select_weekend(events, "2026-12-17", set())
    check("five picks", len(picks), SP.WEEKEND_PICKS)
    check("both days are in it", {p["event"]["date"] for p in picks}, set(dates))
    check("best-scored first", [p["score"] for p in picks],
          sorted((p["score"] for p in picks), reverse=True))
    check("all on Saturday or Sunday", {p["event"]["date"] for p in picks} <= set(dates), True)
    check("no venue twice", len({p["venue"] for p in picks}), len(picks))
    text = SP.compose(picks, "2026-12-17", "weekend")
    first = text["instagram"].split("\n")[0]
    check("hook names a day and the rest", ("Saturday" in first or "Sunday" in first)
          and first.endswith("plus 4 more this weekend."), True)
    check("links the weekend hub", "letsdoitdallas.com/this-weekend/" in text["facebook"], True)
    check("headline", text["headline"], "This Weekend in DFW")
    check("datestamp spans both days", text["datestamp"], "SAT DEC 19 – SUN DEC 20")
    check("five hashtags at most", text["instagram"].count("#") <= 5, True)
    order = [p["event"]["date"] for p in SP.chronological(picks)]
    check("slides run Saturday then Sunday", order, sorted(order))


def test_caption():
    print("caption: hook first, five hashtags, comedy named as comedy")
    def pick(name, area, cat, venue):
        return {"event": {"name": name, "area": area, "category": cat,
                          "time": "7:30 PM", "date": "2026-12-11"},
                "venue": venue, "venue_slug": "", "district": None}
    picks = [pick("Dallas String Quartet - Dallas", "Winspear Opera House, Dallas",
                  "arts", "Winspear Opera House"),
             pick("Chris O'Connor", "Addison Improv, Addison", "festival", "Addison Improv"),
             pick("Night Rider", "Puzzles Deep Ellum, Dallas", "music", "Puzzles Deep Ellum")]
    text = SP.compose(picks, "2026-12-11", "afternoon")
    check("first line is the hook", text["instagram"].split("\n")[0],
          "Dallas String Quartet at Winspear Opera House tonight, plus 2 more.")
    check("five hashtags", text["instagram"].count("#"), 5)
    check("comedian at an improv is comedy", SP._slide_rows(picks)[1]["tag"], "Comedy")
    check("a quartet is not", SP._kind(picks[0]["event"]), "arts")


def test_week():
    print("the Sunday week-ahead post")
    wk = SP._week_dates
    mon_to_fri = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]
    check("Sunday -> the next day's Monday to Friday", wk("2026-12-13"), mon_to_fri)
    check("Thursday -> the Monday after", wk("2026-12-10"), mon_to_fri)
    check("a Monday -> the following week, never today", wk("2026-12-14")[0], "2026-12-21")
    events = EVENTS
    picks = SP.select_week(events, "2026-12-11", set(), frozenset())
    days = [p["event"]["date"] for p in picks]
    check("no pick outside the week", all(d in SP._week_dates("2026-12-11") for d in days), True)
    check("there are picks", len(picks) > 0, True)
    check("at most one pick a day", len(days), len(set(days)))
    text = SP.compose(picks, "2026-12-11", "week")
    check("headline names the week", "THE WEEK AHEAD IN DFW" in text["facebook"], True)
    check("links the event directory", "letsdoitdallas.com/event/" in text["facebook"], True)


def test_free():
    print("the Friday free-this-weekend post")
    events = EVENTS
    picks = SP.select_multi(events, "2026-12-11", set(), frozenset(), "free")
    check("every pick is cost 0", all(p["event"].get("cost") == 0 for p in picks), True)
    check("at least FREE_MIN", len(picks) >= SP.FREE_MIN, True)
    thin = [e for e in events if e.get("cost") == 0][:2]
    check("a thin weekend posts nothing", SP.select_multi(thin, "2026-12-11", set(), frozenset(), "free"), [])
    text = SP.compose(picks, "2026-12-11", "free")
    check("headline says free", "FREE THIS WEEKEND IN DFW" in text["facebook"], True)
    check("links the free hub", "letsdoitdallas.com/free-events/" in text["facebook"], True)
    check("free hashtag", "#freethingstodoindallas" in text["instagram"], True)


def test_mentions():
    print("venue @-mentions")
    events = EVENTS
    picks = SP.select_picks(events, "2026-12-11", set())
    slug = picks[0]["venue_slug"]
    real = SP.load_handles
    try:
        SP.load_handles = lambda: {}
        none = SP.compose(picks, "2026-12-11", "afternoon")
        check("no handles, no mentions", "@" in none["instagram"], False)
        SP.load_handles = lambda: {slug: "testvenue"}
        text = SP.compose(picks, "2026-12-11", "afternoon")
        check("handle follows its venue's line", f"@testvenue" in text["instagram"], True)
        check("Facebook never gets one", "@testvenue" in text["facebook"], False)
        check("caption is otherwise unchanged",
              text["instagram"].replace(" @testvenue", ""), none["instagram"])
        SP.load_handles = lambda: {slug: "testvenue", **{f"x{i}": f"h{i}" for i in range(9)}}
        many = SP.compose(picks, "2026-12-11", "afternoon")["instagram"]
        check("never more than MAX_MENTIONS", many.count("@") <= SP.MAX_MENTIONS, True)
    finally:
        SP.load_handles = real
    check("the shipped file parses", isinstance(SP.load_handles(), dict), True)


def test_tracking_and_save():
    print("tracking links and the save ask")
    events = EVENTS
    picks = SP.select_picks(events, "2026-12-11", set())
    fb = SP.compose(picks, "2026-12-11", "afternoon")["facebook"]
    urls = [w for w in fb.split() if w.startswith("https://letsdoitdallas.com/")]
    check("every Facebook link is tagged", all("utm_source=facebook" in u and "utm_campaign=afternoon" in u for u in urls) and len(urls) >= 1, True)
    ig = SP.compose(picks, "2026-12-11", "afternoon")["instagram"]
    check("Instagram caption has no query strings", "utm_" in ig, False)
    check("daily post asks to save", "Save this for later." in ig, True)
    wk = SP.select_multi(events, "2026-12-11", set(), frozenset(), "weekend")
    check("weekend post names what to save it for", "Save this for Saturday." in SP.compose(wk, "2026-12-11", "weekend")["instagram"], True)
    check("Facebook asks for a share", "Share this with whoever you'd go with." in fb, True)


def main():
    for t in (test_tracking_and_save, test_mentions, test_free, test_week, test_weekend, test_format_split, test_carousel_renders, test_caption, test_out_of_order_slots, test_dallas_date_guard, test_build_skips_when_late):
        t()
        print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
