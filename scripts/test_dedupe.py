#!/usr/bin/env python3
"""Tests for dedupe() in fetch_events.py -- the highest-risk code in the repo.

    python3 scripts/test_dedupe.py

Stdlib only and no network, like test_source_health.py. js/sources.js mirrors
this logic; these cases are the ones both layers must agree on (the browser
side is checked by running its _sameEvent() over the same rows in the preview,
see CLAUDE.md "Dedupe").
"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_events as F                                        # noqa: E402

FAILURES = []


def check(label, got, want):
    if got == want:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}\n          got:  {got!r}\n          want: {want!r}")
        FAILURES.append(label)


def ev(name, area, time="7:00 PM", date="2026-10-06"):
    return {"name": name, "area": area, "time": time, "date": date}


def kept(*rows):
    return [(r["name"], r["area"]) for r in F.dedupe(list(rows))]


def test_identical_title_pass():
    print("pass 1: identical title needs a compatible venue (2026-10-02)")
    check("same show, same venue -> one",
          len(kept(ev("Jazz Night", "Sandaga 813, Dallas"),
                   ev("Jazz Night", "Sandaga 813, Dallas"))), 1)
    check("venue given more fully by one source -> one",
          len(kept(ev("Mo Amer", "Majestic Theatre, Dallas"),
                   ev("Mo Amer", "Majestic Theatre - Dallas, Dallas"))), 1)

    rows = kept(ev("National Night Out", "Cedar Hill", "6:00 PM"),
                ev("National Night Out", "McKinney", "See details"))
    check("same title in two cities -> two (was merged before the fix)", len(rows), 2)
    check("and the split is recorded for the nightly log",
          [(a["area"], b["area"]) for a, b in F._DEDUPE_VENUE_SPLITS],
          [("Cedar Hill", "McKinney")])
    check("two library branches' Story Time -> two",
          len(kept(ev("Baby Bounce & Read", "South Garland Library, Garland", "10:30 AM"),
                   ev("Baby Bounce & Read", "West Garland Library, Garland", "10:30 AM"))), 2)
    check("an unknown venue never merges",
          len(kept(ev("Trivia", ""), ev("Trivia", ""))), 2)

    check("Hyena's Dallas under two spellings -> one",
          len(kept(ev("Erik Griffin", "Hyena's Comedy Nightclub - Dallas, Dallas"),
                   ev("Erik Griffin", "Hyenas Comedy Night Club - Dallas, Dallas"))), 1)
    check("Hyena's Dallas and Hyena's Fort Worth stay two",
          len(kept(ev("Erik Griffin", "Hyenas Comedy Night Club - Dallas, Dallas"),
                   ev("Erik Griffin", "Hyena's Comedy Night Club - Fort Worth, Fort Worth"))), 2)
    print("  the true duplicates pass 1 used to hide need an alias, not a looser rule")
    check("one venue under two spellings -> one, via venue-aliases.json",
          len(kept(ev("Shawn James", "Tannahill's Music Hall & Lounge, Fort Worth"),
                   ev("Shawn James", "Tannahills Tavern and Music Hall, Fort Worth"))), 1)
    check("Punch Line Dallas is Punch Line Irving",
          len(kept(ev("Comedy Showcase", "Punch Line Irving, Irving"),
                   ev("Comedy Showcase", "Punch Line Dallas - Irvine, Irving"))), 1)
    check("'Improv Comedy Club - Arlington' is Arlington Improv (found by the "
          "first nightly run: 10 duplicate listings)",
          len(kept(ev("Damon Williams", "Arlington Improv, Arlington"),
                   ev("Damon Williams", "Improv Comedy Club - Arlington, Arlington"))), 1)
    check("but that alias is keyed WITH its city, so the Addison club is not hijacked",
          F._venue_tokens("Improv Comedy Club - Addison, Addison"), {"improv", "comedy", "club"})
    check("and a variant without a suffix still matches as before",
          F._venue_tokens("Trees - Dallas, Dallas"), F._venue_tokens("Trees, Dallas"))
    check("but two rooms in one building stay apart",
          len(kept(ev("Late Show", "House of Blues Dallas, Dallas"),
                   ev("Late Show", "Cambridge Room at House of Blues, Dallas"))), 2)


def test_times_and_dates():
    print("times and dates still separate what they always did")
    check("2 PM matinee and 8 PM show at one venue -> two",
          len(kept(ev("Hamilton", "Music Hall at Fair Park, Dallas", "2:00 PM"),
                   ev("Hamilton", "Music Hall at Fair Park, Dallas", "8:00 PM"))), 2)
    check("same show on two dates -> two",
          len(kept(ev("Tea Around Town", "Downtown Dallas", date="2026-10-06"),
                   ev("Tea Around Town", "Downtown Dallas", date="2026-10-07"))), 2)


def test_fuzzy_pass_unchanged():
    print("pass 2 (_same_event) is unchanged")
    check("different titles, shared word, same venue and time -> one",
          len(kept(ev("Texas Rangers vs. Chicago White Sox", "Globe Life Field, Arlington"),
                   ev("White Sox at Rangers", "Globe Life Field, Arlington"))), 1)
    check("two comedians in one room at one time -> two",
          len(kept(ev("Jackie Fabulous", "Hyena's Comedy Club, Dallas"),
                   ev("Cipha Sounds", "Hyena's Comedy Club, Dallas"))), 2)


def test_seasonal_words():
    print("seasonal words alone don't make two titles one event (2026-12-01)")
    lo = "Lost Oak Winery, 8101 County Road 1016, Burleson"
    check("Lost Oak 12-05: Holiday Celebration 2:00 vs Holiday Elevated Tasting 1:30 -> two",
          len(kept(ev("Holiday Elevated Tasting", lo, "1:30 PM", "2026-12-05"),
                   ev("Holiday Celebration", lo, "2:00 PM", "2026-12-05"))), 2)
    check("Lost Oak 12-18: Christmas Music Bingo 6:00 vs Candlelight Christmas Tour 5:00 -> two",
          len(kept(ev("Candlelight Christmas Tour", lo, "5:00 PM", "2026-12-18"),
                   ev("Christmas Music Bingo", lo, "6:00 PM", "2026-12-18"))), 2)
    check("an all-day holiday listing does not swallow a timed one",
          len(kept(ev("Lost Oak Holiday Village", lo, "All day"),
                   ev("Holiday Elevated Tasting", lo, "1:30 PM"))), 2)
    check("a non-seasonal shared word still merges as before",
          len(kept(ev("Holiday Elevated Tasting", lo, "1:30 PM"),
                   ev("Elevated Tasting", lo, "2:00 PM"))), 1)

    print("  seasonal-only overlap never merges (the exact-minute exception was removed 2026-12-22)")
    check("same venue, same time, only 'christmas' shared -> two",
          len(kept(ev("Christmas Spectacular", "Meyerson Symphony Center, Dallas", "7:30 PM"),
                   ev("A Dallas Symphony Christmas", "Meyerson Symphony Center, Dallas",
                      "7:30 PM"))), 2)
    check("two rooms reported as one venue, same minute, only 'nye' shared -> two",
          len(kept(ev("CTRL Room NYE 12.31.26", "CTRL Room, Dallas", "9:00 PM", "2026-12-31"),
                   ev("Tree Haus NYE 2027", "CTRL Room, Dallas", "9:00 PM", "2026-12-31"))), 2)
    check("same venue, 15 minutes apart -> two",
          len(kept(ev("Christmas Spectacular", "Meyerson Symphony Center, Dallas", "7:30 PM"),
                   ev("A Dallas Symphony Christmas", "Meyerson Symphony Center, Dallas",
                      "7:45 PM"))), 2)
    check("same time, venue only a subset -> two",
          len(kept(ev("Holiday Crafts", "North Garland Library, Garland", "10:30 AM"),
                   ev("Holiday Storytime", "Library, Garland", "10:30 AM"))), 2)
    check("same time, unknown time on one side -> two",
          len(kept(ev("Holiday Crafts", lo, "See details"),
                   ev("Holiday Storytime", lo, "See details"))), 2)
    check("an all-seasonal title keeps its words, so identical ones still merge",
          F._title_tokens(F._norm_name("Christmas Eve")),
          ({"christmas", "eve"}, {"christmas", "eve"}))
    check("and differently-timed identical all-seasonal titles merge via pass 2 too",
          len(kept(ev("New Year's Eve", "Trees, Dallas", "9:00 PM"),
                   ev("New Years Eve!", "Trees, Dallas", "10:00 PM"))), 1)


def test_dates_in_titles():
    print("a date written into a title is not a shared word (2026-12-22)")
    ctrl = "CTRL Room, Dallas"
    check("12.26.26 and 1.15.27 are dropped from the key",
          (F._norm_name("Zillamatic at CTRL Room 12.26.26"), F._norm_name("CFCF & Doss at Tree Haus 1.15.27")),
          ("zillamatic at ctrl room", "cfcf and doss at tree haus"))
    check("slash dates too, with or without a year",
          (F._norm_name("Comedy Night 12/26"), F._norm_name("Comedy Night 12/26/2026")),
          ("comedy night", "comedy night"))
    check("numbers that are not dates stay",
          (F._norm_name("Super Bowl 60"), F._norm_name("Version 7.5 Launch"), F._norm_name("Studio 54 Night")),
          ("super bowl 60", "version 7 5 launch", "studio 54 night"))
    check("two different shows named for the same date, one reported venue -> two",
          len(F.dedupe([ev("Habibi House at Tree Haus 12.26.26", ctrl, "10:00 PM", "2026-12-26"),
                        ev("Zillamatic at CTRL Room 12.26.26", ctrl, "10:00 PM", "2026-12-26")])), 2)
    check("the same show worded with and without the date -> one",
          len(F.dedupe([ev("Zillamatic at CTRL Room 12.26.26", ctrl, "10:00 PM", "2026-12-26"),
                        ev("Zillamatic at CTRL Room", ctrl, "10:00 PM", "2026-12-26")])), 1)


def test_venueless_listing():
    print("a venue-less copy of a listing (2026-12-15)")
    about = ("The Sounds of the Season concert has become a beloved Southlake family "
             "tradition, bringing audiences together for an evening of favorites.")
    church = "Whites Chapel Methodist Church, 185 S White Chapel Blvd, Southlake, 76092"

    def sots(area, desc="Overview " + about, **kw):
        return dict(ev("Sounds of the Season", area, **kw), description=desc)

    venued = sots(church, "Dec 15 at 7pm | White's Chapel " + about)
    for label, order in [("venue-less first", [sots("Fort Worth"), venued, sots("TX")]),
                         ("venue first", [venued, sots("TX"), sots("Fort Worth")]),
                         ("venue last", [sots("TX"), sots("Fort Worth"), venued])]:
        check(f"three copies -> one, at the church ({label})",
              [r["area"] for r in F.dedupe(order)], [church])
    check("different descriptions -> two",
          len(F.dedupe([sots("Fort Worth"), sots(church, "A completely separate evening "
              "of carols performed by the high school choir and their invited guests.")])), 2)
    check("a description too short to prove anything -> two",
          len(F.dedupe([sots("Fort Worth", "Holiday concert."), sots(church, "Holiday concert.")])), 2)
    check("a different minute -> two",
          len(F.dedupe([sots("Fort Worth"), sots(church, time="7:30 PM")])), 2)
    check("unknown time -> two",
          len(F.dedupe([sots("Fort Worth", time="See details"), sots(church, time="See details")])), 2)
    check("both name a venue -> two, however alike the text",
          len(F.dedupe([sots("Trees, Dallas"), sots(church)])), 2)
    check("another date -> two",
          len(F.dedupe([sots("Fort Worth"), sots(church, date="2026-10-07")])), 2)


def test_districts():
    print("districts: a named venue beats a city word")
    check("Cowtown Coliseum is the Stockyards, not Fort Worth",
          F._slugify_matches("Cowtown Coliseum, Fort Worth"), "stockyards")
    check("Billy Bob's too", F._slugify_matches("Billy Bob's, Fort Worth"), "stockyards")
    check("another Fort Worth venue is still Fort Worth",
          F._slugify_matches("Bass Performance Hall, Fort Worth"), "fort-worth")
    check("a substring match still works",
          F._slugify_matches("Trees, Deep Ellum, Dallas"), "deep-ellum")
    check("an unplaced venue still claims no district",
          F._slugify_matches("Some Unknown Room, Dallas"), None)


def test_named_place():
    def r(name, area, time="5:30 PM"):
        return {"name": name, "area": area, "date": "2026-12-15", "time": time,
                "category": "music", "description": ""}
    def n(a, b):
        return len(F.dedupe([a, b]))
    t = "Three Wide at Scout, Live at The Statler"
    a, b = r(t, "Apothecary Social at The Statler, Dallas"), r(t, "Statler Hotel, Dallas")
    assert n(a, b) == 1, "one show under two names for the building in its title"
    assert n(a, r(t, "Statler Hotel, Dallas", "8:00 PM")) == 2, "a later show stays"
    assert n(a, r(t, "Kessler Theater, Dallas")) == 2, "the other venue must carry the name"
    g = "Family Night at the Library"
    assert n(r(g, "North Garland Library, Garland"), r(g, "South Garland Library, Garland")) == 2, \
        "a generic last word identifies nothing"
    print("  ok  same named place")


def test_mojibake():
    f = F._fix_mojibake
    assert f("George Balanchine???s The Nutcracker?? in Shared Reality") == \
        "George Balanchine\u2019s The Nutcracker in Shared Reality"
    assert f("Oops???I Sang It Again! Pop Queens of the ???90s & ???00s") == \
        "Oops\u2026I Sang It Again! Pop Queens of the \u201990s & \u201900s"
    assert f("Say What??") == "Say What??"
    assert f("Who is it???") == "Who is it???"
    print("  ok  garbled apostrophes")


def test_refile_category():
    def f(cat, name, area):
        return F.refile_category({"category": cat, "name": name, "area": area})
    cases = [
        ("comedy", "festival", "Paul Varghese", "Addison Improv, Addison"),
        ("comedy", "arts", "Marlon Wayans", "Addison Improv, Addison"),
        ("comedy", "music", "Ugly Sweater Comedy Show", "Poor David's Pub, Dallas"),
        ("arts", "festival", "The Nutcracker", "Bass Performance Hall, Fort Worth"),
        ("arts", "food", "A Very Merry Circus", "McKinney"),
        ("music", "festival", "Randy Rogers Band", "Billy Bob's, Fort Worth"),
        ("music", "festival", "Pepe Tovar", "Club Dada, Dallas"),
        ("festival", "festival", "Winter Music Festival", "Club Dada, Dallas"),
        ("festival", "festival", "Texas Christkindl Market", "Globe Life Field, Arlington"),
        ("family", "family", "Kids Comedy Workshop", "Central Library, Garland"),
        ("sports", "sports", "Comedy Night at the Stars", "American Airlines Center, Dallas"),
    ]
    for want, cat, name, area in cases:
        got = f(cat, name, area)
        assert got == want, f"{name}: {cat} -> {got}, want {want}"
    print("  ok  category re-filing")


def test_district_city():
    cases = [
        ("Addison Improv, Addison", None),
        ("Coppell Arts Center, Coppell", None),
        ("Hill Performance Hall at Eisemann Center, Richardson", None),
        ("Credit Union of Texas Event Center, Allen", None),
        ("285 Uptown Blvd., Cedar Hill", None),
        ("Love & War in Texas, Plano", "plano"),
        ("Uptown Dallas", "uptown"),
        ("Oak Cliff, Dallas", None),
        ("East Dallas", None),
        ("Bishop Arts, Oak Cliff", "bishop-arts"),
    ]
    for area, want in cases:
        got = F._slugify_matches(area)
        assert got == want, f"{area}: {got}, want {want}"
    print("  ok  districts match their own city, not a street")


def test_says_free():
    def f(desc):
        return F.says_free({"name": "Event", "description": desc})
    for yes in ["North Texas' most magical FREE holiday wonderland.",
                "Admission is free.", "This event is free and open to the public.",
                "Join us for a free community workout at Lost Oak."]:
        assert f(yes), yes
    for no in ["Free entry when you show your Jeep keys at the box office.",
               "Free admission for members.", "Free admission for kids under 12.",
               "Free parking on site.", "A free-flight aviary.", "Feel free to bring a chair.",
               "Free admission with purchase of a drink.", ""]:
        assert not f(no), no
    print("  ok  free only when the listing says so")


def test_place_from_description():
    def f(area, desc):
        return F.place_from_description({"area": area, "description": desc})
    assert f("McKinney", "A holiday big-top experience to TUPPS Brewery in McKinney.") == "TUPPS Brewery"
    assert f("Dallas", "Shows at Granada Theater in Dallas and at Trees in Dallas.") is None
    assert f("Dallas", "The best brunch in Dallas.") is None
    assert f("Deep Ellum, Dallas", "Music at Club Dada in Dallas.") is None
    assert f("Dallas", "Lights at Downtown in Dallas.") is None
    print("  ok  venue read from a description")


def test_season_listing():
    def e(name, date):
        return {"name": name, "area": "Room, Dallas", "date": date, "time": "7:00 PM",
                "url": "https://example.com", "category": "arts"}
    rows = [e("Lights", f"2026-12-{d}") for d in (22, 23, 24, 25)]
    rows += [e("Carol Sing", "2026-12-22"), e("Eve Mass", "2026-12-24")]
    html = F._season_listing(rows, {"12-24": "Christmas Eve", "12-25": "Christmas Day"})
    def section(anchor):
        part = html.split(f'id="{anchor}"', 1)[1]
        return part.split("<h2", 1)[0]
    assert "Carol Sing" in section("d-2026-12-22") and "Lights" not in section("d-2026-12-22")
    assert 'id="d-2026-12-23"' not in html, "a day with only runs gets no heading"
    assert "Eve Mass" in section("d-2026-12-24") and "Lights" in section("d-2026-12-24")
    assert "Lights" in section("d-2026-12-25") and "Lights" in section("all-season")
    assert "Christmas Eve (2)" in html and "Christmas Day (1)" in html
    print("  ok  the Christmas page is grouped by day")


def test_not_events():
    def f(name, desc=""):
        return F.is_not_event({"name": name, "description": desc})
    for name in ["PARKING PASS ONLY: New Year's Early Eve at PGA Frisco",
                 "Suites: Pentatonix: Christmas in the City Tour",
                 "Library and Computer Lab Closed",
                 "LIBRARY HOLIDAY HOURS: Closed December 25, 2026"]:
        assert f(name), name
    assert f("Christmas Day", "All offices will be closed.")
    for name, desc in [("Behind Closed Doors: A Mystery Dinner", ""), ("Suite Caroline Live", ""),
                       ("Parkinson's Dance Class", ""), ("Library Open House", "Free parking."),
                       ("Christmas Day Brunch", "Offices nearby are closed, we are not.")]:
        assert not f(name, desc), name
    print("  ok  parking, suites and closures are not events")


def test_city_copy():
    def r(area, url, name="Robert Earl Keen", time="8:00 PM"):
        return {"name": name, "area": area, "date": "2026-12-19", "time": time,
                "url": url, "description": None, "category": "music"}
    tm = r("Tannahill's Music Hall & Lounge, Fort Worth", "https://www.ticketmaster.com/e")
    wu = r("Fort Worth", "https://whatsupfortworth.com/event/x/")
    for label, rows, want in [
        ("merged", [tm, wu], 1),
        ("merged whichever comes first", [wu, tm], 1),
        ("different minute", [tm, {**wu, "time": "5:00 PM"}], 2),
        ("different city", [tm, {**wu, "area": "Arlington"}], 2),
        ("a city calendar's row is left alone", [tm, {**wu, "url": "https://www.example.gov/x"}], 2),
    ]:
        got = F.dedupe(rows)
        assert len(got) == want, (label, got)
        if want == 1:
            assert got[0]["area"].startswith("Tannahill"), label
    print("  ok  a bare-city copy of a ticketed show merges, and only that")


def test_grown_up_programs():
    def f(name):
        return F.refile_category({"category": "family", "name": name, "area": "Library, Garland"})
    for name in ["American Mahjong Hour (Adults)", "Medicare Information Session", "Senior Sip & Snack",
                 "Cardmaking with Kari (18+)", "Computer Classes for Adults - File Organization"]:
        assert f(name) == "community", name
    for name in ["Teen Time (Holiday Keychains for Seniors)", "Brick Builders (5-12Y)",
                 "Psychedelic Mixtape (Teens & Adults)", "Grandparents and Seniors Story Time",
                 "Night Sky Tour (All Ages)"]:
        assert f(name) == "family", name
    print("  ok  adult and senior programs leave Family & Kids")


def main():
    for t in (test_identical_title_pass, test_times_and_dates, test_fuzzy_pass_unchanged,
              test_seasonal_words, test_dates_in_titles, test_venueless_listing, test_named_place, test_city_copy, test_mojibake, test_refile_category, test_district_city, test_says_free, test_place_from_description, test_season_listing, test_not_events, test_grown_up_programs, test_districts):
        t()
        print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
