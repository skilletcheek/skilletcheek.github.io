# Lets Do It Dallas — letsdoitdallas.com

A DFW events site: pick a day, see what's happening. Dependency-free static
site (HTML/CSS/vanilla JS, no build step) on GitHub Pages, fed by a nightly
Python aggregator.

**This repo is public.** Never commit API keys, contact lists, pricing
strategy, or anything else you wouldn't publish at letsdoitdallas.com/<file>.

## Stack constraints (deliberate — don't "improve" these)

- **No build step, no Node.** No bundler, no framework, no npm. There is no
  `node` on this machine; JS can't be syntax-checked locally — verify in the
  browser preview instead.
- **Python stdlib only** in `scripts/fetch_events.py`. It runs on a GitHub
  Actions runner with no pip install step. The one exception in `scripts/` is
  the social poster (`social_card.py` needs Pillow), which runs in its own
  workflow that *does* install — see "Daily social post". Nothing the nightly
  aggregator imports may depend on it.
- Only external dependency is Google Fonts.

## Layout

    index.html              the app (single page)
    404.html                hand-maintained "page not found"; Pages serves it at
                                  any missing address, so links start with "/"
    css/styles.css
    js/data.js              CONFIG + curated events + SPONSORED + DISTRICTS/ITINERARIES
    js/sources.js           browser-side feed loading + dedupe
    js/app.js               engine + UI (filters, drawer, JSON-LD, URL params)
    js/tower.js             canvas wireframe Reunion Tower
    js/radar.js             SVG district radar
    js/share.js             send-to-a-friend buttons (homepage strip, every generated page)
    js/scenes.js            unloaded, kept in repo
    scripts/fetch_events.py the nightly aggregator (also generates pages)
    scripts/feeds.json      DATA: which feeds/venues/artists to pull
    scripts/test_source_health.py  hand-run: `python3` it, no deps, no network
    scripts/test_curated.py        hand-run: same; covers load_curated()
    scripts/test_dedupe.py         hand-run: same, for dedupe()
    scripts/test_venues.py         hand-run: same, for write_venues() dormant rules
    scripts/test_events.py         hand-run: same, for ended event pages
    scripts/test_weekend.py        hand-run: same, for the /this-weekend/ listing
    scripts/test_social_post.py    hand-run: same-day pick rules (needs Pillow)
    scripts/notify_submitter.py  hand-run: "your event is live" mail
    scripts/venue_outreach.py    hand-run: "we built you a page" mail
    scripts/pinterest_post.py    weekly Pinterest board (own workflow)
    scripts/social_post.py  daily Facebook + Instagram poster (own workflow)
    scripts/social_card.py  renders the 1080x1350 images social_post.py posts
    social/cards/*.jpg      GENERATED daily; the Facebook card
    social/cards/*.mp4      GENERATED daily; the Instagram Reel, fetched by URL
    social/posted.json      GENERATED daily; the anti-double-post log
    social/pinned.json      GENERATED weekly; which pages are already pinned
    venue-aliases.json      DATA: venue rename map for dedupe
    venue-districts.json    DATA: venue -> district, for venues whose `area`
                                  never names one (36% of rows)
    partners.json           DATA: founding-partner wall
    free-places.json        DATA: 'Always free' block on /free-events/;
                                  free every open day only, see its _readme
    live-events.json        GENERATED nightly
    press.json              GENERATED nightly
    source-counts.json      GENERATED nightly; per-source yields + alarms
    feed.xml                GENERATED nightly; site-wide RSS
    calendar.ics            GENERATED nightly; site-wide iCalendar
    <key>.txt               GENERATED; IndexNow ownership proof (public)

## "Today" is the Dallas date

`fetch_events.py` asks what day it is **only through `_now()`** (since
2026-12-16). On a UTC clock any run after 6 PM CST is already tomorrow, and
GitHub starts the nightly run at all hours: /tonight/ showed the next day for
most of an evening, and one Saturday 6:45 PM run marked 120 event pages "This
date has passed" before their shows began. Never write
`datetime.now(timezone.utc)` for a date; `test_events.py` checks.

## Generated files — never hand-edit

`fetch_events.py` regenerates these nightly and pushes to `main`. Hand edits
get clobbered; change the **Python** instead:

- `live-events.json`, `press.json`, `sitemap.xml`, `robots.txt`,
  `source-counts.json`
- `feed.xml`, `calendar.ics`, and every `*/calendar.ics` under `/district/`,
  `/city/`, `/venue/` and `/free-events/`
- `ffd9813217969d9353baca4cea7b0cb1.txt` (`write_indexnow_key()`)
- `social/cards/*.jpg` and `social/posted.json` — written by the *other*
  workflow (`scripts/social_post.py`, see "Daily social post"), not by
  `fetch_events.py`. Editing `posted.json` by hand is how you double-post.
- `/tonight/`, `/this-weekend/`, `/free-events/`, `/district/*/` hub pages,
  and `/things-to-do/*/` topic pages (see below)
- `/venue/*/` venue pages (`write_venues()`), `/venue/` directory
  (`write_venue_index()`)
- `venue/pages.json` — the venue-page registry (`write_venues()`); see below
- `city/pages.json` — the city-page registry (`write_cities()`), same rules
- `/event/*/` event pages, `/event/` directory and `event/pages.json`
  (`write_events()`); see "Event pages" below
- `/advertise/` (`write_advertise()`), `/submit/` (`write_submit()`)
- the district link block in **`index.html`**, between the `SITEMAP-NAV:START`
  / `SITEMAP-NAV:END` comments (`write_home_nav()`), and the follow-and-share
  strip above the newsletter, between `SOCIAL-CTA:START` / `SOCIAL-CTA:END`
  (`write_home_social()`, built from `SOCIAL`). The rest of index.html is
  hand-written; only that block is generated, so DISTRICTS isn't hand-copied a
  third time. Delete the markers and the build warns and leaves it stale.

Pages go through `_write_page()`, which skips the write when the bytes are
unchanged and records that in `_PAGE_CHANGED`. The sitemap reads it and carries
the previously published `<lastmod>` forward for anything that didn't move —
stamping all 59 URLs with today's date every night is a freshness signal Google
learns to discard. The homepage is deliberately always today: its markup is
static but the listings it renders come from `live-events.json`.

**A venue page is hard to earn and slow to lose, since 2026-11-25.** It takes
`VENUE_MIN_EVENTS` (3) upcoming events to get one, but once published it is
kept while the venue has any (`VENUE_KEEP_EVENTS`, 1), and with none it stays
up **dormant** — noindexed, out of the sitemap, still in `/venue/` — until
`VENUE_GRACE_DAYS` (90) past the last show it listed. `venue/pages.json`
remembers which pages exist, how to render one with no rows, and that date.
Before this, a page was deleted the night a room dipped under 3, and the rooms
that rank are exactly the ones that hover at 0–2 in a 30-day window: the
2026-11-25 Search Console audit found 13 of the 25 venue pages Google was
serving deleted, 17% of all impressions — Rodeo West, the site's most-shown
page, had been created on Oct 19 and deleted on Nov 19. That file was seeded
by hand once, with those 13 recovered from git history; the nightly run owns
it from then on. If it goes missing the loader bootstraps from the venue
directories on disk, so nothing is pruned for being unregistered.

**City pages follow the same rule, since 2026-11-27** (`CITY_KEEP_EVENTS`,
`CITY_GRACE_DAYS`, `city/pages.json`): earned at `CITY_MIN_EVENTS` across
`CITY_MIN_VENUES`, kept while the city has any event, dormant for 90 days
after. It matters more for cities than for venues because `_site_nav()`
lists every city page on every page: Addison and Richardson were created and
deleted on consecutive runs, each flap rewrote all ~760 generated pages, and
IndexNow was sent 758 and 771 "changed" URLs on two nights running. A city
going dormant now changes only the pages that listed its events.

**A dormant page is noindexed — unless people search for the room by name.**
`venue_keep_indexed` in `feeds.json` (since 2026-11-30, `_keep_indexed_venues()`)
lists venue slugs that stay **indexable, in the sitemap and undeleted** while
they list nothing: the grace period never applies to them, and the page says
"nothing on the calendar right now" instead of promising upcoming shows. The
reason is Rodeo West Dallas: the Nov 2026 Search Console audit had it as the
site's most-shown page (644 impressions in 28 days, ~460 of them for "rodeo
west" and its spellings, position ~11) at the moment its ticketing feed — one
to three shows a month — ran dry and the page went dormant and noindexed.
Noindexing the page that ranks for the venue's own name protects against thin
content at the price of the standing; the page is not thin in the sense the
rule exists for. **Add a slug only on Search Console evidence** (the audit's
Pages table), never because a room is big: an empty indexable page for a room
nobody searches is exactly what the rule is there to stop. A slug that matches
no published page prints a `WARNING` in the nightly log, since a typo looks
the same as a working entry. `scripts/test_venues.py` covers it.

**`venue_facts` in `feeds.json`** (since 2026-12-08) puts a hand-checked
address, directions link and one line about the room on a venue page, for
pages that rank while empty. Its `aka` puts the name people search ("Bass
Hall") at the front of the title. Read `_venue_facts_note` before adding one.

**`venue_redirects` in `feeds.json`** (since 2026-12-24) forwards a retired
venue slug to the same place's current page, for old spellings Search Console
still lists as 404s. The stubs have no inbound links on purpose: skip them in
the orphan audit, as for renamed event pages.

After the grace period `write_venues()` **deletes** the directory
(`_prune_stale_venues()`). Without it a venue that went
quiet kept serving a 200 while dropping out of the sitemap and every listing —
an orphan Google can never confirm. It refuses to prune when it would delete
more pages than it kept, on the same reasoning as `COLLAPSE_GUARD_RATIO`.

Every generated page loads the homepage's fonts (`_FONT_HEAD` + `_FONT_CSS`);
a new template that inlines `_PAGE_CSS` needs `{_FONT_HEAD}` above it. `/event/`
has a sticky row of date links.

`/this-weekend/` has its own listing (`_weekend_listing()`, since
2026-12-08): Saturday and Sunday headed separately, **every** listing, shows
first and city-calendar programs under a sub-heading. **On a Sunday it lists
that day alone** (`_this_weekend()`), as the homepage's `nextWeekend()` does;
it used to jump to next weekend. The shared 60-title A-Z
list stopped partway through Saturday on a 167-title weekend. The other hubs
and venue pages still list one row per title, up to `LIST_MAX` (400, was 60
until 2026-12-08), and say how many are left out if it is ever reached.

Each day on `/this-weekend/` opens with up to four photo picks
(`_day_picks()`, since 2026-12-16), scored like the homepage's `pickScore()`;
change one scorer and look at the other. The full list follows.

The homepage runs a `?q=` link as a search (venue pages' "See all events at"
button), SAVED owns a history entry so Back leaves it (`openSaved()` /
`savedPopped()`), and removing an event from SAVED offers UNDO.

The homepage's THIS WEEKEND is a two-day view (since 2026-12-15):
`state.weekend` with `state.date` on the Saturday. Code that means "the events
on screen" reads `viewList()`, and code that means "this event's date" reads
`dateOf(a)`; `state.date` alone is Saturday for a Sunday row. Generated pages
open with `_SITE_HEADER`.

`/tonight/` has its own listing too (`_tonight_listing()`, since 2026-12-15):
starts from 5 PM first in time order, then untimed, then "Earlier in the day".
It was the shared name-ordered list, which put morning storytimes up top.

The homepage shows **picks** above the list (`renderPicks()`, since
2026-12-15): up to four of the day's events scored as a night out, only on an
unfiltered single day. **Paid pins render in
`#pinned`, above the picks** (since 2026-12-22): `/advertise/` sells the first
thing on the page. On the weekend view a pin shows only on its own day's tab.
**Search** forgives one typo and knows a few nicknames
(`searchQuery()`, `SEARCH_ALIASES`), and when the day has no matches the other
dates' matches are the results.

Also since 2026-12-15: **SAVED lists saved events across all upcoming dates**
(`loadSaved()`; a uid carries no date). **The weekend view shows one day at a
time** (`weekendSplit()`), with hand-written places open 6+ hours folded away;
a search looks at both days. **(Late-evening picks: see "the day ends at 3 AM".)** Search
matches from the start of a word, auto-corrects only a dropped, added or
swapped letter in words of 6+, and offers a wrong-letter guess as "did you
mean". `refile_category()` re-files feed rows with a clear signal (stand-up
to `comedy`, The Nutcracker out of `festival`) after dedupe in `main()`.

Since 2026-12-15, also: **no standing `ACTIVITIES` entry for a pro team** (they
claimed games on nights with none). On Dec 24, 25, 31 and Jan 1 a hand-written
place says "check hours" unless it has a `hoursOn` entry for the day (`null` =
closed) or lists it in `holidayOpen`; only add either from the place's own site.
City districts match their own city only, and never a street ("Uptown Blvd").
`says_free()` and `place_from_description()` set `cost: 0` and a display-only
`place` from a listing's own words. The Christmas topic page is grouped by day
(`highlights` in `feeds.json`). The nightly commit includes `index.html`.

A search result on another date **opens over the results** (`openDrawer()`
with `_day`) and must not move `state.date`, or Back strands the visitor on
that day. On a phone `body.searching` hides what sits between the search box
and the results. The drawer lists a run's other performances
(`fillDrawerDates()`), and an empty filtered day names the next date that
matches (`fillNextMatch()`).

SHARE sends the show's `/event/` page when it has one, else a `?date=&e=`
link; an open event always carries its date in the URL. `is_not_event()` /
`isNotAnEvent()` drop parking passes, arena suites and closure notices.
City-calendar rows titled for adults or seniors are re-filed from `family` to
`community`. Oak Cliff and East Dallas are not Bishop Arts or Lower Greenville:
those districts match their own names only.

**A dallasites101 run is listed on each day it is on** (`_run_days()`, since
2026-12-15). The page's `"recurrence"` field gives daily or weekly, but it says
daily for things that are not, so the listing's own words win: "on Wednesdays"
is Wednesdays, "one night only" is its one named date, a series of "four teas"
is left on the single day the RSS gives. Where only the ticket page has the
real dates, add them to `run_schedules` in `feeds.json`. Later days go in
`_D101_EXTRA`, outside the source's yield, so January is not a collapse.
Event pages show the price and a Directions link; search treats "christmas"
and "holiday" as one word.

Since 2026-12-16, on the homepage: an unfiltered list folds **places open all
day** and **daytime city-calendar programs** into one row each
(`splitFolds()`; any search or filter unfolds them). On a phone, FILTERS and
DISTRICTS open as **bottom sheets** (`openFilters()`, `openDistrictPanel()`);
in the page flow both opened below the fold and looked broken. The first quick
button reads TODAY until 4 PM (`todayWord()`). Picks treat a portrait or square
image as a flyer and score it down (`measurePickArt()`). A listing with no
description gets "more at this venue" and "also that night" in its drawer
(`fillThinDrawer()`). SAVED has no date or filter controls, so no filter
applies to it. Event pages have Save and Add to calendar (`_event_actions()` +
`js/share.js`); Save writes the same `rjdd:faves` keys as `toggleFav()`.

**Holidays** (`holiday_rules()`, since 2026-12-16): city calendars don't pull
their weekly programs for holidays, so a city row is dropped on Dec 25 and Jan 1
unless its title is about the holiday, and on any date if it is only the
holiday's name. A listing repeated on 4+ dates gets `checkHours` on Dec 24, 25,
31 and Jan 1; `sources.js` carries it through and the homepage shows it as the
"check hours" note. Christmas-type topic pages (`highlights`) open with photo
cards (`_season_cards()`).

On a phone **an open bottom sheet owns a history entry**, so Back closes it
(`syncSheets()` / `sheetPopped()`). `_sheetLeaving` stops a second
`history.back()` before the first lands, which would leave the site, and
anything that scrolls after a sheet closes goes through `afterSheet()`.
`<main class="booting">` hides the list until the picks have their height
(`settled()`), for at most ~1s: while the feed is still loading
`reservePicks()` draws empty cards in the picks' place, which is what keeps
layout shift at zero without hiding the list on a slow connection. The open
submit form owns a history entry too (`openSubmit()`), and closing it keeps
what was typed.

**On the homepage the day ends at 3 AM** (`siteToday()`): at 12:40 on New
Year's morning "today" is still Dec 31, and `nowMins()` counts past 24:00 to
match. Ask what day it is through `siteToday()`, never `new Date()`. From 9 PM
the picks stay tonight's while three or more are still on, and only then
become tomorrow's.

On the homepage, **opening an event pushes a history entry** so Back closes
the drawer (`openDrawer()` / `closeDrawer()`); `syncUrl()` must keep passing
`history.state` through. **Search also lists matches on other dates**
(`renderOtherDates()`), each date built the same way as its own day view.

A hub page with **no listings** is written and stays linked from `_site_nav()`,
but gets `robots: noindex,follow` and is held out of the sitemap until it has
something (`emit()` / `_hub_html()`). Boilerplate-plus-nav is what Google parks
in "Discovered - currently not indexed"; this says so honestly instead, and
reverses itself the first night the district books an event. The run prints
which hubs it held back.

`main()` also calls `prune_eventbrite()`, which drops finished events from
`eventbrite.json`. That file is hand-refreshed (Eventbrite 405s datacenter IPs)
so nothing else ages it out — by 2026-08-27 all 168 rows had expired and every
visitor was downloading ~30 KB gzipped of them to render nothing. Pruning needs
no network, so CI can do it even though the refresh can't. **An empty
`eventbrite.json` means the source needs a hand refresh**, not that it broke.

`write_hubs()` calls `write_venues()` **first** — it populates `_VENUE_PAGES`,
which `_hub_row()` reads to link listings to venue pages. Reorder that and the
links silently vanish. A venue needs `VENUE_MIN_EVENTS` (3) upcoming events to
get a page; `_is_real_venue()` rejects district labels (`area` sometimes
reports "Lower Greenville"), **bare city names** and touring shows that pose
as venues. The city check reads `DFW_CITIES` and matches exactly, so a venue
that legitimately carries a city in its name ("Arlington Music Hall",
"Addison Improv") still passes. It was added 2026-09-11 when
`fetch_civicplus` — whose `area` is a bare city — would otherwise have built
`/venue/garland/` from 46 library programs and `/venue/cedar-hill/` from 94.

The **$25 one-event boost** (since 2026-12-22) is `boost_rate` in
`partners.json`, shown on both pages and in `notify_submitter.py --boost`; the
submit modal in `index.html` repeats the price by hand. The template for adding
a paid one is above `SPONSORED` in `js/data.js`.

`/advertise/` and `/submit/` read `CONFIG` values from `js/data.js` at **build
time** — after changing an endpoint there, regenerate the page.

## Share and follow

Since 2026-12-11 every generated page's `_site_nav()` carries a `/ SHARE` row
(`_share_links()`: a "Send to a friend" button and a Facebook sharer link) above
`/ FOLLOW`, and loads `js/share.js` with `defer`. The homepage has a
follow-and-share strip generated by `write_home_social()`. The button uses the
native share sheet where there is one and copies the link elsewhere; the
Facebook link is plain HTML and `nofollow`. `js/share.js` is the one script for
both, and nothing else on the site is JS-only for sharing. The nightly commit
includes `index.html` (since 2026-12-15), so a change to `SOCIAL` reaches the
homepage strip on the next run. Event pages also carry the same two
links right under the tickets button (`.share-top`, from `_share_links()`;
`_mark_ended()` leaves them alone). The event drawer's
SHARE button is separate (`shareEvent()` in `js/app.js`).

Changing `_site_nav()` rewrites every generated page: expect the first nightly
run after a change like this to send IndexNow ~760 URLs and move every
`<lastmod>`. That is a one-off, not drift.

## Internal links are the crawl budget

Search Console had all 56 sub-pages in "Discovered - currently not indexed" on
2026-07-23: Google had crawled the homepage and nothing else. Nothing was
technically wrong — 200s, canonicals, valid sitemap — the site just had almost
no internal linking, and on a domain this new that is the whole signal. The
homepage linked 3 of 15 districts and 0 of 38 venue pages; venue pages linked
only to `/`, `/submit/` and `/advertise/`, so every crawl path dead-ended.

Every generated page now carries `_site_nav()` (all hubs, all districts,
`/venue/`), venue pages carry a district breadcrumb plus same-city siblings,
and `/venue/` is a permanent parent for all of them. **Keep the audit at zero
orphans** — no page below the homepage should depend on a listing row for its
only inbound link, because those rows move every night:

```python
import re, pathlib, collections
pages = {}
for f in list(pathlib.Path('.').glob('*/index.html')) + list(pathlib.Path('.').glob('*/*/index.html')) + [pathlib.Path('index.html')]:
    u = str(f.parent).replace('.', '').strip('/')
    pages['/' if not u else f'/{u}/'] = {h.split('?')[0] for h in
        re.findall(r'href="(/[^"]*)"', f.read_text().split('</head>', 1)[-1])}
inbound = collections.Counter(l for s, ls in pages.items() for l in ls if l in pages and l != s)
print([u for u in pages if not inbound[u] and u != '/'])   # must be []
```

**The site links out to the accounts too, since 2026-09-10.** Until then the
funnel ran one way: three posts a day pushed traffic to the site and not one
of the 72 pages linked back to either profile, so everyone who arrived from
search left without knowing the accounts existed. `SOCIAL` in
`fetch_events.py` is the single definition and `_site_nav()` puts a `/ FOLLOW`
row on every generated page. index.html is hand-written, so it mirrors that
list in **two** more places — the `Organization` node's `sameAs` and the
footer's `/ CONNECT` column. **Change one, change all three.** (The homepage's follow-and-share strip is
generated from `SOCIAL`, so it is not a fourth copy.) `sameAs` is the
half that matters to Google: it is what ties the domain and the profiles into
one entity, and nothing else on the domain asserted the connection.

These are the only external links in `_site_nav()`, and they do not affect the
orphan audit above — it counts only hrefs that resolve to a page in this repo.

**`og:image` is per-page on listing pages**, via `_og_image()`. Every generated
page used to ship the same `og-image.png`, so a share of any one of them — a
text, a DM, a Facebook post — looked identical to a share of every other. Hub
and venue pages now use their top listing's own art, falling back to the site
card when the page has no events or the top row has no image. That art is the
promoter's, exactly as it already appears in the same page's Event JSON-LD, so
it asserts nothing new — which is a different question from `social_card.py`'s
refusal to build the *daily post* out of the same images. The `/venue/` and
`/city/` directories, `/advertise/` and `/submit/` keep the site card: they are
not listings, so there is no "top event" whose art would mean anything.

**Links to a filtered homepage (`/?date=`, `/?q=`, `/?city=` …) are
`rel="nofollow"`**, added by `_write_page()` (since 2026-12-08). Each is a copy
of `/` to a crawler, and they were 141 of 146 "Page with redirect" URLs. A new
link of that shape needs nothing extra. `feed.xml` and `calendar.ics` still
use `?e=` permalinks.

Those links must be in the **served HTML**, not rendered by `app.js`. Google
defers JS rendering to a second queue and a new domain does not get to the
front of it — that is why the district block in index.html is generated into
the markup rather than built from `DISTRICTS` at runtime.

## Do NOT run `main()` locally

`scripts/fetch_events.py` needs `TICKETMASTER_KEY` / `SEATGEEK_CLIENT_ID`,
which live in repo secrets, not on this machine. Running `main()` here
overwrites `live-events.json` with a fraction of the data and regenerates
every hub page from it.

Test individual fetchers instead:

```python
import sys; sys.path.insert(0, 'scripts')
import fetch_events as F
from datetime import datetime, timedelta, timezone
start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
F.fetch_ics_feeds(start, start + timedelta(days=30))   # or write_submit(...), etc.
```

## Dedupe — the highest-risk code in the repo

Lives in `dedupe()` / `_same_event()` / `_norm_name()` / `_venue_tokens()` in
`fetch_events.py`, mirrored in `js/sources.js`. **Both layers must agree.**

`_same_event()` requires **all three**: a shared meaningful title token AND
venue-token equality-or-subset AND start times within 90 minutes.

- **One exception, for a row with no venue to compare, since 2026-12-15**
  (`_same_listing()` / `_sameListing()`): same normalized title, date and
  known start minute, one side venue-less (bare DFW city or state-only
  `area`), and 12 words in a row shared between the descriptions. The row
  with the venue is kept, even if it came second. All four are required;
  `scripts/test_dedupe.py` pins them. Replayed over the 128 feeds published
  Oct 15 - Dec 15, it removed 4 rows.
- **A second exception, for one building under two names, since 2026-12-15**
  (`_same_named_place()` / `_sameNamedPlace()`): same normalized title, date
  and known start minute, the title ends "at [the] <word>", and both venue
  names contain that word ("Apothecary Social at The Statler" / "Statler
  Hotel"). This is not an alias, because the building has several rooms.
  Replayed over the feed that day, it removed 1 row.
- **A third exception, for a What's Up Fort Worth copy of a Ticketmaster show
  with only a city for a venue, since 2026-12-16** (`_same_city_copy()` /
  `_sameCityCopy()`): same title and known start minute, those two hosts, and
  the bare city appears in the other row's `area`. Not for other hosts.
- **Before dedupe, `rename_split_shows()` gives one show one title**, from
  `title_aliases` in `feeds.json` (Bass Hall's Nutcracker came under two names,
  Cosm's afternoon showings as "Matinee: ..."). A new event page slug follows
  from the title, and the old page becomes a redirect by itself.
- **`rename_split_shows()` also drops a row's own date from the end of its
  title** (`_undated_title()`, since 2026-12-24): "Legacy of the Longhorn
  12/21" and "12/22" were a page per night. `_undated_slug()` forwards pages
  already published that way, ended ones included.
- **Before dedupe, `drop_misfiled()` applies two lists from `feeds.json`:**
  `venue_mixups` (SeatGeek files some Addison Improv shows under Hyena's
  Dallas; dropped only with a same-minute, shared-title twin at the real club)
  and `blocked_listings` (a source still publishing a show that is over, or,
  with a `date`, one wrong row on one night: a second title for a show already
  listed, or a wrong start time, checked against the venue's own calendar). The
  log prints `SEASON CHECK:` for descriptions that say "this summer" out of
  season or "through September" in the months after it; those are for a person
  to check.
- Every clause is load-bearing. Dropping the title-token check merged two
  different comedians playing the same room at the same nominal time.
- **Seasonal words are not a shared title word, since 2026-12-01.**
  `_SEASONAL` (holiday, christmas, xmas, festive, winter, new, year(s), eve,
  nye, merry, santa) is removed from the title tokens by `_title_tokens()`,
  title side only — `_venue_tokens()` is untouched. A single-venue source
  always passes the venue clause, so "holiday" alone merged two different
  Lost Oak events 30 and 60 minutes apart. One case is deliberate:
  a title made **only** of seasonal words ("Christmas Eve") keeps them, or
  identical all-seasonal titles could never merge in `js/sources.js`, which
  has no identical-title pass. Titles sharing **only** a seasonal word do not
  merge at all. From 2026-12-01 to 2026-12-22 they still did when the venue
  tokens were equal and both start times were the same known minute (the case
  of two sources wording one show differently); that branch never fired on
  the Dec 1 data and its first real firing was wrong: "CTRL Room NYE" and
  "Tree Haus NYE", two rooms the club reports as one venue, both at 9:00 PM,
  so Tree Haus NYE was dropped. It was removed in both layers. Near misses
  are listed twice, which is visible; a wrong merge loses an event, which the
  orphan audit cannot see. Over 2,518 rows on 2026-12-01 the change kept
  exactly the two Lost Oak rows, and Python and the `sources.js` loop (run in
  Chromium) kept the same 1,497; on 2026-12-22, over 1,819 rows, removing the
  branch changed exactly one row in each layer (Tree Haus NYE), 0 orphans.
  Mirrored as
  `_SEASONAL` / `_titleTokens()` / `_sameEvent()` in `js/sources.js`.
- **A date written into a title is not a title word, since 2026-12-22.**
  `_norm_name()` (and `_dedupeKey()` in `js/sources.js`) drop `12.26.26`,
  `1-15-27` and `12/26` forms before the punctuation is stripped. CTRL Room
  titles its shows "Zillamatic at CTRL Room 12.26.26", so two different shows
  the same night shared "12" and "26", and because the club reports one venue
  name for both rooms (CTRL Room / Tree Haus) that was the whole match: the
  club's Dec 26 and Jan 15 Zillamatic nights were dropped by dedupe for weeks
  while its calendar listed them. Only date-shaped runs are removed ("Studio
  54", "Super Bowl 60", "7.5" stay). Over 1,818 rows (curated + feed + every
  keyless source) the only row that changed in either layer was the restored
  Dec 26 show, with 0 orphans. `test_dedupe.py` pins it. The Dec 31 NYE pair had a separate cause, see
  the seasonal bullet above.
- The 90-minute window deliberately keeps a 2 PM matinee separate from the
  8 PM show. Don't collapse it back to a name+date key — that silently ate
  14% of events when `sources.js` did exactly that.
- Renamed venues share no tokens, which no normalization fixes. Add the
  rename to `venue-aliases.json` as **data** rather than loosening
  `_same_event()`. Never alias two rooms in one building (House of Blues vs
  its Cambridge Room) — they run different shows the same night.
- **The identical-title pass checks venues too, since 2026-10-02.**
  `dedupe()`'s cheap first pass (same normalized title + date + compatible
  time) compared no venue, so same-titled events in different places merged:
  McKinney's National Night Out into Cedar Hill's, Garland library branches'
  storytimes into each other, UNT's two simultaneous chamber concerts. It now
  uses `_venues_compatible()`, the same rule as `_same_event()`.
  `js/sources.js` never had that pass, so until then the two layers
  disagreed; over 1,582 rows (live feed + every keyless source) they now
  keep the same 1,101, date for date. A true duplicate that only the old
  pass caught is one venue under two spellings — fix it with an alias
  (Tannahill's, Punch Line Irving and Arlington Improv were added that day;
  the last one only showed up in the first real run, as 10 duplicate
  listings — the live feed is post-dedupe, so offline checks cannot see a
  merge whose losing side left no rows). Every pair the venue check splits is
  printed in the nightly log under `dedupe: N same-title pair(s) kept apart
  by venue`; **read it after changing anything here**.
  `scripts/test_dedupe.py` pins the cases.
- **An alias variant written with its `" - City"` suffix is keyed in full.**
  `_venue_key()` drops that suffix, so "Improv Comedy Club - Arlington" and a
  SeatGeek "Improv Comedy Club - Addison" would share one key and an alias
  would hijack the other city's club. The loader keys such a variant with
  the suffix (`keep_suffix=True`) and lookup tries that first; variants
  without one behave as before. **Look aliases up only through
  `_canonical_venue()`** — until 2026-10-20 venue pages and `organizer.url`
  used the plain key, so suffixed aliases deduped but never reached them. Mirrored in `_loadVenueAliases()` /
  `_venueTokens()` in `js/sources.js` — the two layers produced identical
  venue tokens for all 174 venue strings in the feed (hashed in the
  preview). Old JS reading a new alias file DOES hijack Addison, so ship the
  two together.

**Audit after any dedupe or alias change** (must be 0 orphans):

```python
combined = F.dedupe(live + new_rows)
kept = {id(r) for r in combined}
toks = lambda n: {t for t in F._norm_name(n).split() if t not in F._STOP and len(t) > 1}
orphans = [r['name'] for r in live + new_rows if id(r) not in kept
           and not any(s['date'] == r['date'] and (toks(r['name']) & toks(s['name']))
                       for s in combined)]
```

## Sources

Configured in `scripts/feeds.json`; see its `_readme` and the module docstring
in `fetch_events.py`, which also records **sources already evaluated and
rejected** so they don't get re-probed.

- All city-reporting sources are gated through `is_dfw_city()`. The lat/long
  radius sent to Ticketmaster/SeatGeek is **not** trustworthy on its own.
- Eventbrite answers 405 to datacenter IPs (not UA-based), so it is refreshed
  by hand via `scripts/fetch_eventbrite_local.py`, never in CI. Since
  2026-11-13 a weekly **scheduled task on this Mac** runs it with
  `--publish`: pull, refresh, and commit + push `eventbrite.json` only if
  `validate()` passes (≥ 50 rows, every date valid and not past, every row a
  DFW city and an http(s) link, no email address anywhere — the repo is
  public). Any failure writes and pushes nothing and exits non-zero. It only
  runs while the Claude app is open; a missed week runs on next launch.
- Do214's parser is written but **disabled**: it 403s all non-browser UAs and
  their ToS forbids scraping. Don't enable it by faking a User-Agent.
- Dallasites101 (`fetch_dallasites101`) discovers events via `/event/rss/`
  (its `/calendar/` page was rebuilt as a client-rendered widget sometime
  after 2026-07-21 and stopped shipping any `/event/` links server-side,
  silently taking the scraper from ~8 events/night to 0 until this was
  caught and fixed 2026-08-27) then follows each RSS `<link>` to the
  per-event page's JSON-LD — no bulk API. Small yield (~8), no key,
  `Crawl-delay: 2` in its robots.txt is honored with a `time.sleep(2.0)` per
  event page. **Each RSS item is one occurrence, and its `pubDate` is the day it falls
on** — unlike CivicPlus, where `pubDate` is a publication stamp. A run's
page carries the run's FIRST day as `startDate`, so on Thanksgiving week
2026, when the whole window was ongoing holiday runs (Tour of Trees,
Rudolph, Christmas in the Garden), all 30 read as past and the source
zeroed. A run already under way is now listed on its item's `pubDate` (if
inside the run and the window), with "Runs X – Y." opening its description
— that day only, since a run's range does not say which days have a show.
Its JSON-LD has no time-of-day and no ticket link; both are
  recovered from a `var time = "..."` string and an embedded `"Tickets
  URL"`/`"admission"` blob in the page source. The RSS feed has no category
  or pagination query params — `?category=`, `?page=` are silently ignored —
  it's a fixed ~30-item rolling window, not a filterable query. Around
  2026-09-20 its JSON-LD became one `@graph` (Organization/WebSite/WebPage/
  Event) with `image` as an `ImageObject` — `report_parse_health()` caught it
  as 30/30 `not_event`; the parser now accepts both shapes. CultureMap
  Fort Worth was evaluated the same day (2026-07-21) and rejected
  (client-rendered shell, no feed) — see the module docstring before
  re-probing either.
- A run that produces fewer than half the previous file's events refuses to
  write (`COLLAPSE_GUARD_RATIO` in `fetch_events.py`, main()) and exits
  non-zero instead — this is almost always a dead API key or a source's
  markup changing, not DFW actually going quiet. The Action then fails
  visibly rather than silently pushing a gutted site.
- **That guard watches the TOTAL, which cannot see one source die.** On
  2026-09-11 all six Prekindle pages 404'd in one run — Granada, Sundown,
  Kessler, Poor David's, Three Links, Trees, 68 events of independent live
  music — and the feed still came to 97% of the previous night, so nothing
  went red and the site published without them. An aggregate number is blind
  to a component failing, the same way a lumped "filtered" counter disguised a
  city-parsing bug in `fetch_civicplus()` the same day.

  `check_source_health()` records each source's yield in `source-counts.json`
  and compares it against a **rolling baseline** — the low median of that
  source's last `SOURCE_HISTORY_RUNS` (14) yields, kept in the same file's
  `history` array. It alarms when a source whose baseline is at least
  `SOURCE_ZERO_FLOOR` (3) produces **zero**, or when one whose baseline is at
  least `SOURCE_DROP_MIN` (25) falls below `SOURCE_DROP_RATIO` (50%). The
  zero rule is the one that matters; partial drops are noisy because venues
  really do go quiet, and `seated` legitimately returns 0–1 most nights, which
  is why the floor exists at all.

  **It compares against the median, NOT the previous run**, and both halves of
  that are load-bearing. Until 2026-09-13 it used the single previous run, and
  that guaranteed a weekly false alarm: `dallasites101` is a fixed ~30-item
  rolling window, so on Saturday 2026-09-12 seven of its eleven rows were that
  same Saturday's markets and mixers. Sunday's run dropped all seven as
  past-dated, yielded 4, and tripped the 50% rule against Saturday's peak —
  a red job with nothing wrong, no error logged, and the parser untouched. For
  any source whose events cluster in time, the previous run is systematically
  the high-water mark. **`SOURCE_DROP_MIN` was raised 10 → 25 in the same
  change**, to sit above the small feeds' weekend peaks: the floor's whole
  purpose is to exempt sources for which a 50% swing is a normal week.

  The same previous-run comparison had the opposite bug, silently: a source
  that went dark alarmed **exactly once**, because the next run read the `0`
  it had just written as its own baseline and `was >= SOURCE_ZERO_FLOOR` went
  false. The alarm switched itself off while the source stayed dark — the
  worst possible behaviour for a check whose only job is visibility. The
  median keeps reading the healthy days, so the job stays red until the source
  actually comes back.

  **A yield is a proxy for health, not a measurement of it**, and
  `check_source_health()` reads nothing but yields. dallasites101 can
  legitimately report 4 one day and 11 the next; it can also report 4 because
  26 of 30 pages stopped parsing, and no yield check can tell those apart. A
  scraper that follows links and parses each page survives a site redesign
  without raising, without hitting zero, and with a count that reads like a
  quiet week — which is exactly how it went to 0 unnoticed on 2026-08-27.

  So `report_parse_health()` alarms on the parse-failure **rate**, separately
  from yield. A fetcher counts its per-page outcomes and splits **faults**
  (fetch failed, no JSON-LD, bad JSON, wrong `@type` — the template moved)
  from ordinary **filters** (`past`, `off_area` — the page parsed fine and the
  event simply isn't ours). It alarms when faults are at least
  `SOURCE_UNPARSED_RATIO` (50%) of at least `SOURCE_UNPARSED_MIN` (5) fetched
  pages, and the alarm lands in the same `source-counts.json` → `sourcecheck`
  path as a yield collapse. **Splitting faults from filters is the whole
  point** — lumping them is the same mistake as the single "filtered" counter
  that disguised the `fetch_civicplus` city-parsing bug. `fetch_dallasites101`
  now prints `4 events from 30 links (26 past)` and is the worked example.

  Since 2026-10-02 every template-parsing scraper reports, each in the unit
  where a template change actually shows (`unit=` on `report_parse_health()`):
  **CivicPlus** per city in feed items (no title/`Event date:` block, bad
  date) plus the six feeds as a whole (fetch failures — one city is a blip);
  **Prekindle** in venue pages (fetch, no JSON-LD, bad JSON) and in listed
  events (no name or `startDate`); **singles** and **ICS** in events, per page
  or feed. Ticketmaster, SeatGeek and Seated are keyed APIs, not templates,
  and are left to the yield check. `test_source_health.py` covers each with a
  healthy, a broken and a filters-only fixture. The CivicPlus counters
  surfaced a real gap on day one: multi-day items use `Event dates: X - Y`,
  which `_CP_DATE` didn't read, so every run was silently dropped — fixed the
  same day, see the CivicPlus bullet below.

  **A multi-feed source also records each feed's yield**, as
  `ics_feeds (<host>)` beside the `ics_feeds` total (`_SUB_YIELDS`, since
  2026-10-02), and each gets its own rolling baseline. The total alone could
  not see one feed die: UNT's ~60 events keep it far above zero, and losing
  What's Up Fort Worth's ~25 is not even a 50% drop. A feed records **0
  before it is fetched**, so one that never answers still has a key — an
  absent key has no baseline and can never alarm. The printed total skips
  `"name (part)"` keys so nothing is counted twice. New feeds get a baseline
  after their first run. **Prekindle does the same per venue** since
  2026-11-04 (`prekindle (<venue>)`): its total slid 74 → 50 through October
  while Three Links (moved to TicketWeb) and Sundown at Granada (stopped
  ticketing) each sat at 0, and neither rule could see it — a gradual slide
  never trips the 50% rule, and one dark venue never zeroes the total. Both
  were removed from `prekindle_pages`; `_prekindle_note` in `feeds.json` says
  why. With four venues left, Prekindle's page-level parse check (which needs
  `SOURCE_UNPARSED_MIN` 5 pages) can no longer fire; a broken page now shows
  as that venue's yield going to 0.

  **A feed whose host answers with something that is not the feed is
  "blocked", not dead** (since 2026-11-04). whatsupfortworth.com is on
  SiteGround, and since `cache_bust` sent every request past its proxy cache
  it hands the runner a ~205-char HTML page — apparently its anti-bot
  challenge — on about one run in four, while the same URL serves the
  calendar to anyone else. A 200 with no `BEGIN:VCALENDAR` therefore
  **carries forward** that feed's rows from the previous `live-events.json`
  (matched by the row link's host, still inside the window) via
  `_carry_forward()`, records the key in `_BLOCKED`, and prints the whole
  page. `check_source_health()` turns that into a `SOURCE NOTE` rather than
  an alarm until it has lasted `BLOCKED_ALARM_RUNS` (3) runs in a row, keeps
  the blocked 0 **out of the baseline history** (`"blocked"` on the history
  entry is what `_blocked_streak()` reads), and carrying stops after
  `BLOCKED_CARRY_RUNS` (4) so listings never go more than ~2 days stale.
  A fetch that *fails* — timeout, 404, refused — is not a block and alarms
  exactly as before. **Never answer the challenge or pose as a browser**;
  the real fix is the host allowlisting the fetcher's User-Agent.

  **It writes, it does not raise.** A source going dark must never cost the
  site its nightly refresh — `/tonight/` serving yesterday is worse than a
  feed briefly short one venue class. The workflow runs
  `fetch_events.py sourcecheck` as its **last** step, after the commit, with
  no `continue-on-error`: that is the one thing in that workflow meant to turn
  the job red. Failing inside `main()` instead would skip the commit and leave
  the site stale, which is backwards.

  When it fires, check the source's URL and whether it rate-limited **before**
  changing code: those Prekindle 404s cleared on their own within the hour,
  and three dispatched runs in one afternoon were the likely cause.
- **CivicPlus city calendars** (`fetch_civicplus`, `civicplus_sites` in
  `feeds.json`) — nineteen DFW suburbs all publish the same RSS at the same
  path, so this is **one parser for nineteen sources** and another city is one
  `{site, city}` line. The original six (Garland, Cedar Hill, Grapevine,
  McKinney, Frisco, Lancaster) were joined on 2026-11-13 by nine Dallas-side
  cities (Highland Park, University Park, DeSoto, Mesquite, Rowlett,
  Duncanville, Coppell, Balch Springs, Prosper; ~150 more rows), and four
  Tarrant cities (Mansfield, Southlake, North Richland Hills, Bedford). A
  site entry may carry **`skip_locations`** — Location-block substrings
  dropped as a filter, counted apart from municipal and off-area. Bedford
  uses it for its senior center (`3524 central dr`, ~110 classes a run whose
  titles share no word to skip on, ~95% of the feed). **Read
  `_civicplus_note` in `feeds.json` before probing another city**: it lists
  which ~40 were tried, which 403 the fetcher (Richardson, Carrollton,
  Lewisville… — leave them), and which are thin or noise. ~500 events a run, the library/parks/rec layer
  the ticketing APIs never list. Public records from municipal governments, so no ToS question.

  **The RSS `pubDate` is NOT the event date** — it is when the listing was
  published, and Garland's first item carried 22 May for an event on
  11 September. The real date, time and address are inside the HTML-escaped
  `<description>` on a fixed CivicPlus template. Parsing `pubDate` would file
  every event under the wrong day while the feed still looked healthy.

  **Read the city from its own line.** The first version ran the regex over
  the flattened Location block and greedily matched `"Broadway Blvd. Garland"`
  out of `"4845 Broadway Blvd. Garland, TX 75043"`, which is not a DFW city —
  so `is_dfw_city()` silently dropped 104 of Garland's 105 events. Grapevine
  was the only city that appeared to work, purely because its block carries no
  street line. The counters print `municipal` and `off-area` **separately**
  for exactly this reason: one combined "filtered" number is what disguised a
  parsing bug as a working noise filter.

  **`area` is "&lt;location line&gt;, &lt;City&gt;" and that is load-bearing for
  DEDUPE.** The first version used the bare city, and because every row from
  one city then had identical `_venue_tokens()`, the venue clause in
  `_same_event()` was neutralised — two unrelated Garland library programs an
  hour apart merged on a shared title word like "Library". That silently ate
  **66 of 356 rows, 57 of them Garland's**, and the orphan audit does not
  catch it: over-merging looks exactly like a correct merge to that check.
  Using the location line dropped it to 35.

  The line above the city is a street for most cities, an actual venue name
  for some (Lancaster), and absent for others (Grapevine). `_is_real_venue()`
  rejects the street-shaped ones so no `/venue/4845-broadway-blvd/` is built,
  while a real name like "Lancaster Veterans Memorial Library" earns a page.
  Grapevine keeps the bare city and still over-merges slightly (1%).

  **`_cp_venue_from_title()` lifts the venue out of the title**, which is what
  finally fixed the rest. Garland appends the branch to every listing ("…at
  the North Garland Library"), so two different programs in one building
  shared `{garland, library, north}` and merged — the title clause degenerates
  when a source repeats the venue in every title. Moving it into `area`
  improves both halves at once: dedupe gets a real venue to compare, and the
  listing shows "North Garland Library" instead of a street number. Loss went
  **66 (bare city) → 35 (address line) → 17**.

  The phrase must look like a PLACE, not merely follow the word "at": its
  first or last word has to be in `_CP_VENUE_WORDS`. "Days at Dogwood Canyon
  Podcast" ends on "Podcast" and is left alone; "at Dogwood Canyon" is not.
  Spanish puts the type first ("de la Biblioteca Central"), which is why both
  ends are checked — and those are the SAME buildings as the English names, so
  they are aliased in `venue-aliases.json` rather than special-cased here.

  Side effect, and a welcome one: Garland and Cedar Hill now clear
  `CITY_MIN_VENUES` and get their own `/city/` pages, because the library
  branches are real distinct venues. Five new venue pages come with it
  (the three Garland branches, Central Library, Dogwood Canyon) — that is the
  intended trade, not drift.

  **Multi-day items** (`Event dates: X - Y`, `_CP_DATES`) become **one row
  per day** inside the window — the site is "pick a day", so day 3 of a camp
  belongs on day 3's list, the same way Tea Around Town is 30 dated rows.
  Each row's description opens "Runs Oct 8 – Oct 18." because the feed gives
  a range, not which days actually have a show. Runs over `CP_MAX_RUN_DAYS`
  (31) are skipped as a filter; in practice those are months-long police
  courses, now also caught by `closed enrollment` in `civicplus_skip`. The
  `12:00 AM - 11:59 PM` placeholder becomes no time. For a few hours it was
  blanked on runs only, because blanking it on a single day let the
  identical-title pass (which then compared no venue) merge McKinney's
  "National Night Out" into Cedar Hill's — fixed at the root, see "Dedupe".

  **A city that fails to fetch is retried once, after the others** (plus
  `CP_RETRY_PAUSE`, 20s). On 2026-11-12 Garland, Cedar Hill, Grapevine and
  Lancaster timed out back to back — a CivicPlus platform blip, clear by the
  next run — and ~290 events were off the site for five hours. Twice-failed
  cities alarm as "did not answer", not "template changed": check whether
  CivicPlus is down before touching the parser.

  Its window is a rolling **~14 days**, not `DAYS_AHEAD`, so it thins toward
  the end of the month where Ticketmaster does not. `civicplus_skip` drops
  municipal governance by title substring and `civicplus_categories` infers a
  category (the RSS carries none) — both **data in `feeds.json`**, because
  every city words its agendas differently and the mapping is a heuristic that
  wants tuning from the feed, not a code change.
- **Night clubs come in two ways, and a club must be in only one of them**
  (since 2026-11-15). Until then `nightlife` was 5 of 1,064 feed rows, all
  speed dating.

  *Dated, ticketed nights* — `fetch_club_pages()`, `club_pages` in
  `feeds.json`. CTRL Room and Candleroom publish their nights on their own
  sites as schema.org Event **microdata** (`itemprop` attributes, not
  JSON-LD), on one shared Webflow template, so it is one parser for both.
  The start is read from the `<time>` element's **visible text** — the two
  sites spell the attribute differently (`datetime=` vs `data-raw=`). The
  config `venue` wins over the page's own name ("CTRL Room Dallas") so the
  row matches Eventbrite's "Ctrl Room, Dallas". Each club records its own
  yield (`club_pages (<venue>)`), and a block with no name or unreadable
  start is a parse fault. Ticket links go to `speakeasygo.com`, which is in
  both `_LISTING_HOSTS` lists; the organizer is set from the page. **Read
  `_club_note` in `feeds.json` before probing another club** — it lists the
  nine checked that day and why each is not usable.

  *Standing hours* — hand-written `ACTIVITIES` in `js/data.js` (homepage
  only), for clubs that publish opening hours but no dated listing: Green
  Light Social, Bottled Blonde, Station 4, Sue Ellen's, Round-Up Saloon,
  Stars and Spirits, Club Vivo, Cowboys Dancehall. Thursday–Saturday only,
  each on the hours its own site posted on 2026-11-15, one entry per distinct
  set of hours. Nothing refreshes these. `area` is plain "Dallas" where the
  club's site names no neighbourhood. No Fort Worth club: none of the sites
  tried gave standing hours.

  A club with a dated listing gets **no** standing entry — the homepage
  would show "Candleroom" beside "Exclusive Saturdays ft JARM" on the same
  night, and the two share no title word for dedupe to merge on.
- **The Events Calendar sites are read through their REST API, not the ICS
  export** (`fetch_tribe_rest()`, `tribe_rest` in `feeds.json`, since
  2026-11-30). What's Up Fort Worth's `/events/?ical=1` is capped at 30
  VEVENTs from now and four of those were long-running attractions, so it
  reached 2-3 days ahead: 26 usable events on Nov 30 against **402 in the
  next 30 days** from `/wp-json/tribe/events/v1/events` (9 pages of 50; its
  robots.txt allows `/wp-json/`). The Nov 28 "27 -> 8" alarm was the same
  limit meeting the clock: a run after 00:00 UTC (6 PM CST) treats that
  evening's events as past, and with only 30 events most of them were. The
  ICS entry **stays as the fallback**. Order matters: `tribe_rest` runs
  *before* `ics_feeds`, so the REST row (image, price, full address) wins
  dedupe against its ICS twin and an event only ICS has still survives;
  `_prefer_rest()` drops only the ICS rows that were *carried forward* from
  last night (they are last night's REST rows by link host and would shadow
  tonight's). Health counts are taken before that, so `ics_feeds` keeps its
  baseline. Same bot-challenge page as ICS (about 1 run in 6): carried
  forward, and the alarm waits `BLOCKED_ALARM_RUNS` — never answered. Per
  event: no title or unreadable start is a fault; before-window, off-area and
  canceled are filters. The venue's `city` is free text — "Fort Worth Tx" —
  so `_rest_city()` strips a trailing state before `is_dfw_city()`. A run that
  began before the window (Rodeo Rink, Christmas in the Garden) is skipped,
  as in ICS. Measured offline before shipping: +310 net rows after dedupe,
  0 orphans, ten venues newly clearing `VENUE_MIN_EVENTS` — and with them
  roughly 300 more `/event/` pages, so expect a large IndexNow batch the
  first night.

  **Lost Oak Winery** (Burleson) is the second `tribe_rest` site, since
  2026-12-01, REST only — its ICS export has the same 30-event cap. Its
  venue records are a bare name ("Burleson", "Boerne") with **no city or
  address**, which the DFW gate used to let through, so two optional keys
  exist for it: `venues` maps a city-less venue name to a full area (and an
  unmapped city-less venue is then off-area — that is what keeps the Boerne
  tasting room out), and `skip_titles` drops non-events by title substring
  as a filter. `page_pause` honours its robots.txt `Crawl-delay: 10`.
  **One venue for every row means dedupe's venue clause always passes**, so
  any shared title word within 90 minutes merges two different events: the
  daily all-day "Lost Oak Holiday Village" swallowed all eight "Holiday
  Elevated Tasting" rows until it was skipped, and two more pairs merged
  (a "Holiday Celebration" into a tasting half an hour earlier; "Christmas
  Music Bingo" into a "Candlelight Christmas Tour") until seasonal words
  stopped counting as a shared title word — see "Dedupe". Any other shared
  word still merges them. Same weakness as CivicPlus with a bare city; check
  the dropped pairs before adding a single-venue source.
- Adding an ICS feed: try `<site>/events/?ical=1`, then
  `/wp-json/tribe/events/v1/events`. **Confirm the content-type is
  `text/calendar`** — several DFW sites answer 200 with an HTML page.
  Two feeds since 2026-09-28, so one flaky host can no longer zero the
  source: What's Up Fort Worth and **UNT's campus Localist feed**
  (`calendar.unt.edu/calendar/1.ics`), narrowed to the College of Music's
  halls by `location_match` in `feeds.json` — the other ~90% is club
  meetings and deadlines. Its filtered `?event_types=` export is disallowed
  by UNT's robots.txt, which is why the whole 1.5 MB file is fetched and
  filtered here. **Localist writes times in UTC** (`...T003000Z`);
  `parse_ics_datetime()` converts them to Chicago — read literally, every
  7:30 PM concert landed at 12:30 AM the next day. A feed's optional `city`
  is appended to a bare hall name so the row still resolves a city.
  **UNT's export is slow to build** — `x-runtime` ~43s in Nov 2026, against
  a 30s default timeout, so it needed retries on 13 of 30 runs and lost the
  feed on two. Its `feeds.json` entry carries `timeout: 120`; any feed may.
  It also answers **429** now and then — 7 of 39 nightly runs between Nov 15
  and Nov 29, once on all three attempts (Nov 27 15:16 UTC, which zeroed the
  feed and turned the job red). Its headers say `x-ratelimit-limit: 0` and
  `cache-control: max-age=600`; measured 2026-11-30, the first request took
  21s to build the file and the next came back in 0.8s from cache. The
  working theory (an inference, UNT's side is not visible) is that a request
  arriving while another build is in progress is refused. The retries used to
  wait a flat 10s, inside the same build; `_ics_pause()` now waits at least
  `ICS_RATE_LIMIT_PAUSE` (45s) after a 429/503 — longer if `Retry-After`
  says so, capped at `ICS_PAUSE_MAX` (90s) — and keeps 10s for timeouts and
  404s. If it still 429s after this, check `ics feed failed` lines in the
  logs before touching the pause: a probe by hand right before a run can
  also take the window.
  Rejected 2026-09-28: fortworthreport.org (robots.txt disallows `/events/`,
  and `?ical=1` exports only ~2 days), dallasdoinggood.com (social-service
  listings, not things to do).

## Event pages — `/event/<name>-<venue>/`

Since 2026-11-25. The Search Console audit that day found the homepage's
`?date=&e=` deep links earning about half of all clicks at position ~6:
people search for a specific show, and those client-rendered URLs (canonical
`/`) were the only thing that matched. `write_events()` serves the same thing
as real HTML — ~650 pages, ~5 MB, byte-stable across identical builds.

- **One page per show at a venue, not per performance.** `_event_slug()` is
  name + canonical venue (or city, for rows with no real venue) and carries no
  date; a 28-night run is one page listing 28 dates and 28 Event JSON-LD items.
  Changing the slug shape changes every URL — treat it as frozen, like
  `_feed_id()`.
- **`_collect_event_pages()` runs before any listing renders**, because
  `_hub_row()` links each row's title to its event page and moves the ticket
  link beside it. The pages themselves are written after the venues, so they
  can link venue pages. Reorder that and the links silently vanish, the same
  trap as `write_venues()`.
- **The search description is built from the listing**
  (`_event_meta_description()`, since 2026-12-08): day, time and place, "Free."
  only when `cost` is 0, then the source's own words. `_event_about()` strips
  what sources wrap around them (the CivicPlus date/address/URL trailer,
  "event via SeatGeek" filler) for both the description and the page body.
  Never promise a ticket link there: many rows are free city programs.
- **Lifecycle:** a page exists while its show has an upcoming date. When the
  last listed date passes, `_mark_ended()` edits the published HTML once
  ("This date has passed", links to the venue, this weekend and tonight, no
  ticket links) and it is kept `EVENT_GRACE_DAYS` (30), listed under
  "Recently ended" on `/event/` (so never an orphan) and kept out of the
  sitemap, then deleted. `event/pages.json` records the last date. Deleting
  more pages than are kept is refused, as for venues. It was 7 days and
  unmarked until the 2026-12-08 Search Console audit.
  - **The notice says the date passed, never that the show is over**, and
    keeps the details link: a source can list a run one day at a time.
  - A page that left the feed with its last date **still ahead** (cancelled,
    renamed, source outage) is not marked.
  - `_mark_ended()` matches `_event_html()`'s markup (tickets button, per-date
    links, "that day" button). **Change that template and check it**:
    `scripts/test_events.py` covers it.
- **A renamed show's old page becomes a redirect** (`_successor_slug()`, since
  2026-12-16). When a page leaves the feed with its date still ahead and
  exactly one current page has the same show (same date, same minute,
  `_same_event()`), the old page is replaced with a meta-refresh and canonical
  to it, and marked `moved` in the registry. No confident match, no change.
  These stubs have no inbound links on purpose: skip them in the orphan audit.
- **`/event/` is the guaranteed parent.** An event at an unmatched venue in a
  city with no page appears on no hub; the directory links every one.
- **The homepage's `?e=` deep links point their canonical at the event page**
  (`canonicalForEvent()` in `js/app.js`, since 2026-11-25), and back to `/`
  when the drawer closes. `eventSlug()` there MIRRORS `_event_slug()` — see
  "Two-layer mirrors". It is applied only when the slug is in
  `/event/pages.json`: eventbrite.json, sponsored and curated `ACTIVITIES`
  rows never reach the build and have no page, and a canonical at a 404 is
  worse than `/`.

## Topic pages — `/things-to-do/<slug>/`

Districts, cities and venues answer *where*; people search by occasion and
type ("christmas events dallas", "comedy shows dallas"). Since 2026-11-25
`topic_pages` in `feeds.json` defines one hub per search intent — Christmas,
New Year's Eve, kids, live music, comedy, sports — emitted by `write_hubs()`
through the same `emit()` as the districts, so they get the same
noindex-when-empty rule, a calendar, a `/ THINGS TO DO` row in `_site_nav()`
and a column in the homepage's generated nav block. **Adding one is data
only**: the workflow's `git add` covers `things-to-do` as one directory.

A row matches on category, a word-bounded title phrase, or a venue phrase,
minus `exclude`; `months` gates seasonal pages by the event's month, so out of
season the page goes empty and noindexed but keeps its URL for next year.
**Read `_topic_note` before adding a topic** — Kids deliberately ignores the
`family` category (the city calendars file senior lunches and adult classes
there), and theater and date night were tried and rejected. After changing a
matcher, sample its titles from `live-events.json`: a phrase like "holiday"
also catches "Thanksgiving Holiday | City Offices Closed".

New Year's Eve stays empty (noindexed) until the 30-day feed window reaches
Dec 31, i.e. from about Dec 1. It is the one topic with `eventbrite: true`
(the ticketed parties are mostly only in `eventbrite.json`; those rows link to
Eventbrite and have no `/event/` page), and `lead: "12-31"` puts that day first
and takes the photo cards from it.

## Feeds — RSS and iCalendar

The site parsed ICS from a dozen DFW venues and published none of its own
until 2026-09-10. `write_feed()` and `write_calendar()` in `fetch_events.py`
fix that: `/feed.xml` carries the next `FEED_DAYS` (7) of events, all of them
(`FEED_MAX` is a runaway guard; a 60-item cap used to end it on day one), and
`calendar.ics` files carry the next `CAL_DAYS` (30).

**Calendars are only offered where the filter is durable** — a district, a
city, a venue, or "free". `/tonight/` and `/this-weekend/` deliberately get
none: they are moving windows over events the site-wide calendar already
carries, and subscribing to "tonight" hands someone a feed whose meaning
changes under them every night. `emit(..., calendar=True)` is the switch.

**A hub with no events gets no calendar and no subscribe link.** An empty
calendar is worse than no link — it subscribes someone to silence and reads as
broken rather than quiet. `write_calendar()` returns `None` and
`_subscribe_block()` renders nothing. The site-wide `calendar.ics` is the one
exception (`always=True`): `_site_nav()` links it from every page without
checking, and `fetch-events.yml` names it literally in `git add`, where a
missing path is a **fatal error that fails the whole nightly run**.

### The two ids are not the same id

- `_event_uid()` mirrors `uid()` in `js/app.js` and carries **no date**,
  because app.js resolves it within a single day's list. It is used *only* to
  build the `?e=` deep link, which that function has to match.
- `_feed_id()` appends the date and is what iCalendar `UID` and RSS `guid`
  use. Without the date, 669 events collapsed to 554 ids — a daily listing
  like "Tea Around Town" is one name at one venue at one time on 30 dates, so
  a calendar client keyed on UID kept **one** of them and the tour appeared
  once a month. An RSS reader does the same with a repeated guid.

**Both are frozen once published.** Clients key on them: change either shape
and every event in every subscriber's calendar is deleted and re-added as new.
`_feed_id()` deliberately does *not* match the UID `js/app.js` writes for its
single-event ADD TO CALENDAR download — that one builds its timestamp from the
visitor's own clock, so it already differs between two people in different
timezones and cannot be reproduced server-side.

### Details that are load-bearing

- **`_event_start()` resolves the real instant in `America/Chicago`.** A
  calendar entry is a promise about an instant, so it never used a fixed
  offset. (`_jsonld()` hardcoded `-05:00` when this was written; it has used
  `_dallas_offset()` since 2026-09-11 — see "Two-layer mirrors" — and was
  re-checked on 2026-11-04, after the switch to CST: a Nov 10 event is
  `-06:00`.)
- **Rows with no usable time become all-day entries**, not 10 AM. `app.js`'s
  download button guesses 10 AM; a subscription repeating that guess 30 times
  in someone's calendar is a different thing from doing it once on request.
- **ICS is CRLF and folded at 75 OCTETS** (RFC 5545 3.1), folded on encoded
  bytes rather than characters — an em-dash or accent is multi-byte, and
  splitting mid-character yields a file some clients reject.
- **The feeds are byte-stable across identical builds.** `DTSTAMP` is derived
  from the event rather than `now()`, and RSS carries no `lastBuildDate`;
  otherwise all 66 files would rewrite every night and commit a diff that says
  nothing.
- **Neither goes in `sitemap.xml`** — that is a list of HTML pages for a
  crawler. Discovery is `<link rel="alternate">` in every head, the `/ FEEDS`
  row in `_site_nav()`, and the per-page subscribe line.
- `webcal://` is what makes a calendar link a *subscription*; the `https`
  `.ics` sits beside it because `webcal://` does nothing on a machine with no
  calendar app registered.

## IndexNow

Bing, DuckDuckGo, Yandex, Ecosia and Seznam share one push endpoint: submit a
URL and they crawl it in minutes rather than whenever they next re-read the
sitemap. **Google does not participate**, so this moves the non-Google share
only — which on a domain this new is not nothing.

**The key is not a secret.** `INDEXNOW_KEY` is an ownership *proof*, not a
credential: the protocol requires it to be readable by anyone at
`https://letsdoitdallas.com/<key>.txt`, which is how the endpoint confirms whoever
submitted a URL controls the host. It is the one string in this repo that looks
like an API key and is *meant* to be published — the "never commit API keys"
rule at the top does not apply to it. Rotating it means changing the constant,
letting the nightly run write the new `.txt`, **and updating the filename in
`fetch-events.yml`'s `git add` allowlist**, where it is spelled out literally.
A wrong or missing name is loud rather than silent: the submit step reports
`403 — key file not reachable`.

**Only pages that actually moved get submitted.** `_write_page()` already
tracks this in `_PAGE_CHANGED`, so `changed_urls()` is the handful that really
changed and not all 72 — repeatedly resubmitting unchanged URLs is exactly
what the protocol asks you not to do. On an unchanged rebuild the list settles
to one entry. The homepage is *always* included, for the same reason
`write_hubs()` always stamps it with today in the sitemap: its markup is
static so `_write_page()` never sees it change, but everything it renders
comes from `live-events.json`.

**It runs in its own workflow step, AFTER the push** (`fetch_events.py
indexnow <urls.json>`), for the same reason the social poster splits build
from publish: the engines fetch what you point them at, so submitting before
GitHub Pages has deployed makes every one of them re-crawl the *previous*
version of each page. `cmd_indexnow()` blocks on the deploy actually landing
first.

**The deploy probe is `sitemap.xml`, deliberately, and not one of the
submitted URLs.** `changed_urls()` puts the homepage first and `index.html` is
hand-written, so it usually did *not* change in this push and would confirm a
deploy that has not landed. `sitemap.xml` is rewritten every run and its bytes
differ exactly when something moved — which also makes the no-op case right:
nothing changed means nothing was pushed, and the served copy already matches.

The step is **`continue-on-error: true`**. An indexing hint must never be able
to fail the run that regenerates the site. A failure shows red on the step and
green on the job, which is the visibility this deserves and no more.

## Submit form

`SUBMIT_FIELDS` in `fetch_events.py` is the single definition of the form.
`/submit/` renders from it; the modal in `index.html` is hand-written to
match, and `_check_modal_drift()` warns during the nightly build when they
diverge. Add a field in both places.

**Submissions and newsletter signups go to a private Google Sheet** (since
2026-12-14; Formspree's free tier ran out mid-month). Both
`CONFIG` endpoints are one Apps Script web app bound to that Sheet. The script
lives **only in the Sheet** (Extensions > Apps Script), not in this repo. It
tells the two forms apart by `name`: an entry without one is a newsletter
signup. It drops the honeypot, counts each email's submissions per month,
marks heavy submitters, and emails the Sheet's owner, never the submitter.

- **A new form field must also be added to `FIELDS` in the script**, or it is
  silently left out of the Sheet. Publishing a script edit takes Deploy >
  Manage deployments > New version; a *new* deployment changes the URL.
- **/advertise/ posts to the same script** (since 2026-12-16), in the
  submission fields, with `name` set to `ADVERTISING INQUIRY`.
