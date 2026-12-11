#!/usr/bin/env python3
"""Posts one pick-list a day, "Tonight in DFW", to the Facebook Page and the
linked Instagram Business account. The "morning" and "midday" slots still
work from a manual dispatch. Driven by
.github/workflows/social-post.yml.

Deliberately a SEPARATE script and a separate workflow from fetch_events.py:
a Meta outage, an expired token or a rate limit must never be able to block
the nightly event refresh, and a collapsed feed must never post garbage. This
one only ever READS live-events.json.

    python scripts/social_post.py check                        credentials + linkage
    python scripts/social_post.py build  --slot S --plan P     pick, render, write P
    python scripts/social_post.py publish --slot S --plan P    post it, log it

`--slot` is one of SLOT_ORDER ("morning", "midday", "afternoon") and is required on build
and publish -- see SLOTS below for what distinguishes them.

build and publish are split because Instagram cannot be handed image bytes.
Its Content Publishing API takes an `image_url` that Meta's servers fetch
themselves, so every image has to be committed and live on GitHub Pages
BEFORE the container call. The workflow therefore runs build -> git push ->
publish, and publish blocks on each URL actually going live (_wait_for_pages).

Facebook has no such constraint -- /{page-id}/photos accepts a multipart
upload -- so the Facebook post never depends on Pages having deployed. It is
posted first, for that reason.

THE TWO PLATFORMS GET DIFFERENT MEDIA. Facebook gets one dense card (all
three picks, render_card()) -- its caption already carries the full text and
there's no algorithmic reward there for a format change.

Instagram gets whatever IG_FORMAT names. Since 2026-09-10 that is a REEL: the
same cover-plus-one-slide-per-pick sequence the carousel used, drawn at 9:16
and muxed into a short .mp4 (render_reel()), posted via post_instagram_reel().
A carousel beats a single image, which is why the 2026-09-05 switch happened,
but both are FEED posts and reach mostly people who already follow the
account; a Reel is the only native format Instagram pushes to people who do
not. IG_FORMAT = "carousel" restores the previous behaviour exactly.

Both formats need the same commit-then-publish ordering, because Meta fetches
a video_url exactly the way it fetches an image_url. The reel commits ONE file
a day where the carousel committed four, which matters in a public repo whose
history keeps every card forever.

ENVIRONMENT (both from repo secrets, never from a file in this repo):
    META_SYSTEM_USER_TOKEN   Business system-user token. Long-lived by
                             default, unlike the 60-day Page token you get
                             from the Graph Explorer.
    META_PAGE_ID             Numeric Facebook Page id.
The Instagram user id is NOT configured: it is read from the Page node at
runtime (`instagram_business_account`), which means one less secret to rotate
and a preflight that can tell "not linked" from "wrong id".

RATE LIMITS, checked against Meta's docs on 2026-08-28: Instagram allows 100
API-published posts per rolling 24 hours, queryable at
/{ig-id}/content_publishing_limit, which `check` prints. Three slots a day is
nowhere near that.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Reusing the aggregator rather than re-deriving its slug rules. CLAUDE.md's
# "two-layer mirrors" section is about logic that already exists twice and has
# drifted; a THIRD copy of district/venue resolution is exactly the failure it
# describes. fetch_events.py is import-safe -- its work is behind a
# __main__ guard -- and none of the names used here touch the network or the
# API keys this machine does not have.
import fetch_events as F                                     # noqa: E402
import social_card                                           # noqa: E402

ROOT = F.ROOT
SITE = F.SITE
GRAPH = "https://graph.facebook.com/v26.0"      # latest as of 2026-07-29

CARD_DIR = ROOT / "social" / "cards"
POSTED_FILE = ROOT / "social" / "posted.json"

# Cards are committed so Pages can serve them, so they accumulate in the
# working tree forever. Two months is well past any window in which a link
# still matters, and Instagram copies the image onto its own CDN at publish
# time -- pruning a card does not blank out a live post.
KEEP_DAYS = 60
PICKS = 3
WEEKEND_PICKS = 5        # a carousel has the room a one-image card does not

# One scheduled post a day ("afternoon"); the others are manual-only. Each has
# its own card headline. Same-day
# de-duplication (already_posted_today(), recent_venues()) excludes every
# OTHER slot already logged today, not just the ones earlier in this tuple:
# GitHub runs them out of order often enough (a late catch-up landing after
# the next slot's primary) that slot order is not run order -- see
# _entries_before(). The actual times live in social-post.yml's cron, not
# here, so there is exactly one place that can drift out of sync with
# reality instead of two.
# "weekend" is not one of the day's posts but a weekly extra, Thursdays: Saturday
# and Sunday's best, as a carousel. See _weekend_dates() and WEEKEND_PICKS.
SLOTS = {"morning": "DFW Today", "midday": "DFW This Afternoon",
         "afternoon": "Tonight in DFW", "weekend": "This Weekend in DFW",
         "week": "The Week Ahead in DFW", "free": "Free This Weekend in DFW"}
# Slots that list several days, always as a carousel, one slide a pick. The
# Sunday one, "week", is Monday to Friday, one pick a day: the weekend has its
# own post on Thursday. It looks ahead rather than back because the feed holds
# no attendance or outcomes, so a recap of what happened would be invented.
# "free" is the weekend's cost-0 events, posted Fridays. Free things to do is
# the one topic people reliably search for and send to each other, and
# /free-events/ is the site's most-shown page. A weekend with fewer than
# FREE_MIN of them posts nothing: a "free this weekend" list of one is thin.
MULTI_SLOTS = ("weekend", "week", "free")
FREE_MIN = 3
SLOT_ORDER = tuple(SLOTS)

# What Instagram gets. "split" alternates by week, as a two-week test started
# 2026-12-12: a still-text Reel had 0-12 views on a 4-follower account, and a
# carousel is the format people save. Compare saves and shares per post in
# Instagram Insights, then set this to "reel" or "carousel" to settle it.
# Each logged post records its format in social/posted.json.
#
# Never both in one slot. The reel and the carousel would be the same three
# picks posted twice within a minute of each other.
IG_FORMAT = "split"
SPLIT_START = "2026-12-12"      # first day of the first block (a carousel)
SPLIT_DAYS = 7                  # block length; carousel, reel, carousel, ...


def ig_format_for(today: str) -> str:
    """The Instagram format for a date: IG_FORMAT, or under "split" a
    carousel in the first SPLIT_DAYS from SPLIT_START, a reel in the next, and
    so on. A date before the start gets the reel, the previous behaviour."""
    if IG_FORMAT != "split":
        return IG_FORMAT
    days = (datetime.strptime(today, "%Y-%m-%d")
            - datetime.strptime(SPLIT_START, "%Y-%m-%d")).days
    if days < 0:
        return "reel"
    return "carousel" if (days // SPLIT_DAYS) % 2 == 0 else "reel"


# ------------------------------------------------------------ graph client
class GraphError(RuntimeError):
    """A Graph API error with Meta's own message, which urllib buries in the
    response body instead of the exception."""


def _graph(path: str, token: str, params: dict | None = None,
           post: bool = False, files: dict | None = None):
    params = dict(params or {})
    params["access_token"] = token
    url = f"{GRAPH}/{path.lstrip('/')}"
    data = headers = None
    if files:
        data, headers = _multipart(params, files)
    elif post:
        data = urllib.parse.urlencode(params).encode()
    else:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method="POST" if (post or files) else "GET")
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        try:
            err = json.loads(body)["error"]
            detail = (f"{err.get('type')} code={err.get('code')}"
                      f"/{err.get('error_subcode')}: {err.get('message')}")
        except (ValueError, KeyError):
            detail = body[:500]
        raise GraphError(f"{exc.code} on {path} -- {detail}") from None


def _multipart(fields: dict, files: dict) -> tuple[bytes, dict]:
    """Hand-rolled multipart/form-data so Facebook can take the card as bytes.

    stdlib has no multipart encoder and this repo does not add a dependency
    for 20 lines. Uploading bytes is what lets the Facebook post go out even
    when GitHub Pages has not deployed the card yet.
    """
    boundary = uuid.uuid4().hex
    out = bytearray()
    for key, value in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="{key}"\r\n\r\n{value}\r\n').encode()
    for key, path in files.items():
        path = Path(path)
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        out += (f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="{key}"; filename="{path.name}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n").encode()
        out += path.read_bytes() + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), {"Content-Type": f"multipart/form-data; boundary={boundary}",
                        "Content-Length": str(len(out))}


def _node_kind(token: str, node_id: str) -> str | None:
    """What kind of Graph object is this id? `metadata=1` names the type.

    Used only to turn a confusing failure into an actionable one -- see
    _accounts(). Returns None rather than raising: this runs while already
    handling an error, and a second failure here must not replace the first.
    """
    try:
        meta = _graph(node_id, token, {"metadata": "1", "fields": "id"})
        return (meta.get("metadata") or {}).get("type")
    except GraphError:
        return None


_NO_TOKEN_FIELD = "nonexisting field (access_token)"

# Scopes needed to read a Page token off the Page node and then publish.
# pages_show_list is deliberately NOT here: the 2026-08-28 run listed
# /me/accounts and got a Page token back without it, so demanding it would send
# someone off to regenerate a token that was already fine.
_NEEDED_SCOPES = ("pages_manage_posts", "pages_read_engagement",
                  "instagram_basic", "instagram_content_publish")


def _diagnose(token: str, page_id: str, exc: Exception) -> str:
    """Report what the token can actually see, instead of guessing.

    Graph returns the same "(#100) nonexisting field (access_token)" for a
    wrong id, an unassigned Page and a token missing scopes, and guessing
    between them cost two round trips through the Meta UI. So this asks three
    questions whose answers separate every case, and prints all of them:
    what the id is, what Pages the token can list, and what scopes it carries.

    Note the ids below come back masked as *** in Actions logs when they equal
    the META_PAGE_ID secret -- which is itself the answer to "is the secret the
    same id as the Page the token can see?".
    """
    lines = [f"could not read a Page access token. Raw Graph error: {exc}", ""]

    kind = _node_kind(token, page_id)
    lines.append(f"  META_PAGE_ID resolves to  : {kind or 'UNREADABLE (the token '
                 'cannot see this object at all)'}")

    try:
        pages = _graph("me/accounts", token, {"fields": "id,name,access_token"})
        rows = pages.get("data") or []
        if rows:
            lines.append("  Pages this token can use  :")
            for pg in rows:
                lines.append(f"      {pg.get('id')}  {pg.get('name')}  "
                             f"token={'yes' if pg.get('access_token') else 'NO'}")
        else:
            lines.append("  Pages this token can use  : NONE")
    except GraphError as probe:
        lines.append(f"  Pages this token can use  : listing failed -- {probe}")

    try:
        debug = _graph("debug_token", token, {"input_token": token}).get("data", {})
        scopes = set(debug.get("scopes") or [])
        lines.append(f"  token type                : {debug.get('type')}")
        lines.append(f"  scopes granted            : {', '.join(sorted(scopes)) or 'NONE'}")
        missing = [s for s in _NEEDED_SCOPES if s not in scopes]
        if missing:
            lines.append(f"  MISSING SCOPES            : {', '.join(missing)}")
    except GraphError as probe:
        lines.append(f"  token debug               : failed -- {probe}")

    lines += ["", "  Read it like this:",
              "   * Pages listed as NONE, or the Page missing from the list -> the",
              "     system user does not have the Page. Business settings > Users >",
              "     System users > social-poster > Add assets > Pages.",
              "   * Page listed but token=NO, or scopes missing -> regenerate the",
              "     token with every scope above ticked. Scopes are fixed when the",
              "     token is made; assigning assets afterwards does not add them.",
              "   * META_PAGE_ID resolving to something other than 'page' -> the",
              "     secret holds the wrong id (the App ID is the usual mix-up)."]
    return "\n".join(lines)


def _accounts(token: str, page_id: str) -> dict:
    """Resolve the Page token and the linked Instagram account in one call.

    `instagram_business_account` is ABSENT, not null, when the Instagram
    account is a personal one or is not linked to this Page. That is the one
    failure no code can fix -- the conversion is a manual step in the Meta
    UI -- so it gets its own message rather than a KeyError.
    """
    try:
        node = _graph(page_id, token,
                      {"fields": "name,access_token,instagram_business_account{id,username}"})
    except GraphError as exc:
        # Graph answers "(#100) Tried accessing nonexisting field
        # (access_token)" for BOTH of the plausible setup mistakes, and the
        # message names neither. Ask what the id actually points at, which
        # separates them definitively.
        if _NO_TOKEN_FIELD not in str(exc):
            raise
        raise GraphError(_diagnose(token, page_id, exc)) from None

    if not node.get("access_token"):
        raise GraphError(
            f"Page {page_id} returned no access_token. The system user is "
            f"probably not assigned to this Page: Business Settings > Users > "
            f"System Users > Assign Assets > Pages, with the 'Manage Page' / "
            f"content task ticked.")
    ig = node.get("instagram_business_account")
    if not ig:
        raise GraphError(
            f"Page '{node.get('name')}' has no instagram_business_account. The "
            f"Instagram account is still a personal account, or is not linked "
            f"to this Page. Both are manual fixes in the Meta UI and cannot be "
            f"done over the API: convert the account to Business/Creator in "
            f"the Instagram app (Settings > Account type and tools), then link "
            f"it to the Page in Meta Business Suite > Settings > Accounts > "
            f"Instagram accounts.")
    return {"page_name": node.get("name"), "page_token": node["access_token"],
            "ig_id": ig["id"], "ig_username": ig.get("username")}


# --------------------------------------------------------------- selecting
_TICKETED_HINT = ("ticketmaster", "seatgeek", "ticketweb", "prekindle",
                  "axs.com", "etix", "eventbrite")

# The card's category chips read "Live Music", not "music". Taken from the
# submit form's own list rather than retyped, so the four places that name a
# category -- js/data.js CATEGORIES, /submit/, the modal, and this -- cannot
# drift into three different spellings of "Arts & Museums".
CATEGORY_LABEL = dict(F._SUBMIT_CATEGORIES)


# Ticketing feeds file stand-up under "arts" or "festival", so a comedian went
# out tagged FESTIVALS. The site already has a matcher for this, the one behind
# /things-to-do/comedy/. With no such topic it matches nothing.
_IS_COMEDY = F._topic_matcher(
    next((t for t in F._TOPICS if t["slug"] == "comedy"), {}))


def _kind(ev: dict) -> str:
    """The category as a post should name it."""
    return "comedy" if _IS_COMEDY(ev) else ev["category"]


def _today() -> str:
    """The same "today" write_hubs() uses -- UTC, not America/Chicago.

    They must agree or the post advertises picks that /tonight/ does not list.
    UTC and Dallas share a calendar date for every hour except 00:00-05:00
    UTC, so the workflow's schedule is pinned outside that band; see the
    comment on the cron in social-post.yml.
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# Posts only go out between these Dallas hours. GitHub runs scheduled jobs
# anywhere from 2 to 16 hours late, so on Dec 11 all three of the day's posts
# went out between 12:20 and 1:54 AM, "Tonight in DFW" among them.
POST_FROM_HOUR, POST_UNTIL_HOUR = 7, 18


