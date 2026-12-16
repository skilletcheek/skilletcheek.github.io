#!/usr/bin/env python3
"""Tests for the listing pages: _weekend_listing(), _tonight_listing() and
_list_rows() in
fetch_events.py.

    python3 scripts/test_weekend.py

Stdlib only, no network, writes nothing.
"""

import pathlib
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_events as F                                        # noqa: E402

FAILURES = []
SAT = datetime(2026, 12, 12, tzinfo=timezone.utc)


def check(label, got, want):
    if got == want:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}\n          got:  {got!r}\n          want: {want!r}")
        FAILURES.append(label)


def row(name, date="2026-12-12", time="7:00 PM", area="Test Hall, Dallas",
        url="https://example.com/e"):
    return {"name": name, "date": date, "time": time, "area": area, "url": url}


def names(html):
    return re.findall(r"<strong>(.*?)</strong>", html)


def main():
    civic = sorted(F._city_calendar_hosts())[0]
    events = [row(f"Concert {n:02d}") for n in range(70)]
    events += [dict(row("Zumba", time="09:00 AM", url="https://other.example/Calendar.aspx"),
                    organizer={"name": "City of Test", "url": f"https://www.{civic}"}),
               row("After Hours", time="2:00 AM"),
               row("Matinee", time="2:00 PM"),
               row("Matinee", time="08:00 PM"),
               row("Story Time", area="North Library, Garland"),
               row("Story Time", area="South Library, Garland"),
               row("Sunday Market", date="2026-12-13"),
               row("Next Monday", date="2026-12-14")]
    html = F._weekend_listing(events, SAT)
    sat, _, sun = html.partition('id="sunday"')
    print("the weekend listing")
    check("every show is listed, past the old cap of 60",
          sum(n.startswith("Concert") for n in names(sat)), 70)
    check("Sunday has its own section", names(sun), ["Sunday Market"])
    check("days are headed in words", ("SATURDAY, DEC 12" in html, "SUNDAY, DEC 13" in html),
          (True, True))
    check("no ISO dates in the rows", "2026-12-1" in re.sub(r'href="[^"]*"', "", html), False)
    check("a day outside the weekend is left out", "Next Monday" in html, False)
    check("showtimes of one show are one line", (names(sat).count("Matinee"),
          "2:00 PM, 8:00 PM" in sat), (1, True))
    check("same title at two places stays two lines", names(sat).count("Story Time"), 2)
    shows, _, city = sat.partition("LIBRARIES, PARKS")
    check("city programs follow the shows", (names(city), "Zumba" in names(shows)),
          (["Zumba"], False))
    check("a 2 AM set does not open the day", names(shows)[-1], "After Hours")
    check("an empty weekend renders nothing", F._weekend_listing([], SAT), "")
    check("no picks without photos", "day-picks\"" in html, False)
    art = lambda n, cat, area, t="8:00 PM": dict(
        row(n, time=t, area=area), category=cat, image=f"https://img.example/{n}.jpg", cost=20)
    shows = [art("Big Band", "music", "Hall A, Dallas"), art("Stand Up", "comedy", "Club B, Dallas"),
             art("Ballet", "arts", "Hall C, Dallas"), art("Hockey", "sports", "Arena D, Dallas"),
             art("Kids Camp", "family", "Gym E, Dallas", "9:00 AM")]
    picked = F._weekend_listing(shows, SAT)
    cards = re.findall(r"<b>(.*?)</b>", picked)
    check("four nights out lead the day", sorted(cards),
          ["Ballet", "Big Band", "Hockey", "Stand Up"])
    check("picks sit above the full list",
          picked.index('class="day-picks"') < picked.index("EVERYTHING ON SATURDAY"), True)
    check("the full list still has every show", len(names(picked)), 5)
    check("three candidates make two cards, not an orphan",
          len(re.findall(r"<b>", F._weekend_listing(shows[:3], SAT))), 2)
    print("\nwhich weekend")
    for label, day, dates, text in [
            ("midweek looks ahead", 8, ["2026-12-12", "2026-12-13"], "Dec 12–13"),
            ("Saturday is this one", 12, ["2026-12-12", "2026-12-13"], "Dec 12–13"),
            ("Sunday is today alone", 13, ["2026-12-13"], "Sun, Dec 13"),
            ("Monday moves on", 14, ["2026-12-19", "2026-12-20"], "Dec 19–20")]:
        _sat, got, span = F._this_weekend(datetime(2026, 12, day, tzinfo=timezone.utc))
        check(label, (sorted(got), span), (dates, text))
    sunday = F._weekend_listing([row("Sunday Market", date="2026-12-13")], SAT)
    check("a one-day listing does not promise Saturday",
          ("on Sunday, Dec 13." in sunday, "Saturday" in sunday), (True, False))

    print("\nthe tonight listing")
    ev = [dict(row("Zumba", time="06:00 PM"),
               organizer={"name": "City of Test", "url": f"https://www.{civic}"}),
          row("A Storytime", time="10:30 AM"),
          row("Z Early Show", time="5:00 PM"),
          row("B Late Show", time="09:30 PM"),
          row("After Hours", time="2:00 AM"),
          row("Lights", time="See details"),
          row("Matinee", time="2:00 PM"),
          row("Matinee", time="8:00 PM")]
    html = F._tonight_listing(ev)
    eve, _, rest = html.partition('id="any-time"')
    untimed, _, day = rest.partition('id="daytime"')
    shows, _, city = eve.partition("LIBRARIES, PARKS")
    check("evening shows lead, by start time, not name",
          names(shows), ["Z Early Show", "Matinee", "B Late Show", "After Hours"])
    check("evening city programs follow the shows", names(city), ["Zumba"])
    check("untimed events come between", names(untimed), ["Lights"])
    check("daytime starts are last", names(day), ["A Storytime", "Matinee"])
    check("a part with nothing in it has no heading",
          'id="daytime"' in F._tonight_listing([row("Only", time="8:00 PM")]), False)
    check("no events renders nothing", F._tonight_listing([]), "")

    print("\nwhat the outbound link is called")
    for label, cost, url, want in [
            ("a city program", None, "https://www.cedarhilltx.com/Calendar.aspx?EID=1", False),
            ("unpriced on a ticketing site", None, "https://www.ticketmaster.com/e/1", True),
            ("a known price anywhere", 24, "https://example.com/e", True),
            ("free, even on Eventbrite", 0, "https://www.eventbrite.com/e/1", False),
            ("a lookalike host", None, "https://notseatgeek.com/e", False),
            ("no link at all", None, "", False)]:
        check(label, F._sells_tickets({"cost": cost, "url": url}), want)

    print("\nwhat a search visitor reads")
    line = F._hub_row({"name": "Show", "area": "Trees, Dallas", "date": "2026-12-15",
                      "time": "8:00 PM", "cost": None, "url": "https://example.com/e"})
    check("a date a person would write", ("Tue, Dec 15" in line, "2026-12-15" in line), (True, False))
    html = F._hub_html("t", "d", "https://x/", [], "/?district=deep-ellum", "DEEP ELLUM",
                       "DISTRICT HUB", "district/deep-ellum")
    check("the site header is at the top", html.split("<body>")[1].lstrip().startswith('<header class="top">'), True)
    check("the button says where it goes", "( SEE ALL EVENTS IN DEEP ELLUM ↗ )" in html, True)
    check("no 'live radar' wording", "live radar" in html.lower(), False)

    print("\nthe other list pages")
    many = [row(f"Show {n:03d}") for n in range(F.LIST_MAX)]
    check("lists far past 60 titles",
          len(names(F._list_rows(many[:183], "/?x=1"))), 183)
    check("at the ceiling nothing is said to be missing",
          "more events" in F._list_rows(many, "/?x=1"), False)
    over = F._list_rows(many + [row("One More"), row("Two More")], "/?x=1")
    check("past it, the page says how many are left and where",
          ('href="/?x=1">2 more events' in over, "Two More" in over), (True, False))
    print(f"\n{len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