- **Post URL-encoded with no custom headers** (`postForm()` in `js/app.js`).
  A JSON body triggers a preflight Apps Script cannot answer. It returns 200
  even for a rejected entry, so check the JSON `ok` (`ajax=1` asks for JSON;
  the plain `/submit/` post gets a thank-you page).

### Where a submission shows up

An accepted submission is a row appended to **`events.json`** (hand-edited,
not generated). It reaches the site by two paths, on two schedules:

- **The homepage, on the next Pages deploy** — `js/sources.js` loads
  `events.json` as its own browser source (`source: "json"`).
- **Every generated page, on the next nightly run** — `/tonight/`,
  `/this-weekend/`, `/free-events/`, district/city/venue pages, `feed.xml` and
  every `calendar.ics`, via `load_curated()`. Until 2026-10-10 nothing in
  `fetch_events.py` read `events.json` at all, so every submission was missing
  from all of those while its submitter was being emailed that it was "live".

`load_curated()` hands those rows **to the page writers only, never to
`live-events.json`** — the browser already loads `events.json` directly, and
both files would give every visitor each row twice. It is merged **curated
first**, because `dedupe()` keeps the first occurrence and `loadLiveEvents()`
loads `events.json` before `live-events.json`. Reverse it and the two layers
keep different rows of a duplicate pair, with different titles, times and
`?e=` links. Its field aliases (`cat`, `desc`, `dateISO`) mirror `_fromRows()`
in `js/sources.js`. A malformed row is dropped loudly. An **unparseable file**
is a source fault that turns the job red via `sourcecheck`, because the
homepage cannot parse it either. `scripts/test_curated.py` covers all of it.