def _outside_window(today: str, now: datetime | None = None) -> str | None:
    """Why a post built for `today` (a UTC date) would be wrong to publish
    now, or None.

    Two things must hold: Dallas's date matches `today` (from 7 PM CDT, 6 PM
    CST, the UTC date is a day ahead, and a run on 2026-11-04 posted the next
    day's events as that evening's picks), and it is daytime in Dallas, late
    enough that people are awake and early enough to still make plans.
    """
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo("America/Chicago"))
    dallas = local.strftime("%Y-%m-%d")
    if dallas != today:
        return (f"it is {dallas} in Dallas but {today} in UTC; a post now would "
                f"advertise the wrong day's events")
    if not POST_FROM_HOUR <= local.hour < POST_UNTIL_HOUR:
        return (f"it is {local.strftime('%H:%M')} in Dallas, outside the "
                f"{POST_FROM_HOUR}:00-{POST_UNTIL_HOUR}:00 posting window")
    return None


def _page_exists(path: str) -> bool:
    """Does the site actually serve this page today?

    Read off disk instead of recomputing VENUE_MIN_EVENTS: the venue pages in
    the checkout ARE the published set, and _prune_stale_venues() deletes the
    ones that went quiet. Linking a post at a URL that 404s is worse than
    linking at /tonight/.
    """
    return (ROOT / path.strip("/") / "index.html").exists()


