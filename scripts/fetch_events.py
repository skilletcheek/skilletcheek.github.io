#!/usr/bin/env python3
"""Nightly event aggregator for Lets Do It Dallas.

Runs in GitHub Actions (see .github/workflows/fetch-events.yml) and writes
live-events.json in the repo root, which the site loads alongside events.json.

Sources (all optional — missing keys/feeds are skipped gracefully):
  * Ticketmaster Discovery API   (env TICKETMASTER_KEY)
  * SeatGeek API                 (env SEATGEEK_CLIENT_ID)
  * Any iCal/ICS feeds listed in scripts/feeds.json
  * CivicPlus city calendars (scripts/feeds.json `civicplus_sites`) — six DFW
    suburbs on one shared RSS template; ~350 events a run, the library/parks/
    rec layer the ticketing APIs never list. The RSS pubDate is NOT the event
    date; see fetch_civicplus.
  * Prekindle venue pages, singles/speed-dating pages, Seated artist tours
    (scripts/feeds.json)
  * Dallasites101 — /event/rss/ for discovery + per-event JSON-LD (see
    fetch_dallasites101 comment above it). Small yield (~8 events), no key.
  * Do214 — parser written, DISABLED: it 403s all non-browser UAs, so running
    it would mean spoofing one. See `_disabled_because` in feeds.json.

Sources evaluated and rejected (2026-07-21, so nobody re-litigates them):
  * Bandsintown — 403 "explicit deny"; partner/affiliate app_id required.
  * PredictHQ — paid commercial product; loader exists in js/sources.js but is
    unused, and there is no free tier worth wiring.
  * fortworthtexas.gov — edge-blocked (403 to every UA, browser included).
  * fortworth.com (Simpleview CVB), dfwi.org — HTML only, no ICS/RSS/JSON-LD.
  * fortworth.culturemap.com (CultureMap Fort Worth) — not WordPress, no RSS
    at any common path, and /events/ is a client-rendered app shell with no
    server-side event data and no per-event JSON-LD (the only JSON-LD on that
    page is a contentless CollectionPage stub). Same failure shape as the
    other Simpleview/CVB-style sites above. Re-probe only if the site visibly
    changes platforms.
  * TPWD — has an RSS feed but its items carry NO dates, so it cannot drive a
    date-picking site. Per-park RSS paths 404.
  * Patch DFW — no RSS endpoint (404).

Output rows use the same schema as events.json, plus a derived `city`:
  {name, category, area, city, date, time, cost, description, url}

`city` is the canonical DFW city name (or null) resolved by _city_of(); the
curated rows in events.json carry no such field, so js/app.js recomputes it
from `area` when it is absent rather than assuming it is always present.

Stdlib only — no pip installs needed.
"""

import html as _html
import email.utils
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
FEEDS_FILE = Path(__file__).resolve().parent / "feeds.json"
OUT_FILE = ROOT / "live-events.json"

GEO = {"lat": 32.7767, "lng": -96.7970, "radius_miles": 50}  # 50mi covers the DFW suburbs

# Cities we consider "DFW". The lat/long radius sent to Ticketmaster/SeatGeek is
# NOT trustworthy on its own — TM has returned El Paso (600 mi away) inside a
# 50-mile query because of bad venue geo — so every source that reports a real
# city is gated on this list as well. Hand-configured feeds (ICS, Prekindle) are
# exempt: their `area` is a curated neighborhood like "Deep Ellum", not a city.
DFW_CITIES = {
    "dallas", "fort worth", "arlington", "plano", "irving", "garland", "frisco",
    "mckinney", "grand prairie", "mesquite", "carrollton", "denton", "richardson",
    "lewisville", "allen", "flower mound", "north richland hills", "mansfield",
    "rowlett", "bedford", "euless", "grapevine", "cedar hill", "wylie", "keller",
    "coppell", "hurst", "duncanville", "the colony", "little elm", "prosper",
    "rockwall", "burleson", "haltom city", "southlake", "waxahachie", "cleburne",
    "weatherford", "desoto", "lancaster", "farmers branch", "addison", "sachse",
    "murphy", "highland village", "corinth", "saginaw", "watauga", "crowley",
    "benbrook", "azle", "granbury", "midlothian", "ennis", "greenville",
    "sanger", "roanoke", "argyle", "justin", "aubrey", "melissa", "anna",
    "forney", "terrell", "seagoville", "balch springs", "glenn heights",
    "red oak", "arlington heights", "colleyville", "trophy club", "westlake",
    "las colinas", "university park", "highland park", "farmersville",
}


# Neighborhoods and district labels that are NOT municipalities, mapped to the
# city they sit inside. `area` for the hand-configured ICS/Prekindle feeds is a
# curated district ("Lower Greenville", "Deep Ellum"), which _split_area()
# correctly refuses to guess a city from — 40 of 604 rows on 2026-07-31 had no
# discoverable city, and 39 of those were the labels below. This is the same
# "fix it as data, not by loosening the parser" move as venue-aliases.json.
#
# Municipalities stay OUT of this map even when they are surrounded by another
# city: University Park, Highland Park and Las Colinas are their own entries in
# DFW_CITIES and filter as themselves. Only sub-city neighborhoods belong here.
DISTRICT_CITY = {
    "downtown dallas": "Dallas",
    "victory park": "Dallas",
    "deep ellum": "Dallas",
    "arts district": "Dallas",
    "uptown": "Dallas",
    "oak cliff": "Dallas",
    "bishop arts": "Dallas",
    "design district": "Dallas",
    "lower greenville": "Dallas",
    "east dallas": "Dallas",
    "northwest dallas": "Dallas",
    # Fort Worth's Near Southside; the DISTRICTS radar in js/data.js makes the
    # same call for the same bare token.
    "southside": "Fort Worth",
    "stockyards": "Fort Worth",
}

# str.title() is wrong for these and only these: it produces "Mckinney" and
# "Desoto". Every other name in DFW_CITIES title-cases correctly.
_CITY_CASE = {"mckinney": "McKinney", "desoto": "DeSoto"}


def is_dfw_city(city: str, state: str | None = None) -> bool:
    """True when a source-reported city is in the DFW metro. A missing city is
    allowed through (the radius query already constrained it, and we'd rather
    keep a local event than drop it); a city we DO know and don't recognize is
    rejected. State, when reported, must be Texas — that alone kills the
    'Arlington, VA' / 'Dallas, GA' class of false positive."""
    if state and state.strip().upper() not in ("TX", "TEXAS"):
        return False
    c = (city or "").strip().lower()
    if not c:
        return True
    return c in DFW_CITIES
DAYS_AHEAD = 30


def _now(instant=None):
    """The current time on a Dallas clock, labelled UTC.

    Everything here that asks "what day is it" means the day in Dallas. On a
    UTC clock a run after 6 PM CST is already tomorrow, which put /tonight/ on
    the next day all evening and marked that night's shows "This date has
    passed" before they started. The UTC label is kept so the callers'
    arithmetic and their comparisons with `start`/`end` are unchanged; only
    .date()/strftime() of this value are meaningful. Use it for every "today".
    """
    instant = instant or datetime.now(timezone.utc)
    return instant.astimezone(ZoneInfo("America/Chicago")).replace(tzinfo=timezone.utc)
UA = "rj-does-dallas-fetcher/1.0 (+https://letsdoitdallas.com)"
SITE = "https://letsdoitdallas.com"

# The site's own accounts, one definition. Mirrored by hand in index.html in
# TWO places -- the Organization node's sameAs and the footer's /CONNECT
# column -- because that page is hand-written; change one, change all three.
# _site_nav() puts them on every GENERATED page from here.
#
# Until 2026-09-10 nothing on the domain linked to either account: three posts
# a day pushed traffic to the site and the site sent none back, and Google had
# nothing tying letsdoitdallas.com to the profiles.
SOCIAL = (("https://www.instagram.com/letsdoitdallas", "Instagram"),
          ("https://www.facebook.com/letsdoitdallas", "Facebook"))
PRESS_FILE = ROOT / "press.json"
EVENTBRITE_FILE = ROOT / "eventbrite.json"
# Hand-curated rows from /submit/, loaded by the browser as its own source.
# Read-only here: load_curated() feeds them to the page writers and NEVER
# writes them into live-events.json, which the browser also loads.
CURATED_FILE = ROOT / "events.json"

# Keep in sync with DISTRICTS in js/data.js (slug, label, match substrings)
DISTRICTS = [
    ("downtown-dallas", "Downtown Dallas", ["downtown dallas", "victory park"]),
    ("deep-ellum", "Deep Ellum", ["deep ellum"]),
    ("arts-district", "Arts District", ["arts district"]),
    ("uptown", "Uptown", ["uptown"]),
    ("bishop-arts", "Bishop Arts", ["bishop arts"]),
    ("design-district", "Design District", ["design district"]),
    ("lower-greenville", "Lower Greenville", ["lower greenville"]),
    ("fort-worth", "Fort Worth", ["fort worth", "southside"]),
    ("stockyards", "The Stockyards", ["stockyards"]),
    ("arlington", "Arlington", ["arlington"]),
    ("grapevine", "Grapevine", ["grapevine"]),
    ("irving", "Irving", ["irving", "las colinas"]),
    ("frisco", "Frisco", ["frisco"]),
    # City districts match their own city only. Addison, Coppell and Richardson
    # were filed under Plano until 2026-12-15, 45 of the 48 rows on its page.
    ("plano", "Plano", ["plano"]),
    ("mckinney", "McKinney", ["mckinney"]),
]


def http_json(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.loads(res.read().decode("utf-8"))


def http_text(url: str, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read().decode("utf-8", errors="replace")


def pretty_time(hhmm: str) -> str:
    m = re.match(r"(\d{1,2}):(\d{2})", hhmm or "")
    if not m:
        return "See details"
    h, mi = int(m.group(1)), m.group(2)
    ap = "PM" if h >= 12 else "AM"
    h = h % 12 or 12
    return f"{h}:{mi} {ap}"


def _fix_mojibake(text: str) -> str:
    """Undo an apostrophe a source turned into question marks, one per UTF-8
    byte: "George Balanchine???s The Nutcracker??", "the ???90s". In the same
    text "Oops???I" is a lost ellipsis. The two-byte "??" left
    behind by a (R) or (TM) is dropped, but only in text that also has the
    apostrophe damage -- "Say What??" is a real title."""
    broken = r"(?<=[A-Za-z])\?{3}(?=[a-z])"
    decade = r"\?{3}(?=\d0s)"
    if not re.search(f"{broken}|{decade}", text):
        return text
    text = re.sub(f"{broken}|{decade}", "\u2019", text)
    text = re.sub(r"(?<=[A-Za-z])\?{3}(?=[A-Z])", "\u2026", text)
    return re.sub(r"(?<=[A-Za-z])\?{2}(?!\?)", "", text)


# Ticketing feeds file whatever doesn't fit a segment under "festival", which
# put The Nutcracker, country bands and stand-up all in one chip, and have no
# comedy segment at all. refile_category() moves only rows with a clear signal
# in the title or the room; anything else keeps the source's category.
_COMEDY_TITLE = re.compile(r"\b(comedy|comedians?|stand[- ]?up)\b", re.I)
_COMEDY_VENUE = re.compile(r"\b(improv|comedy|laugh|hyena'?s|punch ?line)\b", re.I)
_STILL_FESTIVAL = re.compile(r"\b(festival|fest|market|fair|crawl|parade|expo)\b", re.I)
_ARTS_TITLE = re.compile(r"\b(nutcracker|christmas carol|ballet|symphony|orchestra|musical|opera|"
                         r"circus|cirque|shared reality)\b", re.I)
_MUSIC_TITLE = re.compile(r"\b(band|concert|live music)\b", re.I)
_MUSIC_VENUE = re.compile(r"\b(music hall|house of blues|granada theater|kessler|longhorn ballroom|"
                          r"poor david'?s|tulips|billy bob'?s|club dada|trees)\b", re.I)


# The city calendars file everything as "family", Medicare sessions included.
_GROWN_UPS = re.compile(r"\b(?:adults?|seniors?|medicare)\b|(?<!\d)(?:18|21|50|55)\s*\+", re.I)
_FOR_YOUNG = re.compile(r"\b(?:kids?|family|families|all ages|teens?|youth|child(?:ren)?|tots?|"
                        r"toddlers?|bab(?:y|ies)|grandparents?)\b", re.I)


def refile_category(row_) -> str:
    """The category a listing should show under. See the note above."""
    cat, name = row_.get("category"), str(row_.get("name") or "")
    venue = _split_area(row_.get("area") or "")[0] or ""
    if cat in ("festival", "arts", "music", "nightlife", "food"):
        if _COMEDY_TITLE.search(name) or _COMEDY_VENUE.search(venue):
            return "comedy"
    if cat == "family" and _GROWN_UPS.search(name) and not _FOR_YOUNG.search(name):
        return "community"
    if cat == "food" and re.search(r"\b(circus|cirque)\b", name, re.I):
        return "arts"
    if cat == "festival" and not _STILL_FESTIVAL.search(name):
        if _ARTS_TITLE.search(name):
            return "arts"
        if _MUSIC_TITLE.search(name) or _MUSIC_VENUE.search(venue):
            return "music"
    return cat


# Phrases that say the public gets in for nothing. Deliberately narrow: a
# false "free" sends someone to a box office without money.
_SAYS_FREE = re.compile(
    r"\b(?:free admission|admission is free|free to attend|free (?:and|&) open to the public|"
    r"free (?:public |community |holiday )?(?:event|wonderland|celebration|festival|workout|concert)|"
    r"free community \w+)\b", re.I)
# ...unless the same sentence puts a condition on it.
_FREE_CONDITION = re.compile(
    r"\b(?:members?|with (?:purchase|paid|admission|a |your)|when you|if you|until|before \d|"
    r"kids?|children|ages?|under \d+|ladies|military|seniors?|students?|residents?|"
    r"not (?:a )?free)\b", re.I)


def says_free(row_) -> bool:
    """True when a listing with no price states that entry is free."""
    text = f"{row_.get('name') or ''}. {row_.get('description') or ''}"
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if _SAYS_FREE.search(sentence) and not _FREE_CONDITION.search(sentence):
            return True
    return False


def place_from_description(row_):
    """The venue a description names, for a row whose `area` is only a city:
    "... to TUPPS Brewery in McKinney." Display only. It is kept out of `area`
    because uid, dedupe and the /event/ slug are all built from that."""
    city = str(row_.get("area") or "").strip()
    if city.lower() not in DFW_CITIES:
        return None
    found = {m.group(1) for m in re.finditer(
        r"\b(?:at|to|inside|into) (?:the )?((?:[A-Z0-9][\w'’&.-]*)(?: (?:[A-Z0-9][\w'’&.-]*|of|and|&)){0,5})"
        r" in (?:downtown )?" + re.escape(city) + r"\b", row_.get("description") or "")}
    if len(found) != 1:
        return None
    name = found.pop()
    return name if _is_real_venue(name) else None


# Listings that are not something to go to: a parking pass or an arena suite
# sold beside the real show, and "we're closed" notices off city calendars.
# Mirrored by isNotAnEvent() in js/sources.js, for eventbrite.json.
_NOT_EVENT_TITLE = re.compile(
    r"^(?:parking\b|suites?\s*:)|\bparking (?:pass|only)\b|\bholiday hours\b|^closed\b|"
    r"\b(?:library|offices?|city hall|computer lab|facilit(?:y|ies))\b.*\b(?:clos(?:ed|ure)|clos(?:es|ing) early)\b", re.I)
_NOT_EVENT_DESC = re.compile(
    r"^\s*(?:all )?(?:city )?(?:offices|facilities) (?:will be|are) closed\b", re.I)


def is_not_event(row_) -> bool:
    return bool(_NOT_EVENT_TITLE.search(str(row_.get("name") or "").strip())
                or _NOT_EVENT_DESC.search(str(row_.get("description") or row_.get("desc") or "")))


def row(name, category, area, date, time, cost, desc, url, image=None, organizer=None):
    # city is derived from the CAPPED area, not the raw one, so the stored
    # field always matches what cityOf() in js/app.js computes from the same
    # stored string.
    area = (area or "Dallas–Fort Worth").strip()[:160]
    out = {
        "name": _fix_mojibake((name or "").strip())[:140],
        "category": category or "festival",
        # 80 used to cut this before _split_area() ever saw a city: a real ICS
        # LOCATION ("The National Multicultural Western Heritage Museum, 2201
        # Dottie Lynn Pkwy, Suite 115, Fort Worth, 76120, United States") is 118
        # chars, and the venue name alone can run past 50. Once severed, no
        # downstream parsing recovers the city -- it's just gone. 160 clears
        # every real address seen so far (longest to date: 118) with margin,
        # while still bounding a feed that dumped paragraph text into LOCATION.
        # _split_area()'s "Un"-prefix noise filter stays regardless, as a
        # second line of defense if a value is ever severed anyway.
        "area": area,
        # Canonical city for the city filter, or None when `area` carries no
        # discoverable one. Deliberately NOT part of dedupe: two sources
        # reporting the same show resolve to the same city anyway, and a null
        # here must never split a duplicate pair into two cards.
        "city": _city_of(area),
        "date": date,
        "time": time or "See details",
        "cost": cost,
        "description": _fix_mojibake((desc or "").strip())[:280],
        "url": url or "#",
        "image": image,
    }
    # {name, url} of whoever actually hosts the event, when the SOURCE knows it
    # (a city calendar is published by the city). Only written when set, so the
    # ~700 rows without one don't add bytes to a file every visitor downloads.
    # _jsonld() and updateSeo() in js/app.js prefer it over the venue guess.
    if organizer:
        out["organizer"] = organizer
    return out


# ---------------------------------------------------------------- Ticketmaster
TM_SEGMENT = {"Music": "music", "Sports": "sports", "Arts & Theatre": "arts",
              "Film": "arts", "Family": "family", "Miscellaneous": "festival"}


def fetch_ticketmaster(start, end):
    key = os.environ.get("TICKETMASTER_KEY", "").strip()
    if not key:
        return []
    out = []
    for page in range(3):  # up to 600 events
        params = urllib.parse.urlencode({
            "apikey": key,
            "latlong": f"{GEO['lat']},{GEO['lng']}",
            "radius": GEO["radius_miles"], "unit": "miles",
            "startDateTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endDateTime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "size": 200, "page": page, "sort": "date,asc",
        })
        try:
            data = http_json(f"https://app.ticketmaster.com/discovery/v2/events.json?{params}")
        except Exception as e:  # noqa: BLE001
            print(f"ticketmaster: page {page} failed: {e}", file=sys.stderr)
            break
        events = (data.get("_embedded") or {}).get("events") or []
        skipped = 0
        for ev in events:
            dates = (ev.get("dates") or {}).get("start") or {}
            venue = ((ev.get("_embedded") or {}).get("venues") or [{}])[0]
            if not is_dfw_city((venue.get("city") or {}).get("name"),
                               (venue.get("state") or {}).get("stateCode")):
                skipped += 1
                continue
            cls = (ev.get("classifications") or [{}])[0]
            seg = ((cls.get("segment") or {}).get("name"))
            price = (ev.get("priceRanges") or [{}])[0].get("min")
            genre = ((cls.get("genre") or {}).get("name") or "").strip()
            desc = f"{genre} event via Ticketmaster." if genre and genre != "Undefined" else "Live event via Ticketmaster."
            imgs = ev.get("images") or []
            img = next((im.get("url") for im in imgs
                        if im.get("ratio") == "16_9" and 500 <= (im.get("width") or 0) <= 1200),
                       imgs[0].get("url") if imgs else None)
            out.append(row(
                ev.get("name"), TM_SEGMENT.get(seg, "festival"),
                ", ".join(x for x in [venue.get("name"), (venue.get("city") or {}).get("name")] if x),
                dates.get("localDate"), pretty_time(dates.get("localTime", "")),
                round(price) if isinstance(price, (int, float)) else None,
                desc, ev.get("url"), img,
            ))
        if skipped:
            print(f"ticketmaster: page {page} dropped {skipped} non-DFW events")
        if page >= int((data.get("page") or {}).get("totalPages", 1)) - 1:
            break
    print(f"ticketmaster: {len(out)} events")
    return out


# -------------------------------------------------------------------- SeatGeek
def sg_category(tax_name: str) -> str:
    t = (tax_name or "").lower()
    if re.search(r"sports|nba|nfl|mlb|nhl|mls|soccer|baseball|basketball|football|hockey|racing|rodeo", t):
        return "sports"
    if re.search(r"concert|music", t):
        return "music"
    if re.search(r"theater|broadway|classical|opera|ballet|dance|literary", t):
        return "arts"
    if "comedy" in t:
        return "nightlife"
    if "family" in t:
        return "family"
    return "festival"


def fetch_seatgeek(start, end):
    cid = os.environ.get("SEATGEEK_CLIENT_ID", "").strip()
    if not cid:
        return []
    out = []
    for page in range(1, 4):  # up to 300 events
        params = urllib.parse.urlencode({
            "client_id": cid,
            "lat": GEO["lat"], "lon": GEO["lng"], "range": f"{GEO['radius_miles']}mi",
            "datetime_local.gte": start.strftime("%Y-%m-%dT00:00:00"),
            "datetime_local.lte": end.strftime("%Y-%m-%dT23:59:59"),
            "per_page": 100, "page": page,
        })
        try:
            data = http_json(f"https://api.seatgeek.com/2/events?{params}")
        except Exception as e:  # noqa: BLE001
            print(f"seatgeek: page {page} failed: {e}", file=sys.stderr)
            break
        events = data.get("events") or []
        skipped = 0
        for ev in events:
            dt = ev.get("datetime_local") or ""
            venue = ev.get("venue") or {}
            if not is_dfw_city(venue.get("city"), venue.get("state")):
                skipped += 1
                continue
            price = (ev.get("stats") or {}).get("lowest_price")
            tax = ((ev.get("taxonomies") or [{}])[0]).get("name", "")
            out.append(row(
                ev.get("short_title") or ev.get("title"), sg_category(tax),
                ", ".join(x for x in [venue.get("name"), venue.get("city")] if x),
                dt[:10] or None, pretty_time(dt[11:16]),
                round(price) if isinstance(price, (int, float)) else None,
                f"{(ev.get('type') or 'live').replace('_', ' ')} event via SeatGeek.",
                ev.get("url"),
                ((ev.get("performers") or [{}])[0]).get("image"),
            ))
        if skipped:
            print(f"seatgeek: page {page} dropped {skipped} non-DFW events")
        if len(events) < 100:
            break
    print(f"seatgeek: {len(out)} events")
    return out


# ------------------------------------------------------------------- ICS feeds
def unfold_ics(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    for line in lines:
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def parse_ics_datetime(val: str):
    val = val.strip()
    m = re.match(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})(Z)?)?", val)
    if not m:
        return None, None
    if m.group(7):
        # UTC ("...T003000Z"). Localist feeds (calendar.unt.edu) write every
        # timed event this way; read literally, a 7:30 PM concert became
        # 12:30 AM on the NEXT day.
        dt = datetime(*(int(g) for g in m.groups()[:6]), tzinfo=timezone.utc)
        local = dt.astimezone(ZoneInfo("America/Chicago"))
        return local.strftime("%Y-%m-%d"), pretty_time(local.strftime("%H:%M"))
    date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    time = pretty_time(f"{m.group(4)}:{m.group(5)}") if m.group(4) else "All day"
    return date, time


# Many calendars (anything running The Events Calendar plugin) ship a
# CATEGORIES line per event. Without this every ICS row landed in the catch-all
# "festival" bucket, which made the vibe filters useless for those venues.
# Matched as substrings, longest first, so "Live Music" wins before "Music".
ICS_CATEGORY = [
    ("live music", "music"), ("concert", "music"), ("music", "music"),
    ("nightlife", "nightlife"), ("bar", "nightlife"),
    ("comedy", "arts"), ("theatre", "arts"), ("theater", "arts"),
    ("performing arts", "arts"), ("galler", "arts"), ("museum", "arts"),
    ("art", "arts"),
    ("food", "food"), ("dining", "food"), ("restaurant", "food"),
    ("market", "market"), ("farmers", "market"),
    ("sports", "sports"), ("rodeo", "sports"), ("equestrian", "sports"),
    ("outdoor", "outdoors"), ("hike", "outdoors"), ("nature", "outdoors"),
    ("park", "outdoors"),
    ("family", "family"), ("kids", "family"), ("children", "family"),
    ("festival", "festival"),
]


def ics_category(raw: str, default: str) -> str:
    """Map an ICS CATEGORIES value onto our vocabulary. An event can carry
    several ('Live Music,Special Event'); first recognised one wins. Falls back
    to the feed's configured category so a hand-tuned feed keeps its label."""
    text = (raw or "").lower()
    if not text:
        return default
    for needle, cat in ICS_CATEGORY:
        if needle in text:
            return cat
    return default


ICS_ATTEMPTS = 3

# Pause between ICS attempts: short for a blip, long after a rate limit. UNT's
# Localist feed answered 429 on 7 of the 39 nightly runs between 2026-11-15
# and 2026-11-29 (once on all three attempts, 10s apart, which zeroed the feed
# and turned the job red). It takes the server 20-43s to BUILD the file and
# then serves a cached copy for 10 minutes (cache-control: max-age=600), so a
# retry 10s later lands in the middle of the same build and a retry after the
# build gets the cached file in under a second -- observed 2026-11-30: 21s for
# the first request, 0.8s for the next. Wait out a build, never hammer one.
ICS_RETRY_PAUSE = 10
ICS_RATE_LIMIT_PAUSE = 45
ICS_PAUSE_MAX = 90


def _ics_pause(err) -> int:
    """Seconds to wait after a failed ICS attempt.

    429 and 503 mean "busy, come back": wait at least ICS_RATE_LIMIT_PAUSE, or
    the host's own Retry-After when it sends a number of seconds (an HTTP-date
    is ignored), capped at ICS_PAUSE_MAX so a hostile value cannot stall the
    nightly run. Anything else -- a timeout, a 404, a refused connection -- is
    a blip, and keeps the short pause.
    """
    if isinstance(err, urllib.error.HTTPError) and err.code in (429, 503):
        try:
            asked = int((err.headers.get("Retry-After") or "").strip())
        except (ValueError, AttributeError):
            asked = 0
        return min(max(asked, ICS_RATE_LIMIT_PAUSE), ICS_PAUSE_MAX)
    return ICS_RETRY_PAUSE


def fetch_ics_feeds(start, end):
    if not FEEDS_FILE.exists():
        return []
    try:
        feeds = json.loads(FEEDS_FILE.read_text()).get("ics_feeds", [])
    except Exception as e:  # noqa: BLE001
        print(f"feeds.json unreadable: {e}", file=sys.stderr)
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for feed in feeds:
        url = feed.get("url")
        if not url:
            continue
        # Retry: whatsupfortworth.com answers in <1s but hard-timed-out from
        # the runner on 3 of 30 runs (Sep 2026), and it is the only feed here,
        # so one blip zeroed the source, dropped ~27 events and went red.
        # Per-feed yield, recorded BEFORE the fetch so a feed that never
        # answers reads 0 -- an absent key has no baseline and never alarms.
        feed_key = f"ics_feeds ({urllib.parse.urlsplit(url).hostname})"
        _SUB_YIELDS[feed_key] = 0
        # cache_bust: whatsupfortworth.com sits behind an nginx proxy cache
        # that stores the export for 30 days (max-age=2592000, keyed on the
        # full URL), so for three days in Oct 2026 the runner was handed a
        # copy whose newest event had already passed -- "0 events from 30
        # VEVENTs (30 before window)", a parse that looks healthy and a
        # source that looks dead. A per-day param is a new cache key: the
        # first run of the day reaches origin, the second gets that copy.
        fetch_url = url
        if feed.get("cache_bust"):
            sep = "&" if urllib.parse.urlsplit(url).query else "?"
            fetch_url = f"{url}{sep}ldd={start.strftime('%Y%m%d')}"
        lines = body = None
        for attempt in range(1, ICS_ATTEMPTS + 1):
            try:
                # `timeout` per feed: UNT's Localist export takes its server
                # ~43s to build (x-runtime, Nov 2026; it was <1s in Sep), so
                # the default 30s timed out on 13 of 30 runs and lost the
                # whole feed on two of them.
                body = http_text(fetch_url, timeout=feed.get("timeout", 30))
                lines = unfold_ics(body)
                break
            except Exception as e:  # noqa: BLE001
                print(f"ics feed failed ({url}, attempt {attempt}/{ICS_ATTEMPTS}): {e}",
                      file=sys.stderr)
                if attempt < ICS_ATTEMPTS:
                    time.sleep(_ics_pause(e))
        if lines is None:
            continue
        # The request succeeded but what came back is not a calendar: the
        # host answered someone it took for a bot. whatsupfortworth.com (on
        # SiteGround) hands the runner a ~205-char HTML page on about one run
        # in four since cache_bust sent every request past its proxy cache.
        # That is the host refusing us, not the feed dying, so the feed's
        # rows from the last good run are carried forward and the alarm
        # waits for BLOCKED_ALARM_RUNS in a row -- see _carry_forward().
        # Never "fixed" by posing as a browser or answering the challenge.
        if "BEGIN:VCALENDAR" not in body:
            host = urllib.parse.urlsplit(url).hostname
            streak = _blocked_streak(feed_key) + 1
            carried = _carry_forward(host, lo, hi) if streak <= BLOCKED_CARRY_RUNS else []
            _BLOCKED[feed_key] = len(carried)
            out.extend(carried)
            short = body.strip()[:600].replace("\r", " ").replace("\n", " ")
            print(f"ics ({url}): BLOCKED -- {len(body)} chars and no calendar "
                  f"({short!r}); carried forward {len(carried)} rows from the last "
                  f"run (blocked {streak} run(s) in a row)")
            continue
        # Optional per-feed knobs, all data in feeds.json:
        #   location_match -- keep only events whose LOCATION contains one of
        #     these (case-insensitive). A whole-campus feed is mostly club
        #     meetings and deadlines; its concert halls are the part we want.
        #   city -- appended to LOCATION when it doesn't already name it, so a
        #     bare "Recital Hall at the Music Building" still resolves a city.
        match = [s.lower() for s in feed.get("location_match") or []]
        city = feed.get("city")
        # Fault: a VEVENT with no parseable DTSTART or no SUMMARY. Out of
        # window, canceled and location_match misses are filters -- counted
        # separately so the log can tell them apart. whatsupfortworth.com
        # yielded 0 on two morning runs (2026-10-23/24) with no error and no
        # fault, and 28 that afternoon; the log could not say whether it had
        # served an empty calendar or a stale one (it sends a 30-day
        # max-age). The newest start date answers that: a stale copy shows
        # every event before the window.
        ev, count, total, faults = None, 0, 0, 0
        filtered = {"before window": 0, "after window": 0,
                    "canceled": 0, "location miss": 0}
        newest = ""
        for line in lines:
            if line.startswith("BEGIN:VEVENT"):
                ev = {}
            elif line.startswith("END:VEVENT") and ev is not None:
                total += 1
                date, start_time = parse_ics_datetime(ev.get("DTSTART", ""))
                title = ev.get("SUMMARY") or ""
                loc = ev.get("LOCATION") or ""
                if not (date and title):
                    faults += 1
                    ev = None
                    continue
                newest = max(newest, date)
                if date < lo:
                    filtered["before window"] += 1
                elif date > hi:
                    filtered["after window"] += 1
                elif re.match(r"(cancell?ed|postponed)\b", title, re.I):
                    filtered["canceled"] += 1
                elif match and not any(s in loc.lower() for s in match):
                    filtered["location miss"] += 1
                else:
                    area = loc or feed.get("area")
                    if city and city.lower() not in area.lower():
                        area = f"{area}, {city}"
                    out.append(row(
                        title,
                        ics_category(ev.get("CATEGORIES"),
                                     feed.get("category", "festival")),
                        area,
                        date, start_time, feed.get("cost"),
                        re.sub(r"\\n", " ", ev.get("DESCRIPTION", ""))[:280],
                        ev.get("URL") or feed.get("fallback_url"),
                    ))
                    count += 1
                ev = None
            elif ev is not None and ":" in line:
                key, _, val = line.partition(":")
                key = key.split(";", 1)[0].upper()
                if key in ("SUMMARY", "DTSTART", "LOCATION", "DESCRIPTION",
                           "URL", "CATEGORIES"):
                    ev[key] = val.replace("\\,", ",").replace("\\;", ";")
        _SUB_YIELDS[feed_key] = count
        if total:
            why = ", ".join(f"{n} {k}" for k, n in filtered.items() if n)
            detail = (f" from {total} VEVENTs, newest {newest}"
                      + (f" ({why})" if why else ""))
        else:
            # A short non-calendar body is printed WHOLE: whatsupfortworth.com
            # sometimes hands the runner a ~205-char HTML page, and its first
            # 40 chars could not say what that page was.
            short = len(body) <= 600
            head = (body.strip() if short else body.lstrip()[:40]).replace("\r", " ").replace("\n", " ")
            detail = f" -- no VEVENTs in {len(body)} chars, {'is' if short else 'starts'} {head!r}"
        print(f"ics ({url}): {count} events{detail}"
              + (f", {faults} UNPARSED" if faults else ""))
        report_parse_health(f"ics_feeds ({urllib.parse.urlsplit(url).hostname})",
                            total, faults, f"{faults} without DTSTART or SUMMARY",
                            unit="events")
    return out


# ------------------------------------------------- The Events Calendar, REST
# Sites running The Events Calendar (Modern Tribe) serve the same events two
# ways, and they are not equivalent. The ICS export (/events/?ical=1) is capped
# at 30 VEVENTs starting from now, and on whatsupfortworth.com four of the 30
# are long-running attractions already underway, so it reached only 2-3 days
# ahead: measured 2026-11-30, 26 usable events against 402 in the next 30 days
# from the REST API. The REST API (/wp-json/tribe/events/v1/events) is
# paginated and takes a date range, so it carries the whole window. Its
# robots.txt allows /wp-json/. Configured in feeds.json's tribe_rest.
REST_PER_PAGE = 50
REST_MAX_PAGES = 12
REST_PAGE_PAUSE = 1.0

# Hosts whose REST fetch delivered FRESH rows this run (not carried forward).
# _prefer_rest() drops those hosts' ICS rows: the REST rows are a superset, and
# keeping both would leave near-duplicates for dedupe to guess at.
_REST_FRESH = set()


def _rest_text(fragment) -> str:
    """Plain text from a field Tribe delivers as HTML with entities
    (`Tea Around Town&#174;`, `<p>...</p>`)."""
    t = re.sub(r"<br\s*/?>|</p>", " ", str(fragment or ""), flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", _html.unescape(t)).strip()


def _rest_cost(raw):
    """Tribe's `cost` is free text: '', 'Free', '$25', '$20 - $40', 'From $15'.
    A number when one can be read (the lowest, which is how every feed price on
    this site is treated), 0 for free, None when it says nothing."""
    t = str(raw or "").strip()
    if not t:
        return None
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", t.replace(",", ""))]
    if nums:
        low = min(nums)
        return int(low) if low == int(low) else low
    return 0 if re.search(r"\bfree\b", t, re.I) else None


def _rest_city(raw) -> str | None:
    """The venue city with a trailing state removed. whatsupfortworth.com
    lists the Dock Bookshop's open mics in "Fort Worth Tx" -- the venue field
    is free text -- which is_dfw_city() rightly does not recognise, so three
    real Fort Worth events were filtered as off-area until this."""
    c = re.sub(r"[,\s]+(?:tx|texas)\.?$", "", _rest_text(raw), flags=re.I).strip(" ,")
    return c or None


def fetch_tribe_rest(start, end):
    """Events from The Events Calendar's REST API, one source per site in
    feeds.json's tribe_rest ({url, source, area, category, fallback_url}).

    The unit for parse health is the event: one with no title or no readable
    start is a fault (the schema moved); before-window, off-area and canceled
    ones are filters. A response that is not JSON and is a short HTML page is
    the host's bot challenge (whatsupfortworth.com sends the same ~205-char
    page here as for ICS) and is handled exactly like a blocked ICS feed:
    last night's rows are carried forward, and the alarm waits for
    BLOCKED_ALARM_RUNS in a row. Never answered or worked around.
    """
    _REST_FRESH.clear()
    if not FEEDS_FILE.exists():
        return []
    try:
        sites = json.loads(FEEDS_FILE.read_text()).get("tribe_rest", [])
    except Exception as e:  # noqa: BLE001
        print(f"feeds.json unreadable: {e}", file=sys.stderr)
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for site in sites:
        base = site.get("url")
        if not base:
            continue
        host = urllib.parse.urlsplit(base).hostname
        key = f"tribe_rest ({host})"
        _SUB_YIELDS[key] = 0
        label = site.get("source") or host
        default_cat = site.get("category", "festival")
        # venues: {name: area} for a site whose venue records carry only a
        # name -- Lost Oak's are "Burleson" and "Boerne", with no city or
        # address -- so the DFW gate below has nothing to read. A city-less
        # venue in the map takes that area (and its last part as the city);
        # one NOT in the map is off-area, since an unmapped name is exactly
        # how the Hill Country location would get in. skip_titles: title
        # substrings that are not events (case sales, standing happy hours,
        # "closed"), dropped as a filter.
        venues = {k.lower(): v for k, v in (site.get("venues") or {}).items()}
        skips = [s.lower() for s in site.get("skip_titles") or []]
        rows, listed, faults, total_pages = [], 0, 0, 1
        filtered = {"before window": 0, "off area": 0, "canceled": 0, "skipped title": 0}
        blocked = None
        page = 1
        while page <= min(total_pages, site.get("max_pages", REST_MAX_PAGES)):
            q = urllib.parse.urlencode({"start_date": lo, "end_date": hi,
                                        "per_page": site.get("per_page", REST_PER_PAGE),
                                        "page": page})
            data = None
            for attempt in (1, 2):
                try:
                    body = http_text(f"{base}?{q}", timeout=site.get("timeout", 30))
                except Exception as e:  # noqa: BLE001
                    print(f"tribe rest failed ({label}, page {page}, attempt {attempt}/2): {e}",
                          file=sys.stderr)
                    if attempt == 1:
                        time.sleep(_ics_pause(e))
                    continue
                try:
                    data = json.loads(body)
                except ValueError:
                    if page == 1 and body.lstrip()[:1] == "<" and len(body) < 2000:
                        blocked = body.strip()[:600].replace("\r", " ").replace("\n", " ")
                    else:
                        print(f"tribe rest ({label}, page {page}): not JSON "
                              f"({len(body)} chars, starts {body.lstrip()[:40]!r})",
                              file=sys.stderr)
                        faults += 1
                break
            if data is None or not isinstance(data, dict):
                break
            total_pages = int(data.get("total_pages") or 1)
            for ev in data.get("events") or []:
                listed += 1
                title = _rest_text(ev.get("title"))
                m = re.match(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})", str(ev.get("start_date") or ""))
                if not (title and m):
                    faults += 1
                    continue
                date, hhmm = m.group(1), m.group(2)
                if date < lo or date > hi:
                    filtered["before window"] += 1
                    continue
                if re.match(r"(cancell?ed|postponed)\b", title, re.I):
                    filtered["canceled"] += 1
                    continue
                if any(s in title.lower() for s in skips):
                    filtered["skipped title"] += 1
                    continue
                venue = ev.get("venue") if isinstance(ev.get("venue"), dict) else {}
                city = _rest_city(venue.get("city"))
                mapped = None
                if venues and not city:
                    mapped = venues.get(_rest_text(venue.get("venue")).lower())
                    if not mapped:
                        filtered["off area"] += 1
                        continue
                    city = mapped.rsplit(",", 1)[-1].strip()
                if not is_dfw_city(city, _rest_text(venue.get("stateprovince") or venue.get("state"))):
                    filtered["off area"] += 1
                    continue
                parts = [_rest_text(venue.get("venue")), _rest_text(venue.get("address")),
                         city, _rest_text(venue.get("zip"))]
                area = mapped or ", ".join(x for x in parts if x) or site.get("area")
                if city and city.lower() not in area.lower():
                    area = f"{area}, {city}"
                cats = " ".join(_rest_text(c.get("name")) for c in ev.get("categories") or []
                                if isinstance(c, dict))
                link = ev.get("url") or ""
                if not link.startswith(("http://", "https://")):
                    link = site.get("fallback_url")
                img = ev.get("image")
                img = img.get("url") if isinstance(img, dict) else None
                rows.append(row(
                    title, ics_category(cats, default_cat), area, date,
                    "All day" if ev.get("all_day") else pretty_time(hhmm),
                    _rest_cost(ev.get("cost")), _rest_text(ev.get("description")),
                    link, img))
            page += 1
            if page <= min(total_pages, site.get("max_pages", REST_MAX_PAGES)):
                # page_pause: a site's robots.txt Crawl-delay (Lost Oak's is 10).
                time.sleep(site.get("page_pause", REST_PAGE_PAUSE))
        if blocked is not None:
            streak = _blocked_streak(key) + 1
            carried = _carry_forward(host, lo, hi) if streak <= BLOCKED_CARRY_RUNS else []
            _BLOCKED[key] = len(carried)
            out.extend(carried)
            print(f"tribe rest ({label}): BLOCKED -- {blocked!r}; carried forward "
                  f"{len(carried)} rows from the last run (blocked {streak} run(s) in a row)")
            continue
        _SUB_YIELDS[key] = len(rows)
        if rows:
            _REST_FRESH.add(host)
        out.extend(rows)
        why = ", ".join(f"{n} {k}" for k, n in filtered.items() if n)
        print(f"tribe rest ({label}): {len(rows)} events from {listed} listed over "
              f"{min(page - 1, total_pages)} page(s)" + (f" ({why})" if why else "")
              + (f", {faults} UNPARSED" if faults else ""))
        report_parse_health(key, listed, faults,
                            f"{faults} missing title or start_date", unit="listed events")
    return out


def _prefer_rest(sources):
    """`sources` ([(name, rows)]) with the CARRIED-FORWARD ICS rows of every
    host whose REST fetch delivered fresh rows removed.

    Only those: when the ICS feed answered normally its rows are fresh, the
    REST rows come first in the order and win dedupe, and an event only the
    ICS feed has survives. But when ICS is blocked its rows are last night's
    copy of THIS host's rows by link host -- which, once REST is the source,
    means last night's REST rows -- so they would shadow tonight's fresh ones
    in dedupe. Health counts are taken BEFORE this, so the ICS feed's own
    yield and blocked bookkeeping are unchanged."""
    stale = {h for h in _REST_FRESH if f"ics_feeds ({h})" in _BLOCKED}
    if not stale:
        return sources
    return [(n, [r for r in got
                 if urllib.parse.urlsplit(r.get("url") or "").hostname not in stale])
            if n == "ics_feeds" else (n, got) for n, got in sources]

# ------------------------------------------------------------------- CivicPlus
# Six DFW suburbs run their city calendar on CivicPlus, which publishes the
# same RSS at the same path on every one of them -- so this is ONE parser for
# six sources, and adding a seventh city is one line in feeds.json.
#
# This is the suburban civic layer the ticketing APIs never see: library
# programs, rec-centre classes, plant swaps, city festivals. Measured
# 2026-09-11 across Garland, Cedar Hill, Grapevine, McKinney, Frisco and
# Lancaster: 379 items, 317 of them absent from live-events.json.
#
# THE pubDate IS NOT THE EVENT DATE. It is when the listing was published --
# Garland's first item carried pubDate 22 May for an event on 11 September.
# The real date, time and address live inside the HTML-escaped <description>
# on a fixed CivicPlus template, which is what the regexes below read. Parsing
# pubDate instead would silently file every event under the wrong day, and the
# feed would still look like it was working.
#
# The window is a rolling ~14 days, not DAYS_AHEAD -- these feeds simply do
# not publish further out, so this source thins toward the end of the month
# where Ticketmaster does not.
CIVICPLUS_PATH = "/RSSFeed.aspx?ModID=58&CID=All-calendar.xml"

_CP_ITEM = re.compile(r"<item>(.*?)</item>", re.S | re.I)
_CP_TAG = lambda t: re.compile(rf"<{t}>(.*?)</{t}>", re.S | re.I)
_CP_TITLE, _CP_LINK, _CP_DESC = _CP_TAG("title"), _CP_TAG("link"), _CP_TAG("description")
_CP_DATE = re.compile(r"Event date:\s*</strong>\s*([A-Za-z]+ \d{1,2}, \d{4})", re.I)
# Multi-day items say "Event dates:" (plural) and give a range. Until
# 2026-10-02 only the singular form was read, so every run -- a week-long
# kids' camp, an 11-day musical -- was silently dropped; the parse-health
# counters surfaced it the day they were added.
_CP_DATES = re.compile(r"Event dates:\s*</strong>\s*([A-Za-z]+ \d{1,2}, \d{4})"
                       r"\s*-\s*([A-Za-z]+ \d{1,2}, \d{4})", re.I)
# "12:00 AM - 11:59 PM" is CivicPlus for "no time given", not a midnight start.
# Briefly applied to multi-day runs only: blanked on a single day, it let
# dedupe()'s identical-title pass -- which then compared no venue -- merge
# McKinney's "National Night Out" into Cedar Hill's. That pass checks venues
# since 2026-10-02, so the rule applies to every item.
_CP_ALLDAY = re.compile(r"Event Time:\s*</strong>\s*12:00\s*AM\s*-\s*11:59\s*PM", re.I)
# A run longer than this would put the same row on every day of the month.
# What reaches it in practice is a months-long training course, not an outing.
CP_MAX_RUN_DAYS = 31
CP_RETRY_PAUSE = 20
_CP_TIME = re.compile(r"Event Time:\s*</strong>\s*(\d{1,2}:\d{2}\s*[AP]\.?M\.?)", re.I)
_CP_LOC = re.compile(r"Location:\s*</strong>(.*?)(?:<strong>|\Z)", re.I | re.S)
_CP_BODY = re.compile(r"Description:\s*</strong>(.*)\Z", re.I | re.S)
# "Grapevine, TX 76051" -- the one field in the block that is always present.
# CivicPlus publishes no venue NAME, only a street line (sometimes) and this.
#
# ANCHORED to a whole line, and applied per line rather than to the flattened
# block. The first version ran over the collapsed text and, because `.` and
# space are in the city class, greedily matched "Broadway Blvd. Garland" out
# of "4845 Broadway Blvd. Garland, TX 75043" -- which is not a DFW city, so
# is_dfw_city() then dropped 104 of Garland's 105 events. Grapevine was the
# only city that survived, purely because its block carries no street line.
_CP_CITY = re.compile(r"^(.*?),\s*(?:TX|Texas)\.?\s*\d{5}", re.I)


def _cp_lines(html_fragment: str) -> list[str]:
    """The Location block split back into its <br>-separated lines. The city
    has to be read from its OWN line; flattening the block first is what made
    the street run into it."""
    parts = re.split(r"<br\s*/?>|\n", html_fragment or "", flags=re.I)
    return [x for x in (_cp_text(p) for p in parts) if x]


# Words that make a trailing phrase a PLACE rather than part of the title.
# Checked as the first OR last word, because English puts the type last
# ("South Garland Library") and Spanish puts it first ("Biblioteca Central").
_CP_VENUE_WORDS = {
    "library", "libraries", "biblioteca", "center", "centre", "hall", "canyon",
    "museum", "theatre", "theater", "gallery", "garden", "gardens", "park",
    "pool", "complex", "plaza", "branch", "station", "studio", "annex",
    "campus", "arena", "field", "house", "commons", "pavilion", "amphitheater",
}

# " at the South Garland Library", " de la Biblioteca Central". Stops at a "/"
# so the bilingual titles ("... at the South Garland Library / Arte de
# Teselado") keep their Spanish half. Requires the phrase to start with a
# capital, which is what keeps it off ordinary prose ("Look at the stars").
_CP_AT = re.compile(r"\s+(?:at|de la|en la)\s+(?:the\s+)?"
                    r"(?P<venue>[A-Z][^/]*?)\s*(?=/|$)")


def _cp_venue_from_title(title: str):
    """(title without the location phrase, venue) — or (title, None).

    Garland appends the branch to every listing, which is why this exists:
    with the venue left in the title, two different programs in one building
    share {garland, library, north} and _same_event() merges them. Lifting it
    out fixes the dedupe AND reads better, since the place then shows up as
    the venue instead of as a street number.

    The phrase must look like a PLACE, not just follow the word "at" —
    "Days at Dogwood Canyon Podcast" ends on "Podcast" and is left alone,
    while "at Dogwood Canyon" is not.
    """
    m = _CP_AT.search(title or "")
    if not m:
        return title, None
    venue = m.group("venue").strip(" .,-–—")
    words = [w.strip(".,!?()").lower() for w in venue.split()]
    if not (2 <= len(words) <= 7):
        return title, None
    if not (words[0] in _CP_VENUE_WORDS or words[-1] in _CP_VENUE_WORDS):
        return title, None
    clean = (title[:m.start()] + title[m.end():]).strip(" -–—/")
    # Cutting out of the middle of a bilingual title leaves "(Ages 6-12)/ Arte"
    clean = re.sub(r"\s*/\s*", " / ", clean).strip()
    # Never trade a real title for a venue: if removing the phrase leaves
    # nothing meaningful, the phrase WAS the title ("Central Library Open
    # House"), so keep the row exactly as it came.
    if len(clean) < 6:
        return title, None
    return clean, venue


def _cp_street(loc_fragment: str):
    """The address line(s) above the "City, TX ZIP" line, or None.

    Load-bearing for DEDUPE, not for display. Every row from one city
    otherwise reports the same `area`, which makes _venue_tokens() identical
    for all of them and neutralises the venue clause in _same_event() -- two
    unrelated Garland library programs an hour apart then merge on a shared
    title word like "Library". Measured 2026-09-11: that silently ate 57 of
    Garland's 104 events. The street is what tells one branch from another.
    """
    lines = _cp_lines(loc_fragment)
    for i, line in enumerate(lines):
        if _CP_CITY.match(line):
            street = ", ".join(lines[:i]).strip(" ,")
            return street or None
    return None


def _cp_find_city(loc_fragment: str):
    for line in _cp_lines(loc_fragment):
        m = _CP_CITY.match(line)
        if m:
            city = m.group(1).strip(" .,")
            # A street line ("4845 Broadway Blvd.") never reaches here because
            # the pattern is anchored, but a leading suite/number can, so drop
            # anything that still carries digits.
            if city and not re.search(r"\d", city):
                return city
    return None


def _cp_text(html_fragment: str) -> str:
    """Strip the inner markup CivicPlus puts inside <description>."""
    t = re.sub(r"<br\s*/?>", " ", html_fragment or "", flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", _html.unescape(t)).strip()


def _cp_category(title: str, hints: dict, default: str) -> str:
    """Keyword map onto our vocabulary. CivicPlus RSS carries no category at
    all, so this is a guess -- which is exactly why the keywords live in
    feeds.json as DATA and can be tuned without touching this file."""
    t = (title or "").lower()
    for needle, cat in hints.items():
        if needle in t:
            return cat
    return default


def fetch_civicplus(start, end):
    """City calendars on the CivicPlus platform.

    Public records published by municipal governments, so there is no ToS
    problem of the kind that keeps Do214 disabled -- and robots.txt on these
    sites disallows `/` only for Baiduspider and Yandex. Note it DOES disallow
    `/RSS.aspx` for everyone; the calendar is at `/RSSFeed.aspx`, a different
    prefix, which is why this path is permitted and worth not "tidying".
    """
    if not FEEDS_FILE.exists():
        return []
    try:
        cfg = json.loads(FEEDS_FILE.read_text())
    except Exception as e:  # noqa: BLE001
        print(f"feeds.json unreadable: {e}", file=sys.stderr)
        return []
    sites = cfg.get("civicplus_sites", [])
    skip = tuple(k.lower() for k in cfg.get("civicplus_skip", []))
    hints = {k.lower(): v for k, v in (cfg.get("civicplus_categories") or {}).items()}
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")

    out, fetch_failed, tried = [], 0, 0
    # A city that fails to fetch is re-queued ONCE, so it is retried after the
    # rest (about a minute later) plus CP_RETRY_PAUSE. On 2026-11-12 four of
    # the six cities timed out back to back -- a CivicPlus platform blip, gone
    # by the next run -- and the site lost ~290 events for five hours.
    queue = [(site, 1) for site in sites]
    paused = False
    for site, attempt in queue:                # grows while iterating, by design
        base = (site.get("site") or "").rstrip("/")
        url = site.get("url") or (base + CIVICPLUS_PATH if base else None)
        if not url:
            continue
        # The city that PUBLISHES the calendar hosts what is on it -- library
        # branches and parks are its departments -- so it is the schema.org
        # organizer, not the room ("North Garland Library" stays the location)
        # and not the event's own city: Cedar Hill's calendar lists a fair at a
        # Lancaster address that Cedar Hill still runs. `organizer` in
        # feeds.json overrides the name for a "Town of" suburb.
        org = ({"name": site.get("organizer") or f"City of {site['city']}",
                "url": f"{base}/"}
               if site.get("city") and base else None)
        if attempt == 1:
            tried += 1
        elif not paused:
            time.sleep(CP_RETRY_PAUSE)
            paused = True
        try:
            xml = http_text(url)
        except Exception as e:  # noqa: BLE001
            if attempt == 1:
                print(f"civicplus failed ({url}): {e}; retrying after the other cities",
                      file=sys.stderr)
                queue.append((site, 2))
            else:
                print(f"civicplus failed again ({url}): {e}", file=sys.stderr)
                fetch_failed += 1
            continue

        # Faults (the shared template moved: an item no longer carries the
        # title or the "Event date:" block, or the date stopped parsing) are
        # counted apart from the filters below them -- see report_parse_health.
        kept = muted = offarea = long_run = placed_out = 0
        # Optional per-city `skip_locations` (feeds.json): Location-block
        # substrings to drop, case-insensitive. Bedford's calendar is ~95%
        # senior-center classes at one address (billiards, euchre, dominoes)
        # whose titles share no word to skip on, and ~110 a run would swamp a
        # day's listings. A filter, counted apart from municipal and off-area.
        loc_skip = tuple(x.lower() for x in site.get("skip_locations") or [])
        faults = {"no_title_or_date": 0, "bad_date": 0}
        items = _CP_ITEM.findall(xml)
        for raw in items:
            item = _html.unescape(raw)
            tm, dm = _CP_TITLE.search(item), _CP_DATE.search(item)
            rm = None if dm else _CP_DATES.search(item)
            if not (tm and (dm or rm)):
                faults["no_title_or_date"] += 1
                continue
            title = _cp_text(tm.group(1))
            # Municipal business is not an outing. The list is data in
            # feeds.json because every city words its agendas differently.
            if any(k in title.lower() for k in skip):
                muted += 1
                continue
            try:
                first = datetime.strptime((dm or rm).group(1), "%B %d, %Y")
                last = datetime.strptime(rm.group(2), "%B %d, %Y") if rm else first
            except ValueError:
                faults["bad_date"] += 1
                continue
            span = (last - first).days + 1
            if span < 1:
                faults["bad_date"] += 1         # ends before it starts
                continue
            if span > CP_MAX_RUN_DAYS:
                long_run += 1
                continue
            # One row per day, like every other recurring listing: the site is
            # "pick a day", so day 3 of a camp has to be on day 3's list.
            # _feed_id() carries the date, so the calendar UIDs stay distinct.
            dates = [d for d in ((first + timedelta(days=i)).strftime("%Y-%m-%d")
                                 for i in range(span)) if lo <= d <= hi]
            if not dates:
                continue

            loc = _CP_LOC.search(item)
            if loc_skip and loc and any(x in _cp_text(loc.group(1)).lower() for x in loc_skip):
                placed_out += 1
                continue
            city = (_cp_find_city(loc.group(1)) if loc else None) or site.get("city")
            street = _cp_street(loc.group(1)) if loc else None
            # The venue named in the TITLE beats the address line: "North
            # Garland Library" is both better dedupe input and better reading
            # than "3845 Saturn Rd." `title` is rewritten without it.
            title, titled_venue = _cp_venue_from_title(title)
            place = titled_venue or street
            # The repo rule for every city-reporting source. A feed that starts
            # syndicating a neighbouring metro's events gets caught here.
            if not is_dfw_city(city, "TX"):
                offarea += 1
                continue

            tmm = None if _CP_ALLDAY.search(item) else _CP_TIME.search(item)
            body = _CP_BODY.search(item)
            desc = _cp_text(body.group(1)) if body else ""
            if rm:
                # The feed gives a range, not which days have a show -- say so.
                desc = (f"Runs {first:%b} {first.day} – {last:%b} {last.day}. " + desc).strip()
            # "<street>, <City>" when the feed gives a street, else the bare
            # city. CivicPlus publishes no venue NAME, so _split_area() reads
            # the street as the venue -- which is what makes dedupe able to
            # tell two library branches apart. _is_real_venue() rejects
            # street-shaped names, so none of them becomes a venue page.
            for date in dates:
                out.append(row(
                    title,
                    _cp_category(title, hints, site.get("category", "family")),
                    f"{place}, {city}" if place else city,
                    date,
                    (tmm.group(1).upper().replace(".", "") if tmm else None),
                    site.get("cost"),
                    desc,
                    _CP_LINK.search(item).group(1).strip() if _CP_LINK.search(item) else base,
                    organizer=org,
                ))
                kept += 1
        # Reported separately on purpose. One combined "filtered" count is
        # what disguised a city-parsing bug as a working noise filter.
        label = site.get("city") or url
        bad = sum(faults.values())
        detail = ", ".join(f"{v} {k}" for k, v in faults.items() if v)
        print(f"civicplus ({label}): {kept} events"
              + (f", {muted} municipal" if muted else "")
              + (f", {placed_out} at skipped locations" if placed_out else "")
              + (f", {offarea} off-area" if offarea else "")
              + (f", {long_run} over {CP_MAX_RUN_DAYS} days" if long_run else "")
              + (f", {bad} UNPARSED ({detail})" if bad else ""))
        report_parse_health(f"civicplus ({label})", len(items), bad, detail,
                            unit="feed items")
    # One city's feed failing is a blip (McKinney 403'd once, 2026-09-20);
    # most of them failing at once is the platform moving the path.
    report_parse_health("civicplus", tried, fetch_failed, f"{fetch_failed} fetch",
                        cause="the cities' sites did not answer (twice) -- check whether "
                              "CivicPlus is down before changing code",
                        unit="city feeds")
    return out


def _jsonld_start(val) -> tuple:
    """("YYYY-MM-DD", "HH:MM" or "") from a schema.org startDate, or ("", "").

    Parsed, not sliced. speeddatingdallas.com wrote "2026-10-4T16:00:00"
    (unpadded day); [:10] made that "2026-10-4T", which crashed the site-wide
    calendar.ics and with it the whole nightly build (2026-10-02), and [11:16]
    read its time as "6:00:" -- a 4 PM event listed at 6 AM."""
    m = re.match(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2}))?",
                 str(val or ""))
    if not m:
        return "", ""
    y, mo, d, hh, mm = m.groups()
    try:
        date = datetime(int(y), int(mo), int(d)).strftime("%Y-%m-%d")
    except ValueError:
        return "", ""
    return date, (f"{int(hh):02d}:{mm}" if hh else "")


# -------------------------------------------------------------------- Prekindle
def fetch_prekindle(start, end):
    """Local venues that sell through Prekindle. Their public listing page
    (prekindle.com/events/<slug>) embeds a schema.org JSON-LD array of
    upcoming events — machine-readable without any API key."""
    if not FEEDS_FILE.exists():
        return []
    try:
        pages = json.loads(FEEDS_FILE.read_text()).get("prekindle_pages", [])
    except Exception:  # noqa: BLE001
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    # Two units: a venue PAGE that stopped carrying parseable JSON-LD, and a
    # listed EVENT inside one that lost its name or startDate. `past` is a
    # filter, not a fault.
    page_faults = dict.fromkeys(("fetch", "no_jsonld", "bad_json"), 0)
    listed = ev_faults = tried = 0
    for p in pages:
        venue, area = p.get("venue", "Venue"), p.get("area", "Dallas")
        url = p.get("url") or (p.get("slug") and f"https://www.prekindle.com/events/{p['slug']}")
        if not url:
            continue
        tried += 1
        # Per-venue yield, set before the fetch so a failed page reads 0 --
        # the same shape as ics_feeds. The prekindle total drifted 74 -> 50
        # over October while Three Links (moved to TicketWeb) and Sundown at
        # Granada (stopped ticketing) each went to 0; a gradual slide never
        # trips the 50% rule, and a venue going dark never trips the zero
        # rule while the other five keep the total up.
        venue_key = f"prekindle ({venue})"
        _SUB_YIELDS[venue_key] = 0
        try:
            html = http_text(url)
        except Exception as e:  # noqa: BLE001
            print(f"prekindle failed ({venue}): {e}", file=sys.stderr)
            page_faults["fetch"] += 1
            continue
        m = re.search(r'application/ld\+json[^>]*>(.*?)</script>', html, re.S)
        if not m:
            print(f"prekindle ({venue}): no JSON-LD block")
            page_faults["no_jsonld"] += 1
            continue
        try:
            events = json.loads(m.group(1))
        except Exception as e:  # noqa: BLE001
            print(f"prekindle ({venue}): bad JSON-LD: {e}", file=sys.stderr)
            page_faults["bad_json"] += 1
            continue
        count = 0
        for ev in events if isinstance(events, list) else [events]:
            listed += 1
            date, _ = _jsonld_start(ev.get("startDate") if isinstance(ev, dict) else None)
            if not (isinstance(ev, dict) and ev.get("name") and date):
                ev_faults += 1
                continue
            if not lo <= date <= hi:
                continue
            price = (ev.get("offers") or {}).get("price")
            try:
                cost = float(price) if price is not None else None
            except (TypeError, ValueError):
                cost = None
            desc = (ev.get("description") or "").strip()
            if not desc or desc == ev.get("name"):
                desc = f"Live at {venue}."
            out.append(row(ev["name"], p.get("category", "music"), area,
                           date, "Doors — see listing", cost, desc, ev.get("url"),
                           ev.get("image")))
            count += 1
        _SUB_YIELDS[venue_key] = count
        print(f"prekindle ({venue}): {count} events")
    report_parse_health("prekindle", tried, sum(page_faults.values()),
                        ", ".join(f"{v} {k}" for k, v in page_faults.items() if v),
                        unit="venue pages")
    report_parse_health("prekindle", listed, ev_faults,
                        f"{ev_faults} missing name or startDate", unit="listed events")
    return out


# ---------------------------------------------------------------- singles/dating
def fetch_singles_pages(start, end):
    """Singles/speed-dating event pages that embed schema.org Event JSON-LD
    directly on the listing page — no per-event page visit needed, unlike
    Prekindle. Configured in feeds.json's singles_pages.

    Evaluated 2026-08-27 alongside three lookalikes (CitySwoon, MyCheekyDate,
    TheFun.Singles): all three carry SOME JSON-LD, but only Organization/
    WebSite/BreadcrumbList — no @type Event anywhere. speeddatingdallas.com is
    the only one that actually embeds real, dated Event objects. Don't re-add
    the other three expecting a different result unless their markup changes.
    """
    if not FEEDS_FILE.exists():
        return []
    try:
        pages = json.loads(FEEDS_FILE.read_text()).get("singles_pages", [])
    except Exception:  # noqa: BLE001
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for p in pages:
        source, url = p.get("source", "Singles"), p.get("url")
        if not url:
            continue
        try:
            html = http_text(url)
        except Exception as e:  # noqa: BLE001
            print(f"singles page failed ({source}): {e}", file=sys.stderr)
            continue
        # One page carries every event, so the unit is the Event object: one
        # that lost its name or a parseable startDate is a fault (the
        # 2026-10-02 crash was one of these); past and off-area are filters.
        # Non-Event JSON-LD blocks (Organization, WebSite) are not counted.
        count = listed = faults = 0
        for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
            try:
                ev = json.loads(m.group(1))
            except (ValueError, TypeError):
                continue
            if not isinstance(ev, dict) or ev.get("@type") != "Event":
                continue
            listed += 1
            date, t = _jsonld_start(ev.get("startDate"))
            if not (ev.get("name") and date):
                faults += 1
                continue
            if not lo <= date <= hi:
                continue
            loc = ev.get("location") or {}
            addr = loc.get("address") or {}
            city, region = addr.get("addressLocality"), addr.get("addressRegion")
            if not is_dfw_city(city, region):
                continue
            area = ", ".join(x for x in [loc.get("name"), city] if x) or "Dallas"
            price = (ev.get("offers") or {}).get("price")
            try:
                cost = float(price) if price is not None else None
            except (TypeError, ValueError):
                cost = None
            time_str = pretty_time(t) if t else "See details"
            out.append(row(ev["name"], "nightlife", area, date, time_str, cost,
                           ev.get("description"),
                           (ev.get("offers") or {}).get("url") or url, ev.get("image")))
            count += 1
        print(f"singles ({source}): {count} events"
              + (f", {faults} UNPARSED" if faults else ""))
        report_parse_health(f"singles ({source})", listed, faults,
                            f"{faults} missing name or startDate", unit="listed events")
    return out


# ------------------------------------------------------------- Club listings
_CLUB_EVENT_SPLIT = 'itemtype="https://schema.org/Event"'


def _club_attr(block, prop):
    """content= of the first <meta itemprop=prop> in `block`, unescaped."""
    m = re.search(r'<meta[^>]*itemprop="%s"[^>]*content=(["\'])(.*?)\1' % prop, block, re.S)
    return _html.unescape(m.group(2)).strip() if m else None


def fetch_club_pages(start, end):
    """Night clubs whose OWN site lists dated, ticketed nights as schema.org
    Event *microdata* (itemprop attributes, not JSON-LD). Configured in
    feeds.json's club_pages; read _club_note there before adding one.

    CTRL Room and Candleroom share one Webflow template fed by their ticketing
    platform, so this is one parser for both, the way Prekindle is. Everything
    is on the listing page; no per-event visit.

    The start time is read from the <time> element's VISIBLE text ("November
    14, 2026 10:00 PM"), not its attribute: the two sites spell the attribute
    differently (datetime="2026-11-14 10:00 pm" vs data-raw="2026-11-14
    22:00") and the text is the one thing they share.

    `venue` in the config is the display name and wins over the page's own
    ("CTRL Room Dallas"), so the row dedupes against the same night arriving
    from Eventbrite as "Ctrl Room, Dallas".
    """
    if not FEEDS_FILE.exists():
        return []
    try:
        pages = json.loads(FEEDS_FILE.read_text()).get("club_pages", [])
    except Exception:  # noqa: BLE001
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for p in pages:
        url, venue = p.get("url"), p.get("venue")
        if not url:
            continue
        key = f"club_pages ({venue or url})"
        # 0 before the fetch, so a page that never answers still has a key
        # and can alarm -- same reasoning as the per-feed ICS yields.
        _SUB_YIELDS[key] = 0
        try:
            page = http_text(url)
        except Exception as e:  # noqa: BLE001
            print(f"club page failed ({venue or url}): {e}", file=sys.stderr)
            continue
        # One page carries every event, so the unit is the Event block. A
        # block with no name or no readable start is a fault (the template
        # moved); past, beyond the window and off-area are filters.
        count = listed = faults = 0
        for block in page.split(_CLUB_EVENT_SPLIT)[1:]:
            listed += 1
            nm = re.search(r'<(?!meta)\w+[^>]*itemprop="name"[^>]*>\s*([^<]+?)\s*<', block)
            tm = re.search(r'<time[^>]*itemprop="startDate"[^>]*>\s*([^<]+?)\s*</time>', block)
            try:
                when = datetime.strptime(tm.group(1), "%B %d, %Y %I:%M %p")
            except (AttributeError, ValueError):
                when = None
            if not (nm and when):
                faults += 1
                continue
            date = when.strftime("%Y-%m-%d")
            if not lo <= date <= hi:
                continue
            loc = block.split('itemprop="location"', 1)[-1]
            city = _club_attr(loc, "addressLocality")
            if not is_dfw_city(city, _club_attr(loc, "addressRegion")):
                continue
            place = venue or _club_attr(loc, "name")
            area = ", ".join(x for x in [place, city] if x) or "Dallas"
            link = _club_attr(block, "url")
            if not (link or "").startswith(("http://", "https://")):
                link = url
            img = re.search(r'<img[^>]*itemprop="image"[^>]*>', block)
            img = re.search(r'src="([^"]+)"', img.group(0)) if img else None
            # "Party event" is the template's placeholder, not a description.
            desc = _club_attr(block, "description")
            if desc and desc.strip().lower() == "party event":
                desc = None
            # ignore_age: CTRL Room's template writes typicalAgeRange 18- on
            # every show (18 of 18 on 2026-12-23) while its ticket pages say
            # "Must be 21+" (16 of 18 state an age, all 21+), so the markup age
            # is a default, not a policy. Say nothing rather than 18+.
            age = None if p.get("ignore_age") else re.match(
                r"(\d+)-$", _club_attr(block, "typicalAgeRange") or "")
            if age:
                desc = f"{desc} Ages {age.group(1)}+." if desc else f"Ages {age.group(1)}+."
            elif p.get("age") and not any(
                    t.lower() in _html.unescape(nm.group(1)).lower()
                    for t in p.get("age_skip_titles", [])):
                # `age` is a hand-checked policy for the whole club; shows
                # whose ticket page states no age are listed in age_skip_titles.
                desc = f"{desc} Ages {p['age']}+." if desc else f"Ages {p['age']}+."
            org = block.split('itemprop="organizer"', 1)
            organizer = None
            if len(org) == 2:
                oname = _club_attr(org[1], "name")
                ourl = re.search(r'<link[^>]*itemprop="url"[^>]*href="([^"]+)"', org[1])
                if oname and ourl:
                    organizer = {"name": venue or oname, "url": ourl.group(1)}
            out.append(row(_html.unescape(nm.group(1)), "nightlife", area, date,
                           pretty_time(when.strftime("%H:%M")), None, desc, link,
                           _html.unescape(img.group(1)) if img else None,
                           organizer=organizer))
            count += 1
        _SUB_YIELDS[key] = count
        print(f"club page ({venue or url}): {count} events from {listed} listed"
              + (f", {faults} UNPARSED" if faults else ""))
        report_parse_health(key, listed, faults,
                            f"{faults} missing name or start time", unit="listed events")
    return out


# ------------------------------------------------------------------- Eventbrite
# Eventbrite retired its public event-search API (/v3/events/search/ now 404s
# without a token, and tokens only reach events you own), so there is no
# supported way to query "events in Dallas" through the API.
#
# Their city discovery pages, however, embed a schema.org ItemList of Events —
# the same machine-readable pattern we already parse for Prekindle. As of
# 2026-07 robots.txt allows /d/ for generic user agents (it disallows their
# internal /api/v3/destination/* and /rss/ paths, which we don't touch).
# 20 events per page; we walk a few pages per city.
EVENTBRITE_PAGE = "https://www.eventbrite.com/d/{slug}/all-events/?page={page}"

# Eventbrite tags each event with its own taxonomy, which beats guessing from
# the title. Anything unmapped (or their catch-all "Other") falls through to the
# keyword pass below.
EB_CATEGORY_MAP = {
    "music": "music",
    "food & drink": "food",
    "arts": "arts", "film & media": "arts", "science & technology": "arts",
    "sports & fitness": "sports", "health & wellness": "sports",
    "travel & outdoor": "outdoors",
    "family & education": "family",
    "fashion & beauty": "market", "home & lifestyle": "market",
    "hobbies & special interest": "market",
    "seasonal & holiday": "festival", "community & culture": "festival",
    "charity & causes": "festival", "religion & spirituality": "festival",
    "business & professional": "festival", "government & politics": "festival",
    "auto, boat & air": "festival",
}
EB_KEYWORDS = [
    ("music",     r"concert|live music|\bband\b|orchestra|jazz|hip hop|open mic|karaoke"),
    ("food",      r"\bfood\b|wine|beer|brunch|tasting|dinner|cocktail|brewery|culinary|bbq"),
    ("arts",      r"\bart\b|gallery|museum|theat|painting|poetry|exhibit"),
    ("outdoors",  r"hike|hiking|\b5k\b|yoga|trail|cycling|kayak|garden"),
    ("sports",    r"tournament|rodeo|league|boxing|wrestl|\bgolf\b"),
    ("family",    r"\bkids\b|family|children|storytime|toddler"),
    ("market",    r"market|vendor|pop-?up|bazaar|craft fair|flea"),
    ("nightlife", r"party|comedy|nightclub|late night|happy hour|day party"),
    ("festival",  r"festival|\bfest\b|celebration|expo|convention"),
]


def eb_category(tags, text: str) -> str:
    for t in tags or []:
        if t.get("prefix") == "EventbriteCategory":
            mapped = EB_CATEGORY_MAP.get((t.get("display_name") or "").strip().lower())
            if mapped:
                return mapped
    low = (text or "").lower()
    for cat, pattern in EB_KEYWORDS:
        if re.search(pattern, low):
            return cat
    return "festival"


def _eb_from_server_data(html: str):
    """Preferred path: the page's own __SERVER_DATA__ blob. Richer than the
    JSON-LD — it carries start_time, the online-event flag and Eventbrite's
    category tags, none of which appear in the structured-data block."""
    i = html.find("window.__SERVER_DATA__")
    if i < 0:
        return []
    j = html.find("{", i)
    if j < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(html[j:])
        results = ((data.get("search_data") or {}).get("events") or {}).get("results") or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for e in results:
        if e.get("is_online_event") or e.get("is_cancelled"):
            continue           # a city guide wants things you can physically attend
        venue = e.get("primary_venue") or {}
        addr = venue.get("address") or {}
        out.append({
            "name": e.get("name"),
            "date": (e.get("start_date") or "")[:10],
            "time": pretty_time(e.get("start_time") or "") if e.get("start_time") else "See details",
            "venue": venue.get("name"),
            "city": addr.get("city"),
            "region": addr.get("region"),
            "desc": e.get("summary"),
            "url": (e.get("url") or "").split("?")[0],
            "image": e.get("image", {}).get("url") if isinstance(e.get("image"), dict) else e.get("image"),
            "cat": eb_category(e.get("tags"), f"{e.get('name','')} {e.get('summary','')}"),
        })
    return out


def _eb_from_jsonld(html: str):
    """Fallback if the blob above moves or is renamed: the schema.org ItemList
    is a public contract and less likely to change, but it has no start times."""
    out = []
    for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>',
                            html, re.S):
        try:
            data = json.loads(block)
        except Exception:  # noqa: BLE001
            continue
        if not (isinstance(data, dict) and data.get("@type") == "ItemList"):
            continue
        for item in data.get("itemListElement") or []:
            ev = item.get("item") or {}
            if ev.get("@type") != "Event":
                continue
            place = ev.get("location") or {}
            addr = place.get("address") or {}
            raw = str(ev.get("startDate") or "")
            out.append({
                "name": ev.get("name"), "date": raw[:10],
                "time": pretty_time(raw[11:16]) if len(raw) >= 16 else "See details",
                "venue": place.get("name"), "city": addr.get("addressLocality"),
                "region": addr.get("addressRegion"), "desc": ev.get("description"),
                "url": (ev.get("url") or "").split("?")[0], "image": ev.get("image"),
                "cat": eb_category(None, f"{ev.get('name','')} {ev.get('description','')}"),
            })
    return out


def _eb_get(url: str, label: str, attempts: int = 3):
    """Fetch a discovery page, backing off on 429. Eventbrite throttles bursts,
    and a throttled source must degrade to "no events" rather than fail the
    nightly build — every caller treats None as 'stop walking this city'."""
    for attempt in range(attempts):
        try:
            return http_text(url)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < attempts - 1:
                wait = 5 * (attempt + 1)
                print(f"eventbrite throttled ({label}), retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            print(f"eventbrite failed ({label}): {e}", file=sys.stderr)
            return None
        except Exception as e:  # noqa: BLE001
            print(f"eventbrite failed ({label}): {e}", file=sys.stderr)
            return None
    return None


def fetch_eventbrite(start, end):
    if not FEEDS_FILE.exists():
        return []
    try:
        locations = json.loads(FEEDS_FILE.read_text()).get("eventbrite_locations", [])
    except Exception:  # noqa: BLE001
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for loc in locations:
        slug = loc.get("slug")
        if not slug:
            continue
        kept = 0
        for page in range(1, int(loc.get("pages", 3)) + 1):
            html = _eb_get(EVENTBRITE_PAGE.format(slug=slug, page=page), f"{slug} p{page}")
            if html is None:
                break
            events = _eb_from_server_data(html) or _eb_from_jsonld(html)
            if not events:
                break                  # out of results, or the markup moved on us
            for e in events:
                if not (e["name"] and lo <= e["date"] <= hi):
                    continue
                if not is_dfw_city(e["city"], e["region"]):
                    continue
                out.append(row(
                    e["name"], e["cat"],
                    ", ".join(x for x in [e["venue"], e["city"]] if x),
                    e["date"], e["time"],
                    None,              # the discovery page carries no price
                    e["desc"], e["url"], e["image"],
                ))
                kept += 1
            time.sleep(2.0)            # be a polite guest on someone else's HTML
        print(f"eventbrite ({slug}): {kept} events")
    return out


# Companion to fetch_eventbrite() above: that one scrapes public discovery
# pages because Eventbrite's search API is gone. This one uses a real token,
# which only reaches events under organizations the token owner belongs to —
# i.e. events YOU create/host on Eventbrite, not a citywide search. Meant for
# self-published local listings, run locally alongside fetch_eventbrite().
EVENTBRITE_API = "https://www.eventbriteapi.com/v3"


def fetch_eventbrite_api(start, end):
    token = os.environ.get("EVENTBRITE_TOKEN", "").strip()
    if not token:
        return []
    headers = {"Authorization": f"Bearer {token}"}
    try:
        orgs = http_json(f"{EVENTBRITE_API}/users/me/organizations/", headers).get("organizations", [])
    except Exception as e:  # noqa: BLE001
        print(f"eventbrite api: failed to list organizations: {e}", file=sys.stderr)
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for org in orgs:
        org_id = org.get("id")
        if not org_id:
            continue
        kept, page = 0, 1
        while True:
            params = urllib.parse.urlencode({
                "status": "live", "order_by": "start_asc", "expand": "venue", "page": page,
            })
            try:
                data = http_json(f"{EVENTBRITE_API}/organizations/{org_id}/events/?{params}", headers)
            except Exception as e:  # noqa: BLE001
                print(f"eventbrite api: org {org_id} page {page} failed: {e}", file=sys.stderr)
                break
            for ev in data.get("events") or []:
                local = ((ev.get("start") or {}).get("local") or "")
                date = local[:10]
                if not (date and lo <= date <= hi):
                    continue
                venue = ev.get("venue") or {}
                addr = venue.get("address") or {}
                name = (ev.get("name") or {}).get("text")
                desc = (ev.get("description") or {}).get("text") or ""
                out.append(row(
                    name, eb_category(None, f"{name} {desc}"),
                    ", ".join(x for x in [venue.get("name"), addr.get("city")] if x),
                    date, pretty_time(local[11:16]) if len(local) >= 16 else "See details",
                    0 if ev.get("is_free") else None,
                    desc, ev.get("url"), (ev.get("logo") or {}).get("url"),
                ))
                kept += 1
            if not (data.get("pagination") or {}).get("has_more_items"):
                break
            page += 1
        print(f"eventbrite api (org {org_id}): {kept} events")
    return out


# ----------------------------------------------------------------------- Seated
# Seated (seated.com) is artist-direct ticketing: the artists who sell through it
# often bypass Ticketmaster entirely, which is exactly the gap it fills here.
# Its API is keyed by ARTIST, not by city — there is no "events in Dallas" query
# — so we walk a watchlist of artist UUIDs and keep only their DFW-area dates.
#
# To add an artist: open their tour page, view source, and copy the UUID out of
# `data-artist-id="..."` (that's the same id their Seated widget uses). Then add
# {artist, id} to "seated_artists" in feeds.json.
#
# Endpoint (public, no key):
#   https://cdn.seated.com/api/tour/<artist-uuid>?include=tour-events
# NOTE: tours.seated.com/api/... answers 200 with text/html (an SPA fallback) —
# it is NOT an API. Only cdn.seated.com returns application/vnd.api+json.
SEATED_API = "https://cdn.seated.com/api/tour"
SEATED_LINK = "https://link.seated.com"

def _seated_is_dfw(formatted_address: str) -> bool:
    """formatted-address looks like 'Fort Worth, TX'. Split it and hand both
    halves to the shared gate. Stricter than is_dfw_city in one way: Seated
    always reports a city, so a missing one here means malformed data, not an
    unknown-but-probably-local venue."""
    parts = [p.strip() for p in (formatted_address or "").split(",")]
    if len(parts) < 2 or not parts[0]:
        return False
    return is_dfw_city(parts[0], parts[-1])


def _seated_local_time(starts_at: str, known: bool) -> str:
    """starts-at is UTC; the widget shows it in venue-local time. Convert to
    Central. If the artist hasn't published a set time, say so rather than
    inventing midnight."""
    if not known or not starts_at:
        return "See details"
    try:
        from zoneinfo import ZoneInfo
        dt = datetime.fromisoformat(starts_at.replace("Z", "+00:00"))
        local = dt.astimezone(ZoneInfo("America/Chicago"))
        return pretty_time(local.strftime("%H:%M"))
    except Exception:  # noqa: BLE001  (no tzdata on the runner, bad timestamp…)
        return "See details"


def fetch_seated(start, end):
    if not FEEDS_FILE.exists():
        return []
    try:
        artists = json.loads(FEEDS_FILE.read_text()).get("seated_artists", [])
    except Exception:  # noqa: BLE001
        return []
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for a in artists:
        aid, name = a.get("id"), a.get("artist", "Artist")
        if not aid:
            continue
        try:
            data = http_json(f"{SEATED_API}/{aid}?include=tour-events")
        except Exception as e:  # noqa: BLE001
            print(f"seated failed ({name}): {e}", file=sys.stderr)
            continue
        artist_name = ((data.get("data") or {}).get("attributes") or {}).get("name") or name
        artist_img = ((data.get("data") or {}).get("attributes") or {}).get("image-url")
        kept = 0
        for ev in data.get("included") or []:
            if ev.get("type") != "tour-events":
                continue
            at = ev.get("attributes") or {}
            date = at.get("starts-at-date-local") or ""
            if not (lo <= date <= hi) or not _seated_is_dfw(at.get("formatted-address")):
                continue
            venue = at.get("venue-name") or ""
            city = (at.get("formatted-address") or "").split(",")[0].strip()
            desc = f"{artist_name} live at {venue}." if venue else f"{artist_name} live in {city}."
            if at.get("is-sold-out"):
                desc += " Sold out."
            out.append(row(
                artist_name, a.get("category", "music"),
                ", ".join(x for x in [venue, city] if x),
                date, _seated_local_time(at.get("starts-at"), at.get("is-starts-at-known")),
                None,  # Seated's API carries no price
                desc,
                f"{SEATED_LINK}/{ev.get('id')}" if ev.get("id") else a.get("url", "#"),
                artist_img,
            ))
            kept += 1
        print(f"seated ({artist_name}): {kept} DFW events")
    return out


# --------------------------------------------------------------------- Do214
# Do214 (DoStuff Media) publishes the DFW city calendar as JSON at the same
# paths as the HTML site, with `.json` appended:
#   https://do214.com/events/<YYYY>/<M>/<D>.json?page=N
# It is versioned (`api_version` in the payload) and key-free. robots.txt
# disallows /assets, /locales, /features, /search, /latest and *view=map — the
# event paths we walk are NOT disallowed.
#
# DISABLED BY DEFAULT — see `_disabled_because` in feeds.json. The endpoint
# 403s every non-browser User-Agent and only answers 'Mozilla/5.0', so running
# it means spoofing a browser to evade a bot block. This parser is finished and
# tested against their live payload; turn it on if Do214 grants access. Do not
# turn it on by faking the UA.
#
# Two deliberate calls here:
#  * We link to the Do214 event page, NOT the payload's `buy_url`. Those are
#    Do214's own affiliate links (etix.prf.hn/click/camref:.../pubref:dostuff),
#    so forwarding them would route our visitors through their commission —
#    and linking back is the fair trade for using their feed.
#  * Results are sorted by popularity, so `max_pages` is a quality knob, not
#    just a rate limit: page 1 is the best of the night, page 8 is the dregs.
DO214_BASE = "https://do214.com/events"
DO214_SITE = "https://do214.com"

DO214_CATEGORY = {
    "music/nightlife": "music",
    "arts/culture": "arts",
    "comedy": "arts",
    "food/drinks": "food",
    "sports/recreation": "sports",
    "sports": "sports",
    "arts & family": "family",
    "family": "family",
    "community": "festival",
}


def do214_category(cat: str) -> str:
    """Map Do214's category to ours. Some rows arrive tagged
    'Arts/Culture (Hidden)' — an internal visibility marker, not a category —
    so strip any trailing parenthetical before matching."""
    c = re.sub(r"\s*\(.*?\)\s*$", "", (cat or "")).strip().lower()
    return DO214_CATEGORY.get(c, "festival")


def _do214_price(ev: dict):
    """ticket_info is free text: '$20-$24, All Ages', '$245', 'All Ages'.
    Pull the money out and ignore the age rating."""
    if ev.get("is_free"):
        return "Free"
    m = re.search(r"\$\d[\d,]*(?:\.\d{2})?(?:\s*[-–]\s*\$?\d[\d,]*(?:\.\d{2})?)?",
                  ev.get("ticket_info") or "")
    return m.group(0).replace(" ", "") if m else None


def _do214_image(ev: dict, photos_base: str):
    img = ev.get("imagery") or {}
    aws = img.get("aws") or {}
    for key in ("poster_w_800", "poster_w_400", "cover_image_w_1200_h_450"):
        if aws.get(key):
            return aws[key]
    photo = img.get("photo") or img.get("poster")
    return f"{photos_base}{photo}" if photo and photos_base else None


def fetch_do214(start, end):
    """Walk Do214's per-day JSON. Keyed by DATE (unlike Seated, which is keyed
    by artist), so we request each day in the window rather than paging a
    single firehose."""
    if not FEEDS_FILE.exists():
        return []
    try:
        cfg = json.loads(FEEDS_FILE.read_text()).get("do214") or {}
    except Exception:  # noqa: BLE001
        return []
    if not cfg.get("enabled"):
        return []

    days = min(int(cfg.get("days", 14)), DAYS_AHEAD)
    max_pages = max(1, int(cfg.get("max_pages", 3)))
    delay = float(cfg.get("delay_ms", 400)) / 1000.0

    out, seen_ids = [], set()
    for offset in range(days):
        day = start + timedelta(days=offset)
        path = f"{DO214_BASE}/{day.year}/{day.month}/{day.day}.json"
        pages, page, kept = max_pages, 1, 0
        while page <= pages:
            try:
                data = http_json(f"{path}?page={page}" if page > 1 else path)
            except Exception as e:  # noqa: BLE001
                print(f"do214 failed ({day:%Y-%m-%d} p{page}): {e}", file=sys.stderr)
                break
            # Page 1 tells us how deep the day actually goes; never exceed
            # max_pages even on a busy Saturday (8+ pages).
            total = ((data.get("paging") or {}).get("total_pages")) or 1
            pages = min(int(total), max_pages)
            photos_base = data.get("photos_base") or ""

            for ev in data.get("events") or []:
                eid = ev.get("id")
                if eid in seen_ids:      # an event can span days and repeat
                    continue
                date = ev.get("begin_date") or ""
                if not date or ev.get("past"):
                    continue
                venue = ev.get("venue") or {}
                if not is_dfw_city(venue.get("city"), venue.get("state")):
                    continue
                seen_ids.add(eid)
                begin = ev.get("tz_adjusted_begin_date") or ev.get("begin_time") or ""
                m = re.search(r"T(\d{2}):(\d{2})", begin)
                out.append(row(
                    ev.get("title"), do214_category(ev.get("category")),
                    ", ".join(x for x in [venue.get("title"), venue.get("city")] if x),
                    date,
                    pretty_time(f"{m.group(1)}:{m.group(2)}") if m else "See details",
                    _do214_price(ev),
                    ev.get("excerpt") or ev.get("description"),
                    f"{DO214_SITE}{ev.get('permalink')}" if ev.get("permalink") else DO214_SITE,
                    _do214_image(ev, photos_base),
                ))
                kept += 1
            page += 1
            if delay:
                time.sleep(delay)
        if kept:
            print(f"do214 ({day:%Y-%m-%d}): {kept} events")
    print(f"do214: {len(out)} events total")
    return out


# ---------------------------------------------------------------- Dallasites101
# Dallasites101 is a Dallas lifestyle blog that also runs its own ticketed
# social meetups (pool parties, silent discos, "serve & social" volunteer
# nights). Individual /event/<slug>/<id>/ pages each carry a real schema.org
# Event JSON-LD block (name/date/venue/address) — same pattern as Prekindle.
# Two things the JSON-LD does NOT carry, both recovered from the surrounding
# page source instead:
#   * time-of-day — a `var time = "8:00 PM to 11:00 PM"` string
#   * a real outbound ticket link + price — some of these events are actually
#     sold through Eventbrite under Dallasites101's own affiliate link, buried
#     in an embedded `{"name":"Tickets URL","value":"...","admission":"$25..."}`
#     blob. Falls back to the event's own page when absent.
#
# Discovery moved from scraping /calendar/ to /event/rss/ on 2026-08-27:
# /calendar/ was rebuilt as a client-rendered widget sometime after
# 2026-07-21 and now ships zero /event/ links in its server HTML — the scraper
# had silently gone from ~8 events/night to 0. /event/rss/ is a real RSS feed
# (confirmed: valid application/rss+xml, robots.txt allows it) whose <link>
# values are the exact same /event/<slug>/<id>/ URLs the per-page JSON-LD step
# below already expects, so only the discovery step changes. It has no
# category or pagination params (?category=…, ?page=… both silently return
# the same fixed ~30-item window) — it's whatever's currently "current" in
# their system, not a filterable query.
DALLASITES101_BASE = "https://www.dallasites101.com"
DALLASITES101_RSS = f"{DALLASITES101_BASE}/event/rss/"


# The second and later days of dallasites101 runs. Kept out of the fetcher's
# return value so its yield stays one row per listing: counted in, a season's
# worth would set a baseline that January trips as a collapse.
_D101_EXTRA = []

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WD = "|".join(_WEEKDAYS)
_MONTH_NUM = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTH_DAY = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)


def _one_night_date(text, first, last):
    """The date of a listing that says it is one night only and names one date
    inside its own run, or None. dallasites101 files these as daily runs: a
    Dec 11 concert was listed on Dec 15."""
    if not re.search(r"\bone (?:night|day) only\b", text, re.I):
        return None
    found = set()
    for m in _MONTH_DAY.finditer(text):
        for y in {first[:4], last[:4]}:
            try:
                d = datetime(int(y), _MONTH_NUM[m.group(1).lower()], int(m.group(2))).strftime("%Y-%m-%d")
            except ValueError:
                continue
            if first <= d <= last:
                found.add(d)
    return found.pop() if len(found) == 1 else None


def _run_days(recurrence, text, first, last, lo, hi):
    """Every date in the window a run is on, or None when we cannot tell.

    The page's own "recurrence" field ("Recurring daily", "Recurring weekly on
    Tuesday") is the starting point, but it says daily for things that are not,
    so the listing's words win: "on Wednesdays" is Wednesdays, "one night only"
    is its one date, and "four themed teas" or "select nights" is unknowable.
    None leaves the listing as it was, on the single day the RSS gives.
    """
    one = _one_night_date(text, first, last)
    if one:
        return [one] if lo <= one <= hi else []
    low = text.lower()
    if re.search(r"\b(?:one (?:night|day) only|select (?:dates|nights|days)|"
                 r"(?:two|three|four|five|six)\s(?!million|hundred|thousand|hours)[^.,]{0,40}\b(?:events|experiences|shows|dates|nights|teas))", low):
        return None
    closed = set()
    for m in re.finditer(rf"\bclosed (?:on )?((?:(?:{_WD})s?(?:,| and| &)?\s*)+)", low):
        closed |= {i for i, w in enumerate(_WEEKDAYS) if w in m.group(1)}
    open_text = re.sub(rf"\bclosed (?:on )?(?:(?:{_WD})s?(?:,| and| &)?\s*)+", "", low)
    named = {i for i, w in enumerate(_WEEKDAYS) if re.search(rf"\b(?:{w}s|every {w})\b", open_text)}
    rec = (recurrence or "").lower()
    if named:
        days = named
    elif rec.startswith("recurring weekly on "):
        days = {i for i, w in enumerate(_WEEKDAYS) if w in rec}
    elif rec == "recurring daily":
        days = set(range(7))
    else:
        return None
    days -= closed
    out, d = [], datetime.strptime(max(first, lo), "%Y-%m-%d")
    stop = min(last, hi)
    while d.strftime("%Y-%m-%d") <= stop:
        iso = d.strftime("%Y-%m-%d")
        # Christmas Day only for a run that says it is on every night.
        if d.weekday() in days and (iso[5:] != "12-25" or "nightly" in low):
            out.append(iso)
        d += timedelta(days=1)
    return out


def _run_schedule(url):
    """{date: [times]} from feeds.json `run_schedules` for this listing, or None."""
    try:
        table = json.loads(FEEDS_FILE.read_text()).get("run_schedules") or {}
    except (OSError, ValueError):
        return None
    return next((v["dates"] for k, v in table.items() if k in url), None)


def fetch_dallasites101(start, end):
    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    try:
        feed = http_text(DALLASITES101_RSS)
    except Exception as e:  # noqa: BLE001
        print(f"dallasites101: rss feed failed: {e}", file=sys.stderr)
        return []

    urls = sorted({_strip_cdata(m) for m in re.findall(r"<link>(.*?)</link>", feed, re.S)
                   if "/event/" in m and "/event/rss" not in m})   # channel self-link

    # Each RSS item is one OCCURRENCE, and its pubDate is the day it falls on
    # ("Fri, 27 Nov 2026 23:59:59 -0600"), unlike CivicPlus, whose pubDate is
    # a publication stamp. It matters for runs: the page's JSON-LD carries the
    # run's first day as startDate, so Thanksgiving week -- when the whole
    # rolling window was Tour of Trees (Nov 14 - Dec 13), Rudolph (Nov 21 -
    # Dec 20) and the like -- read as 30 of 30 "past" and the source zeroed.
    occurs = {}
    for item in re.findall(r"<item>(.*?)</item>", feed, re.S):
        lm = re.search(r"<link>(.*?)</link>", item, re.S)
        pm = re.search(r"<pubDate>(.*?)</pubDate>", item, re.S)
        if lm and pm:
            try:
                occurs[_strip_cdata(lm.group(1)).strip()] = email.utils.parsedate_to_datetime(
                    _strip_cdata(pm.group(1)).strip()).strftime("%Y-%m-%d")
            except (TypeError, ValueError):
                pass

    # Split FAULTS (this page did not parse -- the template moved) from the
    # ordinary filters below them (`past`, `off_area` -- the page parsed fine
    # and the event simply is not ours). Only the first group means anything
    # is broken, and lumping the two is exactly what let the civicplus
    # city-parsing bug read as a working noise filter.
    FAULTS = ("fetch", "no_jsonld", "bad_json", "not_event")
    skipped = dict.fromkeys(FAULTS + ("past", "off_area"), 0)
    ongoing = 0

    out = []
    del _D101_EXTRA[:]
    for url in urls:
        try:
            html = http_text(url)
        except Exception as e:  # noqa: BLE001
            print(f"dallasites101 ({url}): fetch failed: {e}", file=sys.stderr)
            skipped["fetch"] += 1
            continue
        finally:
            time.sleep(2.0)     # robots.txt: Crawl-delay: 2

        m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        if not m:
            skipped["no_jsonld"] += 1
            continue
        try:
            ev = json.loads(m.group(1))
        except (ValueError, TypeError):
            skipped["bad_json"] += 1
            continue
        # Since ~2026-09-20 the site ships one `@graph` (Organization, WebSite,
        # WebPage, Event) instead of a bare Event, which read as 30/30
        # not_event. Accept either shape.
        if isinstance(ev, dict) and isinstance(ev.get("@graph"), list):
            ev = ev["@graph"]
        if isinstance(ev, list):
            ev = next((n for n in ev if isinstance(n, dict) and n.get("@type") == "Event"), {})
        if not isinstance(ev, dict) or ev.get("@type") != "Event" or not ev.get("name"):
            skipped["not_event"] += 1
            continue

        date, _ = _jsonld_start(ev.get("startDate"))
        run_note = ""
        later = []
        last, _ = _jsonld_start(ev.get("endDate"))
        days = None
        if date and last and date < last:
            rec = re.search(r'"recurrence":"(Recurring [^"]+)"', html)
            days = _run_days(rec.group(1) if rec else "",
                             f"{ev['name']}. {ev.get('description') or ''}", date, last, lo, hi)
        times = _run_schedule(url)
        if times is not None:
            days = sorted(d for d in times if lo <= d <= hi)
        if days is not None:
            if not days:
                skipped["past"] += 1
                continue
            if len(days) > 1 or days[0] != _one_night_date(
                    f"{ev['name']}. {ev.get('description') or ''}", date, last):
                run_note = f"Runs {_fmt_day(date)} – {_fmt_day(last)}. "
            date, later = days[0], days[1:]
        elif date and date < lo:
            # A run already under way: list it on the day the feed says this
            # occurrence falls, if that day is inside both the run and our
            # window. Only that day -- a run's range does not say which days
            # have a show (Rudolph plays some dates, not all of them).
            on = occurs.get(url.strip())
            if last and on and date <= on <= last and lo <= on <= hi:
                run_note = f"Runs {_fmt_day(date)} – {_fmt_day(last)}. "
                date = on
                ongoing += 1
        if not (date and lo <= date <= hi):
            skipped["past"] += 1
            continue

        loc = ev.get("location") or {}
        addr = loc.get("address") or {}
        city, region = addr.get("addressLocality"), addr.get("addressRegion")
        if not is_dfw_city(city, region):
            skipped["off_area"] += 1
            continue
        area = ", ".join(x for x in [loc.get("name"), city] if x) or "Dallas"

        tm = re.search(r'var\s+time\s*=\s*"([^"]*)"', html)
        # the site writes ranges as "8:00 PM to 11:00 PM"; the site's own
        # timeRange() parser (js/app.js) splits on an en/em dash, not "to"
        time_str = tm.group(1).replace(" to ", "–") if tm else "See details"

        # prefer the ticket link, then the host's own site, then the listing
        ticket_m = (re.search(r'"name":"Tickets URL","value":"([^"]*)"', html)
                    or re.search(r'"name":"Website URL","value":"([^"]*)"', html))
        ticket_url = ticket_m.group(1) if ticket_m else (ev.get("url") or url)

        # the @graph rewrite also turned `image` into an ImageObject
        image = ev.get("image")
        if isinstance(image, list):
            image = image[0] if image else None
        if isinstance(image, dict):
            image = image.get("url")

        cost = None
        adm_m = re.search(r'"admission":"([^"]*)"', html)
        if adm_m:
            price_m = re.search(r"\$(\d+(?:\.\d+)?)", adm_m.group(1))
            if price_m:
                cost = float(price_m.group(1))          # lowest listed tier
            elif re.search(r"\bfree\b", adm_m.group(1), re.I):
                cost = 0

        # reuses Eventbrite's generic keyword pass (no Eventbrite-specific tags
        # involved when `tags` is None) rather than duplicating EB_KEYWORDS
        desc = ev.get("description")
        shows = [(d, t) for d in [date] + later
                 for t in ((times or {}).get(d) or [time_str])]
        time_str = shows[0][1]
        _D101_EXTRA.extend(row(
            ev["name"], eb_category(None, ev["name"] + " " + (desc or "")),
            area, d, t, cost, (run_note + (desc or "")).strip() or None,
            ticket_url, image) for d, t in shows[1:])
        out.append(row(
            ev["name"], eb_category(None, ev["name"] + " " + (desc or "")),
            area, date, time_str, cost, (run_note + (desc or "")).strip() or None,
            ticket_url, image,
        ))
    unparsed = sum(skipped[k] for k in FAULTS)
    detail = ", ".join(f"{v} {k}" for k, v in skipped.items() if v)
    print(f"dallasites101: {len(out)} events from {len(urls)} links"
          + (f", {ongoing} of them runs already under way" if ongoing else "")
          + (f" ({detail})" if detail else ""))
    report_parse_health("dallasites101", len(urls), unparsed,
                        ", ".join(f"{skipped[k]} {k}" for k in FAULTS if skipped[k]))
    return out


# ----------------------------------------------------------------- press wire
def _strip_cdata(s: str) -> str:
    import html as _html
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s, flags=re.S)
    s = re.sub(r"<[^>]+>", "", s)
    return _html.unescape(s).strip()


def fetch_press():
    """Latest culture headlines from DFW publication RSS feeds -> press.json."""
    if not FEEDS_FILE.exists():
        return []
    try:
        feeds = json.loads(FEEDS_FILE.read_text()).get("rss_feeds", [])
    except Exception:  # noqa: BLE001
        return []
    items = []
    for feed in feeds:
        url, source = feed.get("url"), feed.get("source", "PRESS")
        if not url:
            continue
        try:
            xml = http_text(url)
        except Exception as e:  # noqa: BLE001
            print(f"rss failed ({source}): {e}", file=sys.stderr)
            continue
        got = 0
        for m in re.finditer(r"<item>(.*?)</item>", xml, flags=re.S):
            block = m.group(1)
            t = re.search(r"<title>(.*?)</title>", block, flags=re.S)
            l = re.search(r"<link>(.*?)</link>", block, flags=re.S)
            if not t or not l:
                continue
            items.append({"title": _strip_cdata(t.group(1))[:140],
                          "url": _strip_cdata(l.group(1)),
                          "source": source})
            got += 1
            if got >= 3:
                break
        print(f"rss ({source}): {got} headlines")
    return items[:12]


# ----------------------------------------------------------- hub page builder
def _slugify_matches(area: str):
    """District slug for an event's free-text `area`, or None.

    venue-districts.json is asked FIRST: it places venues whose `area` is just
    "Venue, City" and so never names a district -- 36% of rows, and the reason
    six district pages had no listings at all. A named venue is more specific
    than a city word. Until 2026-11-09 the substring pass ran first, and since
    "fort worth" is checked before "stockyards", every "Cowtown Coliseum, Fort
    Worth" row went to /district/fort-worth/ and /district/stockyards/ sat
    empty and noindexed. Mirrored by districtOf() in js/radar.js; change both
    or the radar and the generated pages will disagree about the same event.
    """
    venue = _VENUE_DISTRICTS.get(_venue_key(area))
    if venue:
        return venue
    # Not the street: "285 Uptown Blvd., Cedar Hill" is not in Uptown.
    a = ", ".join(p for p in (area or "").lower().split(",")
                  if not re.match(r"\s*\d", p))
    for slug, _label, match in DISTRICTS:
        if any(m in a for m in match):
            return slug
    return None


_ADDR_NOISE = re.compile(r"^(united states|usa|us|tx|texas)$", re.I)
_POSTAL = re.compile(r"^\d{5}(-\d{4})?$")


def _split_area(area: str):
    """Split a free-text `area` into (venue, street, city) for schema.org.

    `area` is one field carrying several shapes: a bare district
    ("Lower Greenville"), Ticketmaster's "Venue, City", or an ICS feed's full
    postal address ("Tulips FTW, 112 Saint Louis Avenue, Fort Worth, 76104,
    United States"). Feeding the whole string to `addressLocality` — which the
    JSON-LD did — puts a street address in a field Google reads as a city name
    and risks Event rich-result eligibility.

    Any component may be None; callers must omit rather than guess. In
    particular a single-part area has no discoverable city: "Lower Greenville"
    is a Dallas neighborhood, but inferring "Dallas" from that is exactly the
    guess that produces wrong data for the Fort Worth entries.

    Note `row()` caps `area` at 160 chars, past every real address seen so
    far, but a feed could still hand back something longer than that. Dropping
    empty and noise parts absorbs a tail mangled by that cap ("..., Fort
    Worth, 76107, ").
    """
    def noise(p):
        # If `area` is ever severed by row()'s cap, it lands mid-word in the
        # trailing country, leaving "Un" -- short enough to survive as a
        # locality otherwise. Any prefix of "united states" is that artifact;
        # no DFW city collides ("Union" diverges at the fourth character).
        return (_ADDR_NOISE.match(p) or _POSTAL.match(p)
                or (len(p) >= 2 and "united states".startswith(p.lower())))

    parts = [p.strip() for p in (area or "").split(",")]
    parts = [p for p in parts if p and not noise(p)]
    if not parts:
        return None, None, None
    if len(parts) == 1:
        return parts[0], None, None
    venue, rest = parts[0], parts[1:]
    # A street line starts with a house number; everything else is locality.
    street = [p for p in rest if re.match(r"^\d", p)]
    city = [p for p in rest if p not in street]
    return venue, (", ".join(street) or None), (city[-1] if city else None)


def _city_of(area: str) -> str | None:
    """Resolve `area` to a canonical DFW city name, or None.

    Mirrored by cityOf() in js/app.js — _check_city_drift() fails the nightly
    build if the two lists stop agreeing. Built on _split_area() rather than
    beside it so there is still exactly one address parser.

    Returns None rather than guessing. A row with no resolvable city is not a
    bug to paper over: it drops out of the city filter and stays in the
    unfiltered list, which is the honest outcome for "Dallas–Fort Worth".

    The single-part case is why `venue` is consulted at all: _split_area()
    returns a bare label like "Lower Greenville" in the venue slot with no
    city, and those labels are exactly what DISTRICT_CITY exists to resolve.
    Reading the venue slot is safe only because both lookups are whitelists —
    an actual venue name ("Granada Theater") matches neither and yields None.
    """
    venue, _street, city = _split_area(area)
    cand = (city or venue or "").strip().lower()
    if not cand:
        return None
    if cand in DISTRICT_CITY:
        return DISTRICT_CITY[cand]
    if cand in DFW_CITIES:
        return _CITY_CASE.get(cand, cand.title())
    return None


def _script_json(obj, **kw) -> str:
    """json.dumps() for text going inside a <script> element.

    JSON does not escape "<", so an event titled "</script><script>..." would
    close the block early and run as code on our own page. \\u003c is the same
    character to any JSON parser. Use this, never json.dumps(), in a <script>."""
    return json.dumps(obj, **kw).replace("<", "\\u003c")


def _breadcrumb_jsonld(trail):
    """BreadcrumbList for a page, from [(label, path-or-None), ...].

    The venue pages have carried a visual breadcrumb since the crawl-budget
    work, but nothing machine-readable, so Google had to infer the hierarchy
    from URL shape alone. This states it. The last crumb is the current page
    and carries no item, per schema.org.
    """
    items = []
    for i, (label, path) in enumerate(trail, 1):
        node = {"@type": "ListItem", "position": i, "name": label}
        if path is not None:
            node["item"] = f"{SITE}{path}"
        items.append(node)
    return _script_json({"@context": "https://schema.org",
                         "@type": "BreadcrumbList", "itemListElement": items},
                        ensure_ascii=False)


def _hub_trail(path, heading):
    """Breadcrumb trail for a page emitted by _hub_html().

    /venue/ and /city/ are real directory pages, so those get a middle crumb.
    Districts and the time/cost hubs sit directly under the homepage — there is
    no /district/ index to point at, and inventing one in the markup would
    breadcrumb to a 404.
    """
    label = heading.title() if heading.isupper() else heading
    if path.startswith("city/"):
        return [("Home", "/"), ("Cities", "/city/"), (label, None)]
    return [("Home", "/"), (label, None)]


def _dallas_offset(date_iso: str) -> str:
    """Dallas's UTC offset on a date, as a schema.org suffix ("-05:00" on CDT,
    "-06:00" on CST).

    Both layers hardcoded "-05:00" until 2026-09-11, which is correct for CDT
    and an hour wrong for every event between early November and mid-March --
    startDate is an instant, so half the year of listings told Google the wrong
    one.

    MIRRORED by dallasOffset() in js/app.js, which asks Intl the same question
    about the same instant. Change one, change both.

    The offset is resolved for the DATE (at 12:00 UTC, which is morning in
    Dallas and so always the same calendar day, safely past the 2 AM DST
    switch) rather than for the event's own start time. That makes the two
    layers trivially comparable instead of requiring JS to re-derive a
    per-instant offset. The cost is exact: an event starting between midnight
    and 2 AM on one of the two transition dates a year gets the rest of that
    day's offset. `area`-level precision this data does not have.
    """
    try:
        noon = datetime.strptime(date_iso, "%Y-%m-%d").replace(
            hour=12, tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return "-06:00"
    total = int(noon.astimezone(ZoneInfo("America/Chicago")).utcoffset().total_seconds())
    sign = "-" if total < 0 else "+"
    total = abs(total)
    return f"{sign}{total // 3600:02d}:{total % 3600 // 60:02d}"


# Hosts that sell tickets to, or re-list, other people's events. An event URL on
# one of these says nothing about who runs the event, so its origin must never
# become organizer.url -- "organizer: Granada Theater, url: seatgeek.com" is a
# false statement. Every other host (a venue's own ICS feed, a city's CivicPlus
# calendar) IS the organizer's site. Mirrored as LISTING_HOSTS in js/app.js.
_LISTING_HOSTS = (
    "ticketmaster.com", "ticketweb.com", "seatgeek.com", "prekindle.com",
    "universe.com", "seated.com", "axs.com", "eventbrite.com", "dice.fm",
    "etix.com", "tixr.com", "showclix.com", "stubhub.com", "vividseats.com",
    "livenation.com", "bandsintown.com", "songkick.com", "meetup.com",
    "facebook.com", "instagram.com", "allevents.in", "do214.com",
    "dallasites101.com", "whatsupfortworth.com", "speakeasygo.com",
    # Speakeasy's short domain and Punchup's per-club box offices, both seen
    # first in submitted links (2026-12-11). Mirrored in js/app.js.
    "spkeasy.com", "punchup.live",
)


def _organizer_url(event_url, venue):
    """organizer.url for an event whose organizer we name as its venue.

    Search Console flagged the url missing on every Event (2026-09-14). It was
    dropped on 2026-07-21 because it used to hold the ticketing link, which is
    not the venue's site -- that reasoning still stands, so this never falls
    back to it. In order:

    1. The event URL's origin, when that host is the organizer's own site and
       not a marketplace (_LISTING_HOSTS). Same rule as js/app.js.
    2. The venue's own page on this site, when it has one. It is a page about
       exactly the entity named, and the venue page's Place node already
       carries the same URL. js/app.js cannot know this set, so the homepage's
       runtime JSON-LD omits this step.

    Returns None when neither holds; the caller omits the field rather than
    guess.
    """
    p = urllib.parse.urlparse(event_url or "")
    host = (p.hostname or "").lower()
    if p.scheme in ("http", "https") and host and not any(
            host == h or host.endswith("." + h) for h in _LISTING_HOSTS):
        return f"{p.scheme}://{host}/"
    if venue:
        slug = _venue_slug(_canonical_venue(venue))
        if slug in _VENUE_PAGES:
            return f"{SITE}/venue/{slug}/"
    return None


def _jsonld_description(e, venue, city):
    """A factual one-liner for rows whose source ships no description.

    Built only from fields the listing already shows, so it asserts nothing
    new. Mirrored in updateSeo() in js/app.js."""
    where = venue or (e.get("area") or "").strip()
    if city and where and city.lower() not in where.lower():
        where = f"{where}, {city}"
    return f"{e['name']} at {where}." if where else f"{e['name']} in Dallas–Fort Worth."


def _jsonld(events):
    out = []
    for i, e in enumerate(events[:30]):
        t = re.match(r"(\d{1,2}):(\d{2})\s*(AM|PM)", e.get("time") or "")
        start = e["date"]
        end = e["date"]
        tz = _dallas_offset(e["date"])
        if t:
            h = int(t.group(1)) % 12 + (12 if t.group(3) == "PM" else 0)
            mi = int(t.group(2))
            start = f"{e['date']}T{h:02d}:{mi:02d}:00{tz}"
            # default a 3-hour run, clamped to the same day
            end_min = min(h * 60 + mi + 180, 23 * 60 + 59)
            end = f"{e['date']}T{end_min // 60:02d}:{end_min % 60:02d}:00{tz}"
        url = e["url"] if e["url"] and e["url"] != "#" else SITE
        venue, street, city = _split_area(e["area"])
        addr = {"@type": "PostalAddress", "addressRegion": "TX"}
        if street:
            addr["streetAddress"] = street
        if city:
            addr["addressLocality"] = city
        item = {"@type": "Event", "name": e["name"], "startDate": start, "endDate": end,
                "eventStatus": "https://schema.org/EventScheduled",
                "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
                "location": {"@type": "Place", "name": venue or e["area"], "address": addr},
                "image": [e.get("image") or f"{SITE}/og-image.png"],
                "url": url,
                "performer": {"@type": "PerformingGroup", "name": e["name"]}}
        # The organizer is approximated by the venue, so it needs a real one.
        # A street, a bare city or a neighbourhood is a location, and naming it
        # as an Organization ("1700 Veterans Memorial Parkway", "Oak Cliff") is
        # false; omitting the field is only a Search Console warning.
        src_org = e.get("organizer") or {}
        if src_org.get("name"):
            # The source named the host outright; that beats any venue guess.
            item["organizer"] = {"@type": "Organization", "name": src_org["name"]}
            if str(src_org.get("url") or "").startswith(("http://", "https://")):
                item["organizer"]["url"] = src_org["url"]
        elif venue and _is_real_venue(venue):
            item["organizer"] = {"@type": "Organization", "name": venue}
            org_url = _organizer_url(e.get("url"), venue)
            if org_url:
                item["organizer"]["url"] = org_url
        item["description"] = e.get("description") or _jsonld_description(e, venue, city)
        offer = {"@type": "Offer", "url": url,
                 "availability": "https://schema.org/InStock",
                 "validFrom": f"{e['date']}T00:00:00{tz}"}
        if e.get("cost") is not None:
            offer["price"] = e["cost"]
            offer["priceCurrency"] = "USD"
        item["offers"] = offer
        out.append({"@type": "ListItem", "position": i + 1, "item": item})
    return _script_json({"@context": "https://schema.org", "@type": "ItemList", "itemListElement": out})


def _analytics_snippet():
    """Mirror index.html's Cloudflare beacon onto the generated hub pages.

    The token is read out of index.html rather than duplicated here so there is
    exactly one place to paste it. Returns "" when it is unset (or index.html
    has been restructured), which leaves the hub pages making no beacon call.
    """
    try:
        html = (ROOT / "index.html").read_text()
    except OSError:
        return ""
    m = re.search(r'var\s+CF_BEACON_TOKEN\s*=\s*"([^"]*)"', html)
    token = m.group(1) if m else ""
    if not token:
        return ""
    cfg = json.dumps({"token": token})
    return ('<script type="module" src="https://static.cloudflareinsights.com/beacon.min.js" '
            f"data-cf-beacon='{cfg}'></script>")


def _display_area(area: str) -> str:
    """Human-readable venue line: "Tulips FTW · Fort Worth".

    Printing the raw `area` leaked full postal addresses into the listing, and
    a long one could arrive already mangled by row()'s length cap ("..., Fort
    Worth, 76107, "). Reuses the JSON-LD split so the visible text and the
    structured data name the same place; the street number is dropped as noise
    for a reader.
    """
    venue, _street, city = _split_area(area)
    if venue and city and city.lower() not in venue.lower():
        return f"{venue} · {city}"
    # No venue means the area was empty or only a state ("TX"): say the region.
    return venue or "Dallas–Fort Worth"


# Venues carrying at least this many upcoming events get their own page. Below
# it the page is too thin to rank and just dilutes the crawl budget; at 3 the
# current feed yields ~40 pages.
VENUE_MIN_EVENTS = 3

# ...but only to EARN one. Once published, a page is kept while the venue has
# any upcoming event, and for VENUE_GRACE_DAYS after the last one it listed.
# Until 2026-11-25 a page was deleted the night a venue dipped under 3, and the
# rooms that rank best are exactly the ones that do: big halls book a few runs
# a quarter, so they hover at 0-2 in a 30-day window. Search Console showed 13
# of the 25 venue pages Google was serving had been deleted that way -- Rodeo
# West (356 impressions, position 12, the site's most-shown page), Winspear,
# Wyly, Dickies Arena -- 17% of all impressions pointing at 404s. Rodeo West's
# page was created on Oct 19 and deleted on Nov 19; every flap throws away
# whatever standing the URL had built.
VENUE_KEEP_EVENTS = 1
VENUE_GRACE_DAYS = 90

# Which venue pages have been published, with what is needed to render one
# that has no listings right now, and the date of the last show it listed.
# GENERATED (write_venues()); covered by `venue` in the workflow's git add.
VENUE_REGISTRY = ROOT / "venue" / "pages.json"


def _keep_indexed_venues() -> set:
    """Slugs in feeds.json's `venue_keep_indexed`: venue pages that stay
    INDEXABLE, in the sitemap and undeleted while they list nothing.

    A dormant page is normally noindexed and deleted after VENUE_GRACE_DAYS.
    That is right for a room nobody searches for and wrong for one people do:
    on 2026-11-30 Rodeo West Dallas was the site's most-shown page (644
    impressions in 28 days at position ~11, ~460 of them for "rodeo west"
    and its spellings) and had just gone dormant -- its ticketing feed carries
    one to three shows a month, so it hovers at zero. Noindexing a page that
    ranks on page one for the venue's own NAME throws that standing away to
    protect against thin content, and the page is not thin in the sense the
    rule exists for: it is the right answer to a name search, saying so
    honestly when the calendar is empty.

    Data, not code, for the same reason as venue-districts.json: which rooms
    people search for is a Search Console reading, not something the build can
    know. Add a slug only on evidence. Missing or malformed => empty set.
    """
    try:
        raw = json.loads(FEEDS_FILE.read_text()).get("venue_keep_indexed", [])
    except Exception:  # noqa: BLE001
        return set()
    return {x for x in raw if isinstance(x, str)} if isinstance(raw, list) else set()

# A /city/<slug>/ page needs this many upcoming events to be worth serving.
# Lower than this is a doorway page: a "things to do in X" URL with two
# listings is the kind of thin page Google files under "Discovered - currently
# not indexed" and never comes back to, which is the exact hole this site
# spent 2026-07-23 climbing out of. This is the dial — raise it if the city
# pages start reading thin, lower it as the feed grows.
CITY_MIN_EVENTS = 5

# ...to EARN a city page. Like venues (VENUE_KEEP_EVENTS), a published one is
# kept while the city has any upcoming event, and with none it stays up,
# dormant and noindexed, for CITY_GRACE_DAYS after its last listed event.
# Until 2026-11-27 a city that dipped under the bar was deleted that night:
# Addison and Richardson got pages in the Nov 26 run and 404'd by the next.
# And because _site_nav() lists every city page on every page, each such flap
# rewrote all ~760 generated pages and sent them all to IndexNow (758 and 771
# "changed" URLs on consecutive nights). A stable city set is a stable footer.
CITY_KEEP_EVENTS = 1
CITY_GRACE_DAYS = 90
CITY_REGISTRY = ROOT / "city" / "pages.json"

# ...and listings from at least this many distinct venues. Measured against
# live-events.json on 2026-07-31, every suburb that cleared CITY_MIN_EVENTS on
# its own was dominated by ONE room: Addison was 29/29 Addison Improv, Grand
# Prairie 6/6 Texas Trust CU Theatre. Both already have a /venue/ page carrying
# those exact listings, so "things to do in Addison" would have shipped as a
# near-copy of /venue/addison-improv/ — the same two-of-our-own-URLs-on-one-
# query trap that _is_real_venue() and _CITY_HUB_SKIP exist to avoid, arriving
# from a different direction. A city hub has to be a genuine round-up of the
# city, not one venue's calendar with a city name on it.
CITY_MIN_VENUES = 2

# Cities the site already has a surface for. Emitting /city/<slug>/ for these
# would put two of our own URLs on one query — the same reasoning that makes
# _is_real_venue() reject district labels.
#
#   * Seven DISTRICTS slugs are really cities (fort-worth, arlington, irving,
#     frisco, grapevine, plano, mckinney). Measured against live-events.json on
#     2026-07-31, the district hub for each already selects EXACTLY the same
#     events the city filter does — 113/113 Fort Worth, 107/107 Arlington,
#     49/49 Irving, 20/20 Frisco, 2/2 Grapevine — so a city page would be a
#     byte-for-byte competitor to a URL that is already indexed. Derived from
#     DISTRICTS rather than hand-listed so a new district can't silently
#     reintroduce the collision.
#   * Dallas is excluded separately: the homepage IS the "things to do in
#     Dallas" page (that is its <title>), and splitting that query across two
#     of our own URLs is a bad trade on the site's flagship term. Neighborhood
#     coverage inside Dallas is what the district hubs are for. Drop "Dallas"
#     from this set if you'd rather have the dedicated page.
_CITY_HUB_SKIP = {s for s, _l, _m in DISTRICTS} | {"dallas"}

# Touring productions that report themselves as a venue. They travel, so a
# venue page would outlive the run and strand the URL. Substring, lowercased.
_NOT_VENUES = ("universoul circus",)

# slug -> display name, populated by write_venues() and read by _hub_row() so
# listings can link to a venue page. write_venues() must therefore run before
# the hubs are written; write_hubs() enforces that ordering.
_VENUE_PAGES = {}


def _venue_slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:60].strip("-")


def _city_slug(city: str) -> str:
    """Cities slug by the same rules as venues. One slugifier, so /city/ and
    /venue/ can never disagree about how a name becomes a path."""
    return _venue_slug(city)


# slug -> {name, count}, filled by _collect_city_pages() BEFORE write_venues()
# runs. The venue pages and the venue directory link to city hubs, so the set
# has to be known before the first venue page renders — the same ordering
# hazard _VENUE_PAGES documents, one level up.
_CITY_PAGES = {}


def _collect_city_pages(events):
    """Decide which cities get a /city/<slug>/ page. Writes nothing.

    Split out from write_cities() so the venue pages, which render first, can
    already link to the city hubs.
    """
    counts, venues = {}, {}
    for e in events:
        city = e.get("city") or _city_of(e.get("area", ""))
        if not city:
            continue
        counts[city] = counts.get(city, 0) + 1
        venue, _street, _c = _split_area(e.get("area", ""))
        if venue and _is_real_venue(venue):
            venues.setdefault(city, set()).add(_venue_slug(venue))
    registry = _load_city_registry()
    today = _now().strftime("%Y-%m-%d")
    _CITY_PAGES.clear()
    for city, n in sorted(counts.items()):
        slug = _city_slug(city)
        if not slug or slug in _CITY_HUB_SKIP:
            continue
        earned = n >= CITY_MIN_EVENTS and len(venues.get(city, ())) >= CITY_MIN_VENUES
        kept = slug in registry and n >= CITY_KEEP_EVENTS
        if earned or kept:
            _CITY_PAGES[slug] = {"name": city, "count": n}
    # Registered cities with nothing listed: dormant until the grace runs out.
    for slug, r in registry.items():
        if slug in _CITY_PAGES or slug in _CITY_HUB_SKIP or not r.get("name"):
            continue
        cutoff = (datetime.strptime(r.get("last") or today, "%Y-%m-%d")
                  + timedelta(days=CITY_GRACE_DAYS)).strftime("%Y-%m-%d")
        if today <= cutoff:
            _CITY_PAGES[slug] = {"name": r["name"], "count": 0,
                                 "last": r.get("last")}
    # Sorted by name, so a city joining or going dormant moves only its own
    # entry in the footer, not the order of the rest.
    ordered = dict(sorted(_CITY_PAGES.items(), key=lambda kv: kv[1]["name"]))
    _CITY_PAGES.clear()
    _CITY_PAGES.update(ordered)
    return _CITY_PAGES


def _load_city_registry() -> dict:
    """slug -> {name, last} for every published city page. Bootstraps from the
    directories on disk when the file is missing, so a lost file never prunes a
    live page; those carry no name, so they are kept by the KEEP floor while
    they have events and are not rendered dormant."""
    try:
        return json.loads(CITY_REGISTRY.read_text()).get("cities", {})
    except (OSError, ValueError):
        d = ROOT / "city"
        return {p.name: {} for p in d.iterdir() if p.is_dir()} if d.exists() else {}


def _save_city_registry(last_by_slug):
    prev = _load_city_registry()
    out = {}
    for slug, meta in _CITY_PAGES.items():
        last = max(filter(None, [last_by_slug.get(slug), meta.get("last"),
                                 (prev.get(slug) or {}).get("last")]), default=None)
        out[slug] = {"name": meta["name"], "last": last}
    text = json.dumps({
        "_note": "GENERATED by write_cities() in scripts/fetch_events.py -- do not "
                 "hand-edit. Every published /city/ page and the date of the last "
                 "event it listed; a page is kept while the city has any event and "
                 "for CITY_GRACE_DAYS after `last`.",
        "cities": out}, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if not CITY_REGISTRY.exists() or CITY_REGISTRY.read_text() != text:
        CITY_REGISTRY.write_text(text)


def _city_surface(city: str):
    """The canonical URL for a city, wherever it lives — its own hub, or the
    district hub that already owns the query. None when we have no page for it.

    The venue pages and /city/ both link cities, and both have to point at
    whichever surface actually exists rather than assuming /city/<slug>/."""
    slug = _city_slug(city or "")
    if not slug:
        return None
    if slug in _CITY_PAGES:
        return f"/city/{slug}/"
    if any(slug == s for s, _l, _m in DISTRICTS):
        return f"/district/{slug}/"
    # Dallas gets no /city/ page because the homepage already targets that
    # query — which makes the homepage its surface. Without this the single
    # biggest entry in the city directory renders as dead text.
    if slug == "dallas":
        return "/"
    return None


# "4845 Broadway Blvd.", "6861 W Eldorado Parkway" -- a house number followed
# by a street-type word. Deliberately NOT "starts with a digit": see
# _is_real_venue().
# The house number may be a RANGE ("8800-8840 4th St") -- a suite/building
# range is still an address, and requiring digits-then-space let that one
# through and built /venue/8800-8840-4th-st/.
_STREET_SHAPED = re.compile(
    r"^\d{1,6}(?:\s*-\s*\d{1,6})?\s+.*\b(st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|"
    r"pkwy|parkway|ln|lane|way|ct|court|hwy|highway|pl|place|ter|terrace|"
    r"cir|circle|trl|trail|expy|expressway)\.?$", re.I)


def _is_real_venue(name: str) -> bool:
    """Reject district labels and touring shows masquerading as venues.

    `area` is one field doing several jobs, so a Ticketmaster row can report
    "Lower Greenville" — a neighbourhood that already has a district hub. Giving
    it a venue page too would put two of our own URLs on one query. The district
    check reads DISTRICTS rather than a hand-list so the two stay consistent.

    A bare CITY is rejected for the same reason, and reads from DFW_CITIES for
    the same consistency. fetch_civicplus() is what exposed this: those feeds
    publish no venue name at all, so their `area` is just "Garland" — which
    _split_area() hands back as the venue, and which cleared this check because
    Garland is a city and not one of the 15 DISTRICTS. That would have built
    /venue/garland/ out of 46 library programs and /venue/cedar-hill/ out of 94.
    Grapevine escaped only by coincidence: it happens to be a district slug too.

    Exact matches only. A venue may legitimately carry a city in its name
    ("Arlington Music Hall", "Addison Improv") and those must survive; it is
    the bare, unadorned city that is never a room.

    A bare STREET ADDRESS is rejected too. Sources that publish an address but
    no venue name -- CivicPlus, and some ICS feeds -- leave _split_area()
    reading the street as the venue, which would build /venue/4845-broadway-blvd/.
    Matched on shape (house number + a street-type word) rather than on a
    leading digit, because real venues do start with numbers: "3015 at Trinity
    Groves", "24 Hour Fitness".

    A name built ENTIRELY from place words is rejected last. The exact checks
    above miss every neighbourhood that isn't a district term: "The Cedars"
    (Prekindle's area for Poor David's Pub) cleared them and built
    /venue/the-cedars/, and named itself as the schema.org organizer of 13
    shows. Word-level, so "Fort Worth Cultural District" and "Uptown Dallas"
    fall too, while any real room survives on its one non-place word --
    "Arlington Music Hall", "Three Links Deep Ellum", "Central Library".
    """
    n = (name or "").strip().lower()
    if not n or any(bad in n for bad in _NOT_VENUES):
        return False
    if n in DFW_CITIES:
        return False
    if _STREET_SHAPED.match(n):
        return False
    if any(n == m for _slug, _label, match in DISTRICTS for m in match):
        return False
    return not _is_place_words(n)


# Words that name WHERE, never WHAT. Cities, districts and the neighbourhood map
# are read in, so a new DISTRICTS entry extends this without an edit; the tail
# is the directional/generic vocabulary area labels are built from.
_PLACE_WORDS = frozenset(
    w for n in [*DFW_CITIES, *DISTRICT_CITY, *(m for _s, _l, ms in DISTRICTS for m in ms)]
    for w in re.findall(r"[a-z]+", n)
) | {"the", "near", "downtown", "uptown", "midtown", "north", "south", "east",
     "west", "northeast", "northwest", "southeast", "southwest", "central",
     "cultural", "district", "cedars", "lakewood", "texas", "tx", "dfw",
     "metroplex"}


def _is_place_words(name: str) -> bool:
    """True when every word of `name` is a place word: "West Dallas",
    "The Cedars", "Dallas–Fort Worth". Mirrored as isPlaceWords() in js/app.js."""
    words = re.findall(r"[a-z]+", (name or "").lower())
    return bool(words) and all(w in _PLACE_WORDS for w in words)


# slug -> {name, city, district, count}. Superset of _VENUE_PAGES, filled by the
# same pass; the venue index and the "nearby venues" cross-links read it.
_VENUE_META = {}


# ------------------------------------------------------ crawlable site nav
# Search Console reported all 56 sub-pages as "Discovered - currently not
# indexed" on 2026-07-23: Google had crawled the homepage and nothing else. On
# a domain this new the deciding signal is internal linking, and there was
# almost none — the homepage linked 3 of 15 districts and 0 of 38 venue pages,
# and the venue pages were reachable only from hub pages Google had not
# crawled either. Every generated page now carries this block, so nothing is an
# orphan and no page is more than one hop from every hub.
_TIME_HUBS = [("/tonight/", "Tonight"), ("/this-weekend/", "This Weekend"),
              ("/free-events/", "Free Events")]


def _load_topics() -> list:
    """`topic_pages` from feeds.json: one hub per search intent, at
    /things-to-do/<slug>/. See `_topic_note` there for the matching rules.

    Loaded once at import, like _VENUE_DISTRICTS, because _site_nav() needs the
    list on every page and the venue pages render before write_topics() runs.
    A malformed entry is dropped loudly rather than failing the run: a missing
    topic page is a lost landing page, a failed run is a stale site."""
    try:
        raw = json.loads(FEEDS_FILE.read_text()).get("topic_pages", [])
    except (OSError, ValueError) as e:
        print(f"feeds.json unreadable, no topic pages: {e}", file=sys.stderr)
        return []
    out = []
    for t in raw:
        slug, heading = t.get("slug"), t.get("heading")
        if not (slug and heading and t.get("title") and t.get("desc")) \
                or not re.fullmatch(r"[a-z0-9-]+", slug):
            print(f"WARNING: topic_pages entry skipped (needs a lowercase "
                  f"slug, heading, title, desc): {t!r}", file=sys.stderr)
            continue
        out.append(t)
    return out


_TOPICS = _load_topics()


def _phrases(words):
    """A word-boundary regex for a list of phrases, or None for an empty list.
    Boundaries, not substrings: "elf" must not match "shelf", nor "nye"
    "Kenye"."""
    words = [w.lower() for w in words or () if w]
    if not words:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b")


def _topic_matcher(t):
    """Predicate over event rows for one topic_pages entry."""
    cats = set(t.get("categories") or ())
    terms, venues = _phrases(t.get("terms")), _phrases(t.get("venue_terms"))
    exclude = _phrases(t.get("exclude"))
    months = set(t.get("months") or ())

    def match(e):
        name = (e.get("name") or "").lower()
        if exclude and exclude.search(name):
            return False
        if months and int(e["date"][5:7]) not in months:
            return False
        venue = (e.get("area") or "").split(",")[0].lower()
        return (e.get("category") in cats
                or bool(terms and terms.search(name))
                or bool(venues and venues.search(venue)))
    return match


def _topic_links():
    return [(f"/things-to-do/{t['slug']}/", t["heading"]) for t in _TOPICS]


def _nav_links(pairs, current):
    """Render a link row, printing the current page as text rather than a
    self-link — a page linking to itself is noise for a reader and a crawler."""
    return "\n".join(
        f"<span>{_html.escape(label)}</span>" if href == current
        else f'<a href="{href}">{_html.escape(label)}</a>'
        for href, label in pairs)


def _site_nav(current: str = "") -> str:
    """Footer navigation shared by every generated page. `current` is the
    page's own absolute path (e.g. "/district/uptown/")."""
    districts = [(f"/district/{slug}/", label) for slug, label, _m in DISTRICTS]
    # Every city hub is linked from every generated page, for the same reason
    # the districts are: a page whose only inbound link is a listing row is an
    # orphan by the next nightly run, when the rows move.
    cities = [(f"/city/{slug}/", m["name"]) for slug, m in _CITY_PAGES.items()]
    more = [("/event/", "All events"), ("/city/", "All cities"), ("/venue/", "All venues"),
            ("/advertise/", "Advertise"), ("/submit/", "Submit an event"),
            ("/", "letsdoitdallas.com")]
    # Site-wide feeds, on every generated page. Not in `more` above because
    # _nav_links() would compare them against `current` as if they were pages.
    feeds = [(f"{SITE}/feed.xml", "RSS"), (f"{SITE}/{CAL_NAME}", "Calendar (.ics)")]
    topics = _topic_links()
    topic_block = (f'<p class="k">/ THINGS TO DO</p>'
                   f'<p class="nav">{_nav_links(topics, current)}</p>'
                   if topics else "")
    city_block = (f'<p class="k">/ CITIES</p>'
                  f'<p class="nav">{_nav_links(cities, current)}</p>'
                  if cities else "")
    return (f'<nav class="sitenav" aria-label="Browse Lets Do It Dallas">'
            f'<p class="k">/ WHEN</p>'
            f'<p class="nav">{_nav_links(_TIME_HUBS, current)}</p>'
            f'{topic_block}'
            f'<p class="k">/ DISTRICTS</p>'
            f'<p class="nav">{_nav_links(districts, current)}</p>'
            f'{city_block}'
            f'<p class="k">/ MORE</p>'
            f'<p class="nav">{_nav_links(more, current)}</p>'
            f'<p class="k">/ FEEDS</p>'
            f'<p class="nav">{_nav_links(feeds, "")}</p>'
            f'<p class="k">/ SHARE</p>'
            f'<p class="nav">{_share_links(current)}</p>'
            f'<p class="k">/ FOLLOW</p>'
            f'<p class="nav">{_social_links()}</p>'
            f'</nav>\n<script src="/js/share.js" defer></script>')


def _share_links(current: str = "") -> str:
    """Send-to-a-friend button and a Facebook share link for this page.

    The button needs js/share.js (native share sheet, else copy); the Facebook
    link is plain HTML. Both name the page by its absolute canonical address,
    which is `current` -- or nothing, in which case share.js reads the page's
    own canonical. Facebook's sharer is nofollow: a share is not an endorsement
    the page is vouching for.
    """
    url = f"{SITE}{current}" if current else ""
    data = f' data-url="{_html.escape(url, quote=True)}"' if url else ""
    fb = (f'<a href="https://www.facebook.com/sharer/sharer.php?u='
          f'{urllib.parse.quote(url, safe="")}" target="_blank" '
          f'rel="nofollow noopener">Share on Facebook</a>') if url else ""
    return (f'<button type="button" data-share{data} data-label="Send to a friend">'
            f'Send to a friend</button>{fb}')


def _social_links() -> str:
    """The two outbound account links, on every generated page.

    Not run through _nav_links(): these are external, so the "don't self-link"
    rule there never applies, and they need rel/target that internal nav does
    not. They also do not participate in the zero-orphan audit in CLAUDE.md,
    which only counts hrefs that resolve to a page in this repo.
    """
    return "\n".join(
        f'<a href="{href}" target="_blank" rel="me noopener">{label}</a>'
        for href, label in SOCIAL)


# Every generated page shipped this same file as its og:image, so a share of
# any one of them -- in a text, a DM, a Facebook post -- looked identical to a
# share of every other.
_OG_DEFAULT = f"{SITE}/og-image.png"


def _og_image(events) -> tuple[str, str]:
    """(url, alt) for a listing page's og:image: the first event carrying
    usable art, falling back to the site card.

    The image is the promoter's, exactly as it already appears in this same
    page's Event JSON-LD `image` field -- this makes no claim the markup did
    not already make. That is a different question from social_card.py's
    refusal to build our DAILY POST out of the same art: reposting a
    promoter's key art under our own handle forever is a licensing problem,
    while showing a listing's own art on that listing's page is what the art
    is for.

    https only, mirroring the scheme whitelist _hub_row() applies to the
    ticket link. Measured across live-events.json on 2026-09-10: every host
    serving these (s1.ticketm.net, d1yf68t7nbxlyn.cloudfront.net,
    assets.simpleviewinc.com, i.ticketweb.com, image.seated.com) returns at
    least 640x360, which clears Facebook's 600px-wide threshold for the large
    link card -- so there is nothing to gain from a per-host size filter, and
    a page whose top listing has no art falls back rather than going blank.
    """
    for e in events or ():
        img = str(e.get("image") or "")
        if img.startswith("https://"):
            return img, str(e.get("name") or "Lets Do It Dallas")
    return _OG_DEFAULT, "Lets Do It Dallas"


# Tap-target minimums for the generated pages. index.html got these in the
# TOUCH TARGETS block of css/styles.css; nothing ever applied them here, and
# /tonight/ shipped 65 of its 66 links under 44px -- 13-30px event titles
# stacked at a 12px pitch, which on a phone is a row of near-misses.
#
# Appended to all three sheets below rather than written into each, for the
# reason the _PAGE_CSS comment gives: near-identical copies are how a rule ends
# up live on two page types out of three. Selectors that don't apply to a given
# sheet simply don't match, which is cheaper than keeping three lists correct.
#
# It has to be appended LAST. Several rules here override an earlier one at
# equal specificity (li, .a-nav), where source order is what decides.
#
# The li>a titles and .nav links are the primary target on their row and get
# the full 44px. The venue link inside the meta line is an inline secondary
# target in a run of text, so it gets 30px -- past the 24px WCAG 2.5.8 floor
# without turning a metadata line into a stack of buttons.
_TOUCH_CSS = """
@media(pointer:coarse),(max-width:720px){
li{padding:2px 0}
li>a{display:block;padding:10px 0}
li span{line-height:2.3}
li span a{padding:9px 0}
.sitenav .nav a,.sitenav .nav span{padding:12px 0;margin:0 16px 0 0}
.a-nav{padding:2px var(--pad)}
.a-nav a,.a-foot a{display:inline-block;padding:15px 0}
}
"""


# _site_nav()'s own styling, shared by all three sheets because /advertise/ and
# /submit/ now carry it too.
#
# Everything is scoped under .sitenav for one specific reason: those two pages
# <link> the real /css/styles.css to get the design tokens, and that sheet
# already owns `.nav` -- the site header, display:flex with space-between and a
# bottom border. An unscoped `.nav` here would let the header rules style the
# footer link rows into three bordered flex bars. `class="nav"` is only ever
# emitted by _site_nav(), so scoping costs the hub pages nothing.
#
# `.k` is deliberately NOT redefined unscoped: the hub, venue and directory
# pages use it outside the sitenav as well (breadcrumbs, city headings), and
# that rule stays in _PAGE_CSS. .sitenav .k is what /advertise/ and /submit/
# need, since neither the shared sheet nor their own defines a bare `.k`.
#
# The .a-foot reset is the same class of problem and the sitenav now sits in
# that footer, so it rides along here. /css/styles.css styles the bare element
# `footer` as the homepage's three-column grid with a --line background; both
# these pages inherit it, and above 720px that laid the footer out as
# 1.4fr 1fr 1fr, leaving the content in 41% of the width with two empty, paler
# columns beside it. Harmless while the footer held two links; putting 21 in
# there makes it obvious. The mobile override in that sheet drops the grid to
# one column, which is why this only ever showed on desktop.
#
# Hex rather than var() so the same block works on the standalone hub pages,
# which don't link the shared stylesheet and so have no custom properties.
_SITENAV_CSS = """
.a-foot{display:block;background:none}
.sitenav{margin-top:40px;border-top:1px solid #191C22;padding-top:20px}
.sitenav .k{font-family:ui-monospace,monospace;font-size:11px;letter-spacing:.12em;
  color:#00FF87;margin:16px 0 6px}
.sitenav .nav{display:block;margin:0;padding:0;border:0}
.sitenav .nav a,.sitenav .nav span{display:inline-block;margin:0 16px 8px 0;font-size:13px}
.sitenav .nav a{color:#C7CBD4}
.sitenav .nav a:hover{color:#00FF87}
.sitenav .nav span{color:#4A505C}
.sitenav .nav button{background:none;border:0;padding:0;cursor:pointer;color:#C7CBD4;
  font:inherit;font-size:13px;display:inline-block;margin:0 16px 8px 0}
.sitenav .nav button:hover{color:#00FF87}
@media(pointer:coarse),(max-width:720px){.sitenav .nav button{padding:12px 0;margin:0 16px 0 0}}
"""


# The top of every listing and event page: the homepage's wordmark and the
# three lists people want next. Without it someone arriving from search landed
# on what looked like a different site, with all navigation at the bottom.
_SITE_HEADER = """<header class="top"><a class="logo" href="/">LETS DO IT <b>DALLAS</b></a>
<nav aria-label="Main"><a href="/tonight/">TONIGHT</a><a href="/this-weekend/">THIS WEEKEND</a><a href="/free-events/">FREE</a></nav></header>"""
_HEADER_CSS = """
.top{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0 20px;
  margin:-40px -6vw 28px;padding:8px 6vw;border-bottom:1px solid #191C22}
.top .logo{color:#fff;font-weight:800;font-size:17px;letter-spacing:.06em;padding:12px 0}
.top .logo b{color:#00FF87;font-weight:inherit}
.top nav{display:flex;gap:18px}
.top nav a{color:#C7CBD4;font:11px ui-monospace,monospace;letter-spacing:.1em;padding:15px 0}
.top nav a:hover{color:#00FF87}
"""


# Generated pages wear the homepage's type. Loaded without blocking render.
_FONT_URL = ("https://fonts.googleapis.com/css2?family=Syne:wght@600;700;800"
             "&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap")
_FONT_HEAD = f"""<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin/>
<link rel="stylesheet" href="{_FONT_URL}" media="print" onload="this.media='all';this.onload=null"/>"""
_FONT_CSS = """
h1,.top .logo{font-family:Syne,"Avenir Next",sans-serif}
h1{font-weight:800;line-height:1.15;font-size:clamp(1.4rem,6.6vw,2rem);overflow-wrap:break-word}
.k,.top nav a,li span,.sitenav .k{font-family:"JetBrains Mono",ui-monospace,monospace}
"""

# One copy of the generated-page stylesheet. The hub, venue and venue-index
# templates all inline it; keeping three near-identical copies in sync by hand
# is how the nav ends up styled on two pages out of three.
_PAGE_CSS = """
body{background:#08090B;color:#8A909E;font:15px/1.6 Inter,-apple-system,sans-serif;margin:0;padding:40px 6vw}
h1{color:#fff;font-size:2rem;letter-spacing:.01em}a{color:#00FF87;text-decoration:none}
.k{font-family:ui-monospace,monospace;font-size:11px;letter-spacing:.12em;color:#00FF87}
ul{list-style:none;padding:0}li{padding:12px 0;border-bottom:1px solid #191C22}
li span{display:block;font-family:ui-monospace,monospace;font-size:11px;color:#8A909E}
.cta{display:inline-block;margin:18px 0;border:1px solid #0E3A2F;padding:12px 18px}
.foot{margin-top:28px;font-size:13px}
.share-top{margin:0 0 18px}
.share-top button,.share-top a{display:inline-block;margin:0 10px 8px 0;padding:8px 12px;
  border:1px solid #191C22;background:none;color:#C7CBD4;cursor:pointer;
  font:11px ui-monospace,monospace;letter-spacing:.1em;text-transform:uppercase}
.share-top button:hover,.share-top a:hover{border-color:#0E3A2F;color:#00FF87}
.ev-photo{display:block;width:100%;max-width:520px;height:auto;aspect-ratio:16/9;object-fit:cover;margin:18px 0}
""" + _HEADER_CSS + _SITENAV_CSS + _TOUCH_CSS + _FONT_CSS


# url -> did this run actually change the file. Read when the sitemap is built.
_PAGE_CHANGED = {}


# Links to a filtered view of the homepage (/?date=, /?q=, /?city= ...). They
# are for readers; to a crawler each is another copy of "/".
_FILTER_LINK = re.compile(r'(<a\b[^>]*\bhref="/\?[^"]*")(?![^>]*\brel=)')


def _write_page(path: str, html: str) -> str:
    """Write a generated page, recording whether its bytes actually changed.

    Every URL claiming <lastmod>today</lastmod> on every nightly run is a
    signal Google learns to discard — its sitemap docs say values it finds
    inconsistent with the page are ignored — and all 59 URLs were doing exactly
    that. Most venue pages are unchanged on most nights; only the ones that
    really moved should get a new date.

    Returns the canonical URL, so callers can append it to the sitemap list.
    """
    # Here, so every generated page gets it, old ended event pages included.
    # The 2026-12-08 Search Console check found 141 of 146 "Page with
    # redirect" URLs were these links, about 1,250 of them across the site.
    html = _FILTER_LINK.sub(r'\1 rel="nofollow"', html)
    d = ROOT / path if path else ROOT
    d.mkdir(parents=True, exist_ok=True)
    f = d / "index.html"
    old = f.read_text() if f.exists() else None
    changed = old != html
    if changed:
        f.write_text(html)
    url = f"{SITE}/{path}/" if path else f"{SITE}/"
    _PAGE_CHANGED[url] = changed
    return url


def _published_lastmods() -> dict:
    """URL -> the lastmod already published, so an unchanged page keeps its
    real date instead of being restamped to today."""
    p = ROOT / "sitemap.xml"
    if not p.exists():
        return {}
    try:
        return dict(re.findall(r"<loc>([^<]+)</loc><lastmod>([^<]+)</lastmod>",
                               p.read_text()))
    except OSError:
        return {}


# Sites that sell tickets. Mirrored as TICKET_HOSTS in js/app.js.
_TICKET_HOSTS = (
    "ticketmaster.com", "ticketweb.com", "seatgeek.com", "prekindle.com",
    "universe.com", "seated.com", "axs.com", "eventbrite.com", "dice.fm",
    "etix.com", "tixr.com", "showclix.com", "stubhub.com", "vividseats.com",
    "livenation.com", "speakeasygo.com", "spkeasy.com", "punchup.live",
)


def _fmt_time(t) -> str:
    """A listing's time as displayed: sources write both "04:00 PM" and
    "3:00 PM", and space their dashes differently. Display only -- ids and
    dedupe read the raw string. Mirrored by fmtTime() in js/app.js."""
    t = re.sub(r"\b0(\d:\d\d)", r"\1", str(t or ""))
    return re.sub(r"\s*–\s*", " – ", t)


def _sells_tickets(e) -> bool:
    """Whether a row's outbound link may be labelled "tickets": a known price,
    or an unknown one on a ticketing site. Most unpriced rows are library and
    city programs. Mirrored by sellsTickets() in js/app.js."""
    cost = e.get("cost")
    if cost is not None and cost != "":
        try:
            return float(cost) > 0
        except (TypeError, ValueError):
            pass
    host = (urllib.parse.urlparse(str(e.get("url") or "")).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _TICKET_HOSTS)


def _link_word(e) -> str:
    return "tickets" if _sells_tickets(e) else "details"


def _hub_row(e, omit_venue=None, count=1, last=None, when=None):
    """One listing line. Everything from a feed is escaped.

    107 of the current 541 names carry a bare "&" ("County Line Records & WMG
    Vinyl Take-Back Event"), which went into the markup raw; a name with an
    angle bracket would break the page outright. This is the Python-side
    counterpart of the esc()/safeUrl() rule that js/sources.js already follows.

    `omit_venue` drops the venue from the line on that venue's own page, where
    repeating it on all 60 rows is noise and reads as boilerplate to a crawler.
    """
    url = e["url"] if str(e.get("url") or "").startswith(("http://", "https://")) else "#"
    venue, _street, _city = _split_area(e["area"])
    # Through the alias table, like write_venues(): "Wyly Theatre" rows have to
    # find the page the canonical name built, or the venue link silently drops.
    slug = _venue_slug(_canonical_venue(venue)) if venue else None
    ev = _event_slug(e)
    if when is not None:
        # A list already headed with its day: only the time is left to say.
        bits = [_html.escape(when)] if when else []
    elif count > 1 and last and last != e["date"]:
        bits = [f'{count} dates', f'{_fmt_day(e["date"])} – {_fmt_day(last)}']
    else:
        bits = [_day_label(e["date"]), _html.escape(_fmt_time(e["time"]))]
    if slug != omit_venue:
        where = _html.escape(_display_area(f'{e["place"]}, {e["area"]}' if e.get("place") else e["area"]))
        bits.append(f'<a href="/venue/{slug}/">{where}</a>' if slug in _VENUE_PAGES else where)
    if e.get("checkHours") and count == 1:
        bits.append("check holiday hours")
    # The title goes to the show's own page when it has one, and the ticket
    # link moves beside it: internal links are what get event pages crawled.
    if ev in _EVENT_PAGES:
        if url != "#":
            bits.append(f'<a href="{_html.escape(url, quote=True)}" rel="noopener">{_link_word(e)} ↗</a>')
        head = f'<a href="/event/{ev}/"><strong>{_html.escape(e["name"])}</strong></a>'
    else:
        head = (f'<a href="{_html.escape(url, quote=True)}" rel="noopener">'
                f'<strong>{_html.escape(e["name"])}</strong></a>')
    # no-break before each dot: a wrapped line must not start with "· tickets"
    sep = "\u00a0· "
    return f'<li>{head} <span>/ {sep.join(bits)}</span></li>'



def _fmt_day(iso):
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%b %-d")
    except ValueError:
        return iso


# A safety ceiling for hub and venue lists, not an editorial limit. It was 60
# until 2026-12-08, which cut Live Music off at a third of its 183 titles and
# hid shows from five hubs with nothing on the page saying so.
LIST_MAX = 400


def _list_rows(events, link, **row) -> str:
    """<li> rows for a hub or venue page, one per title. Past LIST_MAX the last
    row says how many are left out and links `link`, where they all are."""
    groups = _group_repeats(events)
    rows = [_hub_row(e, count=n, last=last, **row) for e, n, last in groups[:LIST_MAX]]
    if len(groups) > LIST_MAX:
        rows.append(f'<li><a href="{_html.escape(link)}">{len(groups) - LIST_MAX} more '
                    'events ↗</a></li>')
    return "\n".join(rows)


def _group_repeats(events):
    """Collapse a repeated title into one entry carrying its date range.

    Residencies and tours report one row per performance, so Deep Ellum Art Co
    listed "Drunk Shakespeare" 33 times and was 100% one title; 7 of 38 venue
    pages had a single title over half their rows. That reads as doorway
    content to a crawler and tells a reader nothing 33 times over.

    Yields (event, count, last_date) keeping first-seen order, so the caller
    still has the earliest occurrence to link to. The JSON-LD is deliberately
    left ungrouped: each performance is a real dated Event and Google wants
    them individually.
    """
    order, seen = [], {}
    for e in events:
        key = e["name"].strip().lower()
        if key in seen:
            seen[key][1] += 1
            seen[key][2] = max(seen[key][2], e["date"])
        else:
            seen[key] = [e, 1, e["date"]]
            order.append(key)
    return [tuple(seen[k]) for k in order]


def _city_calendar_hosts() -> set:
    """Hosts of the city calendars in feeds.json (library, parks and city
    programs), without "www."."""
    try:
        sites = json.loads(FEEDS_FILE.read_text()).get("civicplus_sites", [])
    except (OSError, ValueError):
        return set()
    return {urllib.parse.urlparse("//" + c["site"].split("//")[-1]).netloc
            .removeprefix("www.") for c in sites}


# The photo picks above each day on /this-weekend/. Scored like the homepage's
# pickScore() in js/app.js, without its flyer measurement (that needs the image).
_PICK_CAT = {"music": 3, "comedy": 3, "arts": 2, "sports": 2, "nightlife": 2,
             "festival": 2, "food": 2, "market": 1, "outdoors": 0, "family": -3}
_PICK_NOT_A_NIGHT_OUT = re.compile(
    r"\b(lectures?|seminars?|webinars?|info(rmation)? sessions?|neuroscience|medicare|"
    r"support group|networking|book club|orientation|town hall|teen[sz]?|seniors?|"
    r"story ?time|ages?|kids?|youth|toddlers?|bab(y|ies)|librar(y|ies)|camp|class(es)?|"
    r"workshop|grade|meeting|after[- ]?school|open mic|tour)\b", re.I)
WEEKEND_DAY_PICKS = 4
_PICK_CSS = """<style>
.day-picks{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:14px 0 22px}
@media(min-width:720px){.day-picks{grid-template-columns:repeat(4,minmax(0,1fr))}}
.day-picks a{display:flex;flex-direction:column;gap:6px;text-decoration:none;border:1px solid rgba(255,255,255,.12);padding-bottom:10px}
.day-picks a:hover{border-color:currentColor}
.day-picks img{width:100%;aspect-ratio:16/9;object-fit:cover;background:#101216;display:block}
.day-picks b,.day-picks span{padding:0 10px}
.day-picks b{color:#fff;font-size:.88rem;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.day-picks span{font:11px ui-monospace,monospace;color:#9aa0a6}
.day-picks span:last-child{margin-top:auto}
</style>
"""


def _day_picks(events) -> str:
    """Photo cards for one day's best nights out: four, or two on a thin day,
    one per venue and title, different categories first. `events` excludes
    city-calendar programs."""
    def score(e):
        t = _time_minutes(e.get("time"))
        s = _PICK_CAT.get(e.get("category"), 0) + 2
        if t is not None and 17 * 60 <= t <= 23 * 60:
            s += 3
        if e.get("url") and _sells_tickets(e):
            s += 3
        if e.get("cost") is not None:
            s += 1
        if _PICK_NOT_A_NIGHT_OUT.search(f'{e["name"]} {e["area"]}'):
            s -= 9
        return s

    pool = [e for e in events
            if str(e.get("image") or "").startswith("https://")
            and _time_minutes(e.get("time")) is not None]
    scored = sorted(((score(e), e) for e in pool),
                    key=lambda x: (-x[0], _time_minutes(x[1]["time"]), x[1]["name"].lower()))
    picked, venues, cats, names = [], set(), set(), set()
    for distinct_cat in (True, False):
        for s, e in scored:
            if len(picked) == WEEKEND_DAY_PICKS:
                break
            venue, name = e["area"].lower(), e["name"].strip().lower()
            if s < 4 or venue in venues or name in names:
                continue
            if distinct_cat and e.get("category") in cats:
                continue
            slug = _event_slug(e)
            if slug not in _EVENT_PAGES and not str(e.get("url") or "").startswith(("http://", "https://")):
                continue
            picked.append(e)
            venues.add(venue); cats.add(e.get("category")); names.add(name)
    picked = picked[:len(picked) // 2 * 2]   # no orphan in a two-column grid
    if not picked:
        return ""
    cards = []
    for e in sorted(picked, key=lambda e: (_time_minutes(e["time"]) < 300, _time_minutes(e["time"]))):
        slug = _event_slug(e)
        href, rel = ((f"/event/{slug}/", "") if slug in _EVENT_PAGES
                     else (e["url"], ' rel="noopener"'))
        where = _split_area(e["area"])[0] or e["area"]
        cards.append(
            f'<a href="{_html.escape(href, quote=True)}"{rel}>'
            f'<img src="{_html.escape(e["image"], quote=True)}" alt="" loading="lazy" '
            'decoding="async" referrerpolicy="no-referrer" onerror="this.style.visibility=\'hidden\'"/>'
            f'<b>{_html.escape(e["name"])}</b>'
            f'<span>/ {_html.escape(e["time"].lstrip("0"))}</span>'
            f'<span>{_html.escape(where)}</span></a>')
    return '\n<div class="day-picks">' + "".join(cards) + "</div>"


def _weekend_listing(events, sat) -> str:
    """/this-weekend/: Saturday and Sunday under their own headings, every
    listing shown.

    It was one A-Z list capped at 60 titles, which on a 167-title weekend
    stopped partway through Saturday: no Sunday-only event appeared at all.
    Within a day, shows and festivals come first in start-time order and city
    calendar programs follow under their own heading: strict time order opened
    the page on a 2 AM club night and a CPR class. A title is merged only with
    itself at the same place that day, so two libraries' story times stay two
    lines.
    """
    civic = _city_calendar_hosts()

    def is_civic(e):
        # fetch_civicplus() names the publishing calendar as organizer; its
        # event links do not always use that same domain.
        site = (e.get("organizer") or {}).get("url") or e.get("url") or ""
        return urllib.parse.urlparse(site).netloc.removeprefix("www.") in civic

    def order(e):
        t = _time_minutes(e.get("time"))
        # No time goes last; before 5 AM is the end of a night, not the start.
        return (t is None, t is not None and t < 300, t or 0, e["name"].lower())

    jumps, sections, listed = [], [], []
    for d in (sat, sat + timedelta(days=1)):
        iso, name = d.strftime("%Y-%m-%d"), d.strftime("%A")
        shows = {}
        for e in sorted((e for e in events if e["date"] == iso), key=order):
            shows.setdefault((e["name"].strip().lower(), e["area"]), []).append(e)
        if not shows:
            continue
        main, city = [], []
        picks = _day_picks([e for group in shows.values() for e in group
                            if not is_civic(e)])
        for group in shows.values():
            times = list(dict.fromkeys((g.get("time") or "").lstrip("0") for g in group))
            times = [t for t in times if t]
            when = ", ".join(times[:3]) + (f" +{len(times) - 3} more" if len(times) > 3 else "")
            (city if is_civic(group[0]) else main).append(_hub_row(group[0], when=when))
        anchor = name.lower()
        listed.append(d)
        jumps.append(f'<a href="#{anchor}">{name} ({len(shows)})</a>')
        block = (f'<h2 class="k" id="{anchor}">/ {name.upper()}, '
                 f'{_short_day(d).upper()}</h2>') + picks
        if main:
            if picks:
                block += f'\n<h3 class="k">/ EVERYTHING ON {name.upper()}</h3>'
            block += "\n<ul>" + "\n".join(main) + "</ul>"
        if city:
            block += (f'\n<h3 class="k">/ {name.upper()} — LIBRARIES, PARKS &amp; CITY '
                      'PROGRAMS</h3>\n<ul>' + "\n".join(city) + "</ul>")
        sections.append(block)
    if not sections:
        return ""
    if len(listed) > 1:
        when = (f"Saturday and Sunday, {_weekend_span(sat)}.<br/>"
                f"Jump to {' · '.join(jumps)}")
    else:
        when = f"{listed[0].strftime('%A')}, {_short_day(listed[0])}."
    intro = f"<p>Things to do in Dallas, Fort Worth and the suburbs on {when}</p>"
    css = _PICK_CSS if any('class="day-picks"' in s for s in sections) else ""
    return css + intro + "\n" + "\n".join(sections)


SEASON_CARDS_MAX = 8


def _season_cards(events) -> str:
    """Photo cards above a season hub's list: the longest-running and soonest
    listings that have art of their own, one per title and one per image. City
    calendar programs are left to the list. Styled here rather than in
    _PAGE_CSS, which is in every generated page."""
    civic = _city_calendar_hosts()
    shows = {}
    for e in events:
        site = (e.get("organizer") or {}).get("url") or e.get("url") or ""
        if urllib.parse.urlparse(site).netloc.removeprefix("www.") in civic:
            continue
        if not str(e.get("image") or "").startswith("https://"):
            continue
        shows.setdefault(e["name"].strip().lower(), []).append(e)
    ranked = sorted(shows.values(),
                    key=lambda g: (-len({e["date"] for e in g}),
                                   min(e["date"] for e in g), g[0]["name"].lower()))
    cards, images = [], set()
    for group in ranked:
        e = min(group, key=lambda r: r["date"])
        if e["image"] in images:
            continue
        slug = _event_slug(e)
        if slug in _EVENT_PAGES:
            href, rel = f"/event/{slug}/", ""
        elif str(e.get("url") or "").startswith(("http://", "https://")):
            href, rel = e["url"], ' rel="noopener"'
        else:
            continue
        images.add(e["image"])
        last = max(r["date"] for r in group)
        when = (_fmt_day(e["date"]) if last == e["date"]
                else f'{_fmt_day(e["date"])} – {_fmt_day(last)}')
        cards.append(
            f'<a href="{_html.escape(href, quote=True)}"{rel}>'
            f'<img src="{_html.escape(e["image"], quote=True)}" alt="" loading="lazy" '
            'decoding="async" referrerpolicy="no-referrer" onerror="this.style.visibility=\'hidden\'"/>'
            f'<strong>{_html.escape(e["name"])}</strong>'
            f'<span>/ {_html.escape(when)}</span></a>')
        if len(cards) == SEASON_CARDS_MAX:
            break
    if len(cards) < 4:
        return ""
    cards = cards[:len(cards) // 2 * 2]   # no orphan in a two-column grid
    return ("""<style>
.season-cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:20px 0 28px}
@media(min-width:720px){.season-cards{grid-template-columns:repeat(4,minmax(0,1fr))}}
.season-cards a{display:flex;flex-direction:column;gap:6px;text-decoration:none;border:1px solid rgba(255,255,255,.12);padding-bottom:10px}
.season-cards a:hover{border-color:currentColor}
.season-cards img{width:100%;aspect-ratio:16/9;object-fit:cover;background:#101216;display:block}
.season-cards strong,.season-cards span{padding:0 10px}
.season-cards strong{color:#fff;font-size:.88rem;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.season-cards span{font:11px ui-monospace,monospace;color:#9aa0a6;margin-top:auto}
</style>
<div class="season-cards">""" + "".join(cards) + "</div>\n")


def _season_listing(events, highlights, lead=None) -> str:
    """A topic hub with `highlights` (the Christmas page): what is on each day.

    It was one list of every title, 13 screens on a phone, with no way to see
    what is on Christmas Eve. A title on one or two dates is listed under its
    day, a longer run once under "All season" -- except on a highlighted day
    ("MM-DD" -> name), which lists everything on it, runs included, because
    that day is the question being asked. `lead` ("MM-DD") puts that day first
    and takes the photo cards from it alone: a New Year's Eve page should not
    open on a library program from the 28th.
    """
    dates = {}
    for e in events:
        dates.setdefault((e["name"].strip().lower(), e["area"]), set()).add(e["date"])
    runs = {k for k, v in dates.items() if len(v) > 2}
    is_run = lambda e: (e["name"].strip().lower(), e["area"]) in runs

    def order(e):
        t = _time_minutes(e.get("time"))
        return (t is None, t or 0, e["name"].lower())

    jumps, sections = [], []
    for iso in sorted({e["date"] for e in events}):
        special = highlights.get(iso[5:])
        day = [e for e in events if e["date"] == iso and (special or not is_run(e))]
        shows = {}
        for e in sorted(day, key=order):
            shows.setdefault((e["name"].strip().lower(), e["area"]), e)
        if not shows:
            continue
        d = datetime.strptime(iso, "%Y-%m-%d")
        label = f"{d.strftime('%A')}, {_short_day(d)}"
        if special:
            jumps.append(f'<a href="#d-{iso}">{_html.escape(special)} ({len(shows)})</a>')
            label = f"{special} — {label}"
        rows = "\n".join(_hub_row(e, when=_html.escape(_fmt_time(e.get("time") or "")))
                         for e in shows.values())
        section = f'<h2 class="k" id="d-{iso}">/ {_html.escape(label.upper())}</h2>\n<ul>{rows}</ul>'
        sections.insert(0, section) if iso[5:] == lead else sections.append(section)
    season = [e for e in events if is_run(e)]
    if season:
        jumps.append(f'<a href="#all-season">Running all season ({len(runs)})</a>')
        sections.append('<h2 class="k" id="all-season">/ RUNNING ALL SEASON</h2>\n'
                        f'<ul>{_list_rows(season, "/")}</ul>')
    if not sections:
        return ""
    intro = f"<p>Jump to {' · '.join(jumps)}</p>\n" if jumps else ""
    featured = [e for e in events if e["date"][5:] == lead] if lead else events
    return _season_cards(featured) + intro + "\n".join(sections)


def _tonight_listing(events) -> str:
    """/tonight/: what starts from 5 PM first, in start-time order.

    It used to be the shared list, which is in name order: on Dec 15, 2026,
    48 of its 84 rows started before 5 PM and a 10:30 AM storytime sat on the
    first screens. Daytime starts keep their place on the page, below the
    evening. City calendar programs follow the shows in each part, as on
    /this-weekend/. A title is merged only with itself at the same place in
    the same part, so a 2 PM matinee and the 8 PM show are listed in both.
    """
    civic = _city_calendar_hosts()

    def is_civic(e):
        site = (e.get("organizer") or {}).get("url") or e.get("url") or ""
        return urllib.parse.urlparse(site).netloc.removeprefix("www.") in civic

    def part(e):
        t = _time_minutes(e.get("time"))
        if t is None:
            return 1
        return 0 if t >= 17 * 60 or t < 300 else 2

    def order(e):
        t = _time_minutes(e.get("time"))
        # Before 5 AM is the end of the night, so it sorts last.
        return (t is not None and t < 300, t or 0, e["name"].lower())

    labels = [("evening", "Tonight, from 5 PM", "TONIGHT, FROM 5 PM"),
              ("any-time", "Time not listed", "TIME NOT LISTED"),
              ("daytime", "Earlier in the day", "EARLIER IN THE DAY")]
    jumps, sections = [], []
    for i, (anchor, short, heading) in enumerate(labels):
        shows = {}
        for e in sorted((e for e in events if part(e) == i), key=order):
            shows.setdefault((e["name"].strip().lower(), e["area"]), []).append(e)
        if not shows:
            continue
        main, city = [], []
        for group in shows.values():
            times = list(dict.fromkeys((g.get("time") or "").lstrip("0") for g in group))
            times = [t for t in times if t]
            when = ", ".join(times[:3]) + (f" +{len(times) - 3} more" if len(times) > 3 else "")
            (city if is_civic(group[0]) else main).append(_hub_row(group[0], when=when))
        jumps.append(f'<a href="#{anchor}">{short} ({len(shows)})</a>')
        block = f'<h2 class="k" id="{anchor}">/ {heading}</h2>'
        if main:
            block += "\n<ul>" + "\n".join(main) + "</ul>"
        if city:
            block += (f'\n<h3 class="k">/ {heading} — LIBRARIES, PARKS &amp; CITY '
                      'PROGRAMS</h3>\n<ul>' + "\n".join(city) + "</ul>")
        sections.append(block)
    if not sections:
        return ""
    intro = f"<p>Jump to {' · '.join(jumps)}</p>\n" if len(jumps) > 1 else ""
    return intro + "\n".join(sections)


def _app_label(path, heading) -> str:
    """What a hub's button to the homepage says. It was "OPEN THE LIVE RADAR",
    which tells someone arriving from search nothing about where it goes."""
    fixed = {"tonight": "SEE ALL EVENTS TONIGHT",
             "this-weekend": "SEE ALL EVENTS THIS WEEKEND",
             "free-events": "SEE TODAY’S FREE EVENTS"}
    if path in fixed:
        return fixed[path]
    if path.startswith(("district/", "city/")):
        return f"SEE ALL EVENTS IN {heading.upper()}"
    return "BROWSE ALL EVENTS BY DATE"


def _hub_html(title, desc, canonical, events, app_link, heading, note, path,
              cal_url=None, extra="", listing=""):
    rows = _list_rows(events, app_link) or "<li>Fresh listings are added every night.</li>"
    # A hub with no listings is boilerplate plus nav — there is nothing on it to
    # index, and asking anyway is how 41 URLs ended up in "Discovered/Crawled -
    # currently not indexed". Say so honestly instead; `follow` keeps the crawl
    # flowing through _site_nav(), and write_hubs() also keeps the page out of
    # the sitemap until it has something. Both reverse themselves the first
    # night the district books an event.
    robots = "" if events else '<meta name="robots" content="noindex,follow"/>\n'
    # Attribute-escaped: 107 of the current feed's names carry a bare "&",
    # which is exactly the _hub_row() lesson one meta tag further up the page.
    _img, _alt = _og_image(events)
    og_img = _html.escape(_img, quote=True)
    og_alt = _html.escape(_alt, quote=True)
    subscribe = _subscribe_block(cal_url)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
{robots}<link rel="canonical" href="{canonical}"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{canonical}"/>
<meta property="og:image" content="{og_img}"/>
<meta property="og:image:alt" content="{og_alt}"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{og_img}"/>
<script type="application/ld+json">{_jsonld(events)}</script>
<script type="application/ld+json">{_breadcrumb_jsonld(_hub_trail(path, heading))}</script>
{_FONT_HEAD}
<style>{_PAGE_CSS}</style>{_analytics_snippet()}</head><body>
{_SITE_HEADER}
<p class="k">/ LETS DO IT DALLAS — {note}</p>
<h1>{heading}</h1>
<a class="cta" href="{app_link}">( {_app_label(path, heading)} ↗ )</a>
{subscribe}
{listing or f"<ul>{rows}</ul>"}
{extra}
{_site_nav(f"/{path}/")}
</body></html>"""


FREE_PLACES_FILE = ROOT / "free-places.json"


def _free_places_html() -> str:
    """The "Always free" block on /free-events/, from free-places.json (DATA,
    hand-edited -- see its _readme for what qualifies).

    /free-events/ was the most-shown page in Search Console (638 impressions in
    90 days) yet ranked around 42 for "free things to do in dallas": it held
    only that day's listings, while the pages above it list places that are
    free every day. Each place links its district page as well as its own
    site, so the block is internal linking too.

    A bad entry is dropped loudly; an unreadable file renders nothing. Neither
    may cost the page its nightly listings."""
    try:
        places = json.loads(FREE_PLACES_FILE.read_text()).get("places", [])
    except (OSError, ValueError) as e:
        print(f"free-places.json unreadable, no 'Always free' block: {e}",
              file=sys.stderr)
        return ""
    labels = {s: l for s, l, _m in DISTRICTS}
    groups = {}
    for pl in places:
        if not pl.get("name") or not pl.get("note") or pl.get("district") not in labels:
            print(f"WARNING: free-places.json entry skipped (needs name, note "
                  f"and a DISTRICTS slug): {pl!r}", file=sys.stderr)
            continue
        url = str(pl.get("url") or "")
        name = f"<strong>{_html.escape(pl['name'])}</strong>"
        if url.startswith("https://"):
            name = f'<a href="{_html.escape(url, quote=True)}" rel="noopener">{name}</a>'
        d = pl["district"]
        groups.setdefault(pl.get("group") or "DFW", []).append(
            f'<li>{name} <span>/ {_html.escape(pl["note"])} · '
            f'<a href="/district/{d}/">{_html.escape(labels[d])}</a></span></li>')
    if not groups:
        return ""
    # Styled inline, not in _PAGE_CSS: that string is in every generated page,
    # so touching it rewrites all of them and resubmits them to IndexNow.
    return ('<h2 style="color:#fff;font-size:1.3rem;margin:48px 0 4px">'
            'Always free in Dallas–Fort Worth</h2>\n'
            '<p>Places that cost nothing to visit on any day they are open, '
            'whatever is on the calendar above.</p>\n'
            + "\n".join(f'<p class="k">/ {_html.escape(g.upper())}</p>'
                        f'<ul>{"".join(rows)}</ul>' for g, rows in groups.items()))


def _nearby_venues(slug, city, district, limit=6):
    """Sibling venues in the same city, else the same district.

    A venue page used to link only to /, /submit/ and /advertise/, so every
    crawl path through the site terminated there. These links give the crawler
    somewhere to go and a reader the obvious next question ("what else is on
    near here?").
    """
    same = [(s, m) for s, m in _VENUE_META.items()
            if s != slug and ((city and m["city"] == city)
                              or (not city and district and m["district"] == district))]
    same.sort(key=lambda sm: (-sm[1]["count"], sm[1]["name"]))
    return same[:limit]


def _venue_facts() -> dict:
    """`venue_facts` in feeds.json: slug -> hand-checked {aka, street, zip,
    about, url}, all optional, used on that venue's page whether or not it has
    shows. `aka` is the name people actually search; it leads the title."""
    try:
        return json.loads(FEEDS_FILE.read_text()).get("venue_facts", {})
    except (OSError, ValueError):
        return {}


def _venue_html(name, city, street, canonical, events, slug, district,
                cal_url=None, keep_indexed=False):
    """Venue page: the long-tail surface the site otherwise has none of.

    Every listing links straight out to Ticketmaster, so nothing on this domain
    could rank for "<act> <venue>". This page also doubles as outreach — it is
    something to point a venue at that already exists.

    Carries a Place node alongside the event ItemList so the venue reads as an
    entity rather than just a list.
    """
    facts = _venue_facts().get(slug, {})
    street = facts.get("street") or street
    place = {"@context": "https://schema.org", "@type": "Place", "name": name,
             "url": canonical,
             "address": {"@type": "PostalAddress", "addressRegion": "TX",
                         **({"streetAddress": street} if street else {}),
                         **({"postalCode": facts["zip"]} if facts.get("zip") else {}),
                         **({"addressLocality": city} if city else {})}}
    esc_name = _html.escape(name)
    about = ""
    address = ""
    if facts:
        if facts.get("street"):
            address = ", ".join(x for x in (facts["street"], city, "TX") if x)
            address += f" {facts['zip']}" if facts.get("zip") else ""
        bits = []
        if address:
            maps = ("https://www.google.com/maps/search/?api=1&query="
                    + urllib.parse.quote(f"{name}, {address}"))
            bits += [_html.escape(address),
                     f'<a href="{_html.escape(maps)}" rel="noopener">Directions ↗</a>']
        if str(facts.get("url") or "").startswith("https://"):
            bits.append(f'<a href="{_html.escape(facts["url"])}" rel="noopener">'
                        'Official site ↗</a>')
        lines = ([_html.escape(facts["about"])] if facts.get("about") else [])
        lines += [" · ".join(bits)] if bits else []
        about = f"<p>{'<br/>'.join(lines)}</p>\n" if lines else ""
    # The <h1> already carries the name; this line adds only what it doesn't.
    where = " · ".join(([_html.escape(city)] if city else []) + [f"{len(events)} UPCOMING"])
    # Google truncates SERP titles at ~60 characters. "{Venue} Events —
    # Upcoming Shows in {City} | Lets Do It Dallas" cleared that on 47 of 48
    # venue pages (max 101 chars) — long venue names ate the budget before the
    # brand suffix even started. Drop the suffix rather than the venue name or
    # city when it doesn't fit; the domain still shows on its own SERP line.
    #
    # Since 2026-11-25 the words are the ones people search for a venue:
    # "bass hall schedule", "rodeo west dallas upcoming events", "the post
    # fort worth upcoming events" (Search Console audit), and the city is
    # skipped when the name already carries it ("Rodeo West Dallas").
    in_city = (f" — {_html.escape(city)}"
               if city and city.lower() not in name.lower() else "")
    title = _fit_title(
        f"{esc_name} Schedule & Upcoming Events{in_city} | Lets Do It Dallas",
        f"{esc_name} Schedule & Upcoming Events{in_city}",
        f"{esc_name} Upcoming Events{in_city}",
        f"{esc_name} Upcoming Events",
        f"{esc_name} Events")
    aka = _html.escape(facts.get("aka") or "")
    if aka:
        place["alternateName"] = facts["aka"]
        title = _fit_title(
            f"{aka} Schedule — {esc_name}{f', {_html.escape(city)}' if city else ''}",
            f"{aka} Schedule & Upcoming Events{in_city}",
            f"{aka} Schedule{in_city}")
    desc = (f"{f'{aka} ({esc_name})' if aka else esc_name} schedule: upcoming shows and events"
            f"{f' in {_html.escape(city)}' if city else ''}, with dates, times and "
            "ticket links, refreshed nightly.")
    rows = _list_rows(events, f"/?q={urllib.parse.quote(name)}",
                      omit_venue=_venue_slug(name))
    # A dormant page (published before, nothing listed now -- see
    # VENUE_GRACE_DAYS) says so plainly and is noindexed like an empty hub,
    # but keeps its URL, its links and its place in /venue/ so it comes back
    # without starting over the first night the room books something.
    robots = ""
    if not events:
        # keep_indexed (see _keep_indexed_venues): a room people search by
        # name stays indexable while empty, and says so in its description
        # rather than promising "upcoming shows" it does not have.
        if not keep_indexed:
            robots = '<meta name="robots" content="noindex,follow"/>\n'
        else:
            desc = (f"{esc_name}"
                    f"{f' in {_html.escape(city)}' if city and city.lower() not in name.lower() else ''}: nothing on "
                    f"the calendar right now. New shows are listed here the "
                    f"night they are announced.")
            if address:
                desc = (f"{esc_name}, {_html.escape(address)}. Directions, and "
                        "upcoming shows listed the night they are announced.")
        rows = (f"<li>No shows on the calendar for the next {DAYS_AHEAD} days."
                f" New dates show up here the night they are announced"
                f" — or try the venues nearby.</li>")
    d_label = next((l for s, l, _m in DISTRICTS if s == district), None)
    d_href = f"/district/{district}/" if d_label else None
    # The city crumb is skipped when it would resolve to the district link
    # already in this line — for Fort Worth, Arlington, Irving, Frisco and
    # Grapevine the district hub IS the city surface.
    c_href = _city_surface(city)
    breadcrumb = (f'<p class="k">/ LETS DO IT DALLAS — <a href="/venue/">VENUE</a>'
                  + (f' — <a href="{d_href}">{_html.escape(d_label.upper())}</a>'
                     if d_label else "")
                  + (f' — <a href="{c_href}">{_html.escape(city.upper())}</a>'
                     if c_href and c_href != d_href else "")
                  + "</p>")
    # The machine-readable twin of `breadcrumb` above — same crumbs, same
    # order, same skip of a city that would duplicate the district link.
    # It also drops a city whose surface IS the homepage (_city_surface()
    # sends Dallas there): harmless as a visible link, but in a BreadcrumbList
    # it puts the same URL at position 1 and again three crumbs later, which
    # describes a trail that doesn't exist.
    trail = [("Home", "/"), ("Venues", "/venue/")]
    if d_label:
        trail.append((d_label, d_href))
    if c_href and c_href != d_href and c_href != "/":
        trail.append((city, c_href))
    trail.append((name, None))
    near = _nearby_venues(slug, city, district)
    nearby = ""
    if near:
        links = " · ".join(f'<a href="/venue/{s}/">{_html.escape(m["name"])}</a>'
                           for s, m in near)
        where = _html.escape(city) if city else (d_label or "DFW")
        nearby = f'<p class="foot">More in {where}: {links}</p>'
    # Attribute-escaped: 107 of the current feed's names carry a bare "&",
    # which is exactly the _hub_row() lesson one meta tag further up the page.
    _img, _alt = _og_image(events)
    og_img = _html.escape(_img, quote=True)
    og_alt = _html.escape(_alt, quote=True)
    subscribe = _subscribe_block(cal_url)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
{robots}<link rel="canonical" href="{canonical}"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{canonical}"/>
<meta property="og:image" content="{og_img}"/>
<meta property="og:image:alt" content="{og_alt}"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{og_img}"/>
<script type="application/ld+json">{_jsonld(events)}</script>
<script type="application/ld+json">{_script_json(place)}</script>
<script type="application/ld+json">{_breadcrumb_jsonld(trail)}</script>
{_FONT_HEAD}
<style>{_PAGE_CSS}</style>{_analytics_snippet()}</head><body>
{_SITE_HEADER}
{breadcrumb}
<h1>{esc_name}</h1>
<p class="k">{where}</p>
{about}<a class="cta" href="/?q={urllib.parse.quote(name)}">( SEE ALL EVENTS AT {esc_name.upper() if "&" not in esc_name else esc_name} ↗ )</a>
{subscribe}
<ul>{rows}</ul>
{nearby}
<p class="foot">Run {esc_name}? <a href="/submit/">List your shows free</a> — or
<a href="/advertise/">see partner options</a>.</p>
{_site_nav(f"/venue/{slug}/")}
</body></html>"""


def write_venues(events):
    """Emit /venue/<slug>/ for every venue clearing VENUE_MIN_EVENTS.

    Returns the canonical URLs for the sitemap, and fills _VENUE_PAGES so the
    hub listings can link here.
    """
    by_venue = {}
    for e in events:
        venue, street, city = _split_area(e.get("area", ""))
        if not venue or not _is_real_venue(venue):
            continue
        # Same alias table dedupe already trusts (_venue_tokens()) — without
        # this, a venue reported under a declared rename/suffix variant
        # fragments across two page buckets that can each separately stay
        # under VENUE_MIN_EVENTS forever. "Trees" / "Trees - Dallas" did
        # exactly that: 1 event + 2 events, neither cleared the floor alone,
        # so a real Deep Ellum room with real shows had no venue page.
        venue = _canonical_venue(venue)
        slug = _venue_slug(venue)
        if not slug:
            continue
        # First spelling seen wins the display name; a later row may be the
        # truncated one. Keep the longest street/city seen for the same reason.
        g = by_venue.setdefault(slug, {"name": venue, "street": None, "city": None, "events": []})
        g["events"].append(e)
        if street and not g["street"]:
            g["street"] = street
        if city and not g["city"]:
            g["city"] = city
        if len(venue) > len(g["name"]):
            g["name"] = venue

    # Two passes on purpose. _nearby_venues() and _hub_row() both read the
    # slug maps, so every venue that will get a page has to be known before the
    # first page renders — filling the maps as we render meant a venue could
    # only ever cross-link to venues earlier in the alphabet.
    #
    # Which venues get a page: VENUE_MIN_EVENTS to earn one, VENUE_KEEP_EVENTS
    # to keep it, and a registered page with nothing listed stays up, dormant,
    # until VENUE_GRACE_DAYS past the last show it carried.
    registry = _load_venue_registry()
    pinned = _keep_indexed_venues()
    today = _now().strftime("%Y-%m-%d")
    keep = {}
    _VENUE_PAGES.clear()
    _VENUE_META.clear()
    # A page an alias merged into another counts as registered under the
    # canonical slug, so the merge keeps the KEEP floor rather than making the
    # surviving page re-earn VENUE_MIN_EVENTS -- otherwise a room with 1-2
    # shows would lose both URLs the night its alias landed.
    registered = set(registry) | {_venue_slug(_canonical_venue(r["name"]))
                                  for r in registry.values() if r.get("name")}
    for slug, g in by_venue.items():
        floor = VENUE_KEEP_EVENTS if slug in registered else VENUE_MIN_EVENTS
        if len(g["events"]) >= floor:
            g["events"].sort(key=lambda e: (e["date"], e.get("time") or ""))
            prev = (registry.get(slug) or {}).get("last") or ""
            g["last"] = max(prev, g["events"][-1]["date"])
            keep[slug] = g
    for slug, r in registry.items():
        if slug in keep or not r.get("name"):
            continue
        # Merged by an alias since it was published: its rows now land on the
        # canonical venue's page, so this one is retired at once rather than
        # left up for VENUE_GRACE_DAYS as a dormant duplicate of a live page.
        if _venue_slug(_canonical_venue(r["name"])) != slug:
            continue
        cutoff = (datetime.strptime(r.get("last") or today, "%Y-%m-%d")
                  + timedelta(days=VENUE_GRACE_DAYS)).strftime("%Y-%m-%d")
        # A pinned page (venue_keep_indexed) never ages out: the grace period
        # exists to stop dead URLs lingering, and this one is searched for.
        if today <= cutoff or slug in pinned:
            keep[slug] = {"name": r["name"], "street": r.get("street"),
                          "city": r.get("city"), "events": [],
                          "last": r.get("last"), "district": r.get("district")}
    keep = dict(sorted(keep.items()))
    for slug, g in keep.items():
        _VENUE_PAGES[slug] = g["name"]
        _VENUE_META[slug] = {
            "name": g["name"], "city": g["city"], "count": len(g["events"]),
            "district": (_slugify_matches(g["events"][0].get("area", ""))
                         if g["events"] else g.get("district")),
        }

    urls = []
    for slug, g in keep.items():
        # Calendar first: _venue_html() only prints the subscribe line when
        # the file it points at was actually written, and write_calendar()
        # returns None for a room with nothing in the next CAL_DAYS.
        cal = write_calendar(f"venue/{slug}", f"{g['name']} — Lets Do It Dallas",
                             f"Upcoming shows at {g['name']}.", g["events"])
        if cal is None:
            # Nothing links a calendar that write_calendar() declined, but the
            # one written while the room was busy would still be served, frozen.
            (ROOT / "venue" / slug / CAL_NAME).unlink(missing_ok=True)
        url = _write_page(f"venue/{slug}", _venue_html(
            g["name"], g["city"], g["street"], f"{SITE}/venue/{slug}/",
            g["events"], slug, _VENUE_META[slug]["district"], cal_url=cal,
            keep_indexed=slug in pinned))
        # A dormant page is noindexed, so it stays out of the sitemap like an
        # empty hub; it is still linked from /venue/ and its neighbours. A
        # pinned one is indexable, so it is in the sitemap like any other.
        if g["events"] or slug in pinned:
            urls.append(url)
    urls.append(write_venue_index())
    dormant = sorted(s for s, g in keep.items() if not g["events"] and s not in pinned)
    held = sorted(s for s, g in keep.items() if not g["events"] and s in pinned)
    print(f"wrote {len(keep)} venue pages (of {len(by_venue)} venues seen) + /venue/"
          + (f"; {len(dormant)} dormant, noindexed: {', '.join(dormant)}"
             if dormant else "")
          + (f"; {len(held)} dormant, kept indexed: {', '.join(held)}" if held else ""))
    # A slug that matches no published page does nothing, silently -- a typo
    # would look exactly like a working entry, so say so.
    unknown = sorted(pinned - set(keep))
    if unknown:
        print(f"WARNING: venue_keep_indexed names no published venue page: "
              f"{', '.join(unknown)}", file=sys.stderr)
    if _prune_stale_venues(keep, _write_venue_redirects(keep)):
        _save_venue_registry(keep)
    return urls


def _write_venue_redirects(keep) -> set:
    """Write a redirect at each retired slug in feeds.json's `venue_redirects`
    and return those slugs, so the prune leaves them alone.

    Only while the target has a page and the old slug has none of its own; an
    entry that fails either test is skipped, and the prune then removes its
    stub. The stubs are not in the sitemap, the registry or /venue/."""
    try:
        raw = json.loads(FEEDS_FILE.read_text()).get("venue_redirects", {})
    except Exception:  # noqa: BLE001
        return set()
    done = set()
    for old, new in (raw.items() if isinstance(raw, dict) else ()):
        # the slug becomes a path, so it has to be one
        if old != _venue_slug(old) or not isinstance(new, str) \
                or new not in keep or old in keep:
            print(f"WARNING: venue_redirects skipped {old!r} -> {new!r}: needs a "
                  f"published target and an unused slug", file=sys.stderr)
            continue
        _write_page(f"venue/{old}", _moved_html(new, keep[new]["name"], "venue"))
        done.add(old)
    return done


def _load_venue_registry() -> dict:
    """slug -> {name, street, city, district, last} for every published venue
    page. Bootstraps from the venue directories on disk when the file is
    missing, so a first run (or a deleted file) never prunes a live page just
    because it was never registered -- those carry no name, though, so they
    are kept by the KEEP floor while they have events and not rendered dormant.
    """
    try:
        return json.loads(VENUE_REGISTRY.read_text()).get("venues", {})
    except (OSError, ValueError):
        d = ROOT / "venue"
        return {p.name: {} for p in d.iterdir() if p.is_dir()} if d.exists() else {}


def _save_venue_registry(keep):
    out = {slug: {"name": g["name"], "street": g.get("street"),
                  "city": g.get("city"), "district": _VENUE_META[slug]["district"],
                  "last": g.get("last")}
           for slug, g in keep.items()}
    text = json.dumps({
        "_note": "GENERATED by write_venues() in scripts/fetch_events.py -- do not "
                 "hand-edit. Every published venue page, what is needed to render it "
                 "with no listings, and the date of the last show it carried. A page "
                 "is kept while it has any upcoming event and for VENUE_GRACE_DAYS "
                 "after `last`.",
        "venues": out}, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if not VENUE_REGISTRY.exists() or VENUE_REGISTRY.read_text() != text:
        VENUE_REGISTRY.write_text(text)


def _prune_stale_venues(keep, redirects=frozenset()):
    """Delete venue pages that write_venues() no longer keeps: no upcoming
    event and more than VENUE_GRACE_DAYS past the last one. Returns False when
    it refuses to prune (a broken feed), True otherwise.

    Nothing removed a venue directory once written, so a room that stopped
    announcing shows kept serving a 200 while falling out of the sitemap and
    out of every listing — an orphan the crawler had been told about once and
    could never confirm. /venue/trees-dallas/ was sitting in Search Console's
    "Discovered - currently not indexed" bucket in exactly that state. A 404 is
    the honest answer; if the venue books three more shows the page comes back
    on the next run.
    """
    d = ROOT / "venue"
    if not d.exists():
        return True
    stale = [p for p in d.iterdir()
             if p.is_dir() and p.name not in keep and p.name not in redirects]
    # A run that would delete more pages than it kept is a broken feed, not a
    # quiet month. Same reasoning as COLLAPSE_GUARD_RATIO in main().
    if stale and len(stale) > len(keep):
        print(f"REFUSING TO PRUNE: {len(stale)} stale venue pages vs {len(keep)} "
              f"kept — that looks like a broken feed, not venues going quiet.",
              file=sys.stderr)
        # False so the registry is NOT rewritten from a broken feed: it would
        # forget every page this run declined to delete.
        return False
    for p in stale:
        for f in p.iterdir():
            f.unlink()
        p.rmdir()
    if stale:
        print(f"pruned {len(stale)} stale venue pages: "
              f"{', '.join(sorted(p.name for p in stale))}")
    return True


def write_venue_index():
    """/venue/ — the directory page the venue pages never had.

    38 venue pages sat in the sitemap with no single parent linking to them;
    the only inbound links were listing rows on hub pages that Google had not
    crawled. This gives every venue page one stable, permanent link from a page
    that is itself one hop from the homepage, instead of a link that moves the
    moment tonight's lineup changes.
    """
    by_city = {}
    for slug, m in _VENUE_META.items():
        by_city.setdefault(m["city"] or "Dallas–Fort Worth", []).append((slug, m))
    blocks = []
    for city in sorted(by_city):
        rows = "\n".join(
            f'<li><a href="/venue/{slug}/"><strong>{_html.escape(m["name"])}</strong></a> '
            f'<span>/ {m["count"]} upcoming</span></li>'
            for slug, m in sorted(by_city[city], key=lambda sm: sm[1]["name"]))
        # The heading links to the city's own surface where one exists, so the
        # directory feeds the city hubs instead of dead-ending at the venues.
        href = _city_surface(city)
        head = (f'<a href="{href}">{_html.escape(city.upper())}</a>' if href
                else _html.escape(city.upper()))
        blocks.append(f'<p class="k">/ {head}</p><ul>{rows}</ul>')
    title = "DFW Venues — Every Room We Track | Lets Do It Dallas"
    desc = ("Every Dallas–Fort Worth venue on the Lets Do It Dallas radar, with "
            "upcoming shows, dates and tickets for each room.")
    canonical = f"{SITE}/venue/"
    return _write_page("venue", f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
<link rel="canonical" href="{canonical}"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{canonical}"/>
<meta property="og:image" content="{SITE}/og-image.png"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{SITE}/og-image.png"/>
{_FONT_HEAD}
<style>{_PAGE_CSS}</style>{_analytics_snippet()}</head><body>
{_SITE_HEADER}
<p class="k">/ LETS DO IT DALLAS — VENUE DIRECTORY</p>
<h1>DFW VENUES</h1>
<p>{len(_VENUE_META)} rooms across Dallas–Fort Worth, each with its own page of
upcoming shows.</p>
<a class="cta" href="/">( BROWSE ALL EVENTS BY DATE ↗ )</a>
{"".join(blocks)}
<p class="foot">Run one of these rooms? <a href="/submit/">List your shows free</a>.</p>
{_site_nav("/venue/")}
</body></html>""")


# ============================================================== event pages
# One page per show at a venue: /event/<name>-<venue>/. The 2026-11-25 Search
# Console audit found the homepage's ?date=&e= deep links earning about half of
# all clicks at position ~6 -- people search for a specific show ("zedd dallas",
# "nurse john against medical advice tour"), and those URLs were the only thing
# on the domain that matched. They are client-rendered views of the homepage
# with a static canonical of "/", so whether Google keeps them is up to Google.
# These are the same pages, served as real HTML with their own canonical.
#
# A run (a residency, a tour stop with matinees, a weekly trivia night) is ONE
# page listing every date, not one page per performance: 28 near-identical
# pages for A Christmas Carol is exactly the doorway pattern _group_repeats()
# exists to avoid.
#
# Lifecycle: a page exists while its show has an upcoming date. When the last
# date passes it is marked as past (_mark_ended()), listed under "Recently
# ended" in /event/ so it is never an orphan, kept for EVENT_GRACE_DAYS, then
# deleted. It was 7 days until the 2026-12-08 Search Console audit: of the
# ranked event pages, most impressions sat on shows already over, still reading
# as upcoming or already 404.
EVENT_GRACE_DAYS = 30
ENDED_MARK = "<!--ended-->"
EVENT_REGISTRY = ROOT / "event" / "pages.json"

# slug -> upcoming rows, sorted. Filled by _collect_event_pages() BEFORE any
# listing renders, because _hub_row() links each row to its event page.
_EVENT_PAGES = {}


def _event_slug(e) -> str:
    """name + canonical venue (or city, for rows with no real venue). No date:
    the same show at the same room is one page however many nights it runs."""
    venue, _street, city = _split_area(e.get("area", ""))
    where = (_canonical_venue(venue) if venue and _is_real_venue(venue)
             else city or venue or "dfw")
    name = _venue_slug(e.get("name", ""))[:50].strip("-") or "event"
    return f"{name}-{_venue_slug(where)[:30].strip('-')}".strip("-")


def _collect_event_pages(events):
    today = _now().strftime("%Y-%m-%d")
    _EVENT_PAGES.clear()
    for e in events:
        if e.get("date", "") >= today and e.get("name"):
            _EVENT_PAGES.setdefault(_event_slug(e), []).append(e)
    for rows in _EVENT_PAGES.values():
        rows.sort(key=lambda e: (e["date"], _time_minutes(e.get("time")) or 0))


def _day_label(iso, weekday=True) -> str:
    d = datetime.strptime(iso, "%Y-%m-%d")
    return f"{d.strftime('%a')}, {_short_day(d)}" if weekday else _short_day(d)


def _date_span(rows) -> str:
    first, last = rows[0]["date"], rows[-1]["date"]
    if first == last:
        return _day_label(first)
    return f"{_day_label(first, False)} – {_day_label(last, False)}"


_MONTHS = ("January|February|March|April|May|June|July|August|September|October|"
           "November|December")
# What sources put around the actual words: CivicPlus ends a description with
# "<date> <time> - <time> <address> <url>", Garland opens with "11:00 a.m.;",
# some feeds with "Event Details" or the date.
_ABOUT_TRAILER = re.compile(rf"\s*\b(?:{_MONTHS}) \d{{1,2}}, \d{{4}},? \d{{1,2}}:\d\d [AP]M\b.*$")
_ABOUT_LEAD = re.compile(
    rf"^(?:\d{{1,2}}(?::\d\d)?\s*[ap]\.m\.\s*;\s*|Event Details\b:?\s*"
    rf"|(?:\w+day, )?(?:{_MONTHS}) \d{{1,2}}, \d{{4}}\s*[•|]\s*\d{{1,2}}:\d\d\s*[ap]m\s+)",
    re.I)
# Ticketmaster and SeatGeek rows with nothing to say.
_ABOUT_FILLER = re.compile(r".{0,40} event via \w+\.")


# row() caps a description at 280 characters, wherever that falls.
_DESC_CAPPED = 275
# A full stop after four letters, or ! or ?. Not "Dec. 11", "St." or "a.m.".
_SENTENCE_END = re.compile(r"""(?:[a-z]{4,}\.|[!?])["”’)]?(?=\s|$)""")


def _end_cleanly(text) -> str:
    """Text that was cut off mid-sentence, ended at its last whole sentence,
    or at a word with an ellipsis when there isn't one worth keeping.
    Mirrored by endCleanly() in js/app.js."""
    if not text or re.search(r"""[.!?…]["”’)]?$""", text):
        return text
    ends = [m.end() for m in _SENTENCE_END.finditer(text)]
    if ends and ends[-1] >= 60:
        return text[:ends[-1]]
    return text.rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"


def _event_about(rows) -> str:
    """The source's own words about the show, or "" when it has none.
    Mirrored by cardDesc() in js/app.js."""
    for r in rows:
        raw = r.get("description") or ""
        text = " ".join(raw.split())
        text, trailer = _ABOUT_TRAILER.subn("", text)
        text = _ABOUT_LEAD.sub("", re.sub(r"https?://\S+", "", text)).strip()
        if len(raw) >= _DESC_CAPPED and not trailer:
            text = _end_cleanly(text)
        if text and not _ABOUT_FILLER.fullmatch(text):
            return text
    return ""


def _clip(text, limit) -> str:
    if len(text) <= limit:
        return text
    return text[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"


def _event_meta_description(rows, where) -> str:
    """The search snippet: when, where, free if it is, then the source's words.

    Until the 2026-12-08 Search Console audit this repeated the title and ended
    "Time, location and ticket link." on every page, free library programs
    included; pages at positions 7-12 were clicked 0.6% of the time.
    """
    when = _date_span(rows)
    times = {r.get("time") or "" for r in rows}
    if len(times) == 1:
        t = re.fullmatch(r"0?(\d{1,2}):(\d\d)\s*([AP]M)", times.pop())
        # 11:59 PM and midnight are placeholders for "no time yet".
        if t and t.group(0) not in ("11:59 PM", "12:00 AM"):
            when += f", {t[1]}{'' if t[2] == '00' else ':' + t[2]} {t[3]}"
    if len(rows) > 1:
        when += f" ({len(rows)} dates)"
    lead = f"{when} at {where}."
    if all(r.get("cost") == 0 for r in rows):
        lead += " Free."
    about = _event_about(rows)
    room = 158 - len(lead) - 1
    if about and room >= 40:
        return f"{lead} {_clip(about, room)}"
    return _clip(f"{lead} {rows[0]['name']}: times, location and details.", 158)


def _date_runs(rows) -> list:
    """Rows for an event page's date list, with three or more consecutive days
    at the same time grouped into one run: ten "See details" lines in a row
    said nothing ten times. Days that each have their own ticket link stay
    separate, because the link is the point of the line."""
    runs = []
    for r in rows:
        prev = runs[-1][-1] if runs else None
        if (prev and r.get("time") == prev.get("time")
                and (datetime.strptime(r["date"], "%Y-%m-%d")
                     - datetime.strptime(prev["date"], "%Y-%m-%d")).days == 1
                and (r.get("url") == prev.get("url")
                     or not (_sells_tickets(r) or _sells_tickets(prev)))):
            runs[-1].append(r)
        else:
            runs.append([r])
    out = []
    for run in runs:
        out += [run] if len(run) >= 3 else [[r] for r in run]
    return out


def _price_text(r) -> str:
    """"Free", "$20" or "$34+", as priceText() in js/app.js writes it: a feed
    price is a floor, a hand-entered one is exact."""
    cost = r.get("cost")
    if not isinstance(cost, (int, float)) or isinstance(cost, bool) or cost < 0:
        return ""
    if cost == 0:
        return "Free"
    n = f"{cost:.2f}".removesuffix(".00")
    return f"${n}" + ("+" if cost >= 25 and not r.get("_exact") else "")


def _directions_href(e, venue, real, street, city):
    """A maps search for where the event is, or None when all we know is a city."""
    where = venue if real else e.get("place")
    if not (where or street):
        return None
    # For a place read from the listing, a bare-city `area` IS the city.
    bits = [b for b in (where, street, city or (None if real else venue)) if b]
    if not where and venue and venue != city:
        bits = [b for b in (venue, street, city) if b]
    q = ", ".join(dict.fromkeys(bits)) + ", TX"
    return ("https://www.google.com/maps/search/?api=1&amp;query="
            + urllib.parse.quote_plus(q))


def _event_date_line(run, e) -> str:
    r = run[0]
    time = _fmt_time(r.get("time") or "See details")
    if len(run) > 1:
        day = f'Daily, {_day_label(r["date"], False)} – {_day_label(run[-1]["date"], False)}'
    else:
        day = _day_label(r["date"])
    link = ""
    if (str(r.get("url") or "").startswith(("http://", "https://"))
            and r.get("url") != e.get("url")):
        link = f' · <a href="{_html.escape(r["url"], quote=True)}" rel="noopener">{_link_word(r)} ↗</a>'
    price = _price_text(r)
    price = f" · {price}" if price else ""
    return f'<li><strong>{day}</strong> <span>/ {_html.escape(time)}{price}{link}</span></li>'


# Event pages are where search traffic lands, so they wear the homepage's
# type and buttons. Event pages only: _PAGE_CSS is in every generated page.
_EVENT_CSS = """
h1,.top .logo{font-family:Syne,"Avenir Next",sans-serif}
h1{font-weight:800;line-height:1.15}
.k,.top nav a,li span,.share-top button,.share-top a,.cta{font-family:"JetBrains Mono",ui-monospace,monospace}
.cta{font-size:11px;letter-spacing:.1em;text-transform:uppercase;padding:14px 18px}
.cta:not([href^="/"]){background:#00FF87;border-color:#00FF87;color:#08090B;font-weight:500}
.share-top button,.share-top a{min-height:44px;box-sizing:border-box;padding:13px 14px;vertical-align:top}
.share-top button.on{border-color:#0E3A2F;color:#00FF87}
.ev-actions{margin-bottom:0}
"""


def _event_actions(slug, e, canonical) -> str:
    """Save and Add to calendar for the next date. Hidden until js/share.js
    shows them, because neither does anything without it. The uid is
    _event_uid(), so a save here is the same save as on the homepage."""
    ics = "\r\n".join(_ics_fold(l) for l in [
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "PRODID:-//Lets Do It Dallas//DFW Events//EN",
        *_vevent(e, canonical), "END:VCALENDAR"]) + "\r\n"
    q = lambda v: _html.escape(v, quote=True)
    return (f'<p class="share-top ev-actions" hidden>'
            f'<button type="button" data-save="{q(_event_uid(e))}" data-day="{e["date"]}">♡ Save</button>'
            f'<button type="button" data-ics="{q(ics)}" data-file="{slug}.ics">Add to calendar</button></p>')


def _event_html(slug, rows) -> str:
    e = rows[0]
    name = e["name"]
    venue, street, city = _split_area(e["area"])
    real = bool(venue and _is_real_venue(venue))
    canon = _canonical_venue(venue) if real else None
    vslug = _venue_slug(canon) if canon else None
    place = canon or _display_area(e["area"])
    span = _date_span(rows)
    esc_name, esc_place = _html.escape(name), _html.escape(place)
    in_city = (f", {_html.escape(city)}"
               if city and city.lower() not in place.lower() else "")
    title = _fit_title(
        f"{esc_name} at {esc_place}{in_city} — {span} | Lets Do It Dallas",
        f"{esc_name} at {esc_place}{in_city} — {span}",
        f"{esc_name} at {esc_place} — {span}",
        # A long venue name costs the place entirely; the city is the part a
        # local search ("storytime grapevine") actually carries.
        *([f"{esc_name} in {_html.escape(city)} — {span}"]
          if city and city.lower() not in name.lower() else []),
        f"{esc_name} — {span}",
        esc_name)
    where = place.replace(" · ", ", ")
    if city and city.lower() not in where.lower():
        where += f", {city}"
    desc = _html.escape(_event_meta_description(rows, where), quote=True)
    canonical = f"{SITE}/event/{slug}/"
    district = _slugify_matches(e.get("area", ""))
    d_label = next((l for s, l, _m in DISTRICTS if s == district), None)

    where_bits = []
    if vslug and vslug in _VENUE_PAGES:
        where_bits.append(f'<a href="/venue/{vslug}/">{esc_place}</a>')
    else:
        where_bits.append(esc_place)
    if street:
        where_bits.append(_html.escape(street))
    c_href = _city_surface(city) if city else None
    if city and city.lower() not in place.lower():
        where_bits.append(f'<a href="{c_href}">{_html.escape(city)}</a>'
                          if c_href and c_href != "/" else _html.escape(city))
    # Not when the district has the same name as the city or the place already
    # printed: "Bass Performance Hall · Fort Worth · Fort Worth".
    if d_label and d_label.lower() not in {place.lower(), (city or "").lower()}:
        where_bits.append(f'<a href="/district/{district}/">{_html.escape(d_label)}</a>')
    maps = _directions_href(e, canon or venue, real, street, city)
    if maps:
        where_bits.append(f'<a href="{maps}" rel="noopener nofollow">Directions ↗</a>')

    dates = "\n".join(_event_date_line(run, e) for run in _date_runs(rows[:60]))
    about = _clip(_event_about(rows), 600)
    about_html = f"<p>{_html.escape(about)}</p>" if about else ""
    tickets = (f'<a class="cta" href="{_html.escape(e["url"], quote=True)}" rel="noopener">'
               f'( {"TICKETS &amp; DETAILS" if _sells_tickets(e) else "EVENT DETAILS"} ↗ )</a>'
               if str(e.get("url") or "").startswith(("http://", "https://")) else "")
    radar = (f'<a class="cta" href="/?date={e["date"]}&amp;e='
             f'{urllib.parse.quote(_event_uid(e))}">( SEE WHAT ELSE IS ON THAT DAY ↗ )</a>')
    more = ""
    if vslug and vslug in _VENUE_PAGES:
        more = (f'<p class="foot">More at <a href="/venue/{vslug}/">{esc_place}</a>'
                + (f' · more in <a href="/district/{district}/">{_html.escape(d_label)}</a>'
                   if d_label else "") + "</p>")
    trail = [("Home", "/"), ("Events", "/event/")]
    if vslug and vslug in _VENUE_PAGES:
        trail.append((place, f"/venue/{vslug}/"))
    trail.append((name, None))
    _img, _alt = _og_image(rows)
    og_img = _html.escape(_img, quote=True)
    og_alt = _html.escape(_alt, quote=True)
    # The listing's own art only, never the site card _og_image() falls back to.
    art = next((str(r["image"]) for r in rows
                if str(r.get("image") or "").startswith("https://")), "")
    # One source's art is a 1200px original, up to ~2 MB; its host resizes by URL.
    art = art.replace("/upload/c_limit,h_1200,q_75,w_1200/", "/upload/c_limit,f_jpg,h_800,q_70,w_800/") \
        if art.startswith("https://assets.simpleviewinc.com/") else art
    photo = (f'<img class="ev-photo" src="{_html.escape(art, quote=True)}" alt="" '
             f'width="640" height="360" decoding="async" onerror="this.remove()">'
             if art else "")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
<link rel="canonical" href="{canonical}"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{canonical}"/>
<meta property="og:image" content="{og_img}"/>
<meta property="og:image:alt" content="{og_alt}"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{og_img}"/>
<script type="application/ld+json">{_jsonld(rows)}</script>
<script type="application/ld+json">{_breadcrumb_jsonld(trail)}</script>
{_FONT_HEAD}
<style>{_PAGE_CSS}{_EVENT_CSS}</style>{_analytics_snippet()}</head><body>
{_SITE_HEADER}
<p class="k">/ LETS DO IT DALLAS — <a href="/event/">EVENTS</a></p>
<h1>{esc_name}</h1>
<p class="k">{" · ".join(where_bits)}</p>
{tickets}
{_event_actions(slug, e, canonical)}
<p class="share-top">{_share_links(f"/event/{slug}/")}</p>
{photo}
{about_html}
<p class="k">/ {"DATES" if len(rows) > 1 else "WHEN"}</p>
<ul>{dates}</ul>
{radar}
{more}
<p class="foot">Something wrong here? <a href="/submit/">Send a correction or list your own event</a>.</p>
{_site_nav(f"/event/{slug}/")}
</body></html>"""


def _mark_ended(page: str, last: str) -> str:
    """Rewrite a published event page whose last listed date has passed.

    Edits the HTML already on disk, because the rows it was rendered from have
    left the feed. Runs once per page (ENDED_MARK), so an ended page does not
    churn when the site nav changes. If the show books again, write_events()
    renders it from scratch.

    It says the DATE passed, never that the show is over: a source can list a
    run one day at a time, so "no upcoming dates listed" is all we know. For
    the same reason the outbound details link stays.
    """
    if ENDED_MARK in page:
        return page
    h1 = re.search(r"<h1>(.*?)</h1>", page, re.S)
    if not h1:
        return page
    day = _day_label(last)
    desc = (f"{h1.group(1)}: the last date we listed was {day}. "
            "See what's on next in Dallas–Fort Worth.")
    page = re.sub(r'(<meta (?:name="description"|property="og:description") content=")[^"]*(")',
                  lambda m: m.group(1) + desc + m.group(2), page)
    venue = re.search(r'<p class="foot">More at (<a href="/venue/[^"]+/">.*?</a>)', page)
    links = ([f"More at {venue.group(1)}"] if venue else []) + [
        '<a href="/this-weekend/">This weekend</a>', '<a href="/tonight/">Tonight</a>']
    notice = (f"{ENDED_MARK}\n<p><strong>This date has passed.</strong> The last one we "
              f"listed was {day}, and no upcoming dates are on the calendar.<br/>"
              f"{' · '.join(links)}</p>")
    page = re.sub(r'(</h1>\n<p class="k">.*?</p>)',
                  lambda m: m.group(1) + "\n" + notice, page, count=1, flags=re.S)
    page = page.replace("( TICKETS &amp; DETAILS ↗ )", "( EVENT DETAILS ↗ )")
    page = re.sub(r'<p class="share-top ev-actions" hidden>.*?</p>\n', "", page, flags=re.S)
    page = re.sub(r' · <a href="[^"]*" rel="noopener">(?:tickets|details) ↗</a>', "", page)
    return re.sub(r'<a class="cta" href="/\?date=[^"]*"[^>]*>\( SEE WHAT ELSE IS ON THAT DAY ↗ \)</a>',
                  '<a class="cta" href="/this-weekend/">( SEE WHAT’S ON THIS WEEKEND ↗ )</a>',
                  page)


def _load_event_registry() -> dict:
    try:
        return json.loads(EVENT_REGISTRY.read_text()).get("events", {})
    except (OSError, ValueError):
        return {}


def _successor_slug(page: str, today: str):
    """The slug of the current page for the show this orphaned page was about,
    or None. A source rewording a title ("Stars vs. Rangers" -> "Dallas Stars
    vs. New York Rangers") or a corrected venue gives the same show a new slug,
    and the old page would otherwise stay up beside it with a ticket button.

    Read from the page's own Event JSON-LD. A match needs the same date, the
    same known start minute and _same_event(), or a `venue_mixups` pair with a
    shared title word; and every date that matches must agree on one slug."""
    try:
        mixups = json.loads(FEEDS_FILE.read_text()).get("venue_mixups") or []
    except (OSError, ValueError):
        mixups = []
    found = set()
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
        try:
            items = json.loads(block).get("itemListElement") or []
        except (ValueError, AttributeError):
            continue
        for it in items:
            ev = it.get("item") if isinstance(it, dict) else None
            if not isinstance(ev, dict):
                continue
            m = re.match(r"(\d{4}-\d\d-\d\d)T(\d\d):(\d\d)", ev.get("startDate") or "")
            if ev.get("@type") != "Event" or not m or m.group(1) < today:
                continue
            date, mins = m.group(1), int(m.group(2)) * 60 + int(m.group(3))
            loc = ev.get("location") or {}
            venue = loc.get("name") or ""
            city = (loc.get("address") or {}).get("addressLocality") or ""
            area = ", ".join(dict.fromkeys(x for x in (venue, city) if x))
            toks, vt = _title_tokens(ev.get("name") or ""), _venue_tokens(area)
            for slug, rows in _EVENT_PAGES.items():
                for r in rows:
                    if r["date"] != date or _time_minutes(r.get("time")) != mins:
                        continue
                    rt = _title_tokens(r["name"])
                    mixed = any(venue.lower().startswith(x["listed_as"].split(",")[0].lower())
                                and r["area"].lower().startswith(x["really"].lower())
                                for x in mixups) and toks[0] & rt[0]
                    if mixed or _same_event(toks, vt, mins, rt, _venue_tokens(r["area"]), mins):
                        found.add(slug)
    return found.pop() if len(found) == 1 else None


def _undated_slug(slug: str, r: dict):
    """The current page of the show a dated page ("... 12/21") was one night
    of: the same slug without the date, at the same venue. None if there isn't
    one."""
    name = r.get("name") or ""
    undated = _undated_title(name, r.get("last"))
    old, new = (_venue_slug(n)[:50].strip("-") for n in (name, undated))
    if undated == name or not slug.startswith(old + "-"):
        return None
    target = new + slug[len(old):]
    return target if target in _EVENT_PAGES else None


def _moved_html(slug: str, name: str, section: str = "event") -> str:
    url = f"{SITE}/{section}/{slug}/"
    n = _html.escape(name)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<title>{n} has moved | Lets Do It Dallas</title>
<link rel="canonical" href="{url}"/>
<meta http-equiv="refresh" content="0; url=/{section}/{slug}/"/>
</head><body><p>This listing has moved: <a href="/{section}/{slug}/">{n}</a></p></body></html>
"""


def write_events() -> list:
    """Write every /event/<slug>/ page plus the /event/ directory; prune pages
    past EVENT_GRACE_DAYS. Returns the URLs for the sitemap: upcoming events
    and the directory, not the ended ones in their grace period."""
    today = _now()
    cutoff = (today - timedelta(days=EVENT_GRACE_DAYS)).strftime("%Y-%m-%d")
    registry = _load_event_registry()
    urls = []
    for slug, rows in sorted(_EVENT_PAGES.items()):
        urls.append(_write_page(f"event/{slug}", _event_html(slug, rows)))
        registry[slug] = {"name": rows[0]["name"], "last": rows[-1]["date"]}

    # Ended shows: marked as past, kept until the grace period is up. A page
    # that left the feed while its last date is still ahead (cancelled, renamed,
    # a source outage) is kept but NOT marked -- nothing has passed.
    ended = {s: r for s, r in registry.items()
             if s not in _EVENT_PAGES and r.get("last", "") >= cutoff
             and (ROOT / "event" / s / "index.html").exists()}
    today_iso = today.strftime("%Y-%m-%d")
    try:
        blocked = [b["title"].lower() for b in
                   json.loads(FEEDS_FILE.read_text()).get("blocked_listings") or []]
    except (OSError, ValueError):
        blocked = []
    ended = {s: r for s, r in ended.items()
             if not any(b in (r.get("name") or "").lower() for b in blocked)}
    moved = 0
    for slug, r in ended.items():
        if r.get("moved"):
            continue
        # Past or not: a page for one night of a show that has its own page.
        target = _undated_slug(slug, r)
        if not target and r["last"] >= today_iso:
            path = ROOT / "event" / slug / "index.html"
            target = _successor_slug(path.read_text(), today_iso)
        if target:
            registry[slug] = ended[slug] = {**r, "moved": target}
            _write_page(f"event/{slug}", _moved_html(target, _EVENT_PAGES[target][0]["name"]))
            moved += 1
    if moved:
        print(f"event pages: {moved} renamed or moved, now redirecting to the current page")
    for slug, r in ended.items():
        if r.get("moved"):
            continue
        if r["last"] < today_iso:
            page = (ROOT / "event" / slug / "index.html").read_text()
            _write_page(f"event/{slug}", _mark_ended(page, r["last"]))
    keep = set(_EVENT_PAGES) | set(ended)
    d = ROOT / "event"
    stale = [p for p in d.iterdir() if p.is_dir() and p.name not in keep] if d.exists() else []
    # Same reasoning as _prune_stale_venues(): deleting more than we kept is a
    # broken feed, not a quiet month. Refuse, and leave the registry alone.
    if stale and len(stale) > len(keep):
        print(f"REFUSING TO PRUNE: {len(stale)} event pages vs {len(keep)} kept",
              file=sys.stderr)
    else:
        for p in stale:
            for f in p.iterdir():
                f.unlink()
            p.rmdir()
        registry = {s: r for s, r in registry.items() if s in keep}
        text = json.dumps({
            "_note": "GENERATED by write_events() in scripts/fetch_events.py -- do "
                     "not hand-edit. Every /event/ page and the last date it listed; "
                     "a page is deleted EVENT_GRACE_DAYS after that.",
            "events": registry}, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        if not EVENT_REGISTRY.exists() or EVENT_REGISTRY.read_text() != text:
            EVENT_REGISTRY.write_text(text)

    urls.append(_write_event_index({s: r for s, r in ended.items() if not r.get("moved")}))
    print(f"wrote {len(_EVENT_PAGES)} event pages + /event/"
          + (f"; {len(ended)} ended, kept {EVENT_GRACE_DAYS} days" if ended else "")
          + (f"; pruned {len(stale)}" if stale and len(stale) <= len(keep) else ""))
    return urls


_DAYBAR_CSS = """
.daybar{position:sticky;top:0;z-index:2;display:flex;gap:8px;overflow-x:auto;margin:20px -6vw 8px;
  padding:8px 6vw;background:#08090B;border-bottom:1px solid #191C22;scrollbar-width:none}
.daybar::-webkit-scrollbar{display:none}
.daybar a{flex:none;display:flex;align-items:center;min-height:44px;padding:0 12px;border:1px solid #191C22;
  color:#C7CBD4;font:11px "JetBrains Mono",ui-monospace,monospace;letter-spacing:.08em;text-transform:uppercase}
.daybar a:hover,.daybar a:focus-visible{border-color:#0E3A2F;color:#00FF87}
h2.day{margin:24px 0 0;font-weight:400;scroll-margin-top:72px}
"""


def _write_event_index(ended) -> str:
    """/event/ -- every upcoming show, by its first upcoming date. The one page
    guaranteed to link every event page: a listing row on a hub moves nightly,
    and an event at an unmatched venue in a city with no page appears on no hub
    at all."""
    by_day = {}
    for slug, rows in _EVENT_PAGES.items():
        by_day.setdefault(rows[0]["date"], []).append((slug, rows))
    blocks = []
    for day in sorted(by_day):
        items = sorted(by_day[day], key=lambda sr: sr[1][0]["name"].lower())
        lis = "".join(
            f'<li><a href="/event/{slug}/"><strong>{_html.escape(rows[0]["name"])}</strong></a> '
            f'<span>/ {_html.escape(_display_area(rows[0]["area"]))}'
            + (f' · {len(rows)} dates, through {_day_label(rows[-1]["date"], False)}'
               if len(rows) > 1 else "")
            + '</span></li>'
            for slug, rows in items)
        blocks.append(f'<h2 class="k day" id="d-{day}">/ {_html.escape(_day_label(day).upper())}</h2><ul>{lis}</ul>')
    bar = "".join(f'<a href="#d-{day}">{_html.escape(_day_label(day))}</a>' for day in sorted(by_day))
    if bar:
        blocks.insert(0, f'<nav class="daybar" aria-label="Jump to a date">{bar}</nav>')
    if ended:
        lis = "".join(f'<li><a href="/event/{s}/">{_html.escape(r.get("name") or s)}</a></li>'
                      for s, r in sorted(ended.items(), key=lambda sr: sr[1].get("last", ""),
                                         reverse=True))
        blocks.append(f'<p class="k">/ RECENTLY ENDED</p><ul>{lis}</ul>')
    title = "All Upcoming Events in Dallas–Fort Worth | Lets Do It Dallas"
    desc = (f"Every show, game, market and class on the Lets Do It Dallas radar for "
            f"the next {DAYS_AHEAD} days, by date.")
    canonical = f"{SITE}/event/"
    return _write_page("event", f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
<link rel="canonical" href="{canonical}"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{canonical}"/>
<meta property="og:image" content="{SITE}/og-image.png"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{SITE}/og-image.png"/>
{_FONT_HEAD}
<style>{_PAGE_CSS}{_DAYBAR_CSS}</style>{_analytics_snippet()}</head><body>
{_SITE_HEADER}
<p class="k">/ LETS DO IT DALLAS — EVENT DIRECTORY</p>
<h1>EVERY UPCOMING EVENT IN DFW</h1>
<p>{len(_EVENT_PAGES)} shows, games and happenings across Dallas–Fort Worth in the
next {DAYS_AHEAD} days. <a href="/">Pick a day on the homepage</a> to see them by time.</p>
{"".join(blocks)}
{_site_nav("/event/")}
</body></html>""")


def write_cities(events):
    """Emit /city/<slug>/ for every city _collect_city_pages() kept, plus the
    /city/ directory. Returns canonical URLs for the sitemap.

    The city filter this backs is client-side, and Google defers JS rendering
    to a second queue a new domain does not get to the front of — so the only
    version of "things to do in Addison" a crawler will actually see is a page
    that exists in the served HTML.
    """
    by_city = {}
    for e in events:
        city = e.get("city") or _city_of(e.get("area", ""))
        if city:
            by_city.setdefault(_city_slug(city), []).append(e)

    urls = []
    for slug, meta in _CITY_PAGES.items():
        evs = sorted(by_city.get(slug, []),
                     key=lambda e: (e["date"], e.get("time") or ""))
        name = meta["name"]
        esc_name = _html.escape(name)
        cal = write_calendar(f"city/{slug}", f"{name}, TX — Lets Do It Dallas",
                             f"Upcoming events in {name}, Texas.", evs)
        if cal is None:
            # A dormant city: no calendar is linked, so drop the frozen one.
            (ROOT / "city" / slug / CAL_NAME).unlink(missing_ok=True)
        url = (_write_page(f"city/{slug}", _hub_html(
            f"Things to Do in {esc_name}, TX | Lets Do It Dallas",
            f"Upcoming events, live music, markets and things to do in "
            f"{esc_name}, Texas — dates, times and tickets on the Lets Do It "
            f"Dallas event radar.",
            f"{SITE}/city/{slug}/", evs,
            # the ?city= filter Phase 2 wired up, so the page hands off to the
            # live app already filtered to the same city
            f"/?city={urllib.parse.quote(name)}",
            esc_name.upper(), "CITY HUB", f"city/{slug}", cal_url=cal)))
        # An empty hub is noindexed by _hub_html(); keep it out of the sitemap
        # too, as emit() does for districts.
        if evs:
            urls.append(url)
    urls.append(write_city_index(by_city))
    dormant = sorted(s for s, m in _CITY_PAGES.items() if not by_city.get(s))
    print(f"wrote {len(_CITY_PAGES)} city pages + /city/"
          + (f"; {len(dormant)} dormant, noindexed: {', '.join(dormant)}" if dormant else ""))
    if _prune_stale_cities():
        _save_city_registry({slug: max(e["date"] for e in evs)
                             for slug, evs in by_city.items() if evs})
    return urls


def _prune_stale_cities():
    """Delete city pages write_cities() no longer keeps: no upcoming event and
    past CITY_GRACE_DAYS. Returns False when it refuses (a broken feed).

    Identical reasoning to _prune_stale_venues(): a page left serving a 200
    after it fell out of the sitemap and every listing is an orphan the crawler
    was told about once and can never confirm.
    """
    d = ROOT / "city"
    if not d.exists():
        return True
    stale = [p for p in d.iterdir() if p.is_dir() and p.name not in _CITY_PAGES]
    # Same guard as _prune_stale_venues(), plus an absolute floor. That one
    # compares against ~36 kept pages, where "more stale than kept" really does
    # mean a broken feed. The city set is a handful by design, so the bare
    # ratio is hair-trigger AND self-locking: 2 stale vs 1 kept refuses, the
    # two directories survive to be counted stale again tomorrow, and they
    # serve a 200 forever while sitting in no sitemap and no listing — the
    # exact orphan this function exists to delete. The floor keeps the
    # protection that matters (a feed break stranding a whole set) without
    # deadlocking on the small numbers that are normal here.
    if stale and len(stale) > max(len(_CITY_PAGES), 3):
        print(f"REFUSING TO PRUNE: {len(stale)} stale city pages vs "
              f"{len(_CITY_PAGES)} kept — that looks like a broken feed, not "
              f"cities going quiet.", file=sys.stderr)
        return False      # and leave the registry alone, as for venues
    for p in stale:
        for f in p.iterdir():
            f.unlink()
        p.rmdir()
    if stale:
        print(f"pruned {len(stale)} stale city pages: "
              f"{', '.join(sorted(p.name for p in stale))}")
    return True


def write_city_index(by_city):
    """/city/ — the permanent parent for the city hubs.

    Lists every city the feed actually covers, not just the ones with their own
    page: a city whose query a district hub already owns links there instead, so
    this is one page that reaches every city surface on the site. Cities below
    CITY_MIN_EVENTS are named with their count but not linked — there is
    nowhere honest to send that click yet.
    """
    rows = []
    for slug in sorted(by_city, key=lambda s: (-len(by_city[s]), s)):
        evs = by_city[slug]
        name = _html.escape(
            (evs[0].get("city") or _city_of(evs[0].get("area", "")) or slug))
        href = _city_surface(name)
        label = (f'<a href="{href}"><strong>{name}</strong></a>' if href
                 else f"<strong>{name}</strong>")
        rows.append(f'<li>{label} <span>/ {len(evs)} upcoming</span></li>')
    title = "Things to Do by City in Dallas–Fort Worth | Lets Do It Dallas"
    desc = ("Every Dallas–Fort Worth city on the Lets Do It Dallas radar — "
            "upcoming events, live music and markets, city by city.")
    canonical = f"{SITE}/city/"
    return _write_page("city", f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
<link rel="canonical" href="{canonical}"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{canonical}"/>
<meta property="og:image" content="{SITE}/og-image.png"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{SITE}/og-image.png"/>
{_FONT_HEAD}
<style>{_PAGE_CSS}</style>{_analytics_snippet()}</head><body>
{_SITE_HEADER}
<p class="k">/ LETS DO IT DALLAS — CITY DIRECTORY</p>
<h1>BY CITY</h1>
<p>{len(by_city)} Dallas–Fort Worth cities on the radar right now. The busiest
have their own page of upcoming events; the rest are listed here with what's
on, and show up on the homepage.</p>
<a class="cta" href="/">( BROWSE ALL EVENTS BY DATE ↗ )</a>
<ul>{"".join(rows)}</ul>
<p class="foot">Putting on something we're missing?
<a href="/submit/">Submit an event free</a>.</p>
{_site_nav("/city/")}
</body></html>""")


def _config_value(key):
    """Pull a string value out of the CONFIG block in js/data.js.

    Same single-source trick as _analytics_snippet(): data.js stays the one
    place a non-coder edits, and generated pages follow it instead of keeping
    their own copy that silently drifts.
    """
    try:
        js = (ROOT / "js" / "data.js").read_text()
    except OSError:
        return ""
    m = re.search(key + r'\s*:\s*"([^"]*)"', js)
    return m.group(1) if m else ""


# Kept out of the f-string below so the CSS braces don't need doubling.
_ADVERTISE_CSS = """
.wrap{max-width:1100px;margin:0 auto;padding:0 var(--pad)}
.a-nav{border-bottom:1px solid var(--line);padding:14px var(--pad);
  font-family:var(--mono);font-size:11px;letter-spacing:.12em}
.a-hero{padding:clamp(40px,8vw,90px) 0 clamp(30px,5vw,60px);border-bottom:1px solid var(--line)}
.a-kicker{font-family:var(--mono);font-size:11px;letter-spacing:.16em;color:var(--gold);margin-bottom:18px}
.a-hero h1{font-size:clamp(32px,6vw,60px);line-height:1.04;letter-spacing:-.01em;max-width:16ch}
.a-sub{font-size:clamp(15px,2vw,18px);max-width:56ch;margin-top:20px;color:#9AA1B0}
.a-sec{padding:clamp(36px,6vw,68px) 0;border-bottom:1px solid var(--line)}
.a-sec h2{font-size:clamp(20px,3vw,28px);margin-bottom:8px}
.a-lead{font-family:var(--mono);font-size:11px;letter-spacing:.14em;color:var(--em);margin-bottom:16px}
.a-cols{display:grid;grid-template-columns:repeat(3,1fr);gap:1px;background:var(--line);
  border:1px solid var(--line);margin-top:26px}
.a-cols>div{background:var(--bg);padding:24px 20px}
.a-cols h3{font-size:15px;margin-bottom:8px}
.a-cols p{margin:0;font-size:13.5px;color:#7A8090}
@media(max-width:760px){.a-cols{grid-template-columns:1fr}}
.a-stats{display:grid;grid-template-columns:repeat(5,1fr);gap:1px;background:var(--line);
  border:1px solid var(--line);margin-top:26px}
.a-stats>div{background:var(--bg);padding:22px 16px;text-align:center}
.a-stats .n{font-family:var(--display);font-size:clamp(22px,3vw,32px);color:var(--em);font-weight:800;line-height:1}
.a-stats .l{font-family:var(--mono);font-size:9.5px;letter-spacing:.12em;margin-top:9px;color:#7A8090}
/* 5 stats into 2 columns leaves an empty 6th cell that reads as a broken
   box against the 1px grid — let the last one span the row instead. */
@media(max-width:760px){.a-stats{grid-template-columns:repeat(2,1fr)}
  .a-stats>div:last-child{grid-column:1/-1}}
.a-note{border-left:2px solid var(--jade);padding:4px 0 4px 20px;margin-top:24px;
  max-width:68ch;color:#9AA1B0;font-size:14.5px}
.a-ask{margin:22px 0 0;padding:0;list-style:none;max-width:64ch}
.a-ask li{padding:12px 0;border-bottom:1px solid var(--line);font-size:14.5px}
.a-ask li::before{content:"/ ";color:var(--em);font-family:var(--mono)}
.a-cta{display:inline-block;margin-top:26px;border:1px solid var(--em-dim);color:var(--em);
  background:rgba(14,58,47,.18);padding:16px 26px;font-family:var(--mono);
  font-size:12px;letter-spacing:.14em;transition:all .18s}
.a-cta:hover{background:var(--jade);color:var(--white)}
.a-form{display:grid;gap:12px;max-width:520px;margin-top:24px}
.a-form input,.a-form textarea{background:var(--bg-2);border:1px solid var(--line);color:var(--white);
  padding:13px 14px;font-family:var(--body);font-size:14px;border-radius:0}
.a-form input:focus,.a-form textarea:focus{outline:none;border-color:var(--em-dim)}
.a-form button{background:rgba(14,58,47,.18);border:1px solid var(--em-dim);color:var(--em);
  padding:15px;font-size:12px;letter-spacing:.14em;cursor:pointer;transition:all .18s}
.a-alt,.a-status{margin:0;font-size:13px;color:var(--gray)}
.a-alt a{color:var(--em)}
.a-status{color:var(--em)}
.a-form button:hover{background:var(--jade);color:var(--white)}
.a-foot{padding:34px 0;font-family:var(--mono);font-size:11px;letter-spacing:.1em}
.p-wall{display:grid;grid-template-columns:repeat(3,1fr);gap:1px;background:var(--line);
  border:1px solid var(--line);margin-top:26px}
.p-cell{background:var(--bg);min-height:132px;display:flex;flex-direction:column;
  align-items:center;justify-content:center;gap:8px;padding:24px 16px;text-align:center}
.p-cell.filled .p-word{font-family:var(--display);font-weight:800;font-size:19px;
  color:var(--white);letter-spacing:-.01em;line-height:1.2}
.p-cell.filled img{max-width:160px;max-height:52px;object-fit:contain}
.p-cell.filled a{display:block}
.p-area{font-family:var(--mono);font-size:9.5px;letter-spacing:.12em;color:#7A8090;margin-top:8px}
/* Open seats are the offer, not a gap — dashed rule reads as reserved. */
.p-cell.open{border:1px dashed rgba(255,207,92,.22);margin:-1px;background:var(--bg)}
.p-num{font-family:var(--mono);font-size:10px;letter-spacing:.14em;color:#3A3F4B}
.p-open{font-family:var(--mono);font-size:11px;letter-spacing:.16em;color:var(--gold)}
@media(max-width:760px){.p-wall{grid-template-columns:1fr}}
.p-quote{margin:26px 0 0;padding:20px 0 0;border-top:1px solid var(--line);max-width:64ch}
.p-quote blockquote{margin:0;font-size:16px;color:#C7CCD6;line-height:1.6}
.p-quote figcaption{font-family:var(--mono);font-size:10.5px;letter-spacing:.12em;
  color:#7A8090;margin-top:12px}
.demo{border:1px solid var(--line);margin-top:24px}
.demo-label{font-family:var(--mono);font-size:9.5px;letter-spacing:.14em;color:#767D8C;
  padding:10px 14px;border-bottom:1px solid var(--line)}
""" + _SITENAV_CSS + _TOUCH_CSS


def _load_partners():
    """Read partners.json -> (seats, [partner, ...]). Missing/broken file is
    treated as "no partners yet" rather than an error: a malformed edit should
    degrade the section to its empty state, not take the sales page down."""
    try:
        d = json.loads((ROOT / "partners.json").read_text())
    except (ValueError, OSError):
        return 3, [], "", "a year"
    partners = [p for p in d.get("partners", []) if p.get("name")]
    return (int(d.get("seats", 3) or 3), partners,
            (d.get("founding_rate") or "").strip(),
            (d.get("founding_rate_lock") or "a year").strip())


def _boost_rate():
    """The one-time price of pinning a single event, from partners.json.
    Empty (or an unreadable file) means the offer is not shown."""
    try:
        d = json.loads((ROOT / "partners.json").read_text())
    except (ValueError, OSError):
        return ""
    return _html.escape((d.get("boost_rate") or "").strip())


def _boost_section():
    """The single-event offer on /advertise/. The founding spot is monthly and
    written for venues; most submitters are promoting one dated event."""
    rate = _boost_rate()
    if not rate:
        return ""
    return f"""
<section class="a-sec" id="boost"><div class="wrap">
  <div class="a-lead">/ JUST ONE EVENT?</div>
  <h2>Boost it for {rate}. One time, no subscription.</h2>
  <p class="a-sub">For a festival, an expo, a one-night show. We pin your event
  at the top of the homepage's events for its date, above our own picks, with
  the gold SPONSORED badge and your ticket link.</p>
  <ul class="a-ask">
    <li>It's pinned on the event's own date, from the day we set it up through the
    end of that date. Anyone who looks at that date ahead of time sees it there too.</li>
    <li>One boost per date, and none on a night a founding partner has booked.
    If your date is taken, we'll tell you before you pay.</li>
    <li>If your event runs more than one day, it's {rate} for each day you want pinned.</li>
    <li>The regular listing is free either way. Paying doesn't decide whether
    we list you.</li>
  </ul>
  <p class="a-sub">To get one, <a href="/submit/">submit your event</a> and put
  the word BOOST in the description. Once it's approved, we'll email you a
  payment link. Nothing is pinned or charged before that.</p>
</div></section>
"""


def _partners_section(seats, partners):
    """The founding-partner wall.

    /advertise/ promises each partner a spot on this page, so the section has to
    exist before the first venue says yes — otherwise the offer reads hollow at
    exactly the moment it needs to land. With nobody in it, it renders as three
    deliberately open slots rather than a blank gap: an empty seat is the offer,
    not a missing feature.
    """
    cells = []
    for p in partners:
        name = _html.escape(p.get("name", ""))
        area = _html.escape(p.get("area", ""))
        url = _html.escape(safe_http(p.get("url", "")))
        logo = p.get("logo", "")
        if logo:
            mark = '<img src="%s" alt="%s" loading="lazy"/>' % (_html.escape(logo), name)
        else:
            mark = '<span class="p-word">%s</span>' % name
        inner = mark + ('<div class="p-area">%s</div>' % area if area else "")
        if url:
            inner = '<a href="%s" target="_blank" rel="noopener">%s</a>' % (url, inner)
        cells.append('<div class="p-cell filled">%s</div>' % inner)

    for i in range(max(0, seats - len(partners))):
        cells.append(
            '<div class="p-cell open"><span class="p-num">%s</span>'
            '<span class="p-open">OPEN</span></div>'
            % str(len(partners) + i + 1).zfill(2))

    quotes = "".join(
        f'<figure class="p-quote"><blockquote>{_html.escape(p["quote"])}</blockquote>'
        f'<figcaption>— {_html.escape(p.get("quote_by") or p["name"])}</figcaption></figure>'
        for p in partners if p.get("quote"))

    if partners:
        lead = ("These venues went first, before there were any numbers to show them.")
    else:
        lead = ("Nobody has taken one yet — the site is new and we're not going to "
                "pretend otherwise. All three seats are open.")

    return f"""
<section class="a-sec"><div class="wrap">
  <div class="a-lead">/ FOUNDING PARTNERS</div>
  <h2>{len(partners)} of {seats} claimed.</h2>
  <p class="a-sub" style="margin-top:12px">{lead}</p>
  <div class="p-wall">{"".join(cells)}</div>
  {quotes}
</div></section>"""


def safe_http(url):
    """Only http(s) URLs reach the page — a partner entry is hand-edited, but a
    javascript: or data: URL in a link is not something to ship either way."""
    u = (url or "").strip()
    return u if u.startswith(("http://", "https://")) else ""


def write_advertise():
    """Generate /advertise/ — the sponsorship sales page.

    Generated rather than hand-written so the inventory numbers are recomputed
    from the real feed every night. A stale "648 events" on a page a venue
    owner is reading is exactly the kind of thing that costs a sale.

    Deliberately quotes INVENTORY, never audience. The site is new and has no
    meaningful traffic history, and inventing one for a sales page aimed at
    local business owners is both dishonest and trivially checkable.
    """
    events = []
    for fname in ("live-events.json", "eventbrite.json"):
        p = ROOT / fname
        if p.exists():
            try:
                events += json.loads(p.read_text())
            except (ValueError, OSError):
                pass

    venues = {e.get("area") for e in events if e.get("area")}
    dates = sorted({e.get("date") for e in events if e.get("date")})
    span = len(dates)
    # Count the generated SEO hubs only: skip the site root and this page
    # itself, which isn't a landing page and would inflate the number.
    hubs = sum(1 for p in ROOT.rglob("index.html")
               if p.parent != ROOT and p.parent.name != "advertise")

    seats, partners, rate, rate_lock = _load_partners()
    remaining = max(0, seats - len(partners))
    _words = {0: "no", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
    word = _words.get(remaining, str(remaining))

    # Hero copy is derived, not hand-written, so the page can never advertise
    # seats that are already gone — the wall and the headline can't disagree.
    if remaining == 0:
        kicker = "/ FOUNDING PARTNERS — ALL CLAIMED"
        hero_h1 = "All three founding spots are taken."
        hero_sub = ("The founding round is closed. If you want the pinned slot when "
                    "one opens up, tell us and you'll get first refusal.")
        cta_label = "GET ON THE LIST →"
    else:
        seat_word = "spot" if remaining == 1 else "spots"
        kicker = "/ FOUNDING PARTNERS — %d %s LEFT" % (remaining, seat_word.upper())
        # No free period since 2026-12-05: the founding rate is the price from
        # the first day (it used to apply only after 90 free days).
        hero_h1 = ("Own the top of Dallas for %s a month." % _html.escape(rate)
                   if rate else "Own the top of Dallas.")
        hero_sub = ("The pinned #1 slot, on the nights you pick, for %s DFW %s at "
                    "the founding rate. We're new, and we'd rather prove this works "
                    "than talk you into it." % (word, "venue" if remaining == 1 else "venues"))
        cta_label = "CLAIM A FOUNDING SPOT →"

    # Naming the post-trial price beats "founding rates" as a vague promise —
    # unspecified future pricing reads as a setup for a bait-and-switch to
    # anyone who has been sold to before, and it invites the question anyway.
    if rate:
        after_copy = (
            "The spot is <strong>%s a month, locked for %s</strong> — that's the "
            "founding rate, and it doesn't move on you later."
            % (_html.escape(rate), _html.escape(rate_lock)))
    else:
        after_copy = "Email us for the founding rate."

    email = _config_value("contactEmail") or "hello@letsdoitdallas.com"
    endpoint = _config_value("advertiseEndpoint")
    subject = urllib.parse.quote("Founding partner — Lets Do It Dallas")
    body = urllib.parse.quote(
        "Venue / business name:\n"
        "What you'd want to promote:\n"
        "Website or socials:\n"
        "Best contact:\n")
    mailto = f"mailto:{email}?subject={subject}&body={body}"

    if endpoint:
        # The endpoint is the same Apps Script as /submit/, which knows only
        # SUBMIT_FIELDS' names and treats an entry with no `name` as a
        # newsletter signup. So an inquiry is posted in those fields, with
        # `name` marking what it is in the Sheet.
        form = f"""<form class="a-form" action="{endpoint}" method="POST">
<input type="hidden" name="name" value="ADVERTISING INQUIRY"/>
<input name="venue" placeholder="Venue or business name" aria-label="Venue or business name" required/>
<input name="contact_name" placeholder="Your name" aria-label="Your name" autocomplete="name" required/>
<input name="email" type="email" placeholder="Your email" aria-label="Your email" autocomplete="email" required/>
<textarea name="description" rows="3" placeholder="What would you want to promote? Add your website or Instagram." aria-label="What would you want to promote?"></textarea>
<input name="{SUBMIT_HONEYPOT}" tabindex="-1" autocomplete="off" aria-hidden="true" style="position:absolute;left:-9999px"/>
<button type="submit">{cta_label}</button>
<p class="a-status" role="status" hidden></p>
<p class="a-alt">Or email <a href="{mailto}">{email}</a>. How we use this: <a href="/privacy/">privacy</a>.</p>
</form>"""
    else:
        form = f'<a class="a-cta" href="{mailto}">{cta_label}</a>'

    title = ("Advertise on Lets Do It Dallas — Founding Partners, %s a Month" % rate
             if rate else "Advertise on Lets Do It Dallas — Founding Partners")
    desc = ("The pinned top spot on Lets Do It Dallas, on the nights you pick, "
            + ("at the founding rate of %s a month." % rate if rate else "at the founding rate."))
    title, desc = _html.escape(title), _html.escape(desc)

    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
<link rel="canonical" href="{SITE}/advertise/"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{SITE}/advertise/"/>
<meta property="og:image" content="{SITE}/og-image.png"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{SITE}/og-image.png"/>
<link rel="stylesheet" href="/css/styles.css"/>
<link rel="preload" as="style" href="https://fonts.googleapis.com/css2?family=Syne:wght@600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap"/>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Syne:wght@600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" media="print" onload="this.media='all';this.onload=null"/>
<noscript><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Syne:wght@600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap"/></noscript>
<style>{_ADVERTISE_CSS}</style>{_analytics_snippet()}</head><body>

<div class="a-nav"><a href="/">← LETS DO IT DALLAS</a></div>

<header class="a-hero"><div class="wrap">
  <div class="a-kicker">{kicker}</div>
  <h1>{hero_h1}</h1>
  <p class="a-sub">{hero_sub}</p>
  {form}
</div></header>

<section class="a-sec"><div class="wrap">
  <div class="a-lead">/ WHAT YOU GET</div>
  <h2>The gold-badge slot, on the nights you pick.</h2>
  <div class="a-cols">
    <div><h3>Pinned to the top</h3><p>Your card sits above every other listing
    for that day, full-width, with an animated emerald edge and a gold
    SPONSORED badge. It's the first thing anyone browsing that date sees.</p></div>
    <div><h3>Only the days you want</h3><p>Run it every day, or only Fridays and
    Saturdays, or only the week of your event. You're not buying a banner that
    shows up whenever — you're buying the nights that matter to you.</p></div>
    <div><h3>Your link, your copy</h3><p>Headline, description, neighborhood,
    times and a direct link to your own ticketing. We don't put an aggregator
    in between you and your customer.</p></div>
  </div>

  <div class="demo">
    <div class="demo-label">ACTUAL RENDER — THIS IS THE REAL COMPONENT</div>
    <article class="card sponsored" style="cursor:default">
      <div class="card-toprow">
        <span class="idx">(01)</span>
        <span class="tag">/ LIVE MUSIC</span>
        <span class="spon">★ SPONSORED</span>
      </div>
      <div class="card-mid"><div class="card-txt">
        <h3>Your headline goes right here</h3>
        <div class="meta">/ FRIDAY · 8:00 PM</div>
        <!-- Mirrors the ◎-prefixed .meta.loc line cardHtml() in js/app.js
             renders on a real card (2026-09 UX pass) -- this demo is
             labeled "THE REAL COMPONENT," so it has to actually match one,
             not the styling that predates it. -->
        <div class="meta loc">◎ DEEP ELLUM, DALLAS</div>
      </div></div>
      <p class="desc">Two sentences about the night, in your words. Doors, the
      lineup, the thing that makes someone pick you over the other forty things
      happening in DFW that evening.</p>
      <div class="card-foot"><span class="badge">YOUR VENUE</span></div>
    </article>
  </div>
</div></section>

<section class="a-sec"><div class="wrap">
  <div class="a-lead">/ THE INVENTORY</div>
  <h2>What's already on the page.</h2>
  <p class="a-sub" style="margin-top:12px">These are listings, not audience
  numbers — see below. Recounted from the live feed every night.</p>
  <div class="a-stats">
    <div><div class="n">{len(events)}</div><div class="l">EVENTS LISTED</div></div>
    <div><div class="n">{len(venues)}</div><div class="l">DFW VENUES</div></div>
    <div><div class="n">{span}</div><div class="l">DAYS AHEAD</div></div>
    <div><div class="n">{hubs}</div><div class="l">SEO LANDING PAGES</div></div>
    <div><div class="n">24h</div><div class="l">REFRESH CYCLE</div></div>
  </div>
</div></section>

<section class="a-sec"><div class="wrap">
  <div class="a-lead">/ STRAIGHT TALK</div>
  <h2>Why it's priced this low, honestly.</h2>
  <div class="a-note">
  <p style="margin-top:0">We're not going to quote you a traffic number. The site
  launched in July 2026 and we only turned on analytics a few days later, so we
  don't have meaningful audience data yet — and making one up for a page aimed
  at people who run real businesses isn't something we're willing to do.</p>
  <p>That's the reason the founding spots are priced low and the rate is
  locked: you'd be taking a chance on reach we can't prove, so it shouldn't
  cost much to find out. If it sends you people, you'll know.</p>
  <p style="margin-bottom:0">What we can tell you is exactly what's above:
  what's listed, how often it updates, and where it shows up in search.</p>
  </div>
</div></section>

<section class="a-sec"><div class="wrap">
  <div class="a-lead">/ WHAT WE ASK</div>
  <h2>Besides the monthly rate, three things.</h2>
  <ul class="a-ask">
    <li>Your name and logo on this page as a founding partner, so the venues
    after you can see someone went first.</li>
    <li>A sentence after your first 90 days about how it actually went —
    good or bad. We'll publish it either way.</li>
    <li>Tell us when something's wrong. Wrong showtime, dead link, a night we
    missed. You know your calendar better than any feed does.</li>
  </ul>
  <p class="a-sub">{after_copy}</p>
  {form}
</div></section>
{_boost_section()}{_partners_section(seats, partners)}

<footer class="a-foot"><div class="wrap">
  <a href="/">← BACK TO THE RADAR</a> &nbsp;·&nbsp;
  <a href="{mailto}">{email}</a>
  {_site_nav("/advertise/")}
</div></footer>
<script>
document.querySelectorAll(".a-form").forEach(function (f) {{
  f.addEventListener("submit", function (ev) {{
    ev.preventDefault();
    var b = f.querySelector("button"), s = f.querySelector(".a-status"), d = new URLSearchParams(new FormData(f));
    d.set("ajax", "1"); b.disabled = true; s.hidden = false; s.textContent = "Sending…";
    fetch(f.action, {{ method: "POST", body: d }})
      .then(function (r) {{ if (!r.ok) throw 0; return r.json(); }})
      .then(function (j) {{ if (!j.ok) throw 0; f.reset(); s.textContent = "Got it. We'll email you back."; }})
      .catch(function () {{ b.disabled = false; s.textContent = "That didn't go through. Please email {email} instead."; }});
  }});
}});
</script>

</body></html>"""

    return _write_page("advertise", html)


# ------------------------------------------------------------------ /submit/
# THE single definition of the submission form. Both the standalone /submit/
# page (generated here) and the on-site modal in index.html render these exact
# fields, and _check_modal_drift() fails loudly if index.html falls behind —
# two hand-maintained copies of one form is how a venue ends up filling in a
# field we never read.
#
# (name, label, kind, required, placeholder-or-options, half_width)
_SUBMIT_CATEGORIES = [
    ("music", "Live Music"), ("food", "Food & Drink"), ("arts", "Arts & Museums"),
    ("outdoors", "Outdoors & Parks"), ("sports", "Sports"), ("family", "Family & Kids"),
    ("comedy", "Comedy"), ("community", "Classes & Community"), ("market", "Markets"), ("nightlife", "Nightlife"), ("festival", "Festivals"),
]
_SUBMIT_RECUR = [
    ("once", "One-off"), ("weekly", "Every week"), ("monthly", "Every month"),
]
SUBMIT_FIELDS = [
    ("name", "EVENT NAME", "text", True, "Thursday Night Residency", False),
    ("venue", "VENUE", "text", True, "The Free Man", True),
    ("area", "NEIGHBORHOOD / CITY", "text", True, "Deep Ellum, Dallas", True),
    ("date", "DATE", "date", True, "", True),
    ("time", "START TIME", "text", False, "7:00 PM", True),
    ("recurring", "REPEATS", "select", False, _SUBMIT_RECUR, True),
    ("cost", "COST (USD, 0 = FREE)", "number", False, "0", True),
    ("category", "CATEGORY", "select", False, _SUBMIT_CATEGORIES, False),
    ("url", "LINK (TICKETS OR INFO)", "url", False, "https://", False),
    ("description", "SHORT DESCRIPTION", "textarea", False,
     "One or two lines — what makes it worth leaving the house for?", False),
    ("contact_name", "YOUR NAME", "text", True, "", True),
    ("email", "YOUR EMAIL", "email", True, "you@venue.com", True),
]
# Bots fill every input they find, including ones humans can't see. A submission
# with this field set is dropped. Named innocuously — "honeypot" in the markup
# is a giveaway to anything that reads the DOM.
SUBMIT_HONEYPOT = "company_website"


def _submit_field_html(field, cls=""):
    name, label, kind, required, extra, _half = field
    req = " required" if required else ""
    lab = f'<label for="f_{name}">{label}{"" if required else " <i>(optional)</i>"}</label>'
    if kind == "select":
        opts = "".join(f'<option value="{v}">{_html.escape(t)}</option>' for v, t in extra)
        if name == "category":   # optional: untouched must not arrive as Live Music
            opts = '<option value="">Choose one</option>' + opts
        return f'{lab}<select id="f_{name}" name="{name}"{req}>{opts}</select>'
    if kind == "textarea":
        return (f'{lab}<textarea id="f_{name}" name="{name}" rows="3" '
                f'placeholder="{_html.escape(extra)}"{req}></textarea>')
    ph = f' placeholder="{_html.escape(extra)}"' if extra else ""
    mn = ' min="0"' if kind == "number" else ""
    cl = f' class="{cls}"' if cls else ""
    return f'{lab}<input id="f_{name}" name="{name}" type="{kind}"{ph}{mn}{req}{cl}/>'


def _check_modal_drift():
    """The modal in index.html is hand-written; this spec is not. Warn when they
    disagree so a field added here doesn't silently exist on only one of the two
    forms. A warning, not an exception — a drifted modal must never be able to
    break the nightly event fetch."""
    try:
        page = (ROOT / "index.html").read_text()
    except OSError:
        return
    modal = page.partition('id="submitModal"')[2].partition("</div>")[0] or page
    missing = [f[0] for f in SUBMIT_FIELDS if f'name="{f[0]}"' not in page]
    if missing:
        print(f"WARNING: index.html submit modal is missing fields {missing} "
              f"— update it to match SUBMIT_FIELDS in fetch_events.py",
              file=sys.stderr)
    if SUBMIT_HONEYPOT not in modal and SUBMIT_HONEYPOT not in page:
        print("WARNING: index.html submit modal has no honeypot field",
              file=sys.stderr)


def _check_city_drift():
    """cityOf() in js/app.js mirrors _city_of() here, and carries copies of
    DFW_CITIES / DISTRICT_CITY / _CITY_CASE because the browser has to resolve
    a city for rows that have no build-time `city` field (curated events.json,
    a hand-refreshed eventbrite.json, and every row until the next nightly
    run). A name in one table and not the other means an event filters into a
    city on one layer and out of it on the other.

    A warning, not an exception — same reasoning as _check_modal_drift(): a
    drifted mirror must never be able to break the nightly event fetch."""
    try:
        src = (ROOT / "js" / "app.js").read_text()
    except OSError:
        return

    def block(pattern):
        m = re.search(pattern, src, re.S)
        return m.group(1) if m else None

    cities_src = block(r"const DFW_CITIES = new Set\(\[(.*?)\]\)")
    district_src = block(r"const DISTRICT_CITY = \{(.*?)\n\}")
    case_src = block(r"const _CITY_CASE = \{(.*?)\}")
    if cities_src is None or district_src is None or case_src is None:
        print("WARNING: could not locate the city tables in js/app.js — "
              "cannot verify they still mirror _city_of()", file=sys.stderr)
        return

    js_cities = set(re.findall(r'"([^"]+)"', cities_src))
    js_district = dict(re.findall(r'"([^"]+)"\s*:\s*"([^"]+)"', district_src))
    js_case = dict(re.findall(r'(\w+)\s*:\s*"([^"]+)"', case_src))

    for label, only_py, only_js in (
        ("DFW_CITIES", DFW_CITIES - js_cities, js_cities - DFW_CITIES),
        ("DISTRICT_CITY", set(DISTRICT_CITY) - set(js_district),
         set(js_district) - set(DISTRICT_CITY)),
        ("_CITY_CASE", set(_CITY_CASE) - set(js_case),
         set(js_case) - set(_CITY_CASE)),
    ):
        if only_py or only_js:
            print(f"WARNING: {label} has drifted between fetch_events.py and "
                  f"js/app.js — only in Python: {sorted(only_py)}; "
                  f"only in JS: {sorted(only_js)}", file=sys.stderr)

    mismatched = {k: (v, js_district.get(k)) for k, v in DISTRICT_CITY.items()
                  if k in js_district and js_district[k] != v}
    mismatched.update({k: (v, js_case.get(k)) for k, v in _CITY_CASE.items()
                       if k in js_case and js_case[k] != v})
    if mismatched:
        print(f"WARNING: city mappings disagree between fetch_events.py and "
              f"js/app.js (python, js): {mismatched}", file=sys.stderr)


_SUBMIT_CSS = """
.wrap{max-width:1100px;margin:0 auto;padding:0 var(--pad)}
.a-nav{border-bottom:1px solid var(--line);padding:14px var(--pad);
  font-family:var(--mono);font-size:11px;letter-spacing:.12em}
.a-hero{padding:clamp(40px,8vw,90px) 0 clamp(30px,5vw,60px);border-bottom:1px solid var(--line)}
.a-kicker{font-family:var(--mono);font-size:11px;letter-spacing:.16em;color:var(--em);margin-bottom:18px}
.a-hero h1{font-size:clamp(32px,6vw,60px);line-height:1.04;letter-spacing:-.01em;max-width:15ch}
.a-sub{font-size:clamp(15px,2vw,18px);max-width:58ch;margin-top:20px;color:#9AA1B0}
.a-sec{padding:clamp(36px,6vw,68px) 0;border-bottom:1px solid var(--line)}
.a-sec h2{font-size:clamp(20px,3vw,28px);margin-bottom:8px}
.a-lead{font-family:var(--mono);font-size:11px;letter-spacing:.14em;color:var(--em);margin-bottom:16px}
.a-cols{display:grid;grid-template-columns:repeat(3,1fr);gap:1px;background:var(--line);
  border:1px solid var(--line);margin-top:26px}
.a-cols>div{background:var(--bg);padding:24px 20px}
.a-cols h3{font-size:15px;margin-bottom:8px}
.a-cols p{margin:0;font-size:13.5px;color:#7A8090}
@media(max-width:760px){.a-cols{grid-template-columns:1fr}}
.a-note{border-left:2px solid var(--jade);padding:4px 0 4px 20px;margin-top:24px;
  max-width:68ch;color:#9AA1B0;font-size:14.5px}
.s-form{max-width:760px;margin-top:26px}
.s-form label{display:block;font-family:var(--mono);font-size:10.5px;letter-spacing:.14em;
  color:var(--silver);margin:20px 0 7px}
.s-form label i{color:var(--dim);font-style:normal;text-transform:none;letter-spacing:.04em}
.s-form input,.s-form select,.s-form textarea{width:100%;background:#0C0E12;color:var(--ink);
  border:1px solid var(--line);padding:12px 13px;font-family:var(--body);font-size:14.5px;
  border-radius:0;-webkit-appearance:none;appearance:none}
.s-form select{background-image:linear-gradient(45deg,transparent 50%,var(--silver) 50%),
  linear-gradient(135deg,var(--silver) 50%,transparent 50%);
  background-position:calc(100% - 19px) 50%,calc(100% - 13px) 50%;
  background-size:6px 6px,6px 6px;background-repeat:no-repeat;padding-right:38px}
.s-form input:focus,.s-form select:focus,.s-form textarea:focus{outline:none;
  border-color:var(--em);box-shadow:0 0 0 1px var(--em)}
.s-form textarea{resize:vertical}
.s-grid{display:grid;grid-template-columns:1fr 1fr;gap:0 22px}
@media(max-width:640px){.s-grid{grid-template-columns:1fr}}
.s-hp{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}
.s-btn{margin-top:28px;background:var(--em);color:#04120C;border:none;padding:15px 26px;
  font-family:var(--mono);font-size:12px;letter-spacing:.14em;cursor:pointer;font-weight:500}
.s-btn:hover{filter:brightness(1.1)}
.s-cta{display:inline-block;margin-top:24px;border:1px solid var(--em);color:var(--em);
  padding:14px 22px;font-family:var(--mono);font-size:12px;letter-spacing:.14em}
.s-msg{margin-top:18px;font-family:var(--mono);font-size:12px;letter-spacing:.1em;color:var(--em)}
.s-steps{margin:22px 0 0;padding:0;list-style:none;max-width:64ch;counter-reset:s}
.s-steps li{padding:13px 0;border-bottom:1px solid var(--line);font-size:14.5px;counter-increment:s}
.s-steps li::before{content:"0" counter(s) " / ";color:var(--em);font-family:var(--mono);font-size:11px}
@media(max-width:720px){
.a-hero{padding:28px 0 24px}
.a-hero .a-sub{display:none}
.a-sec{padding:28px 0}
.s-form input,.s-form select,.s-form textarea{font-size:16px}
}
""" + _SITENAV_CSS + _TOUCH_CSS


def write_submit(events):
    """Standalone, linkable event-submission page.

    Exists because the on-site modal has no URL: venue outreach needs something
    to paste into an email, and "add your shows free" is a far easier first
    conversation with a venue than "buy a sponsorship" — it warms the same list
    /advertise/ sells to. Same intake model the big DFW aggregators run on.
    """
    email = _config_value("contactEmail") or "hello@letsdoitdallas.com"
    endpoint = _config_value("submitEventEndpoint")
    _check_modal_drift()

    rows = []
    pending = []
    for f in SUBMIT_FIELDS:
        (pending if f[5] else rows).append(f)
        if f[5] and len(pending) == 2:
            rows.append(tuple(pending)); pending.clear()
        elif not f[5] and pending:                      # a full-width field
            rows.insert(-1, tuple(pending)); pending.clear()
    if pending:
        rows.append(tuple(pending))

    body = []
    for r in rows:
        if isinstance(r, tuple) and r and isinstance(r[0], tuple):
            cells = "".join(f"<div>{_submit_field_html(f)}</div>" for f in r)
            body.append(f'<div class="s-grid">{cells}</div>')
        else:
            body.append(_submit_field_html(r))
    fields_html = "\n".join(body)

    if endpoint:
        form = f"""<form class="s-form" action="{endpoint}" method="POST" id="submitPageForm">
{fields_html}
<div class="s-hp" aria-hidden="true"><label for="f_{SUBMIT_HONEYPOT}">Leave this empty</label>
<input id="f_{SUBMIT_HONEYPOT}" name="{SUBMIT_HONEYPOT}" tabindex="-1" autocomplete="off"/></div>
<input type="hidden" name="_subject" value="Event submission — letsdoitdallas.com"/>
<button class="s-btn" type="submit">SUBMIT EVENT →</button>
<p class="s-msg">Free. No account needed.</p>
</form>
<script>document.getElementById("f_date").min = new Intl.DateTimeFormat("en-CA", {{ timeZone: "America/Chicago" }}).format(new Date());</script>"""
    else:
        # No endpoint configured yet — a mailto keeps the page honest rather
        # than rendering a form that silently posts nowhere.
        subject = urllib.parse.quote("Event submission — letsdoitdallas.com")
        mail_body = urllib.parse.quote(
            "Event name:\nVenue:\nNeighborhood / city:\nDate:\nStart time:\n"
            "Repeats (one-off / weekly / monthly):\nCost (0 = free):\n"
            "Category:\nLink:\nShort description:\n\nYour name:\nYour email:\n")
        form = (f'<a class="s-cta" href="mailto:{email}?subject={subject}'
                f'&body={mail_body}">EMAIL US YOUR EVENT →</a>'
                f'<p class="s-msg">Free. We reply to every one.</p>')

    boost_rate = _boost_rate()
    boost = (f"""
  <p class="a-note"><strong>Want it pinned?</strong> For {boost_rate}, one time, we'll pin
  your event above everything else on the homepage for its date, marked SPONSORED. Put the
  word BOOST in the description and we'll email you a payment link once it's
  approved. The listing is free either way.
  <a href="/advertise/#boost">How a boost works</a>.</p>""" if boost_rate else "")

    title = "Submit an Event — Lets Do It Dallas"
    desc = ("List your DFW event free on Lets Do It Dallas. Music, food, markets, "
            "family and outdoors — send it over and we'll get it on the radar.")

    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title}</title>
<meta name="description" content="{desc}"/>
<link rel="canonical" href="{SITE}/submit/"/>
<meta property="og:title" content="{title}"/>
<meta property="og:description" content="{desc}"/>
<meta property="og:type" content="website"/>
<meta property="og:url" content="{SITE}/submit/"/>
<meta property="og:image" content="{SITE}/og-image.png"/>
<meta name="twitter:card" content="summary_large_image"/>
{_FEED_LINK}
<meta name="twitter:image" content="{SITE}/og-image.png"/>
<link rel="stylesheet" href="/css/styles.css"/>
<link rel="preload" as="style" href="https://fonts.googleapis.com/css2?family=Syne:wght@600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap"/>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Syne:wght@600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" media="print" onload="this.media='all';this.onload=null"/>
<noscript><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Syne:wght@600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap"/></noscript>
<style>{_SUBMIT_CSS}</style>{_analytics_snippet()}</head><body>

<div class="a-nav"><a href="/">← LETS DO IT DALLAS</a></div>

<header class="a-hero"><div class="wrap">
  <p class="a-kicker">/ SUBMIT AN EVENT</p>
  <h1>Put your event on the radar.</h1>
  <p class="a-sub">Individual listings are free. We pull {len(events)} events a night
  from the ticketing feeds — but the good stuff those feeds never see is the
  residency, the pop-up, the trivia night, the market. That part only gets here
  if you tell us.</p>
</div></header>

<section class="a-sec"><div class="wrap">
  <p class="a-lead">/ THE FORM</p>
  <h2>Tell us what's happening</h2>
  <p class="a-sub">Takes about a minute. Skip anything marked optional —
  send what you have and we'll chase the rest if we need it.</p>
  {form}{boost}
</div></section>

<section class="a-sec"><div class="wrap">
  <p class="a-lead">/ WHY BOTHER</p>
  <h2>What you get out of it</h2>
  <div class="a-cols">
    <div><h3>A real listing</h3><p>Your event shows up on the day it happens,
      in the right category, with your ticket link — not buried in a feed.</p></div>
    <div><h3>Search pages</h3><p>Listings feed our nightly-built pages for tonight,
      this weekend, free events, and each district. Those are indexed by Google.</p></div>
    <div><h3>Recurring is fine</h3><p>Tell us it's every Thursday and we'll set it up
      once. You don't have to submit it 52 times.</p></div>
  </div>
</div></section>

<section class="a-sec"><div class="wrap">
  <p class="a-lead">/ WHAT HAPPENS NEXT</p>
  <h2>How it gets on the site</h2>
  <ol class="s-steps">
    <li>A human reads it. Every submission, no auto-publish.</li>
    <li>We check it's real, in DFW, and not already on the site from a ticketing feed.</li>
    <li>It goes live, usually within a couple of days.</li>
    <li>If it clashes with something we already list, we merge rather than double it up.</li>
  </ol>
  <p class="a-note"><strong>Straight talk:</strong> we're a young site and we're not
  going to quote you a traffic number we can't back up. Listing is free precisely
  because we'd rather earn the relationship than sell you on numbers.
  If you run a venue and want the pinned spot by the month, that's
  <a href="/advertise/">on the advertise page</a>.</p>
</div></section>

<section class="a-sec"><div class="wrap">
  <p class="a-lead">/ HOUSE RULES</p>
  <h2>What we'll list</h2>
  <p class="a-sub">Anything open to the public and actually happening in the
  DFW metro — music, food and drink, markets, arts, outdoors, sports, family,
  nightlife, festivals. We skip online-only events, anything outside the metro,
  affiliate-link farms, and events with no fixed date. We'll trim marketing
  copy down to a line or two so it reads like the rest of the site.</p>
</div></section>

<!-- carries .a-foot purely so the tap-target rule in _TOUCH_CSS reaches these
     two links; the inline padding still wins over the class's own. -->
<footer class="a-foot" style="padding:34px 0 60px"><div class="wrap">
  <p style="font-family:var(--mono);font-size:11px;letter-spacing:.12em;color:var(--dim)">
  / QUESTIONS? <a href="mailto:{email}">{email}</a> &nbsp;·&nbsp;
  <a href="/">← BACK TO THE RADAR</a></p>
  {_site_nav("/submit/")}
</div></footer>

</body></html>
"""
    return _write_page("submit", html)


_HOME_SOCIAL_START = "<!-- SOCIAL-CTA:START — generated by write_home_social(); edit the generator -->"
_HOME_SOCIAL_END = "<!-- SOCIAL-CTA:END -->"


def write_home_social():
    """Rewrite the follow-and-share strip in index.html between its markers.

    Generated from SOCIAL so the homepage cannot name different accounts than
    the generated pages' FOLLOW row do; before this index.html held two
    hand-copied lists of them (sameAs and the footer) and this would have been a
    third. It sits above the newsletter, whose form is still "coming soon".
    """
    f = ROOT / "index.html"
    html = f.read_text()
    if _HOME_SOCIAL_START not in html or _HOME_SOCIAL_END not in html:
        print("WARNING: SOCIAL-CTA markers missing from index.html — "
              "homepage follow strip not refreshed", file=sys.stderr)
        return
    buttons = "\n".join(
        f'    <a class="btn{" primary" if i == 0 else ""}" href="{href}" '
        f'target="_blank" rel="me noopener">FOLLOW ON {label.upper()} ↗</a>'
        for i, (href, label) in enumerate(SOCIAL))
    block = (f'{_HOME_SOCIAL_START}\n'
             f'<section class="social-cta" aria-label="Follow and share">\n'
             f'  <div class="sc-copy">\n'
             f'    <h2>[ GET THE DAY\'S PICKS ]</h2>\n'
             f'    <p>/ A SHORT LIST EVERY DAY, AND THE WEEKEND\'S EVERY THURSDAY.</p>\n'
             f'  </div>\n'
             f'  <div class="sc-actions">\n{buttons}\n'
             f'    <button class="btn" type="button" data-share '
             f'data-url="{SITE}/this-weekend/" '
             f'data-title="This weekend in Dallas–Fort Worth" '
             f'data-label="SEND THIS WEEKEND TO A FRIEND">'
             f'SEND THIS WEEKEND TO A FRIEND</button>\n'
             f'  </div>\n'
             f'</section>\n'
             f'{_HOME_SOCIAL_END}')
    start = html.index(_HOME_SOCIAL_START)
    end = html.index(_HOME_SOCIAL_END) + len(_HOME_SOCIAL_END)
    updated = html[:start] + block + html[end:]
    if updated != html:
        f.write_text(updated)
        print("refreshed homepage follow strip")


_HOME_NAV_START = "<!-- SITEMAP-NAV:START — generated by write_home_nav(); edit the generator -->"
_HOME_NAV_END = "<!-- SITEMAP-NAV:END -->"


def write_home_nav():
    """Rewrite the district/venue link block in index.html between its markers.

    The homepage is the only page Google had crawled, and it linked 3 of 15
    districts and none of the venue pages — which is why everything below it
    sat in "Discovered - currently not indexed". These links have to be in the
    served HTML, not rendered by app.js: Google defers rendering to a second
    queue, and a new domain does not get to the front of it.

    Generated rather than hand-written because DISTRICTS is already mirrored in
    js/data.js; a third hand-maintained copy is a third thing to drift, and a
    stale entry here is a link to a district page that no longer exists.
    """
    f = ROOT / "index.html"
    html = f.read_text()
    if _HOME_NAV_START not in html or _HOME_NAV_END not in html:
        print("WARNING: SITEMAP-NAV markers missing from index.html — "
              "homepage district links not refreshed", file=sys.stderr)
        return
    links = "\n".join(f'    <a href="/district/{slug}/">{label}</a>'
                      for slug, label, _m in DISTRICTS)
    city_links = "\n".join(
        f'    <a href="/city/{slug}/">{_html.escape(m["name"])}</a>'
        for slug, m in _CITY_PAGES.items())
    city_col = (f'  <div class="f-col f-wide">\n'
                f'    <div class="f-head">/ CITIES</div>\n'
                f'{city_links}\n'
                f'    <a href="/city/">All DFW cities →</a>\n'
                f'  </div>\n') if city_links else ""
    topic_links = "\n".join(f'    <a href="{href}">{_html.escape(label)}</a>'
                            for href, label in _topic_links())
    topic_col = (f'  <div class="f-col f-wide">\n'
                 f'    <div class="f-head">/ THINGS TO DO</div>\n'
                 f'{topic_links}\n'
                 f'    <a href="/event/">Every upcoming event →</a>\n'
                 f'  </div>\n') if topic_links else ""
    block = (f'{_HOME_NAV_START}\n'
             f'{topic_col}'
             f'  <div class="f-col f-wide">\n'
             f'    <div class="f-head">/ DISTRICTS</div>\n'
             f'{links}\n'
             f'    <a href="/venue/">All DFW venues →</a>\n'
             f'  </div>\n'
             f'{city_col}'
             f'  {_HOME_NAV_END}')
    start = html.index(_HOME_NAV_START)
    end = html.index(_HOME_NAV_END) + len(_HOME_NAV_END)
    updated = html[:start] + block + html[end:]
    if updated != html:
        f.write_text(updated)
        print("refreshed homepage district nav")


# ============================================================ feeds (RSS/ICS)
# The site consumed ICS from a dozen DFW venues and published none of its own.
# These two formats are the cheapest distribution there is: an RSS item is
# something a Discord/Slack bot or another DFW blog can republish without
# asking, and a subscribed calendar puts the brand in someone's own week,
# every week, without them visiting the site or opening an app.

# RSS carries a rolling week; the calendars carry everything we hold.
FEED_DAYS = 7
# A ceiling against a runaway source, not an editorial cut. It was 60, which at
# ~100 events a day ended the "week ahead" feed at 5 PM on the first day.
FEED_MAX = 2000
CAL_DAYS = DAYS_AHEAD

# Where a calendar is offered: only where the filter is DURABLE. A district,
# a city, a venue or "free" is still the same query next month, so subscribing
# means something. /tonight/ and /this-weekend/ are moving windows over events
# the site-wide calendar already carries -- subscribing to "tonight" would
# hand someone a feed whose meaning changes under them every night.
CAL_NAME = "calendar.ics"


def _event_uid(e) -> str:
    """The app's own event key, mirroring uid() in js/app.js.

    Carries NO date, because app.js resolves it inside a single day's list
    where the date is implicit. Used only to build the ?e= deep link, which
    that function has to match. For anything spanning days -- a calendar, a
    feed -- use _feed_id().
    """
    return re.sub(r"[^a-z0-9|]+", "-",
                  f"{e['name']}|{e['area']}|{e['time']}".lower())


def _feed_id(e) -> str:
    """Stable, date-scoped id: an iCalendar UID and an RSS guid.

    _event_uid() alone is NOT unique across a multi-day file -- a daily
    listing like "Tea Around Town" is one name at one venue at one time on 30
    different dates, so 669 events collapsed to 554 ids. A calendar client
    keyed on UID keeps ONE of those, so a daily tour showed up once a month;
    an RSS reader does the same with a repeated guid.

    FROZEN once published. Clients key on it: change the shape and every event
    in every subscriber's calendar is deleted and re-added as new.

    Deliberately NOT matched to the UID js/app.js writes for its single-event
    ADD TO CALENDAR download (`uid(a)-<utc stamp>@letsdoitdallas`). That one
    builds its stamp from the visitor's OWN clock -- setHours() on a local
    Date -- so it already differs between two people in different timezones
    and cannot be reproduced here. Someone who both subscribes and downloads
    the same event gets a duplicate; matching an unmatchable format would be
    the worse trade.
    """
    return f"{_event_uid(e)}-{e['date']}"


def _event_permalink(e) -> str:
    """Deep link back into the app: that day, drawer open on that event.
    Both params are read by readUrl() in js/app.js -- and `e` must be the
    date-less _event_uid(), because that is what app.js matches against."""
    return (f"{SITE}/?date={e['date']}"
            f"&e={urllib.parse.quote(_event_uid(e), safe='')}")


def _event_day_start(e):
    """Local midnight on the event's date -- the anchor for rows whose time
    is unusable, so an all-day listing still sorts and dates correctly."""
    try:
        d = datetime.strptime(e["date"], "%Y-%m-%d")
    except ValueError:
        return None
    return d.replace(tzinfo=ZoneInfo("America/Chicago"))


def _event_start(e):
    """Timezone-aware Dallas start, or None when the row has no usable time.

    Uses the real America/Chicago zone for the exact instant: a calendar entry
    is a promise about a moment. (_jsonld() resolves a per-DATE offset via
    _dallas_offset() instead, so it can mirror js/app.js -- see CLAUDE.md.)
    """
    mins = _time_minutes(e.get("time"))
    if mins is None:
        return None
    try:
        d = datetime.strptime(e["date"], "%Y-%m-%d")
    except ValueError:
        return None
    return d.replace(hour=mins // 60, minute=mins % 60,
                     tzinfo=ZoneInfo("America/Chicago"))


def _ics_escape(text: str) -> str:
    r"""RFC 5545 3.3.11: backslash, semicolon and comma are literals only when
    escaped, and a newline becomes a literal \n. Feed text carries all four."""
    return (str(text or "").replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n"))


def _ics_fold(line: str) -> str:
    """RFC 5545 3.1: content lines wrap at 75 OCTETS, continuation lines start
    with a space. Folded on encoded bytes, not characters -- a name with an
    em-dash or an accent is multi-byte, and splitting mid-character produces a
    file some clients reject and others render as mojibake."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    out, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        # 74 leaves room for the leading space every continuation line carries
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur)
            cur = b""
        cur += b
    out.append(cur)
    return "\r\n ".join(chunk.decode("utf-8") for chunk in out)


def _vevent(e, home: str) -> list[str]:
    """One VEVENT. A row with no usable time becomes an all-day entry rather
    than being given an invented o'clock -- app.js's download button defaults
    those to 10 AM, which is a guess a subscription should not repeat 30 times
    in someone's calendar."""
    start = _event_start(e)
    if start is None:
        stamp = ["DTSTART;VALUE=DATE:" + e["date"].replace("-", ""),
                 "DTEND;VALUE=DATE:" + (
                     datetime.strptime(e["date"], "%Y-%m-%d") + timedelta(days=1)
                 ).strftime("%Y%m%d")]
        anchor = datetime.strptime(e["date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        utc = lambda d: d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        # 3 hours, matching _jsonld()'s assumed run. NOT clamped to midnight
        # the way that one is: a 10 PM show really does end tomorrow, and
        # clamping would give an 11:59 PM listing a one-minute duration.
        stamp = [f"DTSTART:{utc(start)}", f"DTEND:{utc(start + timedelta(hours=3))}"]
        anchor = start

    # DTSTAMP is required and is normally "now" -- derived from the event
    # instead so an unchanged calendar is byte-identical night to night. A
    # nightly-churning DTSTAMP would rewrite every .ics on every run and
    # commit 60 files whose content never moved.
    lines = [f"UID:{_feed_id(e)}@letsdoitdallas.com",
             f"DTSTAMP:{anchor.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
             *stamp,
             f"SUMMARY:{_ics_escape(e['name'])}",
             f"LOCATION:{_ics_escape(_display_area(e['area']))}",
             f"URL:{_event_permalink(e)}"]
    desc = (e.get("description") or "").strip()
    # `home` -- this calendar's own page -- and NOT a second copy of the
    # permalink already in URL: above. Google Calendar buries the URL property,
    # so a link in the description earns its place; the permalink does not,
    # because _event_uid() embeds the whole `area` and for an ICS-sourced row
    # that is a full postal address. Duplicating it cost ~250 bytes on every
    # one of 669 events -- 40% of the file, recommitted nightly, to say twice
    # what the entry already said once.
    lines.append(f"DESCRIPTION:{_ics_escape(desc + ' — ' if desc else '')}More: {home}")
    return ["BEGIN:VEVENT", *lines, "END:VEVENT"]


def write_calendar(path: str, name: str, desc: str, events,
                   always: bool = False) -> str | None:
    """Write <path>/calendar.ics (or /calendar.ics for the site-wide one).

    Returns the URL, or None when there is nothing to publish -- an empty
    calendar is worse than no link on a hub: it subscribes someone to silence
    and looks broken rather than quiet.

    `always` overrides that for the SITE-WIDE calendar, which must exist on
    disk unconditionally for two reasons: _site_nav() links /calendar.ics from
    every generated page without checking, and fetch-events.yml names it
    literally in its `git add` allowlist -- and `git add` on a path that does
    not exist is a fatal error that would fail the whole nightly run.
    """
    horizon = (_now() + timedelta(days=CAL_DAYS)).strftime("%Y-%m-%d")
    today = _now().strftime("%Y-%m-%d")
    rows = sorted((e for e in events if today <= e["date"] <= horizon),
                  key=lambda e: (e["date"], _time_minutes(e.get("time")) or 0))
    if not rows and not always:
        return None

    body = ["BEGIN:VCALENDAR", "VERSION:2.0",
            "PRODID:-//Lets Do It Dallas//DFW Events//EN",
            "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
            f"X-WR-CALNAME:{_ics_escape(name)}",
            f"X-WR-CALDESC:{_ics_escape(desc)}",
            "X-WR-TIMEZONE:America/Chicago",
            # Both spellings: REFRESH-INTERVAL is the RFC 7986 one,
            # X-PUBLISHED-TTL is what Outlook actually reads. Without them a
            # client picks its own interval, which can be days.
            "REFRESH-INTERVAL;VALUE=DURATION:PT12H", "X-PUBLISHED-TTL:PT12H"]
    home = f"{SITE}/{path}/" if path else f"{SITE}/"
    for e in rows:
        body += _vevent(e, home)
    body.append("END:VCALENDAR")

    out = ROOT / path / CAL_NAME if path else ROOT / CAL_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    # CRLF is required by RFC 5545 3.1, not a Windows habit.
    text = "\r\n".join(_ics_fold(l) for l in body) + "\r\n"
    if not out.exists() or out.read_bytes() != text.encode("utf-8"):
        out.write_bytes(text.encode("utf-8"))
    return f"{SITE}/{path}/{CAL_NAME}" if path else f"{SITE}/{CAL_NAME}"


def _subscribe_block(cal_url: str | None) -> str:
    """The subscribe line for a page that has its own calendar.

    webcal:// is the scheme calendar clients register for, and it is what
    turns this into a SUBSCRIPTION -- one click, then the calendar re-reads
    the file on its own schedule forever. The same file over https is offered
    beside it because a plain link is what a bot or a spreadsheet wants, and
    because webcal:// does nothing at all on a desktop with no calendar app
    registered -- the same failure mode the newsletter mailto had.
    """
    if not cal_url:
        return ""
    webcal = cal_url.replace("https://", "webcal://", 1)
    return (f'<p class="foot">/ SUBSCRIBE — '
            f'<a href="{webcal}">add these to your calendar</a> · '
            f'<a href="{cal_url}">.ics</a> · '
            f'<a href="{SITE}/feed.xml">RSS</a></p>')


# Autodiscovery: this is how a reader offered "subscribe" when someone pastes
# a page URL into it, rather than making them find /feed.xml themselves.
_FEED_LINK = (f'<link rel="alternate" type="application/rss+xml" '
              f'title="Lets Do It Dallas — What\'s On in DFW" href="{SITE}/feed.xml"/>')


def _rfc822(dt) -> str:
    """RSS wants RFC-822 dates with an English day/month regardless of the
    runner's locale, so the names are spelled out rather than strftime'd."""
    days = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    mons = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
            "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return (f"{days[dt.weekday()]}, {dt.day:02d} {mons[dt.month - 1]} {dt.year} "
            f"{dt:%H:%M:%S} {dt:%z}")


def write_feed(events) -> str:
    """/feed.xml -- the next FEED_DAYS of events, newest listing first.

    One item per event rather than one per day: a bot republishing this wants
    the events, and a reader scanning it wants to see what is actually on. The
    guid is the frozen _event_uid(), so an event that stays in the window for
    six nights running is ONE item a reader has already seen, not six.

    No lastBuildDate: it would change every night whether or not the listings
    did, rewriting the file and committing a diff that says nothing.
    """
    today = _now().strftime("%Y-%m-%d")
    horizon = (_now() + timedelta(days=FEED_DAYS)).strftime("%Y-%m-%d")
    rows = sorted((e for e in events if today <= e["date"] <= horizon),
                  key=lambda e: (e["date"], _time_minutes(e.get("time")) or 0))[:FEED_MAX]

    items = []
    for e in rows:
        start = _event_start(e)
        # Only a real clock time. The feed carries rows whose `time` is prose
        # ("Doors — see listing"), and pasting that into a title reads as a
        # broken string rather than as information.
        clock = e.get("time") if _time_minutes(e.get("time")) is not None else None
        when = _fmt_day(e["date"]) + (f", {clock}" if clock else "")
        where = _display_area(e["area"])
        desc = (e.get("description") or "").strip()
        summary = f"{when} · {where}." + (f" {desc}" if desc else "")
        item = [f"<title>{_html.escape(e['name'])} — {_html.escape(when)}</title>",
                f"<link>{_html.escape(_event_permalink(e), quote=True)}</link>",
                f'<guid isPermaLink="false">{_html.escape(_feed_id(e))}</guid>',
                f"<description>{_html.escape(summary)}</description>",
                f"<category>{_html.escape(e.get('category') or 'event')}</category>"]
        # Always present, so readers that sort on pubDate order the feed by
        # event rather than by whatever they invent for an item lacking one.
        stamp = start or _event_day_start(e)
        if stamp:
            item.append(f"<pubDate>{_rfc822(stamp)}</pubDate>")
        items.append("<item>" + "".join(item) + "</item>")

    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n'
           f'<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
           f"<channel>\n"
           f"<title>Lets Do It Dallas — What's On in DFW</title>\n"
           f"<link>{SITE}/</link>\n"
           f"<description>Live music, food, markets, arts and nightlife across "
           f"Dallas–Fort Worth, refreshed nightly.</description>\n"
           f"<language>en-us</language>\n"
           f"<ttl>720</ttl>\n"
           f'<atom:link href="{SITE}/feed.xml" rel="self" type="application/rss+xml"/>\n'
           + "\n".join(items) +
           f"\n</channel>\n</rss>\n")
    out = ROOT / "feed.xml"
    if not out.exists() or out.read_text() != xml:
        out.write_text(xml)
    return f"{SITE}/feed.xml"


# ============================================================== IndexNow
# Bing, DuckDuckGo, Yandex, Ecosia and Seznam share one push endpoint: submit
# a URL and they crawl it in minutes instead of finding it whenever they next
# feel like re-reading the sitemap. Google does not participate, so this moves
# the non-Google share only -- which on a domain this new is not noise.
#
# _write_page() already tracks exactly what this needs. Most pages are
# unchanged on most nights (that is the whole point of _PAGE_CHANGED), so the
# nightly submission is the handful that really moved, not all 72 -- and
# repeatedly submitting unchanged URLs is what the protocol asks you not to do.
#
# THE KEY IS NOT A SECRET. It is an ownership proof, not a credential: the
# protocol requires it to be readable by anyone at
# https://letsdoitdallas.com/<key>.txt, which is how the endpoint confirms
# whoever submitted the URL controls the host. Committing it to a public repo
# is the intended use, and it is the ONE string in this repo that looks like
# an API key and is meant to be published. Rotating it means changing this
# constant and letting the nightly run write the new .txt.
INDEXNOW_KEY = "ffd9813217969d9353baca4cea7b0cb1"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"


def write_indexnow_key() -> str:
    """Write <key>.txt, the file the endpoint fetches to verify we own the
    host. Content is the key itself and nothing else."""
    f = ROOT / f"{INDEXNOW_KEY}.txt"
    body = INDEXNOW_KEY + "\n"
    if not f.exists() or f.read_text() != body:
        f.write_text(body)
    return f.name


def changed_urls() -> list[str]:
    """URLs whose bytes actually moved this run, plus the homepage.

    The homepage is always included for the same reason write_hubs() always
    stamps it with today in the sitemap: its markup is static, so _write_page()
    never sees it change, but everything it renders comes from
    live-events.json, which is rewritten every night.
    """
    urls = [u for u, moved in _PAGE_CHANGED.items() if moved]
    home = f"{SITE}/"
    return [home] + [u for u in urls if u != home]


def _wait_for_pages(url: str, expect: bytes, timeout: int = 600) -> bool:
    """Block until GitHub Pages serves the bytes we just pushed.

    Submitting before the deploy lands would have every participating engine
    fetch the PREVIOUS version of the page -- the exact failure the social
    poster's own build/publish split exists to avoid, for the same reason:
    someone else's servers do the fetching, on their schedule, not ours.

    Compares the body rather than trusting a 200, because Pages' CDN serves
    the old bytes for a while after a push to the same path.
    """
    deadline, delay, last = time.time() + timeout, 5, "no attempt"
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status == 200 and resp.read() == expect:
                    return True
                last = f"HTTP {resp.status}, body differs"
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
        except OSError as exc:
            last = str(exc)
        print(f"  waiting on GitHub Pages: {last}")
        time.sleep(delay)
        delay = min(delay * 1.6, 60)
    print(f"  gave up waiting for {url} ({last})", file=sys.stderr)
    return False


def submit_indexnow(urls: list[str]) -> int:
    """POST the changed URLs. Returns a process exit code.

    Deliberately tolerant of an empty list and loud about everything else:
    403 and 422 mean the key file is not being served or the host does not
    match, which is a real misconfiguration a silent success would hide for
    months.
    """
    if not urls:
        print("indexnow: nothing changed; not submitting")
        return 0
    if len(urls) > 10000:                       # the protocol's per-request cap
        print(f"indexnow: truncating {len(urls)} URLs to 10000", file=sys.stderr)
        urls = urls[:10000]

    payload = json.dumps({
        "host": SITE.split("://", 1)[1],
        "key": INDEXNOW_KEY,
        "keyLocation": f"{SITE}/{INDEXNOW_KEY}.txt",
        "urlList": urls,
    }).encode("utf-8")
    req = urllib.request.Request(
        INDEXNOW_ENDPOINT, data=payload, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            # 200 = accepted, 202 = accepted with key validation pending.
            print(f"indexnow: HTTP {resp.status} for {len(urls)} URL(s)")
            return 0 if resp.status in (200, 202) else 1
    except urllib.error.HTTPError as exc:
        detail = {403: "key file not reachable or wrong contents",
                  422: "URLs do not match host, or key mismatch",
                  429: "rate limited"}.get(exc.code, exc.reason)
        print(f"indexnow: HTTP {exc.code} — {detail}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"indexnow: submission failed — {exc}", file=sys.stderr)
        return 1


def cmd_indexnow(argv) -> int:
    """`fetch_events.py indexnow <urls.json>` — run AFTER the push.

    Split from the build for the ordering reason in _wait_for_pages(): the
    engines fetch what we point them at, so it has to be live first.
    """
    if not argv:
        print("usage: fetch_events.py indexnow <urls.json>", file=sys.stderr)
        return 2
    path = Path(argv[0])
    if not path.exists():
        print(f"indexnow: {path} not written; the build skipped or failed")
        return 0
    urls = json.loads(path.read_text())
    if not urls:
        print("indexnow: nothing changed; not submitting")
        return 0
    # Probe sitemap.xml, not one of the submitted URLs. Pages deploys the site
    # as a unit, so any single path proves the rest -- but it has to be a path
    # that actually MOVED in this push. changed_urls() always puts the
    # homepage first and index.html is hand-written, so it usually did not
    # change and would confirm a deploy that has not landed. sitemap.xml is
    # rewritten every run and its bytes differ exactly when something did,
    # which also makes the no-op case correct: nothing changed means nothing
    # was pushed, and the served copy already matches.
    probe = ROOT / "sitemap.xml"
    if probe.exists() and not _wait_for_pages(f"{SITE}/sitemap.xml", probe.read_bytes()):
        print("indexnow: deploy not confirmed; skipping submission", file=sys.stderr)
        return 1
    return submit_indexnow(urls)


def _fit_title(*candidates) -> str:
    """The first candidate that fits Google's ~60-character title display,
    or the last one. Every generated title used to end " | Lets Do It
    Dallas", which spent a third of that budget on a brand the result's own
    domain line already shows; the query words go first and the brand only
    where there is room."""
    for t in candidates:
        if len(_html.unescape(t)) <= 60:
            return t
    return candidates[-1]


def _short_day(d) -> str:
    return f"{d.strftime('%b')} {d.day}"


def _this_weekend(now):
    """(Saturday, {ISO dates still to come}, label) for /this-weekend/.

    On a Sunday that is today alone. It used to jump to next weekend, so the
    page people searched on Sunday listed nothing they could still go to; the
    homepage's nextWeekend() (js/app.js) already stayed on the day.
    """
    if now.weekday() == 6:
        return (now - timedelta(days=1), {now.strftime("%Y-%m-%d")},
                f"Sun, {_short_day(now)}")
    sat = now + timedelta(days=(5 - now.weekday()) % 7)
    days = {d.strftime("%Y-%m-%d") for d in (sat, sat + timedelta(days=1))}
    return sat, days, _weekend_span(sat)


def _weekend_span(sat) -> str:
    """"Nov 28–29", or "Jan 31–Feb 1" across a month end."""
    sun = sat + timedelta(days=1)
    if sun.month == sat.month:
        return f"{_short_day(sat)}–{sun.day}"
    return f"{_short_day(sat)}–{_short_day(sun)}"


def _district_title(slug, label, matches):
    """"Design District Events & Things to Do in Dallas" -- the 2026-11-25
    Search Console audit had "design district events" at position 5 with no
    clicks against a title reading "Things to Do in Design District": the
    query's own words, in its order, and the city the neighbourhood is in."""
    # The FIRST match term only: later ones are catch-alls ("northwest
    # dallas" is filed under Plano), and reading them named Plano a Dallas
    # neighbourhood.
    city = DISTRICT_CITY.get(matches[0])
    if city and city.lower() in label.lower():
        where = label                           # "Downtown Dallas"
        tail = ""
    elif city:
        where, tail = label, f" in {city}"      # neighbourhoods
    else:
        where, tail = f"{label}, TX", ""        # the suburb districts
    base = f"{where} Events & Things to Do{tail}"
    return (_fit_title(f"{base} | Lets Do It Dallas", base),
            f"Upcoming events and things to do in {label}"
            f"{f', {city}' if city and city.lower() not in label.lower() else ''}"
            f" — concerts, shows, markets and nightlife, refreshed nightly.")


def _eventbrite_rows() -> list:
    """eventbrite.json for the topic pages that ask for it (`eventbrite` in
    `topic_pages`). The browser loads that file itself, so these rows are never
    merged into live-events.json and have no /event/ pages: a listing links to
    Eventbrite. New Year's Eve is mostly ticketed parties that are only there."""
    try:
        data = json.loads((ROOT / "eventbrite.json").read_text())
    except (OSError, ValueError):
        return []
    today = _now().strftime("%Y-%m-%d")
    rows = data if isinstance(data, list) else data.get("events", [])
    return [r for r in rows
            if isinstance(r, dict) and r.get("name") and r.get("area")
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("date")))
            and r["date"] >= today and not is_not_event(r)]


def write_hubs(events):
    today = _now().strftime("%Y-%m-%d")
    _check_city_drift()
    # Before write_venues(): this only decides which cities get a page and
    # writes nothing, but _site_nav(), the venue breadcrumbs and the venue
    # directory all read _CITY_PAGES, and the venue pages render first. Move
    # this below and every city link on the site silently disappears.
    _collect_city_pages(events)
    # Also before any listing renders: _hub_row() links each row to its event
    # page, so the set of event pages has to be known first. The pages
    # themselves are written last, once _VENUE_PAGES is filled.
    _collect_event_pages(events)
    # First of the writers: it fills _VENUE_PAGES, which _hub_row() reads to
    # link listings to venue pages. Emitting the hubs before this leaves those
    # links off.
    pages = write_venues(events)

    empty_hubs = []

    def emit(path, title, desc, evs, app_link, heading, note, calendar=False,
             extra="", listing=""):
        # Always written and always linked from _site_nav(), so nothing here
        # ever becomes an orphan — but a hub with no listings stays out of the
        # sitemap and carries noindex (see _hub_html). It rejoins both the
        # first night it has an event.
        #
        # `calendar` is off by default because most hubs are moving time
        # windows: subscribing to /tonight/ would hand someone a feed whose
        # meaning changes under them every night, over events the site-wide
        # calendar already carries. Districts and "free" are durable queries
        # and get one.
        # Mixed-case headings (the topic pages: "New Year's Eve in DFW") are
        # used as written; .title() would make that "New Year'S Eve In Dfw".
        label = heading.title() if heading.isupper() else heading
        cal = write_calendar(path, f"{label} — Lets Do It Dallas",
                             desc, evs) if calendar else None
        url = _write_page(path, _hub_html(
            title, desc, f"{SITE}/{path}/", evs, app_link, heading, note, path,
            cal_url=cal, extra=extra, listing=listing))
        (pages if evs else empty_hubs).append(url)

    # Titles lead with "Dallas" and carry the date. The 2026-11-25 Search
    # Console audit: /this-weekend/ said only "DFW", and ranked 15 for "things
    # to do in dfw this weekend" but 33 for the same query with "dallas" --
    # the more-searched one. A date in a time-window title is the usual lever
    # on click rate: it says the page is about THIS weekend, not an old one.
    # "DFW" stays in, as the second spelling people use.
    now = _now()
    tonight = [e for e in events if e["date"] == today]
    tn = f"{now.strftime('%a')}, {_short_day(now)}"
    emit("tonight", _fit_title(
             f"Things to Do in Dallas Tonight ({tn}) | DFW Events",
             f"Things to Do in Dallas Tonight ({tn})"),
         f"What's on tonight, {tn}, in Dallas–Fort Worth: concerts, comedy, "
         "pop-ups and nightlife, refreshed every night.",
         tonight, "/?view=tonight", "TONIGHT IN DALLAS–FORT WORTH", "TIME HUB",
         listing=_tonight_listing(tonight))

    sat, wknd, ws = _this_weekend(now)
    weekend = [e for e in events if e["date"] in wknd]
    emit("this-weekend", _fit_title(
             f"Things to Do in Dallas This Weekend ({ws}) | DFW",
             f"Things to Do in Dallas This Weekend ({ws})"),
         f"This weekend in Dallas–Fort Worth, {ws}: festivals, markets, "
         "concerts and shows, refreshed every night.",
         weekend, "/?view=weekend", "THINGS TO DO IN DALLAS THIS WEEKEND", "TIME HUB",
         listing=_weekend_listing(weekend, sat))

    # /free-events/ is the site's most-shown page (638 impressions) at
    # position ~42: a ranking problem more than a title one. The searches it
    # appears for say "today" and "this weekend" as often as neither.
    emit("free-events", "Free Things to Do in Dallas Today & This Weekend | DFW",
         "Free events in Dallas–Fort Worth today and this weekend: free museums, "
         "free live music, markets and library programs, refreshed nightly.",
         [e for e in events if e.get("cost") == 0], "/?free=1", "FREE IN DFW", "COST HUB",
         calendar=True, extra=_free_places_html())

    for slug, label, _match in DISTRICTS:
        evs = [e for e in events if _slugify_matches(e["area"]) == slug]
        d_title, d_desc = _district_title(slug, label, _match)
        emit(f"district/{slug}", d_title, d_desc,
             evs, f"/?district={slug}", label.upper(), "DISTRICT HUB",
             calendar=True)

    # One hub per search intent -- see `_topic_note` in feeds.json. Durable
    # queries, so each gets a calendar like the districts do; a seasonal one
    # out of season is simply empty, which noindexes it and drops the
    # calendar until the season comes round again.
    for t in _TOPICS:
        evs = [e for e in events if _topic_matcher(t)(e)]
        if t.get("eventbrite"):
            extra_rows = [e for e in _eventbrite_rows() if _topic_matcher(t)(e)]
            evs = dedupe(evs + extra_rows)
        # The radar can filter by category (?cat=) but not by a title phrase,
        # so a terms-only topic (Christmas, comedy) opens the unfiltered radar.
        cats = t.get("categories") or ()
        app_link = f"/?cat={','.join(cats)}" if cats else "/"
        emit(f"things-to-do/{t['slug']}",
             _fit_title(t["title"], t["title"].split(" | ")[0]), t["desc"], evs, app_link,
             t["heading"], "THINGS TO DO", calendar=True,
             listing=_season_listing(evs, t["highlights"], t.get("lead"))
             if t.get("highlights") else "")

    pages += write_cities(events)
    pages += write_events()

    # After the hubs exist, so its "SEO landing pages" count is accurate.
    pages.append(write_advertise())
    pages.append(write_submit(events))

    write_home_nav()
    write_home_social()

    # Not appended to `pages`: the sitemap is a list of HTML pages for a
    # crawler, and neither of these is one. Discovery is the <link
    # rel="alternate"> in every head, the / FEEDS row in _site_nav() and the
    # subscribe line on each hub.
    feed = write_feed(events)
    site_cal = write_calendar("", "Lets Do It Dallas — All DFW Events",
                              "Everything on the Dallas–Fort Worth radar for "
                              "the next 30 days.", events, always=True)
    print(f"wrote {feed.replace(SITE, '')} + {site_cal.replace(SITE, '')}")

    # The IndexNow ownership file, rewritten only if the key changed.
    write_indexnow_key()

    # Hand the changed-URL list to the workflow step that runs AFTER the push.
    # Written to a path the caller names (RUNNER_TEMP in CI) rather than into
    # the repo, so a run leaves no untracked litter behind. Unset locally =
    # not written, which is also what keeps this out of anyone's way when
    # testing a single writer by hand.
    urls_out = os.environ.get("INDEXNOW_URLS_OUT")
    if urls_out:
        moved = changed_urls()
        Path(urls_out).write_text(json.dumps(moved))
        print(f"indexnow: {len(moved)} changed URL(s) queued for submission")

    # An unchanged page keeps the date it was really last modified. The
    # homepage is the exception: its markup is static but the listings it
    # renders come from live-events.json, which is rewritten every night.
    published = _published_lastmods()
    sitemap = "\n".join(
        f"<url><loc>{u}</loc><lastmod>"
        f"{today if _PAGE_CHANGED.get(u, True) else published.get(u, today)}"
        f"</lastmod></url>"
        for u in [SITE + "/"] + pages)
    (ROOT / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{sitemap}\n</urlset>\n')
    (ROOT / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE}/sitemap.xml\n")
    print(f"wrote {len(pages)} hub pages + sitemap.xml + robots.txt")
    if empty_hubs:
        print(f"{len(empty_hubs)} hub(s) had no listings — noindexed and held "
              f"out of the sitemap until they do: "
              f"{', '.join(u.replace(SITE, '') for u in sorted(empty_hubs))}")


# ---------------------------------------------------------------------- dedupe
def _norm_name(name: str) -> str:
    """Normalized title used for de-duplication. Mirrored by _dedupeKey in
    js/sources.js so both layers collapse the same near-duplicates."""
    n = (name or "").lower()
    n = re.sub(r"\(.*?\)", " ", n)              # drop parentheticals like (18+)
    # A date written into the title ("Zillamatic at CTRL Room 12.26.26") is the
    # date column again, not a word about the show: two different shows named
    # with the same date shared "12" and "26", and at a venue that reports one
    # name for two rooms (CTRL Room / Tree Haus) that was enough to drop one.
    n = re.sub(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b|\b\d{1,2}/\d{1,2}\b", " ", n)
    n = n.replace("&", " and ")
    # strip generic show words so "X Tour" and "X" collapse together
    n = re.sub(r"\b(tickets?|tour|live|concert|presents?|featuring|feat|"
               r"with special guests?)\b", " ", n)
    n = re.sub(r"[^a-z0-9]+", " ", n).strip()
    return re.sub(r"^the ", "", n)              # "The Randy Rogers Band" == "Randy Rogers Band"


_STOP = {"the", "a", "an", "at", "vs", "v", "and", "of", "in", "on", "for",
         "with", "not", "featuring", "night", "show", "series"}
# Seasonal filler: words a whole month of unrelated listings share. A source
# with ONE venue (Lost Oak Winery, a CivicPlus city with a bare-city `area`)
# always passes the venue clause, so a shared "holiday" or "christmas" was
# enough to merge two different events -- measured 2026-12-01, "Holiday
# Celebration" (2:00 PM) into "Holiday Elevated Tasting" (1:30 PM) and
# "Christmas Music Bingo" (6:00 PM) into "Candlelight Christmas Tour"
# (5:00 PM). Overlap on these words alone does not count as a shared title
# word -- see _title_tokens() and _same_event(). Title-only: _venue_tokens()
# still uses _STOP, so no venue's tokens changed. Mirrored by _SEASONAL in
# js/sources.js.
_SEASONAL = {"holiday", "holidays", "christmas", "xmas", "festive", "winter",
             "new", "year", "years", "eve", "nye", "merry", "santa"}
_VAGUE_TIMES = ("", "see details", "all day", "doors — see listing")
# Sources disagree about whether a listing's time is doors or downbeat, so allow
# an hour and a half of slack. Wide enough to merge a 7:00/8:00 PM disagreement,
# narrow enough to keep a 2:00 PM matinee separate from the 8:00 PM performance
# (and an early comedy set separate from the late one).
_TIME_SLACK_MIN = 90


def _times_compatible(a, b) -> bool:
    """Could these two start times be the same performance? An unknown time
    can't prove separation, so it counts as compatible."""
    if a is None or b is None:
        return True
    return abs(a - b) <= _TIME_SLACK_MIN


ALIAS_FILE = ROOT / "venue-aliases.json"


def _load_venue_aliases() -> dict:
    """variant name -> canonical name, both reduced to a comparison key.
    Shared with js/sources.js so the browser collapses the same pairs."""
    try:
        raw = json.loads(ALIAS_FILE.read_text()).get("aliases", {})
    except (OSError, ValueError):
        return {}
    out = {}
    for canonical, variants in raw.items():
        for v in list(variants) + [canonical]:
            # A variant written WITH its " - City" suffix is registered under
            # the full key only. "Improv Comedy Club - Arlington" shortened is
            # "improv comedy club", which SeatGeek's Addison club would share --
            # the city is the one word telling the two apart.
            out[_venue_key(v, keep_suffix=_HAS_SUFFIX.search(_venue_part(v)) is not None)] = canonical
    return out


_HAS_SUFFIX = re.compile(r"\s+-\s+[^-]+$")


def _venue_part(name: str) -> str:
    return (name or "").split(",")[0].strip().lower()


def _venue_key(name: str, keep_suffix: bool = False) -> str:
    """Punctuation/suffix-insensitive form used to look an alias up.
    `keep_suffix` keeps a trailing " - City" -- see _load_venue_aliases()."""
    v = _venue_part(name)
    if not keep_suffix:
        v = _HAS_SUFFIX.sub("", v)               # trailing city: "… - Sanger"
    v = v.replace("&", " and ").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", " ", v).strip()


_VENUE_ALIASES = _load_venue_aliases()


def _canonical_venue(name: str) -> str:
    """`name` rewritten through venue-aliases.json, or unchanged.

    The suffix-qualified key first, so "... - Arlington" beats "...". Every
    alias lookup goes through here: until 2026-10-20 only _venue_tokens() tried
    the suffix, so a variant written with one ("Trees - Dallas") deduped
    correctly but never reached its venue page or organizer.url."""
    return (_VENUE_ALIASES.get(_venue_key(name, keep_suffix=True))
            or _VENUE_ALIASES.get(_venue_key(name)) or name)


VENUE_DISTRICT_FILE = ROOT / "venue-districts.json"


def _load_venue_districts() -> dict:
    """_venue_key(venue) -> district slug, for venues whose `area` never names
    a district. Mirrored in js/radar.js so the radar and the generated district
    pages agree. See venue-districts.json for why this is data.

    A value that is not a real DISTRICTS slug is a typo, and a silent one:
    the venue would just keep falling through to "no district" exactly as it
    did before the entry was added. Fail the run instead.
    """
    try:
        raw = json.loads(VENUE_DISTRICT_FILE.read_text()).get("venues", {})
    except (OSError, ValueError):
        return {}
    known = {slug for slug, _label, _match in DISTRICTS}
    out = {}
    for venue, slug in raw.items():
        if slug not in known:
            raise SystemExit(
                f"venue-districts.json: {venue!r} -> {slug!r} is not a district "
                f"slug. Known slugs: {', '.join(sorted(known))}")
        out[_venue_key(venue)] = slug
    return out


_VENUE_DISTRICTS = _load_venue_districts()


# "<home> vs. <away>" / "<away> at <home>". Only the first marker counts, and
# anything after a colon is a promo ("...: Bobblehead Night"), never a team.
_MATCHUP = re.compile(r"\s+(vs\.?|v\.?|at|@)\s+", re.I)


def _home_side(title: str):
    """The home half of a matchup title, or None when it isn't one."""
    t = (title or "").split(":", 1)[0]
    m = _MATCHUP.search(t)
    if not m:
        return None
    return t[m.end():] if m.group(1).lower() in ("at", "@") else t[:m.start()]


def _load_home_teams() -> list:
    """feeds.json `home_teams` as [(team, url, lowered team, venue keys)].

    An entry with no venues would name its team as the home side of every
    matchup it appears in, anywhere -- exactly the neutral-site error the venue
    list exists to prevent -- so that fails the run rather than degrading."""
    try:
        raw = json.loads(FEEDS_FILE.read_text()).get("home_teams", [])
    except (OSError, ValueError):
        return []
    out = []
    for t in raw:
        if not (t.get("team") and t.get("venues")):
            raise SystemExit(f"feeds.json home_teams: {t!r} needs a team and venues")
        keys = {_venue_key(_canonical_venue(v)) for v in t["venues"]}
        out.append((t["team"], t.get("url"), t["team"].lower(), keys))
    return out


def tag_home_teams(rows):
    """Name the home team as organizer on its home games, in place.

    Search Console reads `organizer` as the host, and for a game the host is the
    home team, not the stadium. Runs after dedupe so it applies to whichever
    source's row survived. A row a source already tagged (a city calendar) is
    left alone. Returns how many rows were tagged, for the run log."""
    teams = _load_home_teams()
    tagged = 0
    for r in rows:
        if r.get("organizer") or r.get("category") != "sports":
            continue
        home = (_home_side(r.get("name")) or "").lower()
        if not home:
            continue
        venue = _split_area(r.get("area", ""))[0]
        if not venue:
            continue
        vkey = _venue_key(_canonical_venue(venue))
        for team, url, low, keys in teams:
            if low in home and vkey in keys:
                r["organizer"] = {"name": team, **({"url": url} if url else {})}
                tagged += 1
                break
    return tagged


def _venue_tokens(area: str) -> set:
    """Comparable token set for the venue half of an `area` string. Sources
    punctuate and suffix venues differently — "Cooper's Bar & Grill - Arlington"
    and "Coopers Bar and Grill" must land on the same tokens.

    A renamed venue shares no tokens at all with its old name, which no amount
    of normalization fixes, so variants are first rewritten to a canonical name
    via venue-aliases.json (see that file for why this is data and not a looser
    comparison)."""
    v = _venue_key(_canonical_venue(area))
    return {t for t in v.split() if t not in _STOP and len(t) > 1}


def _time_minutes(t: str):
    if (t or "").strip().lower() in _VAGUE_TIMES:
        return None
    m = re.match(r"\s*(\d{1,2}):(\d{2})\s*(AM|PM)", t or "", re.I)
    if not m:
        return None
    h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "PM" else 0)
    return h * 60 + int(m.group(2))


def _venues_compatible(venue, p_venue) -> bool:
    """Both venues known, and one a subset of (or equal to) the other --
    one string may be a fuller form of the other ("Roanoke Live" vs "Roanoke
    ChopShop Live"). An unknown venue never matches: don't guess. Mirrors
    _subsetOrEqual() + the empty check in js/sources.js _sameEvent()."""
    return bool(venue and p_venue) and (venue <= p_venue or p_venue <= venue)


def _title_tokens(norm: str):
    """(core, every) token sets for a _norm_name() title. `every` is the
    title's meaningful words; `core` is those minus _SEASONAL -- unless that
    would leave nothing ("Christmas Eve", "Holiday"), in which case the
    seasonal words ARE the title and core keeps them. Without that fallback
    two identical all-seasonal titles could never share a core word, and
    js/sources.js, which has no identical-title pass, would stop merging them
    while dedupe()'s pass 1 still did. Mirrored by _titleTokens()."""
    every = {t for t in norm.split() if t not in _STOP and len(t) > 1}
    return (every - _SEASONAL) or every, every


def _same_event(tokens, venue, mins, p_tokens, p_venue, p_mins) -> bool:
    """Two rows on the same date describe one event when the titles share a
    meaningful word, the venues agree, and the times are close.

    `tokens` is a (core, every) pair from _title_tokens().

    Every clause matters. Titles alone miss "White Sox at Rangers" vs "Texas
    Rangers vs. Chicago White Sox". Venue+time alone wrongly merged Jackie
    Fabulous into Cipha Sounds at one comedy club, and Ultimate Bullfighters
    into the Stockyards Championship Rodeo.

    Titles that share ONLY a _SEASONAL word do not match at all (since
    2026-12-22; from 2026-12-01 they merged on identical venue tokens and the
    same start minute). That exception first fired on real data on 2026-12-22
    and was wrong: "CTRL Room NYE" and "Tree Haus NYE" are two rooms that the
    club reports as one venue, both starting at 9:00 PM. A duplicate that
    shares only a seasonal word is listed twice, which is visible and fixable;
    a wrong merge silently deletes an event, which the orphan audit cannot
    see. `every` is still returned by _title_tokens() but no longer read here."""
    (core, every), (p_core, p_every) = tokens, p_tokens
    if not (core & p_core):                # unrelated, or only a seasonal word shared
        return False
    if not _venues_compatible(venue, p_venue):
        return False
    return _times_compatible(mins, p_mins)


# How many words in a row two descriptions must share for _same_listing().
_SHARED_WORDS = 12


def _venueless(area) -> bool:
    """`area` names no venue at all: empty, only a state or country ("TX"), or
    a bare city ("Fort Worth"). Mirrored by _venueless() in js/sources.js."""
    venue, _street, city = _split_area(area or "")
    return not venue or (not city and venue.strip().lower() in DFW_CITIES)


def _word_runs(text) -> set:
    w = re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split()
    n = _SHARED_WORDS
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


def _same_listing(a, b) -> bool:
    """One event where a row has no venue to compare, so _same_event() can't
    say: a source posted "Sounds of the Season" three times on 2026-12-15, at
    White's Chapel, at "Fort Worth" (wrong city) and at "TX", and all three
    were listed.

    All four are required: the same normalized title, the same KNOWN start
    minute, at least one side venue-less, and _SHARED_WORDS words in a row in
    common between the descriptions. Title and time alone would merge one
    city's "National Night Out" into another's. Two rows that both name a
    venue never match here. The caller has already matched the date.
    Mirrored by _sameListing() in js/sources.js."""
    if _norm_name(a["name"]) != _norm_name(b["name"]):
        return False
    mins = _time_minutes(a.get("time"))
    if mins is None or mins != _time_minutes(b.get("time")):
        return False
    if not (_venueless(a.get("area")) or _venueless(b.get("area"))):
        return False
    return bool(_word_runs(a.get("description")) & _word_runs(b.get("description")))


def _same_city_copy(a, b) -> bool:
    """One show from Ticketmaster and again from What's Up Fort Worth, whose
    copy has no venue at all, only the city: Robert Earl Keen at "Tannahill's
    Music Hall & Lounge, Fort Worth" and at "Fort Worth", same night, same
    minute. _same_listing() can't see it, because the two descriptions share
    nothing. All required: the same normalized title, the same KNOWN start
    minute, one row from each of those two hosts, and the aggregator row's
    whole `area` being a city the other row's `area` contains. City calendars
    post bare-city rows for different events under one title, so this is not
    opened to other hosts. Mirrored by _sameCityCopy() in js/sources.js."""
    if _norm_name(a["name"]) != _norm_name(b["name"]):
        return False
    mins = _time_minutes(a.get("time"))
    if mins is None or mins != _time_minutes(b.get("time")):
        return False
    for bare, full in ((a, b), (b, a)):
        area = str(bare.get("area") or "").strip().lower()
        parts = [p.strip() for p in str(full.get("area") or "").lower().split(",")]
        if ("whatsupfortworth.com" in str(bare.get("url") or "")
                and "ticketmaster.com" in str(full.get("url") or "")
                and area in DFW_CITIES and len(parts) > 1 and area in parts[1:]):
            return True
    return False


# Words that end a title after "at" without identifying one building.
_GENERIC_PLACE = frozenset("library center centre theater theatre church museum".split())


def _same_named_place(a, b) -> bool:
    """One show listed under two names for the building its title names:
    "Three Wide at Scout, Live at The Statler" came in on 2026-12-15 at
    "Apothecary Social at The Statler" and at "Statler Hotel". Not an alias:
    the hotel has several rooms. All required: the same normalized title, the
    same KNOWN start minute, and both venue names containing the word the
    title ends on after "at". The caller has already matched the date.
    Mirrored by _sameNamedPlace() in js/sources.js."""
    if _norm_name(a["name"]) != _norm_name(b["name"]):
        return False
    mins = _time_minutes(a.get("time"))
    if mins is None or mins != _time_minutes(b.get("time")):
        return False
    m = re.search(r"\bat (?:the )?([a-z0-9]{5,})\W*$", str(a["name"]).lower())
    if not m or m.group(1) in _GENERIC_PLACE:
        return False
    word = m.group(1)
    return word in _venue_tokens(a.get("area")) and word in _venue_tokens(b.get("area"))


# (kept row, row that pass 1 merged into it before 2026-10-02 and no longer
# does because the venues differ). Printed by main() so a true duplicate --
# one venue under two spellings -- shows up in the log as an alias to add.
_DEDUPE_VENUE_SPLITS = []


def dedupe(rows):
    """Collapse the same event arriving from multiple sources. Keeps the FIRST
    occurrence, so callers should order rows richest-source-first.

    Two passes, because sources disagree about titles:
      1. exact normalized title + date + compatible venue and time — cheap,
         catches most matches
      2. fuzzy same-date comparison via _same_event() — catches the same show
         listed under different titles, venue spellings, or start times.
    See _same_event() for why each of its clauses is required.

    Pass 1 compared NO venue until 2026-10-02, so any two same-titled rows on
    one date merged: McKinney's "National Night Out" into Cedar Hill's, one
    library's "Story Time" into another branch's. js/sources.js never had
    that pass -- every browser merge goes through _sameEvent(), which checks
    venues -- so the two layers also disagreed. A true duplicate that only
    pass 1 was catching has two spellings of one venue; the fix for that is
    venue-aliases.json, the same as for pass 2. Pairs it now keeps apart are
    recorded in _DEDUPE_VENUE_SPLITS for the nightly log."""
    _DEDUPE_VENUE_SPLITS.clear()
    by_date = {}
    for r in rows:
        if not r.get("date") or not r.get("name"):
            continue
        norm = _norm_name(r["name"])
        tokens = _title_tokens(norm)
        venue = _venue_tokens(r.get("area"))
        mins = _time_minutes(r.get("time"))
        dup, split_from = False, None
        day = by_date.setdefault(r["date"], [])
        for i, (p_norm, p_tokens, p_venue, p_mins, p_row) in enumerate(day):
            # identical title on the same day at a compatible venue — a
            # duplicate unless the times are far enough apart to be genuinely
            # separate performances (a 2:00 PM matinee and an 8:00 PM show are
            # two different tickets)
            if norm == p_norm and _times_compatible(mins, p_mins):
                if _venues_compatible(venue, p_venue):
                    dup = True
                    break
                split_from = split_from or p_row
            if _same_event(tokens, venue, mins, p_tokens, p_venue, p_mins):
                dup = True
                break
            if _same_named_place(r, p_row):
                dup = True
                break
            if _same_listing(r, p_row) or _same_city_copy(r, p_row):
                dup = True
                # The one exception to first-wins: keep the row that says where.
                if _venueless(p_row.get("area")) and not _venueless(r.get("area")):
                    day[i] = (norm, tokens, venue, mins, r)
                break
        if dup:
            continue
        if split_from is not None:
            _DEDUPE_VENUE_SPLITS.append((split_from, r))
        day.append((norm, tokens, venue, mins, r))
    unique = [entry[4] for day in by_date.values() for entry in day]
    unique.sort(key=lambda r: (r["date"], r["name"]))
    return unique


# ------------------------------------------------------- per-source health
# COLLAPSE_GUARD_RATIO watches the TOTAL, which is too coarse to see one
# source die. On 2026-09-11 all six Prekindle pages 404'd in the same run --
# Granada, Sundown, Kessler, Poor David's, Three Links, Trees, 68 events of
# independent live music -- and the feed still came to 97% of the previous
# night, so nothing went red and the site published without them. An aggregate
# number cannot see a component fail; that is the same blind spot that let a
# lumped "filtered" counter disguise a city-parsing bug in fetch_civicplus().
#
# So each source's yield is recorded and compared against a rolling baseline.
SOURCE_COUNTS_FILE = ROOT / "source-counts.json"

# How many past runs of per-source yields the file keeps. The comparison is
# against the median of these, NOT against the single previous run -- see
# _source_baseline() for the Sunday-morning false alarm that bought this.
SOURCE_HISTORY_RUNS = 14

# A source that HAD events and now has none is unambiguous: a dead key, a
# moved URL, a vendor 404. That is the case worth waking up for.
SOURCE_ZERO_FLOOR = 3
# A partial drop is noisier -- venues really do go quiet -- so it has to be
# both a big proportional fall and a source large enough for that to mean
# something. The floor sits ABOVE the small feeds' weekend peaks on purpose
# (dallasites101 tops out around 11): for them a 50% swing is a normal week,
# not a fault, and the zero rule above is the one that guards them.
SOURCE_DROP_RATIO = 0.5
SOURCE_DROP_MIN = 25

# A yield is a PROXY for health, not a measurement of it. Every check above
# reads one number -- how many rows a source returned -- and that number
# cannot tell "four events are coming up" from "four events because
# twenty-six of thirty pages stopped parsing". A scraper that follows links
# and parses each page can keep returning a plausible count through a site
# redesign that broke every one of them: no exception is raised, no yield
# hits zero, and the only symptom is a number that looks like a quiet week.
# That is how dallasites101 went from ~8 events a night to 0 unnoticed on
# 2026-08-27, and it is the same blind spot as the lumped "filtered" counter
# that disguised the fetch_civicplus city-parsing bug.
#
# So a fetcher that CAN tell the difference reports it here, and
# check_source_health() folds these into the same alarms path as a yield
# collapse -- written to source-counts.json, turned red by `sourcecheck`
# after the commit. Never raised, for the same reason nothing else here is.
_SOURCE_FAULTS = []

# Per-part yields of a multi-feed source, keyed "<source> (<part>)". The
# source's own total stays its own key -- and keeps its history -- because
# the total cannot see one part die: with two ICS feeds, UNT's ~60 events
# kept `ics_feeds` well above zero whatever What's Up Fort Worth did. Each
# part then gets its own baseline in check_source_health(); the total line
# skips them so nothing is counted twice.
_SUB_YIELDS = {}

# Yield keys whose host answered with something that is not the feed (a bot
# challenge page) this run -> how many rows were carried forward for it.
# check_source_health() notes these instead of alarming until the block has
# lasted BLOCKED_ALARM_RUNS runs in a row, and leaves them out of the rolling
# baseline: a refused night says nothing about the feed's normal yield.
# Carrying stops after BLOCKED_CARRY_RUNS, so listings never go stale for
# longer than about two days (two runs a day).
_BLOCKED = {}
BLOCKED_ALARM_RUNS = 3
BLOCKED_CARRY_RUNS = 4


def _blocked_streak(key) -> int:
    """How many runs in a row, ending with the last one, had `key` blocked."""
    n = 0
    for h in reversed(_load_source_history()):
        if key not in (h.get("blocked") or []):
            break
        n += 1
    return n


def _carry_forward(host, lo, hi) -> list:
    """The last published rows whose link is on `host`, still in the window.

    live-events.json is the previous run's output when the fetchers run, so
    this is what the site showed last night, minus anything now past. Rows
    that lost dedupe to another source last night are not there -- correctly,
    since that source still lists them."""
    try:
        rows = json.loads(OUT_FILE.read_text())
    except (OSError, ValueError):
        return []
    return [dict(r) for r in rows
            if urllib.parse.urlsplit(r.get("url") or "").hostname == host
            and lo <= str(r.get("date")) <= hi]

# Some pages always fail to parse -- a cancelled event, a malformed listing.
# It is a fault when most of a run's pages do, over a sample big enough for
# the ratio to mean anything.
SOURCE_UNPARSED_RATIO = 0.5
SOURCE_UNPARSED_MIN = 5


def report_parse_health(name, pages, unparsed, detail="", unit="fetched pages",
                        cause="the page template probably changed"):
    """Record a fetcher's parse-failure RATE as a health fault.

    Deliberately independent of yield: a source can return a normal-looking
    count while silently failing to parse most of what it fetched, and it is
    the ratio -- not the count -- that says a page template changed under us.
    `pages` is how many were fetched, `unparsed` how many yielded nothing for
    a reason that is a fault rather than a filter. An event legitimately
    outside the date window or outside DFW is NOT unparsed; callers must
    count those separately, which is the whole point.

    `unit` names what was counted. Link-following scrapers count pages; a
    feed (CivicPlus, ICS) or a page carrying many events (Prekindle, singles)
    counts its items, because one fetched page there is all-or-nothing and a
    template change shows up as items that stopped parsing.
    """
    if pages < SOURCE_UNPARSED_MIN:
        return                            # too small a sample to mean anything
    if unparsed < pages * SOURCE_UNPARSED_RATIO:
        return
    _SOURCE_FAULTS.append(
        f"{name}: {unparsed} of {pages} {unit} did not parse"
        + (f" ({detail})" if detail else "")
        + f" — {cause}")


def _load_source_history() -> list:
    """Recent runs' per-source yields, oldest first.

    Migrates the pre-2026-09-13 shape -- {date, counts, alarms} and no
    history -- by seeding the list with that one run, so the first build
    after this change still compares against something instead of going
    blind for a fortnight.
    """
    if not SOURCE_COUNTS_FILE.exists():
        return []
    try:
        data = json.loads(SOURCE_COUNTS_FILE.read_text())
    except (OSError, ValueError):
        return []
    history = data.get("history")
    if isinstance(history, list):
        return [h for h in history
                if isinstance(h, dict) and isinstance(h.get("counts"), dict)]
    if isinstance(data.get("counts"), dict):
        return [{"date": data.get("date", ""), "counts": data["counts"]}]
    return []


def _source_baseline(history: list, name: str):
    """(typical yield, samples) for one source across `history`, or (None, 0).

    The LOW MEDIAN of recent runs, deliberately not the previous run. A
    single prior sample is the wrong yardstick for any source whose events
    cluster in time, and it produced a guaranteed weekly false alarm:
    dallasites101 publishes a fixed ~30-item rolling window with no
    pagination, so on Saturday 2026-09-12 seven of its eleven rows were that
    same Saturday's markets and mixers. Sunday morning's run dropped all
    seven as past-dated, yielded 4, and tripped the 50% rule against
    Saturday's peak -- 11 -> 4, red job, nothing wrong. The feed had not
    changed shape, the parser had not broken, and no error was logged;
    Saturday was simply the high-water mark that every Sunday is measured
    against. Any week would do it again.

    A median over both busy and quiet days has no such peak to anchor on.
    It also fixes the opposite failure, which the previous-run comparison
    had silently: a source that went dark alarmed exactly once, because the
    next run read the 0 it had just written as its own baseline and
    `was >= SOURCE_ZERO_FLOOR` went false. The alarm switched itself off
    while the source stayed dark -- the worst possible behaviour for a check
    whose entire job is visibility. A median keeps reading the healthy days
    and keeps the job red until the source really comes back.

    The low median rather than the mean, so the baseline is always a yield
    this source actually produced and one bumper night cannot raise the bar.
    """
    seen = [h["counts"][name] for h in history
            if isinstance(h["counts"].get(name), int)]
    if not seen:
        return None, 0
    return statistics.median_low(seen), len(seen)


def check_source_health(counts: dict, faults=None, blocked=None) -> list:
    """Compare this run's per-source yields with a rolling baseline, record
    both, and return the alarms.

    `faults` are parse-health problems already reported by the fetchers (see
    report_parse_health); they alarm on their own, independently of yield,
    and default to whatever this run collected. Passing them explicitly is
    for tests.

    Writes rather than raises. A source going dark must not cost the site its
    nightly refresh -- /tonight/ serving yesterday is worse than a feed that
    is briefly short one venue class. The workflow runs `sourcecheck` AFTER
    the commit to turn the job red, so the failure is loud without being
    destructive. Same split, and the same reasoning, as the IndexNow step.
    """
    history = _load_source_history()

    # Parse faults first: they name a specific broken thing, where a yield
    # alarm only says a number moved.
    alarms = list(_SOURCE_FAULTS if faults is None else faults)
    blocked = _BLOCKED if blocked is None else blocked
    for name, now in sorted(counts.items()):
        if name in blocked:
            streak = _blocked_streak(name) + 1
            msg = (f"{name}: host returned no calendar {streak} run(s) in a row "
                   f"(a bot-challenge page, not the feed); carried forward "
                   f"{blocked[name]} rows")
            if streak >= BLOCKED_ALARM_RUNS:
                alarms.append(msg + " -- persistent; ask the host to allowlist us")
            else:
                print(f"SOURCE NOTE: {msg}", file=sys.stderr)
            continue
        base, runs = _source_baseline(history, name)
        if base is None:
            continue                      # first run, or a newly added source
        if base >= SOURCE_ZERO_FLOOR and now == 0:
            alarms.append(f"{name}: {base} -> 0 (source produced nothing; "
                          f"baseline over {runs} run(s))")
        elif base >= SOURCE_DROP_MIN and now < base * SOURCE_DROP_RATIO:
            alarms.append(f"{name}: {base} -> {now} "
                          f"(below {SOURCE_DROP_RATIO:.0%} of its "
                          f"{runs}-run baseline)")

    today = _now().strftime("%Y-%m-%d")
    # A blocked key's 0 is left out of the history entry's counts so it never
    # enters the baseline; "blocked" is what _blocked_streak() reads.
    entry = {"date": today, "counts": {k: v for k, v in counts.items() if k not in blocked}}
    if blocked:
        entry["blocked"] = sorted(blocked)
    SOURCE_COUNTS_FILE.write_text(json.dumps(
        {"date": today, "counts": counts, "alarms": alarms,
         **({"blocked": dict(blocked)} if blocked else {}),
         "history": (history + [entry])[-SOURCE_HISTORY_RUNS:]}, indent=1) + "\n")

    total = sum(v for k, v in counts.items() if " (" not in k)   # parts are in their source
    print("source yields: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
          + f" (total {total})")
    for a in alarms:
        print(f"SOURCE ALARM: {a}", file=sys.stderr)
    return alarms


def cmd_sourcecheck(_argv) -> int:
    """`fetch_events.py sourcecheck` -- run AFTER the commit step.

    Reads what main() recorded and fails the job if a source went dark. Kept
    out of main() deliberately: a non-zero exit there would skip the commit
    and the site would not refresh at all, which is the opposite of what this
    is for.
    """
    if not SOURCE_COUNTS_FILE.exists():
        print("sourcecheck: no source-counts.json; nothing to check")
        return 0
    try:
        data = json.loads(SOURCE_COUNTS_FILE.read_text())
    except (OSError, ValueError) as exc:
        print(f"sourcecheck: unreadable ({exc})", file=sys.stderr)
        return 1
    alarms = data.get("alarms") or []
    if not alarms:
        print(f"sourcecheck: all {len(data.get('counts', {}))} sources healthy")
        return 0
    for a in alarms:
        print(f"SOURCE ALARM: {a}", file=sys.stderr)
    print(f"\n{len(alarms)} source(s) degraded. The site DID refresh -- this is "
          f"a visibility failure, not a broken build. Check the source's URL "
          f"and whether it rate-limited before changing any code; the 2026-09-11 "
          f"Prekindle 404s cleared on their own.", file=sys.stderr)
    return 1


# ------------------------------------------------------------------------ main
# If a source silently breaks (bad key, schema change, vendor outage), the
# fetchers above already degrade gracefully — they catch the error and return
# [], same as an intentionally-unconfigured source. main() couldn't tell "TM
# had zero events tonight" apart from "TM's key just died", and would happily
# overwrite live-events.json with whatever survived, commit it, push it, and
# exit 0. The site would quietly go from ~500 events to ~30 with no failed
# build to flag it. A run is only allowed to shrink the catalog by this much;
# past that it almost certainly means a source broke, not that DFW went quiet.
COLLAPSE_GUARD_RATIO = 0.5


def prune_eventbrite(start) -> None:
    """Drop already-finished events from eventbrite.json.

    Eventbrite answers 405 to datacenter IPs, so this file is refreshed by hand
    (scripts/fetch_eventbrite_local.py) and never in CI — which means when the
    refresh doesn't happen, nothing ages it out. On 2026-08-27 all 168 rows had
    expired (the newest was 2026-08-22, five weeks after the last refresh), and
    every visitor was still downloading ~30 KB gzipped of them on every page
    view to render exactly nothing.

    Pruning needs no network, so the nightly run can do it even though the
    refresh can't. An empty file is the honest end state — it costs a visitor
    almost nothing and says plainly that the source needs a refresh.
    """
    try:
        rows = json.loads(EVENTBRITE_FILE.read_text())
    except (OSError, ValueError):
        return                      # missing or hand-mangled: leave it alone
    if not isinstance(rows, list):
        return
    today = start.strftime("%Y-%m-%d")
    keep = [r for r in rows if (r.get("date") or "") >= today]
    if len(keep) == len(rows):
        return
    EVENTBRITE_FILE.write_text(json.dumps(keep, indent=1, ensure_ascii=False) + "\n")
    print(f"pruned {len(rows) - len(keep)} past events from eventbrite.json "
          f"({len(keep)} upcoming left)"
          + ("  <- EMPTY: re-run scripts/fetch_eventbrite_local.py to refresh it"
             if not keep else ""))


def _curated_cost(v):
    """Mirror of _fromRows() in js/sources.js: "" and null mean unknown,
    anything else is a number. One deliberate divergence: a non-numeric
    string ("call us") is NaN to the browser's Number() and None here, since
    NaN would only render as "$NaN" and serialise as invalid JSON."""
    if v is None or v == "":
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return int(n) if n.is_integer() else n


def load_curated(start, end) -> list:
    """events.json rows inside the build window, shaped like fetched rows.

    Until 2026-10-10 nothing in this file read events.json at all. The
    browser loads it as its own source, so a submitted event appeared on the
    homepage -- but /tonight/, /this-weekend/, /free-events/, the district,
    city and venue pages, feed.xml and every calendar.ics are built here from
    the fetched rows only, so every /submit/ event was missing from all of
    them. That is the part of the site a crawler and a calendar subscriber
    actually see, and the part a submitter was being emailed was "live".

    These rows go to the PAGE WRITERS only, never into live-events.json: the
    browser already loads events.json directly, and writing them into both
    would hand every visitor the same rows twice for dedupe to clean up.

    Field aliases mirror _fromRows() in js/sources.js (category/cat,
    description/desc, date/dateISO) so a row the homepage accepts is a row the
    hub pages accept. No is_dfw_city() gate: these were vetted by a person,
    which is the whole difference from a feed.

    A hand-edited file is exactly where typos land, so damage is contained
    the same way main() contains a malformed fetched row: a bad row is
    dropped loudly, and an unparseable FILE becomes a source fault --
    `sourcecheck` turns the job red after the commit. That is the right
    severity: sources.js cannot parse it either, so every curated event has
    also just vanished from the homepage.
    """
    if not CURATED_FILE.exists():
        return []
    try:
        raw = json.loads(CURATED_FILE.read_text())
        if not isinstance(raw, list):
            raise ValueError("top level is not a list")
    except (OSError, ValueError) as exc:
        _SOURCE_FAULTS.append(f"events.json: unreadable ({exc}) -- every "
                              f"curated event is missing from the site")
        print(f"curated: events.json unreadable: {exc}", file=sys.stderr)
        return []

    lo, hi = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    out = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        date = str(r.get("date") or r.get("dateISO") or "")
        if not r.get("name") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            print(f"DROPPED curated row {r.get('name')!r}: "
                  f"missing name or malformed date {date!r}", file=sys.stderr)
            continue
        if not (lo <= date <= hi):
            continue
        out.append(row(
            r["name"],
            str(r.get("category") or r.get("cat") or "festival").lower(),
            r.get("area"), date, r.get("time"),
            _curated_cost(r.get("cost")),
            r.get("description") or r.get("desc"),
            r.get("url"), r.get("image"), r.get("organizer"),
        ))
        out[-1]["_exact"] = True      # a person typed the price; see _price_text()
    print(f"curated (events.json): {len(out)} of {len(raw)} rows in the "
          f"{lo}..{hi} window")
    return out


_OWN_DATE = re.compile(r"\s+(\d{1,2})/(\d{1,2})(?:/\d{2,4})?(?:\s+matinee)?$", re.I)


def _undated_title(name: str, date: str) -> str:
    """`name` without a trailing "12/21" (or "1/10 Matinee") that repeats
    `date`. Any other number at the end is part of the title and stays."""
    m = _OWN_DATE.search(name or "")
    if m and (date or "")[5:] == f"{int(m.group(1)):02d}-{int(m.group(2)):02d}":
        return name[:m.start()].rstrip(" -–:") or name
    return name


def rename_split_shows(rows):
    """Give one show one title. `title_aliases` in feeds.json: Ticketmaster
    lists Bass Hall's Nutcracker under two names, half the performances each,
    and Cosm prefixes its afternoon showings "Matinee:". A row's own date is
    dropped from the end of its title too: "Legacy of the Longhorn 12/21" got
    a page per performance. Runs before dedupe."""
    try:
        aliases = json.loads(FEEDS_FILE.read_text()).get("title_aliases") or []
    except (OSError, ValueError):
        aliases = []
    n = 0
    for r in rows:
        undated = _undated_title(r["name"], r.get("date"))
        n += undated != r["name"]
        r["name"] = undated
        area = (r.get("area") or "").lower()
        for a in aliases:
            if a["area"].lower() not in area:
                continue
            name, pre = r["name"], a.get("strip_prefix")
            if pre and name.startswith(pre):
                r["name"] = name[len(pre):]
            elif a.get("from") == name:
                r["name"] = a["to"]
            n += r["name"] != name
    print(f"listings: retitled {n} rows of split shows")
    return rows


def drop_misfiled(rows):
    """Drop a marketplace row that names the wrong room, and blocked listings.

    Both are data in feeds.json. `venue_mixups`: a source files some of one
    club's shows under another club. A row is dropped only when the right club
    has a row on the same date, at the same minute, sharing a title word --
    the same minute alone would drop a real show that happens to start with
    an unrelated one. `blocked_listings`: titles a source keeps publishing
    after the show is over, or, with `date` / `area` / `time`, one wrong row
    on one night."""
    try:
        cfg = json.loads(FEEDS_FILE.read_text())
    except (OSError, ValueError):
        return rows
    words = lambda r: {t for t in _norm_name(r["name"]).split()
                       if t not in _STOP and len(t) > 2}
    key = lambda r: (r["date"], _time_minutes(r.get("time")))
    blocked = cfg.get("blocked_listings") or []

    def is_blocked(r, b):
        return (b["title"].lower() in r["name"].lower()
                and b.get("date", r["date"]) == r["date"]
                and b.get("area", "").lower() in (r.get("area") or "").lower()
                and b.get("time", r.get("time")) == r.get("time"))
    out = []
    for r in rows:
        if any(is_blocked(r, b) for b in blocked):
            continue
        area = (r.get("area") or "").lower()
        twin = None
        for m in cfg.get("venue_mixups") or []:
            if (m["host"] in (r.get("url") or "") and area.startswith(m["listed_as"].lower())
                    and key(r)[1] is not None):
                twin = next((o for o in rows if o is not r
                             and (o.get("area") or "").lower().startswith(m["really"].lower())
                             and key(o) == key(r) and words(o) & words(r)), None)
                if twin:
                    print(f"  wrong venue: {r['date']} {r['name'][:50]!r} is at {m['really']}")
                    break
        if not twin:
            out.append(r)
    print(f"listings: dropped {len(rows) - len(out)} misfiled or blocked rows")
    return out


# City calendars post weekly programs on a repeating schedule and don't pull
# them for holidays, so Christmas Day listed library story times.
_CLOSED_DAYS = {"12-25", "01-01"}
_HOLIDAY_DATES = {"12-24", "12-25", "12-31", "01-01"}
_HOLIDAY_TITLE = re.compile(
    r"\b(?:christmas|xmas|holiday|santa|lights|new year|nye|first day|polar|"
    r"hanukkah|chanukah|kwanzaa)", re.I)
_HOLIDAY_NAME_ONLY = re.compile(
    r"^(?:christmas(?: eve| day)?|new year['\u2019]?s?(?: eve| day)?)"
    r"(?:\s*[-\u2013(]?\s*(?:city )?(?:holiday|observed)\)?)*$", re.I)


def holiday_rules(rows):
    """What a holiday does to a day's listings.

    From a city calendar: a row that is only the holiday's name is dropped, and
    on Christmas Day and New Year's Day so is any program whose title says
    nothing about the holiday. From any source: a listing that repeats on four
    or more dates is a schedule, not a promise, so on the four holiday dates it
    gets `checkHours`, which the site shows as "check hours before you go"."""
    civic = _city_calendar_hosts()
    key = lambda r: (r["name"].strip().lower(), r.get("area") or "")
    dates = {}
    for r in rows:
        dates.setdefault(key(r), set()).add(r["date"])
    out = []
    for r in rows:
        org = r.get("organizer") or {}
        host = urllib.parse.urlparse(org.get("url") or r.get("url") or "").netloc
        city_row = (str(org.get("name") or "").startswith("City of ")
                    or host.removeprefix("www.") in civic)
        day, name = r["date"][5:], r["name"].strip()
        if city_row and _HOLIDAY_NAME_ONLY.match(name):
            continue
        if city_row and day in _CLOSED_DAYS and not _HOLIDAY_TITLE.search(name):
            continue
        if day in _HOLIDAY_DATES and len(dates[key(r)]) >= 4:
            r["checkHours"] = True
        out.append(r)
    return out


_SEASON_MONTHS = {"spring": (2, 3, 4, 5, 6), "summer": (5, 6, 7, 8, 9),
                  "fall": (8, 9, 10, 11), "autumn": (8, 9, 10, 11)}


_MONTH_NUMBERS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), 1)}


def season_warnings(rows):
    """Titles whose own description says "this summer" on a date that isn't, or
    "through September" on a date in the months after September.
    Printed for a person to check and add to `blocked_listings`; never dropped
    automatically, because copy goes stale on events that are still on."""
    out = {}
    for r in rows:
        for m in re.finditer(r"\bthis (spring|summer|fall|autumn)\b",
                             r.get("description") or "", re.I):
            season = m.group(1).lower()
            if int(r["date"][5:7]) not in _SEASON_MONTHS[season]:
                out.setdefault(r["name"], season)
        for m in re.finditer(
                r"\b(?:through|thru|until) (?:the end of )?(%s)\b" % "|".join(_MONTH_NUMBERS),
                r.get("description") or "", re.I):
            month = m.group(1).lower()
            # One to five months behind the listing's date. Further back than
            # that reads as next year: "through January", said in December.
            if 1 <= (int(r["date"][5:7]) - _MONTH_NUMBERS[month]) % 12 <= 5:
                out.setdefault(r["name"], "through " + month)
    return out


def main():
    now = _now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=DAYS_AHEAD)

    # Order matters: the dedupe below keeps the FIRST occurrence, so richer
    # sources go first. Seated is last — it carries no price, so it should only
    # contribute shows the ticketing APIs don't already have.
    # Eventbrite is deliberately absent: it answers 405 to datacenter IPs, so it
    # is refreshed by hand via scripts/fetch_eventbrite_local.py into
    # eventbrite.json, which the site loads as a separate source.
    # Do214 sits after the primaries and before Seated: it is an aggregator, so
    # when it carries the same show as Ticketmaster we want TM's row (direct
    # ticket link, firmer price) to win dedupe. Its value is the small-venue
    # and food/arts inventory the ticketing APIs never list at all.
    # Dallasites101 sits alongside Do214: it's a small-yield lifestyle-blog
    # source (~8 events at a time) that sometimes carries a real ticket link
    # and price, so it deserves the same "before Seated" priority.
    # fetch_singles_pages sits with Prekindle: same "scrape the listing page's
    # own JSON-LD, no API key" shape and the same firm price.
    # fetch_club_pages sits with them: a club's own listing, no key. Its
    # per-club yields are recorded too, like Prekindle's per-venue ones.
    # fetch_civicplus sits with fetch_ics_feeds: both are calendars published
    # by the organisation that runs the events, so neither is second-hand. It
    # is placed after the ticketing APIs for the usual reason -- when the same
    # show appears in both, Ticketmaster's row (direct ticket link, firmer
    # price) should win dedupe. In practice these collide almost never: a
    # library story time is not for sale anywhere.
    # An ordered list rather than one concatenation, so each source's yield can
    # be counted without changing the ORDER, which dedupe depends on.
    sources = [
        ("ticketmaster", fetch_ticketmaster(start, end)),
        ("seatgeek", fetch_seatgeek(start, end)),
        ("tribe_rest", fetch_tribe_rest(start, end)),
        ("ics_feeds", fetch_ics_feeds(start, end)),
        ("civicplus", fetch_civicplus(start, end)),
        ("prekindle", fetch_prekindle(start, end)),
        ("singles_pages", fetch_singles_pages(start, end)),
        ("club_pages", fetch_club_pages(start, end)),
        ("do214", fetch_do214(start, end)),
        ("dallasites101", fetch_dallasites101(start, end)),
        ("seated", fetch_seated(start, end)),
    ]
    # Counts first: health tracking sees what each fetcher PRODUCED, before
    # _prefer_rest() drops the stale carried-forward ICS rows a fresh REST
    # fetch supersedes. tribe_rest runs BEFORE ics_feeds so its richer rows
    # (image, price, full address) win dedupe against the ICS twins.
    source_counts = {name: len(got) for name, got in sources}
    rows = [r for _name, got in _prefer_rest(sources) for r in got]
    source_counts.update(_SUB_YIELDS)
    rows += _D101_EXTRA
    print(f"dallasites101: {len(_D101_EXTRA)} more rows for the later days of runs")

    # Every page writer, the feeds and calendar.ics parse `date` strictly; one
    # malformed row from one minor source crashed the whole build on
    # 2026-10-02 and left the site stale. Drop it loudly instead.
    bad = [r for r in rows if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("date")))]
    if bad:
        for r in bad:
            print(f"DROPPED malformed date {r.get('date')!r}: {r.get('name')}", file=sys.stderr)
        rows = [r for r in rows if r not in bad]

    rows = drop_misfiled(rows)
    rows = rename_split_shows(rows)
    unique = dedupe(rows)
    for title, season in season_warnings(unique).items():
        print(f"SEASON CHECK: {title[:70]!r} says 'this {season}' but is listed out of season")
    if _DEDUPE_VENUE_SPLITS:
        print(f"dedupe: {len(_DEDUPE_VENUE_SPLITS)} same-title pair(s) kept apart by venue "
              "(a true duplicate here means a venue alias is missing):")
        for a, b in _DEDUPE_VENUE_SPLITS:
            print(f"  {a['date']} {a['name'][:50]!r}: {a.get('area')!r} | {b.get('area')!r}")
    print(f"home teams: tagged {tag_home_teams(unique)} games")
    before = len(unique)
    unique = [r for r in unique if not is_not_event(r)]
    print(f"listings: dropped {before - len(unique)} parking, suite and closure rows")
    before = len(unique)
    unique = holiday_rules(unique)
    print(f"listings: dropped {before - len(unique)} city programs on holidays, "
          f"{sum(1 for r in unique if r.get('checkHours'))} rows marked check hours")
    refiled = 0
    for r in unique:
        cat = refile_category(r)
        refiled += cat != r["category"]
        r["category"] = cat
    print(f"categories: re-filed {refiled} rows")
    freed = placed = 0
    for r in unique:
        if r.get("cost") is None and says_free(r):
            r["cost"] = 0
            freed += 1
        place = place_from_description(r)
        if place:
            r["place"] = place
            placed += 1
    print(f"listings: {freed} marked free from their description, {placed} given a venue")

    previous_count = None
    if OUT_FILE.exists():
        try:
            previous_count = len(json.loads(OUT_FILE.read_text()))
        except (OSError, ValueError):
            previous_count = None   # unreadable old file can't gate anything

    if previous_count and len(unique) < previous_count * COLLAPSE_GUARD_RATIO:
        print(
            f"REFUSING TO WRITE: {len(unique)} events is less than "
            f"{COLLAPSE_GUARD_RATIO:.0%} of the previous {previous_count}. "
            f"This almost always means a source broke (dead API key, schema "
            f"change, vendor outage), not that DFW genuinely went quiet. "
            f"live-events.json, press.json and the hub pages are left "
            f"untouched — investigate the per-source counts printed above.",
            file=sys.stderr,
        )
        sys.exit(1)

    OUT_FILE.write_text(json.dumps(unique, indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {len(unique)} events -> {OUT_FILE.name}")

    # Before check_source_health(), which reads _SOURCE_FAULTS: an unreadable
    # events.json has to land in this run's alarms, not next run's.
    # Deliberately AFTER live-events.json is written -- see load_curated().
    curated = load_curated(start, end)

    # After the write, so a source alarm never costs the site its refresh --
    # the run still publishes, and `sourcecheck` turns the job red afterwards.
    check_source_health(source_counts)

    PRESS_FILE.write_text(json.dumps(fetch_press(), indent=1, ensure_ascii=False) + "\n")
    prune_eventbrite(start)
    # Curated FIRST: dedupe() keeps the first occurrence, and loadLiveEvents()
    # in js/sources.js loads events.json before live-events.json, so the
    # homepage keeps the curated row of any pair. The hub pages have to keep
    # the same one or the two layers disagree on which title, time and link
    # an event has -- and the ?e= deep link emailed to the submitter is built
    # from exactly those fields.
    write_hubs(dedupe(curated + unique))


if __name__ == "__main__":
    # One extra mode, kept off main()'s path entirely: `indexnow` runs in its
    # own workflow step after the push, submits nothing itself and fetches no
    # feeds. main() stays the no-argument nightly build it has always been.
    if len(sys.argv) > 1 and sys.argv[1] == "indexnow":
        sys.exit(cmd_indexnow(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "sourcecheck":
        sys.exit(cmd_sourcecheck(sys.argv[2:]))
    main()