Side effect, and a correct one: curated rows count toward
`VENUE_MIN_EVENTS`, so the three ArmeniaFest rows gave St. Sarkis Armenian
Church a venue page.

**A hand-entered price is exact; a feed price is a floor.** Ticketmaster's
`priceRanges.min`, SeatGeek's `lowest_price` and dallasites101's "lowest
tier" are all starting prices, so `js/app.js` renders them "$50+". A
submitter's $50 is just $50. `HAND_ENTERED` in `js/app.js` names the
person-typed sources (`curated`, `json`, `sheet`, `sponsored`), and
`priceText()` leaves the "+" off those. The same set already defined
HIDDEN GEMS, which now reads it instead of carrying its own copy. The
generated hub pages show no price, so this has no Python half.

## Pinterest board

`.github/workflows/pinterest-post.yml` runs `scripts/pinterest_post.py`
weekly (Sunday 11:00 UTC, clear of every other cron here) and pins up to
`--limit` (5) pages that have never been pinned.

**Pinterest is a search index, not a feed, and that changes the unit.** A pin
has a multi-year half life, so the daily "DFW TODAY — THU SEP 10" card is
exactly the wrong thing to put on a board: stale tomorrow and stale forever
after. The unit here is a **place** — one pin per district, city,
`/free-events/` and venue page. "Things to Do in Deep Ellum" stays true, and
the page it links to refreshes itself nightly.