def _hour(ev: dict) -> int | None:
    m = re.match(r"\s*(\d{1,2}):(\d{2})\s*([AaPp])", ev.get("time") or "")
    if not m:
        return None
    hour = int(m.group(1)) % 12
    return hour + (12 if m.group(3).lower() == "p" else 0)


def _weekend_dates(today: str) -> list[str]:
    """The Saturday and Sunday a "this weekend" post is about: the coming ones,
    or what is left of the current one. Mirrors _this_weekend() in
    fetch_events.py, which lists a Sunday as that day alone."""
    day = datetime.strptime(today, "%Y-%m-%d")
    wd = day.weekday()                              # Monday = 0
    if wd == 6:
        dates = [day]
    elif wd == 5:
        dates = [day, day + timedelta(days=1)]
    else:
        sat = day + timedelta(days=5 - wd)
        dates = [sat, sat + timedelta(days=1)]
    return [d.strftime("%Y-%m-%d") for d in dates]


def _week_dates(today: str) -> list[str]:
    """The Monday to Friday a "week ahead" post is about: the next Monday
    strictly after `today` (so a Sunday is the day before it), then four more."""
    day = datetime.strptime(today, "%Y-%m-%d")
    mon = day + timedelta(days=(7 - day.weekday()) % 7 or 7)
    return [(mon + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(5)]


def _multi_dates(slot: str, today: str) -> list[str]:
    return _week_dates(today) if slot == "week" else _weekend_dates(today)


def chronological(picks: list[dict]) -> list[dict]:
    """Picks in the order a weekend reads: by day, then start time."""
    return sorted(picks, key=lambda p: (p["event"]["date"],
                                        _hour(p["event"]) if _hour(p["event"]) is not None else 99))


def select_week(events: list[dict], today: str, recent: set[str],
                exclude_names: frozenset[str] = frozenset()) -> list[dict]:
    """One pick for each weekday of the coming week, best-scored first.

    Venues an earlier day used are penalised for the later ones, and a day
    with nothing simply has no pick, so a thin week gives a shorter list
    instead of a repeat.
    """
    chosen: list[dict] = []
    for date in _week_dates(today):
        used = {v.lower() for p in chosen for v in [p["venue"]] if v}
        chosen += select_picks(events, today, recent | used,
                               exclude_names=exclude_names, dates=[date], limit=1)
    return sorted(chosen, key=lambda p: -p["score"])


def select_multi(events: list[dict], today: str, recent: set[str],
                 exclude_names: frozenset[str], slot: str) -> list[dict]:
    if slot == "free":
        free = [e for e in events if e.get("cost") == 0]
        picks = select_weekend(free, today, recent, exclude_names)
        return picks if len(picks) >= FREE_MIN else []
    return (select_week if slot == "week" else select_weekend)(
        events, today, recent, exclude_names)


def select_weekend(events: list[dict], today: str, recent: set[str],
                   exclude_names: frozenset[str] = frozenset()) -> list[dict]:
    """WEEKEND_PICKS for a weekend post, spread over both days.

    Scored over the whole weekend, five picks all came from Saturday, which is
    the busier day, and a post about the weekend that never mentions Sunday
    sends Sunday's audience elsewhere. So each day is picked on its own, three
    to the first day and the rest to the second, and a day with too little
    hands its places to the other. Venues the first day used are penalised for
    the second, as recent venues are across days. Returned best-scored first,
    so picks[0] is the one the cover and the hook name.
    """
    dates = _weekend_dates(today)
    quota = ([WEEKEND_PICKS] if len(dates) == 1
             else [(WEEKEND_PICKS + 1) // 2, WEEKEND_PICKS // 2])
    chosen: list[dict] = []
    for date, want in zip(dates, quota):
        used = {v.lower() for p in chosen for v in [p["venue"]] if v}
        chosen += select_picks(events, today, recent | used,
                               exclude_names=exclude_names, dates=[date], limit=want)
    if len(chosen) < WEEKEND_PICKS:
        names = exclude_names | {F._norm_name(p["event"]["name"]) for p in chosen}
        extra = select_picks(events, today, recent, exclude_names=names,
                             dates=dates, limit=WEEKEND_PICKS - len(chosen))
        chosen += extra
    return sorted(chosen, key=lambda p: -p["score"])


def select_picks(events: list[dict], today: str, recent_venues: set[str],
                  exclude_names: frozenset[str] = frozenset(),
                  dates: list[str] | None = None,
                  limit: int = PICKS) -> list[dict]:
    """Rank today's events and take up to PICKS, spread across categories.

    The scoring is all proxies, because live-events.json carries no
    attendance, no popularity and no capacity, and `cost` is null on 83% of
    rows -- so "most expensive tier as a proxy for notability" cannot be the
    spine of this. What the site already knows is used instead:

      +4  the venue cleared VENUE_MIN_EVENTS and has its own page. That is the
          site's own existing judgement that this is a real recurring room,
          computed nightly, and it costs nothing to reuse.
      +2  the row resolves to a district hub -- it is somewhere we can name.
      +2  a ticketing host in the url: a ticketed show is an event, where a
          museum's opening hours are not.
      +1  a non-null cost, for the same reason, weaker because it is so sparse.
      +2  starts 17:00-23:00. The post says TONIGHT; a 10 AM exhibit does not.
      -5  the same name appears on 5+ dates in the feed. These are standing
          exhibitions and distillery tours that run all summer -- technically
          on tonight, but nobody's plan for a Friday, and they would otherwise
          dominate every night's post identically.
      -6  this venue was posted in the last 7 days. Without it the two or
          three biggest rooms in DFW take every slot forever. Over the 31
          dates in live-events.json on 2026-08-28 this yielded 46 distinct
          venues across 93 slots, with no venue used more than 5 times.

    Category and venue spread are hard constraints applied after scoring, not
    weights, because a constraint is easier to reason about than a tuned
    number: three arena concerts is a worse post than a concert, a game and a
    festival, whatever the individual scores say.

    `exclude_names` is how the day's second post is guaranteed never to repeat
    the first's: it is a hard filter, applied before scoring, of
    F._norm_name() values already picked earlier the same day. Unlike
    recent_venues (a soft -6, so a repeat is merely disfavored across days)
    this one is absolute -- the same event cannot be featured twice on the
    same day even if nothing else on the feed comes close to its score.
    """
    runs = {}
    for ev in events:                       # how many distinct dates each name runs
        runs.setdefault(F._norm_name(ev["name"]), set()).add(ev["date"])

    scored = []
    wanted = set(dates or [today])
    for ev in [e for e in events if e["date"] in wanted
               and F._norm_name(e["name"]) not in exclude_names]:
        venue, _street, _city = F._split_area(ev["area"])
        slug = F._venue_slug(venue or "")
        district = F._slugify_matches(ev["area"])
        score = 0
        if venue and F._is_real_venue(venue) and _page_exists(f"venue/{slug}"):
            score += 4
        if district and _page_exists(f"district/{district}"):
            score += 2
        if any(h in (ev.get("url") or "").lower() for h in _TICKETED_HINT):
            score += 2
        if ev.get("cost") is not None:
            score += 1
        hour = _hour(ev)
        if hour is not None and 17 <= hour <= 23:
            score += 2
        if len(runs.get(F._norm_name(ev["name"]), ())) >= 5:
            score -= 5
        if venue and venue.lower() in recent_venues:
            score -= 6
        scored.append((score, ev, venue, slug, district))

    # Sorted by score, then by start time, so an otherwise flat day still
    # produces a stable, sensible ordering instead of feed order.
    scored.sort(key=lambda t: (-t[0], _hour(t[1]) if _hour(t[1]) is not None else 99))

    picks, taken, used_cats, used_venues = [], set(), set(), set()

    def take(entry):
        score, ev, venue, slug, district = entry
        taken.add(id(ev))
        used_cats.add(_kind(ev))
        used_venues.add((venue or "").lower())
        picks.append({"event": ev, "score": score, "venue": venue,
                      "venue_slug": slug, "district": district})

    # Three passes, each dropping one constraint. Distinct categories AND
    # distinct venues first; then venues only; then whatever is left.
    #
    # Both constraints have to be able to give way, because the feed is not
    # evenly spread: 'music' alone is 300 of 667 rows, and on a thin Monday a
    # strict rule with no backfill would quietly post one pick instead of
    # three. Venue distinctness outranks category distinctness -- run against
    # every date in live-events.json on 2026-08-28, the two-pass version put
    # Three Links Deep Ellum in slots 01 and 03 of the same card, which reads
    # like a paid placement for one room.
    for distinct_cat, distinct_venue in ((True, True), (False, True), (False, False)):
        for entry in scored:
            if len(picks) == limit:
                break
            _score, ev, venue, _slug, _district = entry
            if id(ev) in taken:
                continue
            if distinct_cat and _kind(ev) in used_cats:
                continue
            if distinct_venue and (venue or "").lower() in used_venues:
                continue
            take(entry)
    return picks


# ---------------------------------------------------------------- captions
_CAT_TAG = {"music": "dallasmusic", "food": "dallasfood", "arts": "dallasarts",
            "outdoors": "dallasoutdoors", "sports": "dallassports",
            "family": "dallasfamily", "market": "dallasmarkets",
            "nightlife": "dallasnightlife", "festival": "dallasfestivals",
            "comedy": "dallascomedy"}
# Instagram's limit is five hashtags a post (December 2025): these three plus
# the kinds of the first picks.
_BASE_TAGS = ["thingstodoindallas", "dallasevents", "dfw"]
MAX_TAGS = 5
MAX_MENTIONS = 5        # @-mentions per Instagram caption; the limit is 20, but
                        # a caption that is mostly tags reads as spam


def load_handles() -> dict[str, str]:
    """venue slug -> Instagram handle, from social-handles.json (DATA).

    A malformed entry is dropped with a warning rather than posted: a mention
    that is not a real handle tags nobody, and one that is the wrong handle
    tags a stranger. The file is public, so nothing private belongs in it.
    """
    f = ROOT / "social-handles.json"
    if not f.exists():
        return {}
    try:
        raw = json.loads(f.read_text()).get("venues", {})
    except (ValueError, AttributeError) as exc:
        print(f"WARNING: social-handles.json unreadable ({exc}); no mentions",
              file=sys.stderr)
        return {}
    out = {}
    for slug, handle in raw.items():
        h = str(handle).strip().lstrip("@")
        if re.fullmatch(r"[A-Za-z0-9._]{1,30}", h):
            out[slug] = h
        else:
            print(f"WARNING: social-handles.json: {slug!r} -> {handle!r} is not "
                  f"an Instagram handle; skipped", file=sys.stderr)
    return out
_WHEN = {"morning": "today", "midday": "this afternoon",
         "afternoon": "tonight"}


def _day(ev: dict) -> str:
    return datetime.strptime(ev["date"], "%Y-%m-%d").strftime("%a").upper()


def _line(pick: dict, index: int, with_day: bool = False) -> str:
    ev = pick["event"]
    # "Doors — see listing" and "See details" are placeholders, not times.
    t = "" if (ev["time"] or "").strip().lower() in F._VAGUE_TIMES else ev["time"]
    when = f"{_day(ev)} {t}".strip() if with_day else t
    return (f"{index:02d} / {ev['name']}\n"
            f"     {' · '.join(x for x in (when, F._display_area(ev['area'])) if x)}")


# CTA phrasing differs by slot for the same reason the headline does: an 8 AM
# post saying "all of TONIGHT" reads oddly next to a pick that's an 8 AM tea
# tasting. Both still link to /tonight/ -- it's the site's own hub for
# "today's events" regardless of time of day, there's no separate /today/.
_CTA = {"morning": "See everything on today",
        "midday": "See what's on this afternoon",
        "afternoon": "All of tonight", "weekend": "Everything this weekend",
        "week": "Every upcoming event", "free": "Every free event"}
_HUB = {"weekend": "this-weekend", "week": "event", "free": "free-events"}   # the rest link /tonight/


def _short(name: str, limit: int = 45) -> str:
    """An event name without its tour or subtitle, for a one-line hook."""
    head = re.split(r"\s+[-–—|]\s+|:\s+|\s+w/\s+|\s+\(", name)[0].strip() or name
    if len(head) > limit:
        head = head[:limit].rsplit(" ", 1)[0].rstrip(" ,&") + "…"
    return head


def _hook(picks: list[dict], slot: str) -> str:
    """The first caption line, which is all a feed shows before "more". It
    used to be the headline and date, which the image already says."""
    top = picks[0]
    name, venue = _short(top["event"]["name"]), top["venue"]
    where = (f" at {venue}" if venue and F._is_real_venue(venue)
             and " at " not in name and venue.lower() not in name.lower() else "")
    if slot in MULTI_SLOTS:
        day = datetime.strptime(top["event"]["date"], "%Y-%m-%d").strftime("%A")
        span = {"weekend": "this weekend", "week": "this week",
                "free": "free things this weekend"}[slot]
        return (f"{name}{where} {day}, free, plus {len(picks) - 1} more {span}."
                if slot == "free" and len(picks) > 1 else
                f"{name}{where} {day}, plus {len(picks) - 1} more {span}."
                if len(picks) > 1 else f"{name}{where} {day}.")
    more = f", plus {len(picks) - 1} more." if len(picks) > 1 else "."
    return f"{name}{where} {_WHEN[slot]}{more}"


def _utm(url: str, slot: str, source: str = "facebook") -> str:
    """The URL tagged so analytics can say which post sent a visitor.

    Only Facebook's links are clickable, so only they carry it; Instagram's
    captions name a bare domain and send people through the bio link, which
    is tagged by hand (see CLAUDE.md). The pages ignore the query string and
    their canonicals do not carry it, so this cannot make a duplicate page.
    utm_campaign is the slot ("weekend", "free"...), utm_content the day.
    """
    return f"{url}?utm_source={source}&utm_medium=social&utm_campaign={slot}"


# The save/share ask. Platforms weight saves and shares far above likes, and a
# list people plan around is exactly what gets saved, so the multi-day posts
# say what to save it for.
_SAVE = {"weekend": "Save this for Saturday.", "week": "Save this for the week.",
         "free": "Save this for the weekend."}


def _mention_lines(body: str, listed: list[dict]) -> str:
    """The Instagram body, with a venue's @handle after its line when we have
    one. A mention notifies the venue, which is the only way a small account
    reaches another audience. Instagram only: Facebook's API cannot tag a Page
    from caption text, and a literal "@handle" there is just noise."""
    handles = load_handles()
    lines, used, seen = body.split("\n"), 0, set()
    for i, pick in enumerate(listed):
        h = handles.get(pick.get("venue_slug") or "")
        # Each pick is two lines: the name, then "when · where".
        at = i * 2 + 1
        if h and at < len(lines) and used < MAX_MENTIONS and h.lower() not in seen:
            lines[at] += f" @{h}"
            used += 1
            seen.add(h.lower())
    return "\n".join(lines)


def compose(picks: list[dict], today: str, slot: str) -> dict:
    """Facebook and Instagram captions for one of SLOTS.

    Same voice as the page -- slash kickers, caps, no adjectives (see
    index.html's hero and the hub headings in fetch_events.py). Instagram gets
    hashtags and a bare domain because captions there are not clickable;
    Facebook gets the real URLs.
    """
    stamp = datetime.strptime(today, "%Y-%m-%d")
    label = SLOTS[slot]
    multi = slot in MULTI_SLOTS
    if multi:
        dates = _multi_dates(slot, today)
        d0, d1 = (datetime.strptime(d, "%Y-%m-%d") for d in (dates[0], dates[-1]))
        span = (d0.strftime("%a %b %d") if d0 == d1 else
                f"{d0.strftime('%a %b %d')} – {d1.strftime('%a %b %d')}").upper()
        datestamp = span
    else:
        span = stamp.strftime("%a %b %d").upper()
        datestamp = stamp.strftime("%a · %b %d · %Y")
    head = f"{label.upper()} — {span}"
    listed = chronological(picks) if multi else picks
    body = "\n".join(_line(p, i, multi) for i, p in enumerate(listed, 1))
    hub = _HUB.get(slot, "tonight")

    top = picks[0]
    deep = None
    if top["venue_slug"] and _page_exists(f"venue/{top['venue_slug']}"):
        deep = f"{SITE}/venue/{top['venue_slug']}/"
    elif top["district"] and _page_exists(f"district/{top['district']}"):
        deep = f"{SITE}/district/{top['district']}/"

    hook = _hook(picks, slot)
    fb = (f"{hook}\n\n{head}\n\n{body}\n\n"
          f"{_CTA[slot]} → {_utm(f'{SITE}/{hub}/', slot)}")
    if deep:
        fb += f"\nMore at {top['venue'] or top['district']} → {_utm(deep, slot)}"
    fb += "\n\nShare this with whoever you'd go with."

    base = (["thingstodoindallas", "dallasevents", "dfwweekend"] if slot == "weekend"
            else ["freethingstodoindallas", "thingstodoindallas", "dfwweekend"]
            if slot == "free" else _BASE_TAGS)
    tags = base + [_CAT_TAG[_kind(p["event"])] for p in picks
                         if _kind(p["event"]) in _CAT_TAG]
    seen, ordered = set(), []
    for tag in tags:
        if tag not in seen:
            seen.add(tag)
            ordered.append("#" + tag)
    ordered = ordered[:MAX_TAGS]
    ig_body = _mention_lines(body, listed)
    ig = (f"{hook}\n\n{head}\n\n{ig_body}\n\n"
          f"{_SAVE.get(slot, 'Save this for later.')} Send it to whoever you'd go with.\nFull list at letsdoitdallas.com/{hub} — "
          f"link in bio.\n\n" + " ".join(ordered))

    # 2,200 is Instagram's caption ceiling; three picks land near 500, but a
    # feed row with a pathological name should truncate rather than 400.
    if len(ig) > 2200:
        ig = ig[:2197].rstrip() + "..."
    return {"facebook": fb, "instagram": ig,
            "headline": label,
            "datestamp": datestamp}


# --------------------------------------------------------------- posted log
def load_posted() -> dict:
    """Read social/posted.json, migrating the pre-2026-08-31 single-post-a-day
    shape (date -> {facebook, instagram, picks, venues}) to the slotted one
    (date -> slot -> {...}) on the fly.

    A day is detected as legacy-shaped when its value has no SLOT_ORDER key at
    the second level -- i.e. it looks like an entry, not a dict of entries.
    Folded into "midday", the new slot closest in time to the old single
    18:30 UTC run. This never touches the file on disk; a day only gets
    rewritten in the new shape once something posts for it again.
    """
    if not POSTED_FILE.exists():
        return {}
    try:
        raw = json.loads(POSTED_FILE.read_text())
    except ValueError:
        print("  posted.json unreadable; treating as empty", file=sys.stderr)
        return {}
    migrated = {}
    for date, entry in raw.items():
        if isinstance(entry, dict) and any(k in SLOT_ORDER for k in entry):
            migrated[date] = entry
        else:
            migrated[date] = {"midday": entry}
    return migrated


def save_posted(log: dict) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    trimmed = {k: v for k, v in log.items() if k >= cutoff}
    POSTED_FILE.parent.mkdir(parents=True, exist_ok=True)
    POSTED_FILE.write_text(json.dumps(trimmed, indent=1, sort_keys=True) + "\n")


def _entries_before(log: dict, today: str, slot: str):
    """Yield every logged entry that should count as "already happened" from
    the point of view of building `slot` on `today`: every entry on an
    earlier date, and every OTHER slot logged today, whatever its position in
    SLOT_ORDER. Only `slot`'s own entry is skipped, so a retry after a
    partial post (Facebook done, Instagram failed) rebuilds the same picks.

    Until 2026-11-04 this skipped today's LATER slots too, on the assumption
    that slots run in SLOT_ORDER. They don't: GitHub delays scheduled runs by
    hours, so a catch-up can land after the next slot has posted. On Nov 2, 3
    and 4 the morning slot ran after another slot that day, could not see it,
    and posted the identical three picks a second time. A slot that has not
    run has no entry, so there is nothing to protect by skipping later ones.
    """
    for date, slots in log.items():
        for s, entry in slots.items():
            if date == today and s == slot:
                continue
            yield date, entry


def recent_venues(log: dict, today: str, slot: str, days: int = 7) -> set[str]:
    since = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")
    return {v.lower() for date, entry in _entries_before(log, today, slot)
            if since <= date <= today for v in entry.get("venues", []) if v}


def already_posted_today(log: dict, today: str, slot: str) -> frozenset[str]:
    """Normalized names of events already picked TODAY in any other slot, so
    this slot can never repeat one of them -- see
    select_picks()'s exclude_names. Checked against `picks`, which
    cmd_publish() writes unconditionally before either platform is attempted,
    so this still excludes correctly even if the earlier slot's post failed.
    """
    return frozenset(F._norm_name(n) for date, entry in _entries_before(log, today, slot)
                     if date == today for n in entry.get("picks", []))


def prune_cards(today: str) -> int:
    cutoff = (datetime.strptime(today, "%Y-%m-%d")
              - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    gone = 0
    # .mp4 as well as .jpg since the reel landed -- a card directory that
    # pruned only the images would grow a video a day forever.
    for card in sorted(CARD_DIR.glob("*.jpg")) + sorted(CARD_DIR.glob("*.mp4")):
        if card.stem < cutoff:
            card.unlink()
            gone += 1
    return gone


# ------------------------------------------------------------- pages wait
def _wait_for_pages(url: str, expect_bytes: int, timeout: int = 900) -> None:
    """Block until GitHub Pages serves THIS card, not a cached older one.

    Instagram fetches image_url from its own servers, so a container created
    before Pages deploys fails with an opaque media error. Content-Length is
    compared as well as the status, because a re-run on the same date rewrites
    the same path and Pages' CDN will happily serve the previous bytes for a
    while -- a 200 alone would let us publish yesterday's card under today's
    caption.
    """
    deadline = time.time() + timeout
    delay, last = 5, "no attempt"
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url, method="HEAD",
                                         headers={"User-Agent": F.UA})
            with urllib.request.urlopen(req, timeout=30) as resp:
                served = int(resp.headers.get("Content-Length") or 0)
                if resp.status == 200 and served == expect_bytes:
                    print(f"  pages serving {url} ({served} bytes)")
                    return
                last = f"{resp.status}, {served} bytes (want {expect_bytes})"
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
        except OSError as exc:
            last = str(exc)
        print(f"  waiting on GitHub Pages: {last}")
        time.sleep(delay)
        delay = min(delay * 1.6, 60)
    raise TimeoutError(
        f"{url} did not go live within {timeout}s (last: {last}). The card is "
        f"committed, so a re-run of this workflow will pick it up; check the "
        f"pages-build-deployment workflow first.")


# ------------------------------------------------------------- publishing
def post_facebook(page_id: str, page_token: str, message: str, card: Path) -> str:
    """Photo post with the bytes attached, so this never waits on Pages."""
    res = _graph(f"{page_id}/photos", page_token,
                 {"message": message, "published": "true"},
                 files={"source": card})
    return str(res.get("post_id") or res.get("id"))


def _poll_container(container_id: str, token: str, attempts: int = 30,
                    delay: int = 5) -> None:
    """Block until a media container reaches FINISHED, the status poll the
    docs require for every container -- child, parent, or single-image.

    media_publish on a container still IN_PROGRESS returns a generic error, so
    status_code is polled first. ERROR carries status, which is the only
    place the real reason (bad aspect, non-JPEG, unreachable URL) ever
    appears.
    """
    for _ in range(attempts):
        state = _graph(container_id, token, {"fields": "status_code,status"})
        code = state.get("status_code")
        if code == "FINISHED":
            return
        if code == "ERROR":
            raise GraphError(f"container {container_id} failed: {state.get('status')}")
        time.sleep(delay)
    raise GraphError(f"container {container_id} never reached FINISHED")


def post_instagram_carousel(ig_id: str, token: str, caption: str,
                           image_urls: list[str]) -> str:
    """Carousel publish: one child container per image, then a parent
    container that references them, then media_publish on the parent.

    Children take NO caption -- Instagram's own docs are explicit that
    captions on carousel children are unsupported; the caption lives on the
    parent only. `children` is a comma-separated STRING of container ids
    ("id1,id2,id3"), not the JSON array Meta's own reference page describes
    it as -- verified against multiple independent working examples on
    2026-09-02 rather than trusting the doc text, since the ambiguity there
    would have meant guessing wrong on a live post, the same kind of
    doc/reality mismatch that cost a wrong guess earlier this session on the
    Page-token failure message.

    Each container (every child, then the parent) is polled to FINISHED
    before the next step, the same caution the single-image flow already
    used -- an unfinished child referenced by the parent is exactly the kind
    of failure that would otherwise surface as an opaque media error with no
    field naming which slide was the problem.
    """
    child_ids = []
    for url in image_urls:
        cid = _graph(f"{ig_id}/media", token,
                     {"image_url": url, "is_carousel_item": "true"}, post=True)["id"]
        _poll_container(cid, token)
        child_ids.append(cid)

    parent = _graph(f"{ig_id}/media", token,
                    {"media_type": "CAROUSEL", "children": ",".join(child_ids),
                     "caption": caption}, post=True)["id"]
    _poll_container(parent, token)
    return str(_graph(f"{ig_id}/media_publish", token,
                      {"creation_id": parent}, post=True)["id"])


def post_instagram_reel(ig_id: str, token: str, caption: str,
                        video_url: str) -> str:
    """Reel publish: one container, polled to FINISHED, then media_publish.

    Structurally the single-image flow with media_type=REELS and a video_url
    -- Meta fetches the file itself here too, so the commit-to-Pages-first
    ordering the carousel needs is unchanged and _wait_for_pages() still
    guards it.

    Polled longer than an image container (10 min against the carousel's
    2.5): Meta transcodes the video server-side, so FINISHED arrives on
    Meta's schedule rather than ours, and a poll that gives up early would
    look exactly like a failed upload while the reel was still processing
    fine.

    share_to_feed puts it on the profile grid as well as in the Reels tab.
    The grid is what a venue or a first-time visitor actually lands on, and
    a grid with holes in it reads as an abandoned account.
    """
    cid = _graph(f"{ig_id}/media", token,
                 {"media_type": "REELS", "video_url": video_url,
                  "caption": caption, "share_to_feed": "true"}, post=True)["id"]
    _poll_container(cid, token, attempts=60, delay=10)
    return str(_graph(f"{ig_id}/media_publish", token,
                      {"creation_id": cid}, post=True)["id"])


# ------------------------------------------------------------------ modes
def _creds(allow_unconfigured: bool = False) -> tuple[str, str] | None:
    """Read the two secrets, distinguishing "not set up yet" from "broken".

    Both absent is the setup window: the Meta Page and Instagram account are
    manual, Meta-UI-only work that takes days, and until they exist there is
    nothing to post to. Failing red every night through that window trains you
    to ignore the one alarm that matters, so callers passing
    allow_unconfigured get None and skip quietly.

    Exactly ONE absent is never that -- it is a typo'd secret name or a
    half-finished setup, and it exits non-zero. So does a token that is
    present but rejected, which never reaches this function at all. The quiet
    path is narrow on purpose: deleting a secret later still fails loudly,
    because deleting one of two leaves the other behind.
    """
    token = os.environ.get("META_SYSTEM_USER_TOKEN", "").strip()
    page_id = os.environ.get("META_PAGE_ID", "").strip()
    if allow_unconfigured and not token and not page_id:
        return None
    missing = [n for n, v in (("META_SYSTEM_USER_TOKEN", token),
                              ("META_PAGE_ID", page_id)) if not v]
    if missing:
        raise SystemExit(f"missing environment: {', '.join(missing)} "
                         f"(GitHub repo Settings > Secrets and variables > Actions)")
    return token, page_id


_UNCONFIGURED = (
    "META_SYSTEM_USER_TOKEN and META_PAGE_ID are both unset, so the Meta "
    "accounts are not connected yet. Nothing rendered, nothing committed, "
    "nothing posted. See 'Daily social post' in CLAUDE.md for the setup "
    "order, then run: python scripts/social_post.py check")


def cmd_check(_args) -> int:
    token, page_id = _creds()
    acct = _accounts(token, page_id)
    print(f"  page      : {acct['page_name']} ({page_id})")
    print(f"  instagram : @{acct['ig_username']} ({acct['ig_id']})")
    quota = _graph(f"{acct['ig_id']}/content_publishing_limit", acct["page_token"],
                   {"fields": "config,quota_usage"})
    for entry in quota.get("data", []):
        print(f"  ig quota  : {entry.get('quota_usage')} of "
              f"{entry.get('config', {}).get('quota_total')} in the last 24h")
    debug = _graph("debug_token", token, {"input_token": token}).get("data", {})
    expires = debug.get("expires_at")
    print(f"  token     : type={debug.get('type')} app={debug.get('app_id')} "
          f"expires={'never' if not expires else datetime.fromtimestamp(expires, timezone.utc)}")
    if expires:
        print("  WARNING: this token expires. Regenerate it as a system-user "
              "token with 'Token expiration: Never'.", file=sys.stderr)
    missing = sorted({"pages_manage_posts", "pages_read_engagement",
                      "instagram_basic", "instagram_content_publish"}
                     - set(debug.get("scopes") or []))
    if missing:
        print(f"  WARNING: token is missing scopes: {', '.join(missing)}",
              file=sys.stderr)
    return 0


def _slide_rows(picks: list[dict], with_day: bool = False) -> list[dict]:
    """The per-pick text a slide needs, in the order the picks were chosen.
    One derivation, used by both Instagram formats and the Facebook card."""
    rows = []
    for p in picks:
        kind = _kind(p["event"])
        rows.append({
            "name": p["event"]["name"],
            "meta": (f"{_day(p['event'])} · " if with_day else "")
                    + f"{p['event']['time']} · {F._display_area(p['event']['area'])}",
            "tag": "Comedy" if kind == "comedy" else CATEGORY_LABEL.get(kind, kind),
            # Comedy has no site color of its own; it borrows the arts one.
            "cat": "arts" if kind == "comedy" else kind})
    return rows


def _render_instagram(text: dict, picks: list[dict], today: str, slot: str,
                      font_cache: Path, fmt: str,
                      with_day: bool = False,
                      cover_pick: str | None = None) -> list[Path]:
    """Render Instagram's media and return what must be live on Pages.

    Both formats are the same sequence of slides -- a cover, then one per
    pick. The carousel commits each slide and posts them as children; the
    reel draws the same slides at 9:16 into a TEMP directory, muxes them
    into one .mp4 and commits only that. So the reel adds one file a day to
    the repo where the carousel added four, which matters because
    prune_cards() only deletes from the working tree: git keeps every card
    this site has ever posted, forever, in a public repo.
    """
    rows = _slide_rows(picks, with_day)
    n = len(rows)
    cover = cover_pick or rows[0]["name"]

    if fmt == "carousel":
        out = [CARD_DIR / f"{today}-{slot}-ig0.jpg"]
        social_card.render_cover_slide(text["headline"], text["datestamp"],
                                       n, out[0], font_cache,
                                       top_pick=cover)
        social_card.verify_card(out[0])
        for i, r in enumerate(rows, 1):
            slide = CARD_DIR / f"{today}-{slot}-ig{i}.jpg"
            social_card.render_pick_slide(
                index=i, total=n, name=r["name"], meta=r["meta"], tag=r["tag"],
                cat_slug=r["cat"], is_last=(i == n),
                out_path=slide, cache_dir=font_cache)
            social_card.verify_card(slide)
            out.append(slide)
        return out

    if fmt != "reel":
        raise ValueError(f"Instagram format is {fmt!r}; expected 'reel' or 'carousel'")

    size = (social_card.REEL_W, social_card.REEL_H)
    shared = dict(size=size, safe_bottom=social_card.REEL_SAFE_BOTTOM,
                  swipe=False, scale=social_card.REEL_SCALE)
    reel = CARD_DIR / f"{today}-{slot}.mp4"
    with tempfile.TemporaryDirectory(prefix="reel-frames-") as tmp:
        tmp = Path(tmp)
        frames = [tmp / "f0.jpg"]
        social_card.render_cover_slide(text["headline"], text["datestamp"],
                                       n, frames[0], font_cache,
                                       top_pick=cover, **shared)
        for i, r in enumerate(rows, 1):
            frame = tmp / f"f{i}.jpg"
            social_card.render_pick_slide(
                index=i, total=n, name=r["name"], meta=r["meta"], tag=r["tag"],
                cat_slug=r["cat"], is_last=(i == n),
                out_path=frame, cache_dir=font_cache,
                max_name_lines=social_card.REEL_NAME_LINES, **shared)
            frames.append(frame)
        social_card.render_reel(frames, reel)
    social_card.verify_reel(reel)
    return [reel]


def cmd_build(args) -> int:
    # Checked here and not only in publish so the setup window leaves the repo
    # completely untouched. Rendering first would commit a card a day that
    # nothing ever posts, and card commits are what the Instagram fetch reads
    # -- a pile of orphans is a confusing thing to come back to.
    if _creds(allow_unconfigured=True) is None:
        print(_UNCONFIGURED)
        Path(args.plan).write_text(json.dumps({"skip": "not configured"}) + "\n")
        return 0

    today, slot = _today(), args.slot
    multi = slot in MULTI_SLOTS
    log = load_posted()
    done = log.get(today, {}).get(slot, {})
    if done.get("facebook") and done.get("instagram"):
        print(f"already posted {slot} for {today} (fb={done['facebook']['id']} "
              f"ig={done['instagram']['id']}); nothing to do")
        Path(args.plan).write_text(json.dumps({"skip": "already posted"}) + "\n")
        return 0

    stale = None if args.any_time else _outside_window(today)
    if stale:
        print(f"skipping {slot} for {today}: {stale}. A later run (or "
              f"tomorrow's) will post; a manual dispatch now would hit this too.")
        Path(args.plan).write_text(json.dumps({"skip": "outside posting window"}) + "\n")
        return 0

    events = json.loads((ROOT / "live-events.json").read_text())
    exclude = already_posted_today(log, today, slot)
    if slot == "free":
        # Thursday's weekend post has usually named the best free event
        # already; the same five picks a day apart read as filler.
        yday = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        exclude = exclude | frozenset(F._norm_name(n) for n in
                                      log.get(yday, {}).get("weekend", {}).get("picks", []))
    recent = recent_venues(log, today, slot)
    picks = (select_multi(events, today, recent, exclude, slot) if multi
             else select_picks(events, today, recent, exclude_names=exclude))
    if not picks:
        # Not an error either way. DFW has quiet Mondays (no events), and on
        # a thin day the earlier slot can plausibly claim everything worth
        # posting (exhausted) -- a run that posted an empty or repeat card
        # would be worse than a run that posted nothing.
        reason = ("too few free events this weekend" if slot == "free" else
                  "no distinct events left today" if exclude else "no events")
        print(f"{reason} for {today} [{slot}]; nothing to post")
        Path(args.plan).write_text(json.dumps({"skip": reason}) + "\n")
        return 0

    text = compose(picks, today, slot)
    font_cache = Path(args.font_cache)

    # Facebook keeps the single dense card exactly as before: its caption
    # already carries all three picks as text, and there is no algorithmic
    # reward on FB for a format change the way there is on Instagram.
    card = CARD_DIR / f"{today}-{slot}.jpg"
    social_card.render_card(text["headline"], text["datestamp"],
                            _slide_rows(picks, multi)[:PICKS], card, font_cache)
    social_card.verify_card(card)

    # Instagram gets whichever of the two native formats ig_format_for() names,
    # built from the same cover-plus-one-slide-per-pick sequence either way.
    # The multi-day posts are always carousels: they are the ones people save,
    # and a five-pick list has no business being squeezed into 11 seconds of
    # video.
    ig_format = "carousel" if multi else ig_format_for(today)
    ig_assets = _render_instagram(
        text, chronological(picks) if multi else picks, today, slot,
        font_cache, ig_format, with_day=multi,
        cover_pick=picks[0]["event"]["name"])

    removed = prune_cards(today)

    plan = {"date": today, "slot": slot, "card": str(card.relative_to(ROOT)),
            "card_url": f"{SITE}/social/cards/{today}-{slot}.jpg",
            "card_bytes": card.stat().st_size,
            "ig_format": ig_format,
            "ig_assets": [{"url": f"{SITE}/social/cards/{a.name}",
                          "bytes": a.stat().st_size} for a in ig_assets],
            "facebook": text["facebook"], "instagram": text["instagram"],
            "picks": [p["event"]["name"] for p in picks],
            "venues": [p["venue"] for p in picks if p["venue"]],
            "scores": [p["score"] for p in picks]}
    Path(args.plan).write_text(json.dumps(plan, indent=1, ensure_ascii=False) + "\n")
    print(f"picked {len(picks)} for {today} [{slot}] (scores {plan['scores']}):")
    for name in plan["picks"]:
        print(f"  - {name}")
    print(f"rendered {ig_format} for Instagram: "
          + ", ".join(a.name for a in ig_assets))
    if removed:
        print(f"pruned {removed} card(s) older than {KEEP_DAYS} days")
    print(f"\n--- facebook ---\n{text['facebook']}\n\n--- instagram ---\n{text['instagram']}")
    return 0


def cmd_publish(args) -> int:
    plan = json.loads(Path(args.plan).read_text())
    if plan.get("skip"):
        print(f"nothing to publish: {plan['skip']}")
        return 0
    # build already skips when unconfigured, so this only fires if publish is
    # run on its own against an older plan file.
    if _creds(allow_unconfigured=True) is None:
        print(_UNCONFIGURED)
        return 0

    token, page_id = _creds()
    # Resolved BEFORE the dry-run exit on purpose. A dry run that returned
    # here would exercise none of the parts that actually break -- the token,
    # the asset assignment, the Instagram linkage -- and would pass just as
    # happily with no credentials at all, which makes it worse than useless as
    # the "test it safely" button. This way it is a real preflight that stops
    # one step short of posting.
    acct = _accounts(token, page_id)

    if args.dry_run:
        print(f"dry run: credentials resolve to "
              f"{acct['page_name']} / @{acct['ig_username']}")
        shape = ("a reel" if plan["ig_format"] == "reel"
                 else f"a {len(plan['ig_assets'])}-slide carousel")
        print(f"dry run: would post {plan['card_url']} to Facebook and "
              f"{shape} to Instagram")
        return 0
    today, slot, log = plan["date"], plan["slot"], load_posted()
    entry = log.setdefault(today, {}).setdefault(slot, {})
    entry["picks"], entry["venues"] = plan["picks"], plan["venues"]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Written back after EACH platform, so a failure on the second one cannot
    # make a re-run repost the first. This is the whole idempotency story:
    # keyed on the date and the platform, not on a "last run" timestamp.
    failures = []
    if entry.get("facebook"):
        print(f"facebook: already posted ({entry['facebook']['id']})")
    else:
        try:
            post_id = post_facebook(page_id, acct["page_token"],
                                    plan["facebook"], ROOT / plan["card"])
            entry["facebook"] = {"id": post_id, "at": now}
            save_posted(log)
            print(f"facebook: posted {post_id}")
        except (GraphError, OSError) as exc:
            failures.append(f"facebook: {exc}")

    if entry.get("instagram"):
        print(f"instagram: already posted ({entry['instagram']['id']})")
    else:
        try:
            # Every asset, whatever the format: Meta fetches the reel's .mp4
            # from Pages exactly as it fetches a carousel child's .jpg, so
            # the same deploy race applies to both.
            for asset in plan["ig_assets"]:
                _wait_for_pages(asset["url"], asset["bytes"])
            urls = [a["url"] for a in plan["ig_assets"]]
            if plan["ig_format"] == "reel":
                media_id = post_instagram_reel(
                    acct["ig_id"], acct["page_token"], plan["instagram"], urls[0])
                shape = "reel"
            else:
                media_id = post_instagram_carousel(
                    acct["ig_id"], acct["page_token"], plan["instagram"], urls)
                shape = f"{len(urls)}-slide carousel"
            entry["instagram"] = {"id": media_id, "at": now, "format": plan["ig_format"]}
            save_posted(log)
            print(f"instagram: posted {media_id} ({shape})")
        except (GraphError, OSError, TimeoutError) as exc:
            failures.append(f"instagram: {exc}")

    save_posted(log)
    for line in failures:
        print(line, file=sys.stderr)
    # Partial success still exits non-zero: the platform that worked is
    # recorded, so a re-run only retries the one that did not, but a silent
    # half-post is exactly the failure that goes unnoticed for weeks.
    return 1 if failures else 0


def cmd_handles(_args) -> int:
    """List the venues the feed books most that have no handle yet, so the
    file can be filled in from the top. Prints; changes nothing."""
    have = load_handles()
    events = json.loads((ROOT / "live-events.json").read_text())
    count: dict[str, list] = {}
    for ev in events:
        venue, _street, _city = F._split_area(ev["area"])
        if venue and F._is_real_venue(venue):
            slug = F._venue_slug(venue)
            if _page_exists(f"venue/{slug}"):
                count.setdefault(slug, [venue, 0])[1] += 1
    todo = sorted(((c, slug) for slug, c in count.items() if slug not in have),
                  key=lambda t: -t[0][1])
    print(f"{len(have)} handle(s) on file; {len(todo)} venue page(s) without one:\n")
    for (venue, n), slug in todo:
        print(f"  {n:3d} events  {slug:45s} {venue}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="verify token, Page and Instagram linkage")
    sub.add_parser("handles", help="list busy venues with no Instagram handle on file")
    for name in ("build", "publish"):
        p = sub.add_parser(name)
        p.add_argument("--plan", default="social-plan.json")
        if name == "build":
            # publish takes no --slot: it reads "slot" back out of the plan
            # file build wrote, which is the one place that value should
            # live. A second copy on the CLI could disagree with the plan
            # and nothing would ever catch it.
            p.add_argument("--slot", required=True, choices=SLOT_ORDER)
            p.add_argument("--font-cache", default=".font-cache")
            # For dry runs only: look at tonight's post at any hour.
            p.add_argument("--any-time", action="store_true")
        else:
            p.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    return {"check": cmd_check, "build": cmd_build, "publish": cmd_publish,
            "handles": cmd_handles}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