That is why it posts **once per target and then never again**, why it is
weekly rather than daily, and why it is its own script and workflow rather
than a third platform in `social_post.py`. It also means the board grows with
the site by itself: a venue that clears `VENUE_MIN_EVENTS` next month becomes
a new target on the next run, and when everything is pinned the run no-ops.

**`render_pin()` carries no event names and no date.** Listing "Sep 12: The
Holdup" would make a pin still being surfaced in two years look abandoned. The
pin's value is the click through to a page that is always current, not the
sample. The category tagline *is* read from the feed, so it cannot drift from
what the place actually books.

**The title shrinks to fit; it is never clipped.** `_wrap()` breaks on spaces,
so a single word longer than the column ("STOCKYARDS" at 88px) ran off the
edge, and at the line cap it ellipsized "The National Multicultural Western
Heritage Museum" into "THE NATIONAL MULTICU…". A pin is a search result that
has to say what it is, so the type adapts to the name. All 66 current target
names were checked to render in full.

**No build/publish split.** Unlike Instagram, Pinterest's create-pin endpoint
takes the image bytes directly (`media_source.source_type = "image_base64"`),
so there is no commit-to-Pages dance, no `_wait_for_pages()`, and **nothing is
committed but the log** — a public repo does not grow an image a week forever.

**A hub with no upcoming events is never pinned.** Those pages carry
`noindex` until they have something; pinning boilerplate is how a board stops
being worth following.

One secret, **`PINTEREST_ACCESS_TOKEN`**. The board id is deliberately not
configured — it is resolved from `BOARD_NAME` at runtime, the same reasoning
that keeps the Instagram user id out of the secrets. Absent = the run skips
quietly and touches nothing, the same narrow path `social_post.py` takes while
a platform is being stood up by hand.

What breaks it:

- **Token expiry.** Pinterest access tokens are short-lived unless minted
  through the refresh flow; there is no equivalent of Meta's never-expiring
  system-user token. `python scripts/pinterest_post.py check` is the preflight.
  A 401 is reported with that hint attached rather than as a traceback.
- **The board not existing.** `_board_id()` raises with the boards it *did*
  find and refuses to create one — a script should not guess which existing
  board was meant, and creating one silently scatters pins onto a board you
  use for something else.
- The request *bodies* come from Pinterest's v5 docs and have **not** been
  exercised against a real token. The three endpoints were probed on
  2026-09-10 and all exist (401 to a bad token, not 404), but treat the first
  live run as the test and read the error text — the same doc/reality gap that
  cost a wrong guess on Instagram's carousel `children` parameter.

## Hand-run outreach mail

Two scripts draft an email and print it. **Neither one sends anything, and
neither may grow the ability to** — `scripts/notify_submitter.py` (a submitter's
event is live) and `scripts/venue_outreach.py` (a venue has its own page).

**No contact list, ever.** This repo is public and `events.json` is served at
`letsdoitdallas.com/events.json`, so an address stored anywhere in it is an
address published to the world — a directory of local venue owners and event
submitters. Both scripts take the address on `--to`, use it once for a
`mailto:`, and write it nowhere. That is the reason the "email the submitter on
publish" Action does not exist, and it is the same reason there is no outreach
queue: the ceiling is deliberate.

`venue_outreach.py` is the backlink half of the crawl-budget problem. Internal
linking is what a new domain can do for itself; an inbound link from the
venue's own site is the part it cannot, and the venue has a real reason to give
one, because the page is about them. The second effect is the one that pays
sooner: a venue that likes the page often posts it to their own audience.

Details that matter in the draft:

- **The correction offer comes before the link ask.** The correction is the
  part with value for the venue and the part that gets a reply; leading with
  the ask makes the whole email read as link-begging.
- **Every number and date is read from the live feed**, so the venue can
  verify the email by clicking one link. The ask only lands if what is being
  offered is obviously already real.
- **The calendar line only appears when that venue's `calendar.ics` actually
  exists on disk.** The per-venue files are written by the nightly build, so
  between shipping a change and the next run they do not — and a second link
  that 404s undoes the one thing the email is trying to prove.
- The venue-slug mapping is `_split_area()` + `_venue_slug()` **imported** from
  `fetch_events.py`, not reimplemented. Get it wrong and you send a venue a
  link to somebody else's page.
- `--list` ranks by upcoming show count and flags likely arenas/sheds from
  their name. It is a guess shown for skipping, never a filter: a
  Ticketmaster-fed arena has a marketing department, no incentive to link out,
  and nobody who answers this email.

Bulk-mailing 48 venues from a script is how a new domain becomes a spam
complaint. 48 personal emails sent by a person over a couple of weeks is how it
gets 48 links.

## Daily social post

`.github/workflows/social-post.yml` posts one pick-list a day, "Tonight in
DFW" (slot `afternoon`), to the Facebook Page and the linked Instagram
Business account, from `live-events.json`. `scripts/social_post.py` is the
whole thing; `scripts/social_card.py` only draws the images.

**It is a separate workflow on purpose.** The nightly refresh is the site;
this is marketing. A dead Meta token or an Instagram outage must never be able
to leave `/tonight/` serving yesterday, and a run that tripped
`COLLAPSE_GUARD_RATIO` must never be able to post from a gutted feed. The
poster only ever *reads* `live-events.json`.

**The build/publish split is not stylistic — Instagram forces it.** The
Content Publishing API takes an `image_url` that *Meta's* servers fetch; there
is no way to hand it bytes, and no text-only post. So the card has to be
committed and live on GitHub Pages *before* the container call, and the
workflow runs `build` → commit+push → `publish`. `publish` blocks on the URL
going live (`_wait_for_pages`), comparing `Content-Length` and not just the
status — a re-run on the same date rewrites the same path, and Pages' CDN will
serve the previous bytes for a while, which would publish yesterday's card
under today's caption.

Facebook has no such constraint: `/{page-id}/photos` takes a multipart upload
(`_multipart()`, hand-rolled because stdlib has no encoder). That is why
**Facebook is posted first** — it cannot be blocked by a slow Pages deploy.

**The two platforms get different media.** Facebook still gets one dense card
(`render_card()`, all three picks) — its caption already carries the full text
and there's no algorithmic reward on FB for a format change.

**Instagram alternates carousel and Reel by week, since 2026-12-12**
(`IG_FORMAT = "split"`, `ig_format_for()`, `SPLIT_START`, `SPLIT_DAYS`): a
two-week test, because the still-text Reels had 0-12 views on a 4-follower
account. Dec 12-18 is a carousel, Dec 19-25 a Reel. Each post's format is in
`social/posted.json`; compare **saves and shares** per post in Instagram
Insights, then set `IG_FORMAT` to `"reel"` or `"carousel"` to settle it. The
two paragraphs below describe each format.

**Instagram's Reel, since 2026-09-10** (`IG_FORMAT` in `social_post.py`;
set it to `"carousel"` to restore exactly what ran between 2026-09-05 and
then). It is the same cover-plus-one-slide-per-pick sequence the carousel
used, drawn at 9:16 and muxed into a ~11s MP4 by `render_reel()`, posted with
`post_instagram_reel()`. A carousel beats a single image — that was the
2026-09-05 change — but both are *feed* posts, shown mostly to existing
followers; a Reel is the only native format Instagram pushes to people who
don't follow the account, which is the whole problem for an account this new.
**Never post both in one slot**: they would be the same three picks twice.

`render_reel()` shells out to **ffmpeg**, which is *not* a pip dependency and
**is not preinstalled on `ubuntu-latest`** — `social-post.yml` installs it with
apt in its own step before the build. That was assumed the other way on
2026-09-10 and disproved the same day by a dry run on a throwaway branch; if
you are tempted to drop the install step because "the runner has ffmpeg",
it does not. `_ffmpeg()` names that step as the cause when the binary is
missing instead of raising a bare `FileNotFoundError`. `verify_reel()` is `verify_card()` for video and
asserts the Reels spec locally, for the same reason: a bad container comes
back from Meta as a generic "media upload failed" naming no field.

**The apt install is unpinned, so the ffmpeg version moves under this
workflow.** On 2026-11-14 the runner installed ffmpeg 8.0.1 and all five
runs that day failed in `build` with `pix_fmt yuvj420p; must be yuv420p` —
nothing was posted. The frames are JPEGs, which are *full-range* YUV.
ffmpeg 6 squeezed them to limited range as a side effect of
`format=yuv420p`; ffmpeg 7+ carries colour range through the filter graph as
its own property, so the same graph encoded full-range H.264, which ffprobe
reports as `yuvj420p` and `verify_reel()` correctly refuses.
`reel_filtergraph()` now asks for the conversion by name
(`scale=out_range=tv` before `format=yuv420p`) and `render_reel()` tags the
stream `-color_range tv`. **Both are load-bearing; don't drop the `scale` as
redundant** — it is redundant only on ffmpeg 6. Output on 6.1.1 is
unchanged, and a `dry_run` dispatch confirmed the build on the runner's
ffmpeg 8. When a reel fails `verify_reel()` with no change to this repo,
read the `installed: ffmpeg version …` line in the "Install ffmpeg" step
first. A `workflow_dispatch` with `dry_run: true` on a branch is the way to
test an encode change against the runner's ffmpeg: it builds and verifies
the reel, posts nothing and commits nothing, at any hour (`--any-time`).

The frames are **the carousel's own renderers** at a different size —
`render_cover_slide()` / `render_pick_slide()` take `size`, `scale`,
`safe_bottom`, `swipe` and `max_name_lines`, and that is the entire
difference. A second set of reel-only drawing code would be exactly the
two-layer-mirror drift this file warns about elsewhere. Three of those
parameters are not cosmetic: `safe_bottom` (340px) keeps the footer out from
under Instagram's caption overlay; `scale` (1.3) exists because a 1920-tall
frame is 42% taller than the carousel slide but exactly as wide, so type sized
for 4:5 reads small in it; and `max_name_lines` (6, against the carousel's 4)
is required *by* that scale — at 1.3x a long name wraps past four lines, and
leaving the cap alone made the bigger format ellipsize names the smaller one
printed in full.

The reel commits **one** file a day where the carousel committed four: the
9:16 frames are rendered into a temp directory and only the MP4 is kept.
`prune_cards()` deletes from the working tree but git keeps every card this
site has ever posted, in a public repo, forever — so the frames are cuts over
static images with a short crossfade rather than a pan/zoom, which would make
every frame differ from the last and multiply the bitrate for decoration.
A silent AAC track is muxed in deliberately; Meta's spec states audio
requirements without stating audio is optional.

Each pick slide's category tag renders in that
category's own site color (`CATEGORY_COLOR`, mirroring `CATEGORIES` in
`js/data.js` the same way `_split_area()` mirrors `splitArea()`) instead of
the brand green everything else uses — color that changes slide to slide is
itself a reason to keep swiping, not decoration.

**A pick slide's content block is vertically centered, not pinned under the
masthead.** The first version top-anchored everything, and a one-line name
("Mo Amer") next to a four-line one ("Half Foot Hog, Asshats, Kiss With Your
Teeth") left the short-name slides looking roughly half-empty while the long
one filled the frame — inconsistent density between slides of the *same*
carousel reads as unfinished, not intentional. `render_pick_slide()` measures
the wrapped name first and centers the whole block (tag + name + meta) in the
middle band between the masthead and the footer, so both cases land with the
same visual weight.

**The carousel's `children` parameter is a comma-separated string
("id1,id2,id3"), not the JSON array Meta's own reference page describes it
as** — verified against multiple independent working examples on 2026-09-05
rather than trusted from the doc text, the same kind of doc/reality gap that
already cost one wrong guess this session on the Page-token failure message.
Carousel children also take NO caption (Instagram rejects it); the caption
lives on the parent container only. Every container — each child, then the
parent — is polled to FINISHED (`_poll_container()`) before the next step,
the same caution the original single-image flow used, so an unfinished child
referenced by the parent never surfaces as an opaque "media upload failed"
with no field naming which slide was the problem.

**Why the card is ours and not the feed's `image`.** Measured 2026-08-28: 647
of 667 rows carry one, but 105 are 280x210 SeatGeek thumbnails (under
Instagram's 320px floor), several hosts serve PNG (the API takes JPEG and
nothing else), and the 485 usable Ticketmaster JPEGs are the promoter's
copyrighted key art — not something to repost daily under our own handle
forever. `verify_card()` asserts every constraint in the media spec locally,
because a bad container comes back as a generic "media upload failed" with no
field naming the reason. It runs on every slide of the carousel too, not just
the Facebook card.

**Idempotency is keyed on date + slot + platform**, in `social/posted.json`, written
back after *each* platform. A Facebook-succeeded/Instagram-failed run exits
non-zero but records the Facebook id, so the retry only retries Instagram.
This is why the "Commit the posted log" step is `if: always()` — losing that
file after a partial post is what makes the next run double-post to Facebook.

Two secrets, both in repo Settings > Secrets, following the
`TICKETMASTER_KEY` pattern: **`META_SYSTEM_USER_TOKEN`** (a Business
*system-user* token — the 60-day Page token from the Graph Explorer expires
and silently breaks this) and **`META_PAGE_ID`**. The Instagram user id is
deliberately *not* configured: it is read from the Page node
(`instagram_business_account`) at runtime, so there is one less thing to
rotate and the preflight can tell "not linked" from "wrong id".

`python scripts/social_post.py check` is the preflight — it prints the Page,
the linked IG account, the 24h publishing quota, and whether the token is a
system-user token that never expires. Run it after any credential change.

**Both secrets absent = the run skips silently and touches nothing.** Standing
up the Meta side is manual, Meta-UI-only work that takes days, and failing red
every night through that window trains you to ignore the one alarm that
matters. The quiet path is deliberately narrow: exactly *one* secret missing
is a typo or a half-finished setup and exits non-zero, as does a token that is
present but rejected. Deleting a secret later still fails loudly, because
deleting one of two leaves the other behind. `_creds(allow_unconfigured=)` is
the switch; `check` never takes the quiet path.

**One post a day, daytime only**, since 2026-12-11 (it was three). A review
that day found 4 Instagram followers, Reels at 0-12 views, and all three of
the day's posts published between 12:20 and 1:54 AM Dallas time. Three
near-identical Reels compete with each other, and a "Tonight" post at 1 AM is
seen by nobody.

**The cron times are attempts, not posting times.** GitHub has run this
repo's scheduled jobs 2 to 16 hours late, so the workflow has five, all for
`afternoon`, and `_outside_window()` decides: `build` skips unless it is
`POST_FROM_HOUR`-`POST_UNTIL_HOUR` (7 AM-6 PM) in Dallas and the Dallas date
matches the UTC date, and skips again once the day is posted. A day where no
run lands in the window is **missed on purpose**; dispatch by hand if it
matters. Only an outside trigger (something that calls `workflow_dispatch`
on time) would make the hour reliable. `morning` and `midday` still work from
a manual dispatch. To pause posting, comment out the `cron:` lines.

**Missed days and late runs** (since 2026-12-16). `social-watch.yml` runs
`scripts/social_watch.py` once a day and goes red, which emails the owner, if
yesterday's post (plus Thursday's `weekend` or Sunday's `week`) is not in
`posted.json`. `scripts/social_trigger.py` dispatches whatever is due today and
unposted; it is what a scheduled task on the Mac runs, because a dispatch
starts at once and a GitHub cron may not start until night.

**Tracking links and the save ask** (since 2026-12-11): Facebook captions'
links carry `?utm_source=facebook&utm_medium=social&utm_campaign=<slot>`
(`_utm()`), so Cloudflare Web Analytics can say which post sent a visitor.
Instagram captions are not clickable and name a bare domain, so **the
Instagram bio link must be tagged by hand**:
`https://letsdoitdallas.com/?utm_source=instagram&utm_medium=social&utm_campaign=bio`.
The pages ignore the query and their canonicals do not carry it. Whether the
dashboard splits by query string is something to confirm in the first week.
The Instagram caption's last ask is "Save this for <when>" (`_SAVE`) before the
send-to-a-friend line, because saves and shares outweigh likes.

**Venue @-mentions** (since 2026-12-11): `social-handles.json` maps a
`/venue/<slug>/` folder to that venue's Instagram handle, and
`_mention_lines()` appends it to the venue's line in the **Instagram** caption
only (at most `MAX_MENTIONS`, 5). It starts empty and does nothing until
filled. It is **public data** (served at `/social-handles.json`) and a wrong
handle tags a stranger, so add one only after opening the profile and
confirming it is the venue's own account. `python3 scripts/social_post.py
handles` lists the busiest venue pages still missing one. Malformed handles are
skipped with a warning. It does not use Instagram's photo `user_tags`, which
need pixel coordinates on each slide.

**Fridays add a free-this-weekend carousel** (since 2026-12-11): slot `free`,
the weekend's `cost == 0` events, spread over Saturday and Sunday as the
Thursday post is, linking `/free-events/`. Four crons ending `* * 5`. It posts
nothing when fewer than `FREE_MIN` (3) are listed, and it excludes whatever
Thursday's `weekend` post already named, so the two never run the same picks.
`cost` is null on most rows, so this is only the events that *say* they are
free; that undercounts, which is the safe direction.

**Sundays add a third kind, the week-ahead carousel** (since 2026-12-11): slot
`week`, "The Week Ahead in DFW", from four crons ending `* * 0`. It picks one
event per weekday, Monday to Friday of the coming week (`_week_dates()`,
`select_week()`), always an Instagram carousel, and links `/event/` because no
hub covers that range. It looks *ahead*, not back: the feed has no attendance
or outcomes, so a recap of what happened would be invented. A day with nothing
simply has no pick. Same 7 AM-6 PM window and `posted.json` rules as the other
slots.

**Thursdays add a second post, the weekend carousel** (since 2026-12-12): slot
`weekend`, "This Weekend in DFW", from four extra crons ending `* * 4` (the
workflow's "Determine slot" step reads the cron string). It picks
`WEEKEND_PICKS` (5) with `select_weekend()` -- three from Saturday, two from
Sunday, because scoring the whole weekend put all five on Saturday -- and is
always an Instagram carousel (a cover, then one slide per pick, Saturday first,
each marked SAT or SUN); Facebook gets the one-image card of the top three and
a caption listing all five. It links `/this-weekend/`, runs inside the same
7 AM-6 PM window, and is logged in `posted.json` under its own slot, so it
never blocks or repeats the daily post. `_weekend_dates()` mirrors
`_this_weekend()`: a Sunday is that day alone.

**Caption and card rules** (same date): the first caption line is a hook
naming the top pick (`_hook()`); at most `MAX_TAGS` (5) hashtags, Instagram's
limit; stand-up is labelled Comedy via the `/things-to-do/comedy/` matcher
(`_kind()`), because ticketing feeds file it under arts or festival; text that
is too wide shrinks (`_fit()`) and never runs off the frame; and the Reel
cover is centered inside the square the profile grid crops to, with the top
pick's name on it. `scripts/test_social_post.py` covers the first three.

A day's second slot must never repeat the first's picks, so
`social/posted.json` is nested `date -> slot -> {facebook, instagram, picks,
venues}`, and `already_posted_today()` hard-excludes (in `select_picks()`,
before scoring even starts) any event **any other slot** already featured
that day. Until 2026-11-04 it looked only at slots *earlier in
`SLOT_ORDER`*, assuming slots run in order; GitHub's delays break that (a
catch-up lands after the next slot's primary), and on Nov 2, 3 and 4 the
same three picks went out twice a day. `_entries_before()` now skips only
the building slot's own entry, so a retry after a partial post still
rebuilds the same picks — see that function's docstring for why this is a hard filter and
not the same -6 soft penalty `recent_venues` applies across days. On a day
thin enough that a later slot has nothing left to post, it skips cleanly
rather than repeating an earlier slot's picks or posting an empty card. Cards
are named `<date>-<slot>.jpg` so no two of the day's posts ever share a file.
`load_posted()` migrates the pre-2026-08-31 flat one-post-a-day shape
on read, folding a legacy day into `"midday"` (the closest slot in time to
the old single 18:30 UTC run) without rewriting the file until something
posts for that day again.

What breaks it:

- **The Instagram account being personal or unlinked.** `instagram_business_
  account` is then *absent* from the Page node. This cannot be fixed in code
  or over the API; it is a manual conversion in the Instagram app plus a link
  in Meta Business Suite. `_accounts()` raises with those exact steps.
- **That link is made from the PAGE, not from the Instagram asset.** Claiming
  the Instagram account into the Business portfolio and assigning it to the
  system user is *not* enough and does not populate the field — verified the
  hard way on 2026-08-28, where the account was claimed, owned and assigned
  with full access while the Page still reported nothing. `Business settings >
  Accounts > Instagram accounts > Connect assets` offers only ad accounts. The
  real control is `Business settings > Accounts > Pages > <page> > Connect
  assets > Instagram account`, and it requires an interactive Instagram login,
  so it can never be automated.
- **Diagnosing a Page-token failure**: Graph returns the same
  `(#100) nonexisting field (access_token)` for a wrong id, an unassigned Page
  and a token missing scopes. `_diagnose()` prints what the id resolves to,
  which Pages the token can list, and its scopes, because guessing between
  them sent someone into the Meta UI twice for nothing. Note that ids matching
  a secret come back masked as `***` in Actions logs — a Page id printing as
  a raw number is itself proof it differs from `META_PAGE_ID`, which is how
  the wrong-id case was finally caught.
- **A run landing at night, or after the UTC date rolls over.** `_today()` uses the UTC
  date so it agrees with `write_hubs()`; from 00:00 UTC (7 PM CDT / 6 PM CST)
  until Dallas's midnight the UTC date is a day ahead. The crons are pinned
  outside that band, but GitHub's delay is not: the 21:00 UTC afternoon
  catch-up ran at 00:57 UTC on 2026-11-04 and posted Nov 4's picks on the
  evening of Nov 3. `_outside_window()` makes `build` skip whenever
  Dallas's date differs from the UTC date — there is no correct day to post
  then — or when it is outside 7 AM-6 PM. A manual dispatch skips too; that
  is intended. `--any-time` (set by the workflow for dry runs only) bypasses
  both.
- **Forgetting `social` in the workflow's `git add` allowlist** — the same
  trap documented under Deploy, and worse here: an uncommitted card means the
  Instagram fetch 404s. The reel is a `.mp4` under the same directory, so the
  existing `git add -A social` covers it.
- Instagram allows 100 API-published posts per rolling 24h (verified
  2026-08-28, printed by `check`). This posts once, so the limit is only ever
  reached by a loop bug.

Pick selection (`select_picks()`) is all proxies, because the feed has no
attendance or capacity and `cost` is null on 83% of rows — so "price as a
proxy for notability" can't carry it. It leans on what the site already
computed: a venue that earned its own `/venue/` page is a real recurring room.
Full scoring rationale is in that function's docstring. Three passes drop one
constraint at a time (distinct category + distinct venue → distinct venue →
anything); the venue rule outranks the category rule because the two-pass
version put one Deep Ellum room in slots 01 and 03 of the same card.

## Performance rules learned the hard way

- **Never use `ctx.shadowBlur` in a per-frame canvas path.** It's a full
  gaussian blur per draw call; it cost 39,888 ms of main-thread work and took
  PSI mobile to a TBT of 33 seconds. Use stacked additive strokes and
  pre-rendered sprites (see `js/tower.js`).
- Feed files are fetched once per page view and cached in `_fileCache`
  (`sources.js`). Don't re-fetch on date change.
- All feed text must go through `esc()` before `innerHTML`, and feed URLs
  through `safeUrl()`. Real listings contain `<angle brackets>` and quotes.
  **The same rule applies in Python**: `_hub_row()` escapes via `_html.escape`
  and whitelists the URL scheme. 107 of 541 names carry a bare `&`. **JSON
  inside a `<script>` goes through `_script_json()`, never `json.dumps()`**
  (since 2026-12-29): a title containing `</script>` would otherwise run as
  code. `test_events.py` checks.

## Two-layer mirrors

Like `dedupe()`, some logic exists in both Python and JS and **both must
agree**: `_split_area()` (`fetch_events.py`) / `splitArea()` (`js/app.js`) feed
the same schema.org address into the generated pages and the homepage's runtime
JSON-LD. Cross-check by hashing both over `live-events.json` after any change.
`addressLocality` must be a city — it once held the whole postal address.

`_dallas_offset()` (`fetch_events.py`) / `dallasOffset()` (`js/app.js`) is the
timezone half of that same schema.org pair. **Both hardcoded `-05:00` until
2026-09-11** — correct on CDT, an hour wrong from early November to mid-March,
and `startDate` is an instant, so half the year of listings told Google the
wrong one. Both now ask their platform (`zoneinfo` / `Intl`) for the offset at
**12:00 UTC on the event's date** — morning in Dallas, so always the same
calendar day and safely past the 2 AM switch.

Resolving per-date rather than per-instant is what makes the two layers
trivially comparable; the exact cost is that an event starting between
midnight and 2 AM on one of the two transition days a year takes the rest of
that day's offset. Cross-check by running both over every date in
`live-events.json` plus the transition dates — they agreed on all 41 on
2026-09-11. `js/app.js` cannot be syntax-checked on this machine, so that
check runs in the browser preview.

Note the ICS feeds do **not** use this: `_event_start()` resolves the real
instant through `ZoneInfo`, because a calendar entry is a promise about a
moment and has no mirror to stay comparable with.

`_organizer_url()` + `_LISTING_HOSTS` (`fetch_events.py`) / `organizerUrl()` +
`LISTING_HOSTS` (`js/app.js`) fill Event `organizer.url`, which Search Console
flagged missing on every item (2026-09-14). The event URL's origin is used
**only when the host is not a ticket marketplace or aggregator** — "Granada
Theater, url: seatgeek.com" is false, which is why the field was dropped on
2026-07-21. Python then falls back to the venue's own `/venue/` page; JS can't
see `_VENUE_PAGES` and omits the field instead. The organizer *name* is the
venue from `_split_area()`, and it is only emitted when `_is_real_venue()` /
`isRealVenue()` passes — a street, a bare city or a neighborhood is a location,
not an Organization. That check now also rejects names made **entirely of place
words** (`_PLACE_WORDS` / `isPlaceWords()`, built from `DFW_CITIES`,
`DISTRICT_CITY` and the `DISTRICTS` terms): "The Cedars", "West Dallas",
"Fort Worth Cultural District". Until 2026-09-14 Prekindle rows carried a bare
neighborhood as `area` ("Oak Cliff" for The Kessler, "The Cedars" for Poor
David's), which named the neighborhood as organizer, built
`/venue/the-cedars/`, and kept the same show from deduping against its
Ticketmaster listing. **A `prekindle_pages` `area` must start with the venue
name.** A source that knows the real host says so with an optional
`organizer: {name, url}` on the row (`row(..., organizer=)`, written only when
set), and both layers prefer it over the venue guess — `sources.js` has to
carry it through `_normalize()` or the homepage silently loses it.
`fetch_civicplus()` sets it to "City of `<city>`" and the calendar's site for
every row: the city that *publishes* the calendar, not the event's own city
(Cedar Hill's lists a fair at a Lancaster address) and not the branch library,
which stays the location. `organizer` on a `civicplus_sites` entry overrides
the name. Curated `ACTIVITIES` in `js/data.js` (homepage-only, no Python side)
carry a hand-set `venue`, used as both organizer and location because their
`area` is always a neighborhood; the organizer url is the entry's `url` unless
`venueUrl: null` says that link isn't the venue's own (a district
association). Team home games set `organizer: {name, url}` to the team, which
wins as organizer while `venue` stays the location.

Feed games get the same from `tag_home_teams()`, run in `main()` right after
`dedupe()` over every source, driven by `home_teams` in `feeds.json` (team,
url, home venues). A row is tagged only when the team is on the **home side**
of the title (`_home_side()`: "A vs. B" → A, "B at A" → A; text after a colon
is ignored) **and** the event is at one of that team's venues. The venue half
is load-bearing: the title alone names Oklahoma as host of Oklahoma vs. Texas
at the Cotton Bowl and the Savannah Bananas as host at Globe Life Field.
Ticketmaster has no home-team field and SeatGeek's could not be verified
without a key, which is why this is data and not a fetcher change. A team
whose home games stop being tagged has usually moved venues — add the venue. Area-wide entries — a crawl, a stroll — deliberately have none. The two layers agreed on all 172 venue names in the feed and `data.js`
that day — rerun that comparison in the browser preview after touching either
list. **Adding a source on a new
marketplace or re-lister means adding its host to both lists.** Rows with no
source description get a factual "`<name>` at `<venue>, <city>`." line
(`_jsonld_description()`, mirrored inline in `updateSeo()`). Missing `price` is
left alone on purpose: `cost` is null on ~85% of rows and inventing one is
worse than the warning.

`_sells_tickets()` + `_TICKET_HOSTS` (`fetch_events.py`) / `sellsTickets()` +
`TICKET_HOSTS` (`js/app.js`) decide whether an outbound link is labelled
TICKETS or EVENT INFO / details: a known price, or an unknown one on a
ticketing site. **A new ticketing source means adding its host to both.**
`_mark_ended()` matches both labels.

`_fmt_time()`, `_event_about()` and `_end_cleanly()` (`fetch_events.py`) /
`fmtTime()`, `cardDesc()` and `endCleanly()` (`js/app.js`) clean up a listing's
time and description for display, on the event pages and on the homepage.
Display only: ids and dedupe read the raw strings. Both produced identical
output over all 1,162 rows of the feed on 2026-12-15.

`_event_slug()` (`fetch_events.py`) / `eventSlug()` (`js/app.js`) build the
`/event/` URL a `?e=` deep link names as its canonical. Both lean on mirrors
already listed here (`_split_area()`, `_is_real_venue()`, the alias table via
`_canonical_venue()` / `_canonicalVenue()` in `js/sources.js`), so drift in
any of those shows up here too. Cross-check by hashing both over every row of
`live-events.json` in the browser preview; they agreed on all 763 on
2026-11-25. A mismatch is not a 404 (JS only uses slugs listed in
`/event/pages.json`) but it silently leaves that event's canonical at `/`.

`SOCIAL` (`fetch_events.py`) is a three-way one, and the only one where two of
the three copies are hand-written markup: the constant, index.html's `sameAs`,
and index.html's footer column. See "Internal links are the crawl budget".

`_slugify_matches()` (`fetch_events.py`) / `districtOf()` (`js/radar.js`) is the
other one: it decides an event's district for both the generated
`/district/*/` pages and the homepage radar's per-district counts. Both ask
`venue-districts.json` **first**, then do a substring pass over `area`. Until
2026-11-09 the order was reversed, and because `"fort worth"` is matched
before `"stockyards"`, all 45 Cowtown Coliseum and Billy Bob's rows went to
`/district/fort-worth/` while `/district/stockyards/` sat empty and noindexed
— which is what Search Console's "Excluded by 'noindex' tag" notice surfaced.
An entry in that file now overrides the substring match, so when adding one
check it moves only the rows you mean it to.

**Districts are matched on free text, so a venue whose name doesn't contain its
district never matched.** Most ticketing rows are just "Venue, City", so on
2026-08-27 that was 230 of 635 events in no district at all and six district
pages — Downtown Dallas, Arts District, Uptown, Design District, Stockyards,
Grapevine — serving nothing but boilerplate and nav, which is exactly the
"Discovered/Crawled - currently not indexed" bucket. Fix it by **adding the
venue to `venue-districts.json`**, never by loosening the substring list: a
term broad enough to catch American Airlines Center ("dallas") swallows the
whole metroplex. Values are validated against `DISTRICTS` at load, so a typo'd
slug fails the run instead of silently dropping the venue.

Adding a NEW district means hand-placing it on the radar (`DISTRICTS` in
`js/data.js` carries x/y and `labelDir` tuned to avoid label collisions), which
is why Fair Park and The Cedars are currently filed under `downtown-dallas` in
`venue-districts.json` rather than getting their own entries.

## Verification gotchas

- **Grepping a generated page: split on `</head>` first.** The inline
  `<style>` block matches class-name regexes and produces false readings.
- The embedded browser pane loads pages in a hidden tab. Deep-scroll
  screenshots render black (hide preceding sections via JS instead), rAF
  loops are paused, and `first-contentful-paint` reads ~2400 ms as an
  artifact. Check `document.visibilityState` before believing paint metrics.
- PageSpeed Insights: the keyless API is quota-exhausted and the report is a
  SPA. Open the `pagespeed.web.dev/analysis/...` URL in the Browser pane and
  read `window.__LIGHTHOUSE_MOBILE_JSON__`.

## Deploy

`git push origin main` deploys (PAT in macOS Keychain, no prompt). **Two**
Actions also push — the nightly fetch and the daily social post — so **rebase
before pushing** if either has run. They push through
`.github/push-with-retry.sh`, which rebases and retries rather than failing,
because a rejected push in the social job strands a card that the Instagram
call is about to fetch from Pages.

No `gh` CLI on this machine — dispatch workflows via the REST API using the
PAT from `git credential fill`. A **204** means accepted. Parse run payloads
with `json.loads(..., strict=False)`: they echo the triggering commit
message, and a multi-line message puts raw control characters in a JSON
string.

The Action's commit step uses an **explicit path allowlist** for `git add`.
Anything `fetch_events.py` writes that isn't listed is regenerated on the
runner and then thrown away, while `sitemap.xml` — which *is* listed — still
advertises it: that is how 14 venue pages 404'd for 18 days. **Add a writer,
add its directory to that line in the same commit.**

Scheduled runs are **not guaranteed** — GitHub delays them under load and
sometimes drops them entirely (2026-08-27: the 09:00 slot never fired). Because
hub pages bake "today" in at build time, a skipped run leaves `/tonight/`
serving yesterday under a heading that says TONIGHT, silently and all day.
Hence two crons; the second no-ops when the first worked. If you're debugging
"the site says the wrong day", check the Actions run list before the code.

## Local shell

zsh, which does **not** word-split unquoted variables. `R="--resolve h:p:ip";
curl $R url` passes one giant argument and fails. Quote the flag or use an
array.
