/* =========================================================================
 *  Lets Do It Dallas — application logic
 *  All original functionality (recurrence engine, sources, filters, faves,
 *  calendar export, forms, sponsored pinning) is preserved; this build adds
 *  the status bar, vibe filters, district radar wiring, live-now detection,
 *  JSON-LD injection, dynamic meta, URL params and the slide-out drawer.
 *  ========================================================================= */

/* ---- recurrence engine (curated + sponsored) ---------------------------- */
function _mmdd(d) {
  return String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
}
function _inRange(date, start, end) {
  const cur = _mmdd(date);
  return start <= end ? (cur >= start && cur <= end) : (cur >= start || cur <= end);
}
function _nthWeekday(date) { return Math.floor((date.getDate() - 1) / 7) + 1; }
// Thu/Fri/Sat/Sun -> days until the Monday that immediately follows. Used by
// beforeFirstMonday below; First Monday Trade Days runs the four days before
// the first Monday of each month, which crosses the month boundary whenever
// that Monday falls in the first four days of its month (e.g. Nov 2026: the
// run is Oct 29 - Nov 1), so this can't be expressed as a fixed day-of-month.
const _DAYS_TO_MONDAY = { 4: 4, 5: 3, 6: 2, 0: 1 };

/* hoursOn: { "MM-DD": "5:00 PM – 10:00 PM" | null } on a recurring entry
   overrides its time on those dates; null means closed that day. Added
   2026-12-11 for the Arboretum, which the venue says is closed by day on
   Dec 25 and Jan 1 and open 5-10 PM for Holiday at Night. */
function _hoursOn(activity, date) {
  const h = activity.hoursOn;
  return h && Object.prototype.hasOwnProperty.call(h, _mmdd(date)) ? h[_mmdd(date)] : undefined;
}
function _withHours(activity, date) {
  const t = _hoursOn(activity, date);
  return t === undefined ? activity : { ...activity, time: t };
}

/* Standing hours are not to be trusted on these days. A place with its own
   `hoursOn` entry for the date, or one listed in `holidayOpen`, has been
   checked; every other one says so on its card. */
const HOLIDAYS = new Set(["12-24", "12-25", "12-31", "01-01"]);
function holidayNote(activity, date) {
  const day = _mmdd(date);
  if (!HOLIDAYS.has(day) || _hoursOn(activity, date) !== undefined) return null;
  if ((activity.holidayOpen || []).includes(day)) return null;
  return "Holiday — check hours before you go";
}
function happensOn(activity, date) {
  const r = activity.recur;
  if (!r) return false;
  if (_hoursOn(activity, date) === null) return false;
  // Dated limits: startsOn/endsOn and closed:[[from, to]], "YYYY-MM-DD",
  // inclusive. Unlike hoursOn's "MM-DD" these don't repeat every year, which
  // is what a one-off holiday closure or a class that starts in January needs.
  const iso = isoDate(date);
  if (activity.startsOn && iso < activity.startsOn) return false;
  if (activity.endsOn && iso > activity.endsOn) return false;
  if ((activity.closed || []).some(([a, b]) => iso >= a && iso <= b)) return false;
  const dow = date.getDay();
  if (r.daily) return true;
  if (r.weekly) return r.weekly.includes(dow);
  if (r.monthly) return dow === r.monthly.day && _nthWeekday(date) === r.monthly.week;
  if (r.dateRange) {
    if (!_inRange(date, r.dateRange.start, r.dateRange.end)) return false;
    return r.dateRange.weekly ? r.dateRange.weekly.includes(dow) : true;
  }
  if (r.beforeFirstMonday) {
    const offset = _DAYS_TO_MONDAY[dow];
    if (offset === undefined) return false;
    const nextMon = new Date(date);
    nextMon.setDate(nextMon.getDate() + offset);
    return nextMon.getDay() === 1 && nextMon.getDate() <= 7;
  }
  return false;
}

/* ---- state -------------------------------------------------------------- */
const state = {
  date: siteToday(),
  weekend: false,         // THIS WEEKEND: state.date is the Saturday and Sunday shows too
  live2: [],              // that Sunday's feed rows
  openDay: null,          // which of the two days the open event is on
  activeCats: new Set(),
  vibes: new Set(),
  district: null,
  city: null,             // canonical city name from cityOf(), or null for all
  search: "",
  sort: "time",
  freeOnly: false,
  favesOnly: false,
  live: [],
  liveStamp: 0,          // bumped whenever state.live is replaced (memo key)
  loadingLive: false,
  openEvent: null,       // uid of the event in the drawer, mirrored to ?e=
  pendingEvent: null,    // ?e= read at boot, opened once the day's list exists
  landingEvent: false,   // that ?e= came with the page load: no history entry to push
  faves: new Set(JSON.parse(localStorage.getItem("rjdd:faves") || "[]")),
  savedList: null,        // SAVED view: saved events across dates, once loaded
  savedLoading: false,
};

const el = (id) => document.getElementById(id);

/* Event text comes from third-party feeds (Ticketmaster, Eventbrite, Prekindle,
   the Google Sheet) and goes straight into innerHTML, so it must be escaped.
   This is not hypothetical: a real listing titled
   "2026 CORTIS TOUR <PUT YOUR PHONE DOWN> IN IRVING" rendered as
   "2026 CORTIS TOUR  IN IRVING" — the browser parsed the angle brackets as a
   tag and ate the words. Titles containing a double quote broke out of
   data-id="…" and left the card with no working click handler at all. */
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* Feed URLs land in href/src attributes. Anything that is not http(s) — a
   javascript: or data: URL from a compromised or sloppy feed — becomes a
   harmless "#" rather than something the visitor can click into. */
function safeUrl(u) {
  const s = String(u ?? "").trim();
  return /^https?:\/\//i.test(s) ? s : "#";
}

/* Split a free-text `area` into [venue, street, city] for schema.org.

   Mirror of _split_area() in scripts/fetch_events.py — see that docstring for
   the shapes involved and why a missing city stays missing rather than being
   guessed at. Any element may be null; the caller omits the field. */
const _ADDR_NOISE = /^(united states|usa|us|tx|texas)$/i;
const _POSTAL = /^\d{5}(-\d{4})?$/;

function splitArea(area) {
  const parts = String(area ?? "").split(",").map((p) => p.trim())
    .filter((p) => p && !_ADDR_NOISE.test(p) && !_POSTAL.test(p)
      // If row()'s length cap in fetch_events.py ever severs an address, it
      // lands mid-word in the trailing country, leaving "Un" -- short enough
      // to otherwise survive as a locality. Any prefix of "united states" is
      // that artifact; no DFW city collides ("Union" diverges at the fourth
      // character). Ported from _split_area()'s noise() after that exact
      // truncation ("...Fort Worth, 76102, Un") made this pick "Un" as the
      // city instead of "Fort Worth" -- the cap has since been raised, but
      // this stays as a second line of defense.
      && !(p.length >= 2 && "united states".startsWith(p.toLowerCase())));
  if (!parts.length) return [null, null, null];
  if (parts.length === 1) return [parts[0], null, null];
  const [venue, ...rest] = parts;
  const street = rest.filter((p) => /^\d/.test(p));
  const city = rest.filter((p) => !street.includes(p));
  return [venue, street.join(", ") || null, city.length ? city[city.length - 1] : null];
}

/* ---- city resolution -----------------------------------------------------

   Mirror of DFW_CITIES / DISTRICT_CITY / _CITY_CASE / _city_of() in
   scripts/fetch_events.py. _check_city_drift() warns during the nightly build
   if the two sets stop agreeing — a city that exists on one side only would
   filter events out of the list on one layer and not the other.

   live-events.json rows carry a build-time `city`, so cityOf() usually just
   reads the field. The derive path is not dead code and cannot be dropped:
   the curated rows in js/data.js have no city field at all, eventbrite.json
   is refreshed by hand and keeps whatever schema it had at the time, and
   every row lacks the field until the next nightly build runs. */
const DFW_CITIES = new Set([
  "addison", "allen", "anna", "argyle", "arlington", "arlington heights",
  "aubrey", "azle", "balch springs", "bedford", "benbrook", "burleson",
  "carrollton", "cedar hill", "cleburne", "colleyville", "coppell",
  "corinth", "crowley", "dallas", "denton", "desoto", "duncanville",
  "ennis", "euless", "farmers branch", "farmersville", "flower mound",
  "forney", "fort worth", "frisco", "garland", "glenn heights", "granbury",
  "grand prairie", "grapevine", "greenville", "haltom city",
  "highland park", "highland village", "hurst", "irving", "justin",
  "keller", "lancaster", "las colinas", "lewisville", "little elm",
  "mansfield", "mckinney", "melissa", "mesquite", "midlothian", "murphy",
  "north richland hills", "plano", "prosper", "red oak", "richardson",
  "roanoke", "rockwall", "rowlett", "sachse", "saginaw", "sanger",
  "seagoville", "southlake", "terrell", "the colony", "trophy club",
  "university park", "watauga", "waxahachie", "weatherford", "westlake",
  "wylie",
]);

/* Sub-city neighborhoods only. Municipalities that happen to be surrounded by
   a bigger city — University Park, Highland Park, Las Colinas — stay out of
   this map on purpose and filter as themselves. */
const DISTRICT_CITY = {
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
  "southside": "Fort Worth",
  "stockyards": "Fort Worth",
};

/* Title-casing is wrong for these and only these. */
const _CITY_CASE = { mckinney: "McKinney", desoto: "DeSoto" };

function cityOf(a) {
  if (a && a.city) return a.city;
  const [venue, , city] = splitArea(a && a.area);
  // The venue slot is consulted because splitArea() returns a bare label
  // ("Lower Greenville") there with no city. Safe only because both lookups
  // below are whitelists — a real venue name matches neither and yields null.
  const cand = String(city || venue || "").trim().toLowerCase();
  if (!cand) return null;
  if (DISTRICT_CITY[cand]) return DISTRICT_CITY[cand];
  if (DFW_CITIES.has(cand)) {
    return _CITY_CASE[cand] || cand.replace(/\b[a-z]/g, (c) => c.toUpperCase());
  }
  return null;
}

/* Mirror of _display_area() in scripts/fetch_events.py: "Tulips FTW · Fort
   Worth" instead of the raw feed string. cardHtml() and the OPEN NOW rail
   printed a.area directly, which is fine for "Downtown Dallas" but leaks the
   full postal address -- street, ZIP, "United States" -- for any venue the
   feed didn't already shorten, wrapping a row built to be one line into two
   or three. Deliberately not used in the drawer or the map/ICS/share strings:
   there, the full address is the useful form, not noise. */
function displayArea(area) {
  const [venue, , city] = splitArea(area);
  if (venue && city && !venue.toLowerCase().includes(city.toLowerCase())) return `${venue} · ${city}`;
  // No venue means the area was empty or only a state ("TX"); callers say DFW.
  return venue || "";
}

/* Card location line. A district match used to REPLACE the venue outright
   ("Gurriers / DOWNTOWN DALLAS" instead of "Gurriers / House of Blues ·
   Downtown Dallas") -- the exact same information loss displayArea() above
   already guards against for city, just re-introduced one layer up once
   RADAR.districtOf() enters the picture. splitArea()'s venue slot is the
   same string venueDistrictOf() in sources.js keyed the district match on
   (both take area.split(",")[0]), so there's nothing to double-check here --
   if a district matched, the venue it matched via is exactly this venue. The
   bidirectional .includes() guard covers a bare-city area ("Downtown
   Dallas", no comma) where splitArea's "venue" and the district label are
   the same string; showing it twice would be noise, not information. */
/* Whether there is anywhere to give directions to. A city alone is not. */
function hasPlace(a) {
  if (a.place || a.venue) return true;
  const area = String(a.area || "").trim().toLowerCase();
  return !!area && !DFW_CITIES.has(area) && area !== "dallas–fort worth";
}
/* The full address for the drawer, minus a city the venue name already ends
   with: "House of Blues Dallas, Dallas" says Dallas twice. */
function fullArea(area) {
  const m = String(area || "").match(/^([^,]+?)\s*,\s*([^,\d]+)$/);
  if (!m || !DFW_CITIES.has(m[2].trim().toLowerCase())) return area;
  return m[1].toLowerCase().endsWith(" " + m[2].trim().toLowerCase()) ? m[1] : area;
}
/* Pop-up experiences are often their own "venue": the city is the location. */
function venueIsTitle(a) {
  const flat = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  const [venue, , city] = splitArea(a.area);
  return venue && city && flat(venue) === flat(a.name) ? city : null;
}
function areaLabel(a) {
  return a.place ? `${a.place} · ${a.area}` : displayArea(a.area);
}
function locationLabel(a, dLabel) {
  if (a.place) return areaLabel(a);
  if (venueIsTitle(a)) return dLabel || venueIsTitle(a);
  if (!dLabel) return displayArea(a.area) || "DFW";
  const [venue] = splitArea(a.area);
  if (venue) {
    const v = venue.toLowerCase(), d = dLabel.toLowerCase();
    if (!v.includes(d) && !d.includes(v)) return `${venue} · ${dLabel}`;
    // "Punch Line Irving" already says where it is, but it IS the venue
    if (v !== d && v.includes(d) && isRealVenue(venue)) return venue;
  }
  return dLabel;
}

/* Stable per-event identity, used for favorites and for matching a clicked
   card back to its data. Must include the time: venues run the same act twice
   in one night (a 7:30 and a 9:45 set) at the same address, and keying on
   name+area alone made those two cards indistinguishable — clicking the late
   show opened the early show's drawer and its ticket link. */
const uid = (a) => `${a.name}|${a.area}|${a.time}`.toLowerCase().replace(/[^a-z0-9|]+/g, "-");

/* Rows a person typed in -- data.js ACTIVITIES, SPONSORED, events.json, the
   sheet -- as opposed to rows a feed reported. The distinction matters for
   price: every feed cost is a FLOOR (Ticketmaster priceRanges.min, SeatGeek
   lowest_price, dallasites101's lowest tier), so "$50+" is honest there. A
   hand-entered cost is what the organizer told us the ticket costs, and the
   "+" turned a flat $50 submission into "from $50". */
const HAND_ENTERED = new Set(["curated", "json", "sheet", "sponsored"]);
const priceText = (a) =>
  `$${a.cost}${a.cost >= 25 && !HAND_ENTERED.has(a.source) ? "+" : ""}`;

/* How many real events a visitor sees before the unsold-inventory house ad.
   Was 4 (slot 5): the page's own highest-value inventory -- the first screen
   a first-time visitor meets -- was being spent advertising ad space instead
   of proving the feed works. High enough now to be well past the first
   screen on any device; list.splice() below still clamps to list.length on a
   thin day, so this never throws when there are fewer events than the slot. */
const HOUSE_AD_SLOT = 14;

/* ---- date/time helpers --------------------------------------------------- */
function fmtDate(d) {
  return d.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" });
}
function isoDate(d) {
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
}
function parseTimeToMinutes(t) {
  const m = String(t).match(/(\d{1,2}):?(\d{2})?\s*(AM|PM)/i);
  if (!m) return 24 * 60;
  let h = parseInt(m[1], 10);
  const min = m[2] ? parseInt(m[2], 10) : 0;
  const ap = m[3].toUpperCase();
  if (ap === "PM" && h !== 12) h += 12;
  if (ap === "AM" && h === 12) h = 0;
  return h * 60 + min;
}
function timeRange(t) {
  const parts = String(t).split(/[–—-]/);
  const start = parseTimeToMinutes(parts[0]);
  let end = parts[1] ? parseTimeToMinutes(parts[1]) : start + 150;
  if (/late/i.test(t)) end = 26 * 60;
  if (end < start) end += 24 * 60;           // ranges crossing midnight
  return [start, end];
}
/* One listing can have two sessions in a day, joined by "&". */
function sessions(t) { return String(t).split(/\s+&\s+/); }
/* When the next session starts today, or the first one if all have started. */
function nextStart(a) {
  const starts = sessions(a.time).map(parseTimeToMinutes).filter((t) => t < 24 * 60);
  if (!starts.length) return 24 * 60;
  return starts.find((t) => t >= nowMins()) ?? starts[0];
}
/* A night out doesn't end at midnight: until 3 AM "today" is still yesterday,
   so at 12:40 on New Year's morning the list is New Year's Eve. Anything that
   asks what day it is goes through siteToday(), and nowMins() keeps counting
   past 24:00 to match (12:40 AM is 24:40). */
function siteToday() {
  const d = new Date();
  if (d.getHours() < 3) d.setDate(d.getDate() - 1);
  return d;
}
function isToday(d) {
  const n = siteToday();
  return d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth() && d.getDate() === n.getDate();
}
function nowMins() {
  const h = new Date().getHours();
  return (h < 3 ? h + 24 : h) * 60 + new Date().getMinutes();
}

/* SORT / TIME used to be "earliest first" unconditionally, so opening the
   site at 7 PM still put 6 AM markets and 10 AM museum openings at the very
   top of today's list -- the first screen was entirely things already over.
   On today's date only, an event that already started sorts as if it were
   tomorrow's version of itself (+2000, comfortably clear of both the day's
   real 0-1439 range and the dateless ALSO-ON marker at 1440), so what's
   actually still ahead leads and what's already happened settles to the
   bottom in its own chronological order -- still visible, just not blocking
   the fold. Other dates and the two alternate sorts (name/cost) are
   untouched: "what's happening later today" only means something for today. */
function timeSortKey(a) {
  const t = parseTimeToMinutes(a.time);
  if (t >= 24 * 60) return 1800;               // no time listed: after the late shows
  if (isLateStart(a)) return t + 24 * 60;      // a 2 AM set ends the night
  if (!isToday(dateOf(a))) return t;
  if (nowMins() >= 24 * 60 && t >= 17 * 60 && isLiveNow(a)) return t;   // after midnight, what's still going leads
  const next = nextStart(a);
  return next >= nowMins() ? next : t + 2000;
}

/* Starts before 5 AM and is over by noon: the end of a night out, not the
   start of a morning. An all-day "12:00 AM – 11:59 PM" is neither. */
function isLateStart(a) {
  const t = parseTimeToMinutes(a.time);
  if (t >= 5 * 60) return false;
  return timeRange(a.time)[1] <= 12 * 60 || /late/i.test(a.time);
}

/* ---- the days on screen ---------------------------------------------------
   Normally one. THIS WEEKEND shows Saturday and Sunday together; rows are then
   tagged with their day (_day), because time sorting, the drawer's date and
   the calendar download all depend on which of the two an event is on. */
function viewDates() {
  if (!state.weekend || state.date.getDay() !== 6) return [state.date];
  const sun = new Date(state.date);
  sun.setDate(sun.getDate() + 1);
  return [state.date, sun];
}
function dateOf(a) {
  if (!a._day) return state.date;
  const [y, m, d] = a._day.split("-").map(Number);
  return new Date(y, m - 1, d);
}
const cardKey = (a) => (a._day ? `${a._day}|${uid(a)}` : uid(a));
let _viewCache = { key: null, list: null };
function viewList() {
  if (state.favesOnly) return state.savedList || [];
  const days = viewDates();
  if (days.length < 2) return baseListForDate(state.date);
  const key = isoDate(state.date) + "|" + state.liveStamp;
  if (_viewCache.key !== key) {
    const tag = (date, live) => dayListFrom(date, live).map((a) => ({ ...a, _day: isoDate(date) }));
    _viewCache = { key, list: [...tag(days[0], state.live), ...tag(days[1], state.live2)] };
  }
  return _viewCache.list;
}
function viewSponsored() {
  // One weekend day is on screen at a time, and a pin belongs to its own date.
  const days = weekendTabbed(searchQuery()) ? [viewDates()[weekendDay]] : viewDates();
  if (viewDates().length < 2) return sponsoredForDate(state.date);
  const seen = new Set();
  return days.flatMap((d) => sponsoredForDate(d).map((a) => ({ ...a, _day: isoDate(d) })))
    .filter((a) => !seen.has(uid(a)) && seen.add(uid(a)));
}
/* The date between the arrows: short where the long form wraps to two lines. */
const _tinyScreen = window.matchMedia("(max-width: 400px)");
const _phoneScreen = window.matchMedia("(max-width: 720px)");
function dateDisplayLabel() {
  if (!_tinyScreen.matches || state.favesOnly || viewDates().length > 1) return viewLabel();
  return state.date.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}
function fitLabels() {
  el("dateDisplay").textContent = dateDisplayLabel();
  el("searchInput").placeholder = _phoneScreen.matches ? "SEARCH" : "SEARCH EVENTS / VENUES / DISTRICTS";
}
function viewLabel() {
  if (state.favesOnly) return "Saved";
  const days = viewDates();
  if (days.length < 2) return fmtDate(state.date);
  const f = (d) => d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return `Sat–Sun, ${f(days[0])} – ${f(days[1])}`;
}

function isLiveNow(a) {
  if (!isToday(dateOf(a))) return false;
  if (parseTimeToMinutes(a.time) >= 24 * 60) return false;
  const n = nowMins();
  return sessions(a.time).some((part) => {
    const [s, e] = timeRange(part);
    return (n >= s && n <= e) || (n + 24 * 60 >= s && n + 24 * 60 <= e);
  });
}

/* Before the evening, "12 LIVE NOW" mostly means parks and museums are open —
   say so. After 5 PM the word earns its stage energy. */
function liveWord() { return nowMins() < 17 * 60 ? "OPEN" : "LIVE"; }

/* ---- vibes (derived from existing fields only) --------------------------- */
const VIBES = {
  "chill":      { label: "CHILL & ACOUSTIC", test: (a) => ["arts", "outdoors", "market"].includes(a.cat) || /jazz|acoustic|garden|trail|museum|story|stroll/i.test(a.name + " " + (a.desc || "")) },
  "high":       { label: "HIGH ENERGY", test: (a) => ["sports", "nightlife", "festival"].includes(a.cat) || /crawl|rodeo|honky|concert|country/i.test(a.name + " " + (a.desc || "")) },
  "late":       { label: "LATE NIGHT", test: (a) => parseTimeToMinutes(a.time) >= 21 * 60 || /late|midnight|2:00 AM/i.test(a.time) },
  "date":       { label: "FIRST DATE APPROVED", test: (a) => ["arts", "food", "music", "comedy"].includes(a.cat) && (a.cost == null || a.cost <= 30) },
  "solo":       { label: "SOLO EXPLORER", test: (a) => ["arts", "outdoors", "market"].includes(a.cat) },
  "group":      { label: "GROUP OUTING", test: (a) => ["sports", "nightlife", "festival", "food"].includes(a.cat) },
  "next2h":     { label: "IN NEXT 2 HOURS", test: (a) => { if (!isToday(dateOf(a))) return false; const s = parseTimeToMinutes(a.time); const n = nowMins(); return s >= n && s <= n + 120; } },
  "gems":       { label: "HIDDEN GEMS", test: (a) => HAND_ENTERED.has(a.source) && (a.cost == null || a.cost <= 15) },
};
// "+ SHOW" told a visitor there was more, never how much -- eight secondary
// filters felt like an unknown-length list behind a vague link. Read off the
// object so the count can't drift from the filters that actually render.
const VIBES_COUNT = Object.keys(VIBES).length;

/* ---- data assembly ------------------------------------------------------- */
function sponsoredForDate(date) {
  const iso = isoDate(date);
  return SPONSORED
    .filter((s) => !s.sponsorUntil || s.sponsorUntil >= iso)
    .filter((s) => happensOn(s, date))
    .map((s) => ({ ..._withHours(s, date), source: "sponsored", sponsor: s.sponsor || "Sponsored" }));
}

/* A single render asks for the day's list up to four times (grid, radar, ON NOW
   rail, status count), and each call re-ran the recurrence engine over every
   curated activity and rebuilt the array. Memoize it for the current date +
   live payload; refreshLive() and any state change that swaps state.live bumps
   the stamp, so this can never serve a stale day. */
let _dayCache = { key: null, list: null };
function dayListFrom(date, live) {
  const curated = ACTIVITIES.filter((a) => happensOn(a, date)).map((a) => ({ ..._withHours(a, date), source: "curated", holidayNote: holidayNote(a, date) }));
  const seen = new Set(curated.map((c) => c.name.toLowerCase()));
  // checkHours comes from holiday_rules() in fetch_events.py
  return [...curated, ...live.filter((l) => !seen.has((l.name || "").toLowerCase()))
    .map((l) => l.checkHours ? { ...l, holidayNote: "Holiday — check hours before you go" } : l)];
}
function baseListForDate(date) {
  const key = isoDate(date) + "|" + state.liveStamp;
  if (_dayCache.key === key) return _dayCache.list;
  _dayCache = { key, list: dayListFrom(date, state.live) };
  return _dayCache.list;
}

/* Every word of the query must appear, in any order: "christmas lights" has to
   find "Christmas in the Park: lights and music". `q` is already lowercased. */
function matchesQuery(text, q) {
  const hay = _searchable(text);
  return _searchable(q).split(/\s+/).every((w) =>
    SEARCH_ALIASES.has(w)
      ? new RegExp(`\\b${w}\\b`).test(hay) || SEARCH_ALIASES.get(w).some((alt) => _startsAWord(hay, alt))
      : _startsAWord(hay, w));
}
/* At the start of a word, not anywhere in it: "rink" used to find every
   Food & Drink event, and "drag" the Old Dragon Stadium Park. */
function _startsAWord(hay, w) {
  for (let i = hay.indexOf(w); i !== -1; i = hay.indexOf(w, i + 1)) {
    if (i === 0 || !/[a-z0-9]/.test(hay[i - 1]) || !/^[a-z0-9]/.test(w)) return true;
  }
  return false;
}
/* "new years" has to find "New Year's", and "standup" or "stand up", "Stand-Up". */
function _searchable(s) {
  return String(s || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f'\u2019]/g, "").replace(/-/g, " ");
}
/* What people type for what the listing says. Whole words only, so "hob" does
   not find every hobby class. Values are written as _searchable() leaves them. */
const SEARCH_ALIASES = new Map(Object.entries({
  mavs: ["dallas mavericks"], wings: ["dallas wings"], fcd: ["fc dallas"],
  dso: ["dallas symphony"], fwso: ["fort worth symphony"],
  dma: ["dallas museum of art"], aac: ["american airlines center"],
  hob: ["house of blues"], xmas: ["christmas", "holiday"], nye: ["new year"],
  standup: ["stand up", "comedy"], cowtown: ["fort worth"],
  // half of December's events say "holiday" and half say "Christmas"
  christmas: ["christmas", "holiday", "xmas"], holiday: ["holiday", "christmas"],
}));

/* Typos. A word of 6+ letters that starts no word in any listing, and is one
   dropped, doubled or swapped letter away from one that does, is corrected. A
   wrong LETTER is only ever offered as "did you mean": that is as often a
   different word as a typo ("skating" is one letter from "seating"). Shorter
   words are left alone entirely ("oasis" is one letter from "basis"). */
let _vocab = null, _vocabLoading = false, _fixed = { raw: null, q: "", suggest: "" };
function loadSearchVocab() {
  if (_vocab || _vocabLoading) return;
  _vocabLoading = true;
  allFeedRows().then((rows) => {
    const counts = new Map(), names = new Set();
    const addName = (text) => {
      for (const w of _searchable(text).split(/[^a-z0-9]+/)) if (w) names.add(w);
    };
    for (const r of rows) addName(r.name);
    for (const a of ACTIVITIES) addName(a.name);
    const add = (text) => {
      for (const w of _searchable(text).split(/[^a-z0-9]+/)) if (w) counts.set(w, (counts.get(w) || 0) + 1);
    };
    for (const r of rows) add(`${r.name} ${r.description || r.desc || ""} ${r.area || ""}`);
    for (const a of ACTIVITIES) add(`${a.name} ${a.desc || ""} ${a.area || ""}`);
    for (const c of Object.values(CATEGORIES)) add(c.label);
    _vocab = { counts, names, text: [...counts.keys()].join(" ") };
    _fixed.raw = null;
    if (state.search.trim()) render();
  }).catch(() => { _vocabLoading = false; });
}
/* "slip" = a letter dropped, added or two swapped; "letter" = one wrong letter. */
function _typoKind(a, b) {
  if (a === b || Math.abs(a.length - b.length) > 1) return null;
  let i = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i++;
  if (a.length === b.length) {
    if (a.slice(i + 1) === b.slice(i + 1)) return "letter";
    return a[i] === b[i + 1] && a[i + 1] === b[i] && a.slice(i + 2) === b.slice(i + 2) ? "slip" : null;
  }
  const [short, long] = a.length < b.length ? [a, b] : [b, a];
  return short.slice(i) === long.slice(i + 1) ? "slip" : null;
}
function searchQuery() {
  let raw = state.search.trim().toLowerCase();
  if (!raw || state.favesOnly) return "";   // Saved shows everything saved
  // "jazz tonight" is a search for jazz; the day is already picked above
  raw = raw.replace(/\s+(tonight|today)$/, "").replace(/^(tonight|today)\s+(?=\S)/, "");
  if (_fixed.raw === raw) return _fixed.q;
  if (!_vocab) { loadSearchVocab(); return raw; }
  let unsure = false;
  const typed = _searchable(raw).split(/\s+/);
  const guess = typed.slice();
  const q = typed.map((w, k) => {
    if (w.length < 6 || !/^[a-z]+$/.test(w) || SEARCH_ALIASES.has(w) || _startsAWord(_vocab.text, w)) return w;
    const best = { slip: [w, 0], letter: [w, 0] };
    for (const [cand, c] of _vocab.counts) {
      const kind = _typoKind(w, cand);
      // a suggested different word has to come from an event's name
      if (kind && c > best[kind][1] && (kind === "slip" || _vocab.names.has(cand))) best[kind] = [cand, c];
    }
    if (best.slip[1]) return (guess[k] = best.slip[0]);
    if (best.letter[1]) { guess[k] = best.letter[0]; unsure = true; }
    return w;
  }).join(" ");
  _fixed = { raw, q, suggest: unsure ? guess.join(" ") : "" };
  return q;
}

function applyFilters(list) {
  const q = searchQuery();
  let out = list.slice();
  // Saved has no filter controls on screen, so no filter may hide anything in it
  if (state.favesOnly) {
    return out.filter((a) => state.faves.has(uid(a)))
      .sort((a, b) => String(a._day).localeCompare(String(b._day)) || timeSortKey(a) - timeSortKey(b));
  }
  if (state.activeCats.size) out = out.filter((a) => state.activeCats.has(a.cat));
  if (state.district) out = out.filter((a) => RADAR.districtOf(a) === state.district);
  if (state.city) out = out.filter((a) => cityOf(a) === state.city);
  for (const v of state.vibes) out = out.filter((a) => VIBES[v].test(a));
  if (state.freeOnly) out = out.filter((a) => a.cost === 0);
  if (q) out = out.filter((a) =>
    matchesQuery(`${a.name} ${a.desc} ${a.area} ${(CATEGORIES[a.cat] || {}).label || ""}`, q));
  out.sort((a, b) => {
    if (a._day !== b._day) return String(a._day).localeCompare(String(b._day));
    if (state.sort === "name") return a.name.localeCompare(b.name);
    if (state.sort === "cost") return (a.cost ?? 999) - (b.cost ?? 999) || a.name.localeCompare(b.name);
    return timeSortKey(a) - timeSortKey(b) || a.name.localeCompare(b.name);
  });
  return out;
}

/* ---- filter bars --------------------------------------------------------- */
function buildFilters() {
  const box = el("filters");
  box.innerHTML = "";
  const mk = (label, active, onclick) => {
    const c = document.createElement("button");
    c.className = "chip" + (active ? " active" : "");
    c.textContent = label;
    c.onclick = onclick;
    return c;
  };
  box.appendChild(mk("ALL", state.activeCats.size === 0, () => { state.activeCats.clear(); render(); }));
  for (const [key, c] of Object.entries(CATEGORIES)) {
    box.appendChild(mk(c.label.toUpperCase(), state.activeCats.has(key), () => {
      state.activeCats.has(key) ? state.activeCats.delete(key) : state.activeCats.add(key);
      render();
    }));
  }
}
/* Rebuilt per day from that day's events, so the list only offers cities the
   visitor can actually get results in — a static list of all 76 DFW_CITIES
   would be mostly dead options on any given night.

   Counts are taken BEFORE the other filters run, on purpose: making them
   react to the category and vibe chips would leave the numbers shifting under
   the visitor between every click, and a city reading "(0)" that still had
   events on it reads as a bug. */
function buildCities() {
  const sel = el("citySel");
  if (!sel) return;
  const counts = new Map();
  for (const a of viewList()) {
    const c = cityOf(a);
    if (c) counts.set(c, (counts.get(c) || 0) + 1);
  }
  // A city picked on a busy night must survive the date moving to a quiet one.
  // Without this the select would fall back to showing ALL CITIES while
  // state.city was still filtering — the control and the list disagreeing.
  if (state.city && !counts.has(state.city)) counts.set(state.city, 0);

  const opts = [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  sel.innerHTML = "";
  const all = document.createElement("option");
  all.value = "";
  all.textContent = "ALL CITIES";
  sel.appendChild(all);
  for (const [city, n] of opts) {
    const o = document.createElement("option");
    o.value = city;
    o.textContent = `${city.toUpperCase()} (${n})`;
    sel.appendChild(o);
  }
  sel.value = state.city || "";
}

function buildVibes() {
  const box = el("vibes");
  if (!box) return;
  box.innerHTML = "";
  for (const [key, v] of Object.entries(VIBES)) {
    const c = document.createElement("button");
    c.className = "chip vibe" + (state.vibes.has(key) ? " active" : "");
    c.textContent = "/ " + v.label;
    c.onclick = () => {
      state.vibes.has(key) ? state.vibes.delete(key) : state.vibes.add(key);
      render();
    };
    box.appendChild(c);
  }
}

/* ---- cards --------------------------------------------------------------- */
/* Whether we can honestly call the outbound link "tickets": a known price, or
   an unknown one on a site that sells tickets. Most unpriced rows are library
   and city programs. MIRRORS _sells_tickets() + _TICKET_HOSTS in
   scripts/fetch_events.py, which labels the generated pages. */
const TICKET_HOSTS = [
  "ticketmaster.com", "ticketweb.com", "seatgeek.com", "prekindle.com",
  "universe.com", "seated.com", "axs.com", "eventbrite.com", "dice.fm",
  "etix.com", "tixr.com", "showclix.com", "stubhub.com", "vividseats.com",
  "livenation.com", "speakeasygo.com", "spkeasy.com", "punchup.live",
];
function sellsTickets(a) {
  if (a.cost != null) return a.cost > 0;
  try {
    const host = new URL(a.url).hostname.toLowerCase();
    return TICKET_HOSTS.some((h) => host === h || host.endsWith(`.${h}`));
  } catch (_) { return false; }
}

/* Static — used in the drawer, where the price sits beside the real outbound
   button and doesn't need to double as one. */
function costBadge(a) {
  if (a.cost === 0) return `<span class="badge free">FREE</span>`;
  if (a.cost == null) return sellsTickets(a) ? `<span class="badge">TICKETED</span>` : "";
  return `<span class="badge">${priceText(a)}</span>`;
}

/* Card-footer version: the price chip is the highest-visibility real estate
   on the card after the title, and it used to just sit there as a label
   while the actual call to action (DETAILS) rendered at the same size and
   color as the ♡ button next to it. When there's a real URL to send someone
   to, the chip IS that action. data-act="ticket" is read by
   wireGridDelegation() so the click doesn't *also* pop the drawer open behind
   the new tab -- same treatment the ♡ button already gets there.
   The house ad (url === "#advertise") isn't an event and has no real price;
   showing "FREE" on a pitch for ad space read as a data-entry mistake, so it
   renders no chip at all -- the ★ SPONSORED tag above already marks the card. */
function costAction(a) {
  if (a.url === "#advertise") return "";
  const hasLink = a.url && a.url !== "#";
  // "TICKETED" reads as a static label; "TICKETS" reads as the start of an
  // action -- use whichever one actually matches what the chip does. Neither,
  // unless sellsTickets() says so.
  let priceLabel;
  if (a.cost === 0) priceLabel = "FREE";
  else if (a.cost != null) priceLabel = priceText(a);
  else if (sellsTickets(a)) priceLabel = hasLink ? "TICKETS" : "TICKETED";
  else if (hasLink) priceLabel = "EVENT INFO";
  else return "";
  const label = hasLink ? `${priceLabel} →` : priceLabel;
  const cls = "badge" + (a.cost === 0 ? " free" : "") + (hasLink ? " link" : "");
  if (!hasLink) return `<span class="${cls}">${label}</span>`;
  const href = esc(safeUrl(withAffiliate(a.url)));
  return `<a class="${cls}" data-act="ticket" href="${href}" target="_blank" rel="noopener">${label}</a>`;
}

/* A listing's time as displayed: sources write both "04:00 PM" and "3:00 PM".
   Display only -- uid() reads the raw string. MIRRORS _fmt_time() in
   scripts/fetch_events.py. */
function fmtTime(t) {
  return String(t ?? "").replace(/\b0(\d:\d\d)/g, "$1").replace(/\s*–\s*/g, " – ");
}

/* The source's own words about the event, as displayed: without the city
   calendars' date/address trailer, without "rock event via SeatGeek." filler,
   and not stopping mid-sentence where the feed's 280-character cap fell.
   MIRRORS _event_about() and _end_cleanly() in scripts/fetch_events.py, which
   do the same for the event pages. */
const _MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December";
const _ABOUT_TRAILER = new RegExp(`\\s*\\b(?:${_MONTHS}) \\d{1,2}, \\d{4},? \\d{1,2}:\\d\\d [AP]M\\b.*$`);
const _ABOUT_LEAD = new RegExp(`^(?:\\d{1,2}(?::\\d\\d)?\\s*[ap]\\.m\\.\\s*;\\s*|Event Details\\b:?\\s*|(?:\\w+day, )?(?:${_MONTHS}) \\d{1,2}, \\d{4}\\s*[•|]\\s*\\d{1,2}:\\d\\d\\s*[ap]m\\s+)`, "i");
const _ABOUT_FILLER = /^.{0,40} event via \w+\.$/;
function endCleanly(text) {
  if (!text || /[.!?…]["”’)]?$/.test(text)) return text;
  let end = 0;
  for (const m of text.matchAll(/(?:[a-z]{4,}\.|[!?])["”’)]?(?=\s|$)/g)) end = m.index + m[0].length;
  if (end >= 60) return text.slice(0, end);
  return text.replace(/\s+\S*$/, "").replace(/[ ,;:\-–—]+$/, "") + "…";
}
function cardDesc(a) {
  const raw = String(a.desc || "");
  let text = raw.split(/\s+/).filter(Boolean).join(" ");
  const trailer = _ABOUT_TRAILER.test(text);
  text = text.replace(_ABOUT_TRAILER, "").replace(/https?:\/\/\S+/g, "").replace(_ABOUT_LEAD, "").trim();
  if (raw.length >= 275 && !trailer) text = endCleanly(text);
  return _ABOUT_FILLER.test(text) ? "" : text;
}

/* Feed art is sized for a hero: one source hands out 1200px PNGs, 1.9 MB for a
   box 211px wide. Its image host takes the size in the URL, so ask for less. */
function thumbUrl(url, w) {
  return safeUrl(url).replace(
    /^(https:\/\/assets\.simpleviewinc\.com\/simpleview\/image\/upload\/)c_limit,h_1200,q_75,w_1200\//,
    `$1c_limit,f_jpg,h_${w},q_70,w_${w}/`);
}
function cardHtml(a, i) {
  const c = CATEGORIES[a.cat] || { label: "Event" };
  const fav = state.faves.has(uid(a));
  const sponsored = a.source === "sponsored" || a.sponsor;
  // no photo and nothing to read: a shorter card on a phone
  const compact = !sponsored && !a.image && !cardDesc(a);
  const live = isLiveNow(a);
  const districtSlug = RADAR.districtOf(a);
  const dLabel = districtSlug ? (DISTRICTS.find((d) => d.slug === districtSlug) || {}).label : null;
  // width/height match the .card-thumb box so the browser can reserve the space
  // before the remote image lands (and it satisfies Lighthouse's sizing audit)
  const thumb = a.image
    ? `<div class="card-thumb"><img src="${esc(thumbUrl(a.image, 200))}" alt="" width="64" height="64" loading="lazy" decoding="async" onerror="this.parentElement.remove()"></div>`
    : "";
  return `
    <article class="card ${sponsored ? "sponsored" : ""}${compact ? " compact" : ""}" data-id="${esc(cardKey(a))}"
             style="--d:${Math.min((i || 0) * 40, 400)}ms">
      <div class="card-toprow">
        <span class="idx">(${String((i || 0) + 1).padStart(2, "0")})</span>
        <span class="tag">/ ${esc(c.label.toUpperCase())}</span>
        ${live ? `<span class="live-ring" title="Happening now"><i></i>${liveWord()}</span>` : ""}
        ${sponsored ? `<span class="spon">★ SPONSORED</span>` : ""}
      </div>
      <div class="card-mid">
        <div class="card-txt">
          <h3>${esc(a.name)}</h3>
          <!-- No date here: the grid only ever holds one day, and the toolbar
               above already names it. Repeating it printed the same string on
               all 91 cards and cost a line of height on each. -->
          <div class="meta">/ ${esc(fmtTime(a.time).toUpperCase())}</div>
          <!-- ◎ instead of a plain "/" — same glyph the district picker uses
               elsewhere on the page, and location is the field that actually
               eliminates most rows on a metroplex this size, so it gets a
               distinct signal instead of the time line's exact treatment. -->
          <div class="meta loc">◎ ${esc(locationLabel(a, dLabel).toUpperCase())}</div>
          ${a.holidayNote ? `<div class="meta holiday">! ${esc(a.holidayNote.toUpperCase())}</div>` : ""}
        </div>
        ${thumb}
      </div>
      <p class="desc">${esc(cardDesc(a))}</p>
      <div class="card-foot">
        ${costAction(a)}
        <div class="foot-actions">
          <button class="icon-btn fav ${fav ? "on" : ""}" data-act="fav" title="Save">${fav ? "♥" : "♡"}</button>
          <button class="icon-btn" data-act="open">DETAILS</button>
        </div>
      </div>
    </article>`;
}

/* ---- folded groups ---------------------------------------------------------
   A weekday is ~130 listings, and a third of them are museums that are open
   every day or daytime programs from a city calendar. Unfiltered, each kind
   is one row above the list until tapped. Any search or filter unfolds them. */
const openFolds = new Set();
function isCityProgram(a) {
  return /^City of /i.test((a.organizer && a.organizer.name) || "")
    && !["festival", "music", "market"].includes(a.cat)
    && parseTimeToMinutes(a.time) < 17 * 60;
}
/* On a holiday nobody has confirmed most of these are open, so don't say so. */
function placesLabel(items) {
  const unsure = items.filter((a) => a.holidayNote).length;
  if (!unsure) return "PLACES OPEN ALL DAY";
  return unsure === items.length ? "PLACES · CHECK HOLIDAY HOURS" : "PLACES · SOME MAY BE CLOSED";
}
function splitFolds(list, q) {
  const plain = !q && !state.favesOnly && !state.activeCats.size && !state.vibes.size
    && !state.freeOnly && !state.district && !state.city && state.sort === "time";
  if (!plain) return { main: list, folds: [] };
  const folds = [
    { key: "places", label: "PLACES OPEN ALL DAY",
      items: weekendTabbed(q) ? [] : list.filter((a) => isAllDayPlace(a) && parseTimeToMinutes(a.time) < 17 * 60) },
    { key: "programs", label: "CITY CLASSES & PROGRAMS", items: list.filter(isCityProgram) },
  ].filter((f) => f.items.length >= 3);
  folds.forEach((f) => { if (f.key === "places") f.label = placesLabel(f.items); });
  const gone = new Set(folds.flatMap((f) => f.items));
  const main = list.filter((a) => !gone.has(a));
  // never fold a thin day down to almost nothing
  return main.length >= 5 ? { main, folds } : { main: list, folds: [] };
}
function foldsHtml(folds) {
  return folds.map((f) => {
    const open = openFolds.has(f.key);
    return `<button type="button" class="fold-row" data-fold="${f.key}" aria-expanded="${open}">
        <span>${f.items.length} ${f.label}</span><i>${open ? "− HIDE" : "+ SHOW"}</i>
      </button>${open ? f.items.map((a, i) => cardHtml(a, i)).join("")
        + `<div class="card-filler" aria-hidden="true"></div>`.repeat((currentGridCols() - f.items.length % currentGridCols()) % currentGridCols()) : ""}`;
  }).join("");
}

/* Mirrors the two breakpoints on .grid in css/styles.css (1020px, 660px) --
   same "two-layer" contract the rest of this file already keeps with
   fetch_events.py, just CSS<->JS instead of Python<->JS. Needed because a
   daypart group that isn't a multiple of the live column count leaves an
   empty trailing cell painted in the grid's own gap color (a highlight, not
   the page background), which reads as a broken card. See .card-filler. */
function currentGridCols() {
  if (window.innerWidth <= 660) return 1;
  if (window.innerWidth <= 1020) return 2;
  return 3;
}

/* The newsletter section is below the whole day's list, ~40 screens down on a
   phone, so a one-line version sits after the tenth card. Gone once they've
   signed up on this device. What they've typed survives a re-render. */
const INLINE_SIGNUP_AFTER = 10;
let inlineEmail = "";
function hasSubscribed() {
  try { return !!localStorage.getItem("rjdd:subscribed"); } catch (_) { return false; }
}
function inlineSignupHtml() {
  return `<form class="nl-inline" data-signup>
    <span>/ THE BEST OF DFW BY EMAIL, ONCE A WEEK. LAUNCHING SOON.</span>
    <div class="nl-form">
      <input type="email" aria-label="Your email address" autocomplete="email"
             placeholder="YOU@EMAIL.COM" value="${esc(inlineEmail)}" required />
      <button class="btn primary" type="submit">NOTIFY ME</button>
    </div>
  </form>`;
}

function adCardHtml() {
  if (!CONFIG.adsEnabled) return "";
  return `<article class="card ad-card"><div class="ad-label">ADVERTISEMENT</div>
    <div class="ad-slot">Your 300×250 ad here</div></article>`;
}

/* ---- render -------------------------------------------------------------- */
/* Maps the data-id on a rendered card back to its event. Rebuilt each render. */
let gridIndex = new Map();

function wireGridDelegation() {
  const grid = el("grid");
  if (!grid) return;
  el("pinned")?.addEventListener("click", onCardClick);
  grid.addEventListener("input", (e) => {
    if (e.target.closest("[data-signup]")) inlineEmail = e.target.value;
  });
  grid.addEventListener("submit", (e) => {
    const form = e.target.closest("[data-signup]");
    if (!form) return;
    e.preventDefault();
    subscribe(form);
  });
  grid.addEventListener("click", (e) => {
    const fold = e.target.closest("[data-fold]");
    if (fold) {
      const k = fold.dataset.fold;
      openFolds.has(k) ? openFolds.delete(k) : openFolds.add(k);
      render();
      el("grid").querySelector(`[data-fold="${k}"]`)?.focus({ preventScroll: true });
      return;
    }
    onCardClick(e);
  });
}
function onCardClick(e) {
  const cardEl = e.target.closest(".card");
  if (!cardEl) return;
  const item = gridIndex.get(cardEl.dataset.id);
  if (!item) return;
  const act = e.target.closest("[data-act]");
  if (act && act.dataset.act === "fav") { e.stopPropagation(); toggleFav(item); return; }
  // The ticket chip is a real link (new tab) -- let the browser handle the
  // navigation, just don't also pop the drawer open behind it.
  if (act && act.dataset.act === "ticket") { e.stopPropagation(); return; }
  openDrawer(item);
}

/* Before evening the day's list opens on morning events and tonight's shows
   are many screens down. Shown only when TONIGHT is a later group. */
function updateJumpTonight(on) {
  const btn = el("jumpTonight");
  if (!btn) return;
  const heads = [...el("grid").querySelectorAll(".time-break")];
  const i = heads.findIndex((h) => h.textContent === "/ TONIGHT");
  btn.style.visibility = "";
  btn.hidden = !(on && i > 0);
  btn.onclick = () => heads[i].scrollIntoView({ block: "start" });
}

function render() {
  if (el("jumpTonight")) el("jumpTonight").hidden = true;
  document.body.classList.toggle("saved-view", state.favesOnly);
  document.body.classList.toggle("searching", !!state.search.trim());
  el("savedHead").hidden = !state.favesOnly;
  fitLabels();
  el("datePicker").value = isoDate(state.date);
  buildFilters();
  buildCities();
  buildVibes();
  updateQuickButtons();
  el("freeToggle").classList.toggle("active", state.freeOnly);
  el("faveToggle").classList.toggle("active", state.favesOnly);
  // "Starting in the next two hours" is meaningless once the date picked
  // isn't today -- VIBES.next2h.test() already always returns false then,
  // this just stops offering a control that would silently do nothing.
  el("soonToggle").hidden = !isToday(state.date);
  el("soonToggle").classList.toggle("active", state.vibes.has("next2h"));
  /* Must reproduce the .nav-lbl span from index.html — CSS drops it below 720px
     so the label reads "♥ (3)" and the three nav actions fit one row. Only
     interpolation is Set.size, an integer, so there's nothing to esc() here.
     display:none also drops the word from the a11y tree, hence the aria-label. */
  el("faveToggle").innerHTML = `♥ <span class="nav-lbl">SAVED </span>(${state.faves.size})`;
  el("faveToggle").setAttribute("aria-label", `Saved events (${state.faves.size})`);

  if (state.favesOnly && !state.savedList) loadSaved();
  const q = searchQuery();
  const sponsored = (state.favesOnly ? [] : viewSponsored()).filter((s) => {
    if (state.activeCats.size && !state.activeCats.has(s.cat)) return false;
    if (state.freeOnly && s.cost !== 0) return false;
    if (state.district && RADAR.districtOf(s) !== state.district) return false;
    // A paid placement still has to be in the city the visitor asked for —
    // same call the district filter already makes one line up.
    if (state.city && cityOf(s) !== state.city) return false;
    if (state.favesOnly && !state.faves.has(uid(s))) return false;
    // sponsored pins must match an active search too — otherwise a fruitless
    // query returns the house ad as its only "result"
    if (q && !matchesQuery(`${s.name} ${s.desc} ${s.area}`, q)) return false;
    return true;
  });
  const base = applyFilters(viewList());
  // cardKey, not uid: a Saturday pin must not hide the same show's Sunday row
  const sponsoredIds = new Set(sponsored.map(cardKey));
  const organic = base.filter((b) => !sponsoredIds.has(cardKey(b)));

  // A paying sponsor bought position 1 — that is the product, so it pins
  // in #pinned, above the photo picks (since 2026-12-22; it sat below them).
  // The house ad has not; it used to take the same slot, which meant the first
  // thing every visitor met was a full-width pulsing advert for advert space
  // (an entire screen of it on a phone) before a single real event.
  const paid = sponsored.filter((s) => !s.house);
  const house = sponsored.filter((s) => s.house);
  const { shown, folded } = weekendSplit(organic, q);
  const { main, folds } = splitFolds(shown, q);
  // No #pinned means a cached older index.html: the pins go in the list instead.
  const pinBox = el("pinned");
  const list = pinBox ? [...main] : [...paid, ...main];
  if (pinBox) {
    pinBox.innerHTML = paid.map((a, i) => cardHtml(a, i)).join("");
    pinBox.hidden = !paid.length;
  }
  const total = paid.length + shown.length;  // the ad is not an event; don't count it
  // and don't run it at all on a day with nothing to advertise against
  if (house.length && total) list.splice(Math.min(HOUSE_AD_SLOT, list.length), 0, ...house);
  el("count").innerHTML = state.loadingLive
    ? `${total} LISTED · <span class="live-loading">SYNCING LIVE FEEDS…</span>`
    : state.favesOnly ? savedCountLabel(total)
    : `${total + folded} ${total + folded === 1 ? "EVENT" : "EVENTS"} — ${countLabel(q)}${state.district ? " / " + state.district.replace(/-/g, " ").toUpperCase() : ""}${state.city ? " / " + esc(state.city.toUpperCase()) : ""}`;

  const grid = el("grid");
  if (state.favesOnly && !total && !q) {
    grid.innerHTML = `<div class="empty" style="grid-column:1/-1">
      <div><strong>${!state.savedList && state.faves.size ? "LOADING YOUR SAVED EVENTS…" : "NOTHING SAVED THAT’S STILL COMING UP."}</strong></div>
      ${!state.savedList && state.faves.size ? "" : `<div>Tap ♡ on any event and it will be here, whatever day it’s on.</div>
      <div class="empty-actions"><button class="btn" data-empty-saved>BACK TO EVENTS</button></div>`}
    </div>`;
    const back = grid.querySelector("[data-empty-saved]");
    if (back) back.onclick = closeSaved;
    gridIndex = new Map();
  } else if (!total && !folded) {
    // Offer the way out, don't just describe it — the console is a scroll away.
    const filtered = state.activeCats.size || state.vibes.size || state.freeOnly
      || state.favesOnly || state.district || state.city || q;
    grid.innerHTML = `<div class="empty" style="grid-column:1/-1">
      <div><strong class="empty-head">${q ? "SEARCHING OTHER DATES…" : "NO SIGNALS ON THIS FREQUENCY."}</strong></div>
      <div class="empty-sub">${filtered ? "Nothing matches those filters on this date." : "Nothing listed for this date yet."}</div>
      <div class="empty-next" aria-live="polite"></div>
      ${q && _fixed.suggest ? `<div class="empty-suggest">Did you mean <button type="button" data-suggest>${esc(_fixed.suggest)}</button>?</div>` : ""}
      <div class="empty-actions">
        ${filtered ? `<button class="btn" data-empty="clear">CLEAR FILTERS</button>` : ""}
        <button class="btn" data-empty="next">NEXT DAY ›</button>
        <button class="btn" data-empty="weekend">THIS WEEKEND</button>
      </div></div>`;
    const suggest = grid.querySelector("[data-suggest]");
    if (suggest) suggest.onclick = () => {
      state.search = _fixed.suggest; el("searchInput").value = state.search; render();
    };
    grid.querySelectorAll("[data-empty]").forEach((b) => {
      b.onclick = () => {
        const act = b.dataset.empty;
        if (act === "clear") {
          state.activeCats.clear(); state.vibes.clear();
          state.freeOnly = false; state.favesOnly = false; state.district = null;
          state.city = null;
          state.search = ""; el("searchInput").value = "";
          render();
        } else if (act === "next") {
          el("nextDay").click();
        } else {
          goToWeekend();
        }
      };
    });
    if (filtered && !q) fillNextMatch(grid.querySelector(".empty-next"));
    gridIndex = new Map();   // otherwise a stale ?e= could resolve against the last day
  } else {
    // Group the day into scannable stretches when sorted by time. Unparseable
    // times sort to 24h+ and land under LISTED (doors/times on the venue page).
    // On today's date, timeSortKey() has already pushed anything that already
    // started to the bottom -- label that stretch explicitly rather than
    // silently replaying MORNING/AFTERNOON a second time under cards that
    // are, confusingly, sorted after TONIGHT.
    const daypart = (a) => {
      const t = isToday(dateOf(a)) ? nextStart(a) : parseTimeToMinutes(a.time);
      if (t >= 24 * 60) return "/ ALSO ON — SEE LISTINGS FOR TIMES";
      if (isLateStart(a)) return "/ LATE NIGHT";
      if (isToday(dateOf(a)) && nowMins() >= 24 * 60 && t >= 17 * 60 && isLiveNow(a)) return "/ STILL GOING";
      if (isToday(dateOf(a)) && t < nowMins()) return "/ EARLIER TODAY";
      if (t < 12 * 60) return "/ MORNING";
      if (t < 17 * 60) return "/ AFTERNOON";
      if (t < 21 * 60) return "/ TONIGHT";
      return "/ LATE NIGHT";
    };
    const useBreaks = state.sort === "time" && total > 9;
    const cols = currentGridCols();
    // Pads whatever group just closed out to a full row, so a trailing 1 or 2
    // cards don't leave the grid's own gap color showing through an
    // otherwise-empty tile. No-ops on a group that already divides evenly, or
    // before the very first header (groupCount still 0).
    const padGroup = (n) => { if (n % cols) return `<div class="card-filler" aria-hidden="true"></div>`.repeat(cols - (n % cols)); return ""; };
    let html = foldsHtml(folds), lastPart = null, lastDay = null, groupCount = 0;
    const perDay = {};
    for (const a of organic) if (a._day) perDay[a._day] = (perDay[a._day] || 0) + 1;
    list.forEach((a, i) => {
      // pinned sponsored cards sit above the timeline — no header over them,
      // and being full-width (.card.sponsored spans 1/-1) they don't belong
      // to either the group before or after for padding purposes
      const isPinned = a.source === "sponsored" || a.sponsor;
      if (a._day && !isPinned && a._day !== lastDay) {
        html += padGroup(groupCount);
        html += `<div class="time-break day-break" data-day="${a._day}">${esc(fmtDate(dateOf(a)).toUpperCase())} — ${perDay[a._day] || 0}</div>`;
        lastDay = a._day; lastPart = null; groupCount = 0;
      }
      if (useBreaks && !isPinned) {
        const part = daypart(a);
        if (part !== lastPart) {
          html += padGroup(groupCount);
          html += `<div class="time-break">${part}</div>`;
          lastPart = part; groupCount = 0;
        }
      }
      html += cardHtml(a, i + (pinBox ? paid.length : 0));
      if (!isPinned) groupCount++;
      if (i === INLINE_SIGNUP_AFTER - 1 && list.length > INLINE_SIGNUP_AFTER && !hasSubscribed()) {
        html += padGroup(groupCount) + inlineSignupHtml();
        groupCount = 0;
      }
      if (CONFIG.adsEnabled && i === 5) { html += adCardHtml(); groupCount++; }
    });
    html += padGroup(groupCount);
    grid.innerHTML = html;
    updateJumpTonight(!q && !state.favesOnly && !state.weekend && isToday(state.date));
    // Look-ups go through a Map instead of list.find() per card: wiring 400
    // cards meant 400 linear scans, each rebuilding uid() strings — ~80k
    // needless string ops. The click handlers themselves are delegated once in
    // wireControls() rather than re-bound on every render.
    // Both weekend days, so a shared link to a Sunday event still opens.
    gridIndex = new Map([...paid, ...list, ...organic].map((a) => [cardKey(a), a]));
  }

  const typed = _searchable(state.search.trim());
  if (q && !state.loadingLive && q !== typed) {
    const note = document.createElement("span");
    note.className = "count-fix";
    note.textContent = ` · SHOWING “${q.toUpperCase()}”`;
    el("count").append(note);
  }
  renderOtherDates(state.favesOnly ? "" : q);
  renderPicks(shown);
  renderDayTabs(organic, q);
  renderPastNote();
  renderFarNote();
  renderSeason();
  RADAR.update(viewList().concat(sponsored));
  renderOnNow();
  const sky = el("skyDate");
  if (sky) sky.textContent = viewLabel().toUpperCase();
  // Every other filter control scrolls away with the console. This is the
  // only surviving sign, once you've scrolled past it, that the list is
  // narrowed -- and the one place on the whole page a scrolled-down visitor
  // can act on that without a trip back to the top.
  const activeFilterCount = state.activeCats.size + state.vibes.size
    + (state.freeOnly ? 1 : 0) + (state.favesOnly ? 1 : 0)
    + (state.district ? 1 : 0) + (state.city ? 1 : 0) + (q ? 1 : 0);
  // Category, city and vibe live behind this button on a phone, so it has to
  // say when one of them is on.
  const tucked = state.activeCats.size + state.vibes.size + (state.city ? 1 : 0);
  const filterShow = el("filterShow");
  if (filterShow) {
    const n = total + folded;
    filterShow.textContent = n ? `SHOW ${n} ${n === 1 ? "EVENT" : "EVENTS"}` : "NO EVENTS MATCH";
  }
  const filtersToggle = el("filtersToggle");
  if (filtersToggle) {
    filtersToggle.textContent = tucked ? `FILTERS (${tucked})` : "FILTERS";
    filtersToggle.classList.toggle("on", !!tucked);
  }
  const skyFilters = el("skyFilters");
  if (skyFilters) {
    skyFilters.hidden = !activeFilterCount;
    el("skyFilterCount").textContent = activeFilterCount;
  }
  el("radarJump").classList.toggle("active", !!state.district);
  el("radarJump").innerHTML = state.district
    ? `◎ ${esc(state.district.replace(/-/g, " ").toUpperCase())} ✕`
    : "◎ DISTRICTS";
  updateStatusCount();
  updateSeo([...paid, ...shown]);
  // A shared ?e= link. Held until the event actually exists in the day's list —
  // live feeds land after the first render, so the target often isn't there yet.
  if (state.pendingEvent) {
    const target = gridIndex.get(state.pendingEvent);
    if (target) { state.pendingEvent = null; openDrawer(target); }
  }
  syncUrl();
}

/* ---- the weekend view's tabs, and the saved view's count ------------------
   Both days on one page was 115 screens on a phone, with Sunday 61,000px down.
   One day at a time, with the places that are simply open all day folded away.
   A search looks at both days, unfolded. ---------------------------------- */
let weekendDay = 0, showAllDay = false;
function weekendTabbed(q) {
  return !state.favesOnly && !q && viewDates().length > 1;
}
function isAllDayPlace(a) {
  if (a.source !== "curated") return false;
  const [s, e] = timeRange(a.time);
  return parseTimeToMinutes(a.time) < 24 * 60 && e - s >= 6 * 60;
}
function weekendSplit(organic, q) {
  if (!weekendTabbed(q)) return { shown: organic, folded: 0 };
  const iso = isoDate(viewDates()[weekendDay]);
  const day = organic.filter((a) => a._day === iso);
  const places = day.filter(isAllDayPlace);
  if (showAllDay) return { shown: [...day.filter((a) => !isAllDayPlace(a)), ...places], folded: 0 };
  return { shown: day.filter((a) => !isAllDayPlace(a)), folded: places.length };
}
function countLabel(q) {
  if (!weekendTabbed(q)) return viewLabel().toUpperCase();
  return fmtDate(viewDates()[weekendDay]).toUpperCase();
}
function savedCountLabel(total) {
  if (!state.savedList) return "SAVED";
  const gone = state.faves.size - state.savedList.length;
  return `${total} SAVED — ALL DATES${gone > 0 ? ` · ${gone} PASSED OR NO LONGER LISTED` : ""}`;
}
function renderDayTabs(organic, q) {
  const box = el("dayTabs");
  if (!box) return;
  if (!weekendTabbed(q) || state.loadingLive) { box.hidden = true; return; }
  const days = viewDates();
  const inDay = (i) => organic.filter((a) => a._day === isoDate(days[i]));
  const placeRows = inDay(weekendDay).filter(isAllDayPlace);
  const places = placeRows.length;
  box.innerHTML = days.map((d, i) =>
    `<button type="button" data-day="${i}" aria-pressed="${i === weekendDay}">${d.toLocaleDateString("en-US", { weekday: "long" }).toUpperCase()} <span>${inDay(i).length}</span></button>`
  ).join("") + (places ? `<button type="button" class="allday" data-allday aria-expanded="${showAllDay}">${showAllDay ? "HIDE" : "SHOW"} ${places} ${placesLabel(placeRows)}</button>` : "");
  box.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.allday !== undefined) showAllDay = !showAllDay;
    else weekendDay = +b.dataset.day;
    render();
  };
  box.hidden = false;
}
function renderSeason() {
  const box = el("season");
  if (!box) return;
  const today = _mmdd(siteToday());
  let any = false;
  box.querySelectorAll("a[data-from]").forEach((a) => {
    a.hidden = today < a.dataset.from || today > a.dataset.until;
    any = any || !a.hidden;
  });
  box.hidden = !any;
}
/* The feed reaches about 30 days out. Past that a day shows only the places
   that are always open, which reads as "nothing is on" unless we say why. */
let _horizonP = null;
function feedHorizon() {
  if (!_horizonP) {
    _horizonP = _fetchRows(CONFIG.aggregatedJsonUrl).then((rows) => {
      const last = rows.reduce((m, r) => (r.date > m ? r.date : m), "");
      if (!last) _horizonP = null;          // feed didn't load; ask again later
      return last;
    });
  }
  return _horizonP;
}
function renderFarNote() {
  const box = el("farNote");
  if (!box) return;
  feedHorizon().then((last) => {
    const far = !!last && !state.favesOnly && isoDate(viewDates()[0]) > last;
    box.hidden = !far;
    if (!far) return;
    const [y, m, d] = last.split("-").map(Number);
    const through = new Date(y, m - 1, d).toLocaleDateString("en-US", { month: "short", day: "numeric" });
    box.querySelector("span").textContent =
      `Most events for this date aren’t posted yet (listings run through ${through}). Here’s what’s usually open.`;
  });
}
function renderPastNote() {
  const box = el("pastNote");
  if (!box) return;
  const past = !state.favesOnly && isoDate(viewDates().slice(-1)[0]) < isoDate(siteToday());
  box.hidden = !past;
  if (!past) return;
  box.querySelector("span").textContent = `THIS DATE HAS PASSED — ${fmtDate(state.date).toUpperCase()}`;
  box.querySelector("button").onclick = () => goToDate(siteToday());
}

/* ---- search: matches on other dates ---------------------------------------
   The grid holds one day, so search used to answer "0 events" for a show that
   opens on Thursday. With a query typed, every upcoming date is searched as
   well and the matches are listed under the grid, one row per show per place.
   Each date is built exactly as its own day view is (same sources, dedupe and
   filters), so a row's uid resolves once we navigate to it. ----------------- */
const OTHER_MAX = 30;
const CURATED_SEARCH_DAYS = 30;   // recurring entries have no last date
const _otherDays = new Map();     // iso -> Promise<that day's full list>
let _otherToken = 0;

function otherDateList(iso) {
  if (!_otherDays.has(iso)) {
    const [y, m, d] = iso.split("-").map(Number);
    const date = new Date(y, m - 1, d);
    _otherDays.set(iso, loadLiveEvents(date).then((live) => dayListFrom(date, live)));
  }
  return _otherDays.get(iso);
}

/* An empty filtered day names the next day that isn't. */
let _nextMatchToken = 0;
async function fillNextMatch(box) {
  const token = ++_nextMatchToken;
  if (!box || state.loadingLive || state.favesOnly || state.weekend || state.vibes.has("next2h")) return;
  const stale = () => token !== _nextMatchToken || !document.contains(box);
  const d = new Date(Math.max(state.date, siteToday()));
  box.textContent = "Looking for the next one…";
  for (let i = 0; i < 30; i++) {
    d.setDate(d.getDate() + 1);
    const list = applyFilters(await otherDateList(isoDate(d)));
    if (stale()) return;
    if (!list.length) continue;
    const cats = [...state.activeCats];
    const what = cats.length === 1 ? (CATEGORIES[cats[0]] || {}).label || "match" : "match";
    const where = state.city ? ` in ${state.city}` : "";
    const when = d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn primary";
    b.textContent = `NEXT ${what}${where}: ${when} →`.toUpperCase();
    const to = new Date(d);
    b.onclick = () => goToDate(to);
    box.replaceChildren(b);
    return;
  }
  box.textContent = "Nothing matching in the next 30 days.";
}

async function findOtherDates(q) {
  const today = isoDate(siteToday()), here = isoDate(state.date);
  const hit = (name, desc, area, cat) =>
    matchesQuery(`${name} ${desc || ""} ${area || ""} ${(CATEGORIES[cat] || {}).label || ""}`, q);
  // Cheap pass over the raw rows first: only dates that can match get built.
  const dates = new Set();
  for (const r of await allFeedRows()) {
    const iso = r.date || r.dateISO;
    if (iso && iso >= today
        && hit(r.name, r.description || r.desc, r.area, (r.category || r.cat || "festival").toLowerCase())) dates.add(iso);
  }
  const curated = ACTIVITIES.filter((a) => hit(a.name, a.desc, a.area, a.cat));
  if (curated.length) {
    const d = siteToday();
    for (let i = 0; i < CURATED_SEARCH_DAYS; i++, d.setDate(d.getDate() + 1)) {
      if (curated.some((a) => happensOn(a, d))) dates.add(isoDate(d));
    }
  }
  dates.delete(here);
  for (const d of viewDates()) dates.delete(isoDate(d));
  const shows = new Map();
  for (const iso of [...dates].sort()) {
    for (const a of applyFilters(await otherDateList(iso))) {
      const key = `${a.name}|${a.area}`.toLowerCase();
      if (!shows.has(key)) shows.set(key, { a, iso, dates: new Set() });
      shows.get(key).dates.add(iso);
    }
  }
  return [...shows.values()];
}

async function renderOtherDates(q) {
  const token = ++_otherToken;
  let box = el("otherDates");
  if (!box) {
    box = document.createElement("section");
    box.id = "otherDates";
    box.className = "other-dates";
    box.setAttribute("aria-live", "polite");
    el("grid").after(box);
  }
  // "In the next 2 hours" is a question about today only.
  if (!q || state.loadingLive || state.vibes.has("next2h")) {
    box.hidden = true; box.innerHTML = "";
    const head = el("grid").querySelector(".empty-head");
    if (head) head.textContent = "NO SIGNALS ON THIS FREQUENCY.";
    return;
  }
  const shows = await findOtherDates(q);
  if (token !== _otherToken) return;
  // With nothing on this date, the other dates ARE the results: say so in place
  // of the empty state, which would otherwise fill the screen above them.
  const empty = el("grid").querySelector(".empty");
  if (empty) {
    empty.classList.toggle("has-other", !!shows.length);
    empty.querySelector(".empty-head").textContent = shows.length
      ? `NOTHING ${isToday(state.date) ? "TODAY" : "ON THIS DATE"} — ${shows.length} ON OTHER DATES`
      : "NO SIGNALS ON THIS FREQUENCY.";
    empty.querySelector(".empty-sub").hidden = !!shows.length;
  }
  if (!shows.length) { box.hidden = true; box.innerHTML = ""; return; }
  const day = (iso) => {
    const [y, m, d] = iso.split("-").map(Number);
    return new Date(y, m - 1, d).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }).toUpperCase();
  };
  const row = (s, i) => {
    const more = s.dates.size - 1;
    return `<button type="button" class="od-row" data-i="${i}"${i >= OTHER_MAX ? " hidden" : ""}>
      <span class="od-date">${day(s.iso)}${more ? ` <em>+${more} ${more === 1 ? "DATE" : "DATES"}</em>` : ""}</span>
      <span class="od-name">${esc(s.a.name)}</span>
      <span class="od-meta">/ ${esc(fmtTime(s.a.time).toUpperCase())} · ${esc((displayArea(s.a.area) || "DFW").toUpperCase())}</span>
    </button>`;
  };
  box.innerHTML = `<h3 class="od-head">/ ON OTHER DATES — ${shows.length} ${shows.length === 1 ? "MATCH" : "MATCHES"}</h3>
    ${shows.map(row).join("")}
    ${shows.length > OTHER_MAX ? `<button type="button" class="btn od-more">SHOW ${shows.length - OTHER_MAX} MORE</button>` : ""}`;
  box.onclick = (e) => {
    if (e.target.closest(".od-more")) {
      box.querySelectorAll(".od-row[hidden]").forEach((r) => { r.hidden = false; });
      e.target.closest(".od-more").remove();
      return;
    }
    const r = e.target.closest(".od-row");
    if (!r) return;
    // Opened over the results, on its own day, without moving the page to that
    // day: Back has to return to the search as it was.
    const s = shows[+r.dataset.i];
    openDrawer({ ...s.a, _day: s.iso });
  };
  box.hidden = false;
  // With results today this section is below the grid, so say it exists.
  const count = el("count");
  count.querySelector(".od-jump")?.remove();
  const jump = document.createElement("button");
  jump.type = "button";
  jump.className = "od-jump";
  jump.textContent = `+ ${shows.length} ON OTHER DATES ↓`;
  jump.onclick = () => box.scrollIntoView({ behavior: "smooth", block: "center" });
  count.append(" ", jump);
}

/* ---- picks: a few of the day's best, above the list -----------------------
   The list is in time order, so on a weekday it opens with after-school
   programs and the headline show is screens down. Same idea as the social
   poster's select_picks(): score on proxies for "a night out", then spread
   over venues and categories. Shown only on an unfiltered single day. -------- */
const PICKS_MAX = 4;
const PICK_CAT = { music: 3, comedy: 3, arts: 2, sports: 2, nightlife: 2, festival: 2, food: 2, market: 1, outdoors: 0, family: -3 };
const PICK_NOT_A_NIGHT_OUT = /\b(lectures?|seminars?|webinars?|info(rmation)? sessions?|neuroscience|medicare|support group|networking|book club|orientation|town hall|teen[sz]?|seniors?|story ?time|ages?|kids?|youth|toddlers?|bab(y|ies)|librar(y|ies)|camp|class(es)?|workshop|grade|meeting|after[- ]?school|open mic|tour)\b/i;
/* A portrait or square image is nearly always a flyer, and a flyer cropped to
   16:9 is unreadable. The shape is only known once the image loads, so
   renderPicks() measures the leading candidates first. */
const _pickShape = new Map();   // image url -> Promise; resolved value kept in _flyers
const _flyers = new Set();
function measurePickArt(list) {
  const todo = list
    .filter((a) => a.image)
    .map((a) => ({ a, s: pickScore(a) }))
    .filter((x) => x.s >= 4)
    .sort((x, y) => y.s - x.s)
    .slice(0, 12)
    .map(({ a }) => {
      if (!_pickShape.has(a.image)) {
        _pickShape.set(a.image, new Promise((done) => {
          const img = new Image();
          img.onload = () => {
            if (img.naturalWidth < img.naturalHeight * 1.2) _flyers.add(a.image);
            done();
          };
          img.onerror = done;
          img.src = thumbUrl(a.image, 520);
        }));
      }
      return _pickShape.get(a.image);
    });
  return Promise.race([Promise.all(todo), new Promise((r) => setTimeout(r, 1200))]);
}
function pickScore(a, date) {
  const t = parseTimeToMinutes(a.time);
  let s = PICK_CAT[a.cat] ?? 0;
  if (date && _mmdd(date) === "12-31" && /\b(?:nye|new year|countdown)/i.test(a.name)) s += 6;
  if (t >= 17 * 60 && t <= 23 * 60) s += 3;
  if (a.url && sellsTickets(a)) s += 3;
  if (a.image) s += _flyers.has(a.image) ? -3 : 2;
  if (a.cost != null) s += 1;
  if (PICK_NOT_A_NIGHT_OUT.test(`${a.name} ${a.area}`)) s -= 9;
  if (/^City of /i.test((a.organizer && a.organizer.name) || "")) s -= 6;
  if (a.source === "curated") s -= 3;   // standing hours, the same every week
  return s;
}
function choosePicks(list, date) {
  const now = nowMins();
  const scored = list
    .filter((a) => {
      const t = parseTimeToMinutes(a.time);
      // not a place whose holiday hours nobody has checked
      // late in the evening, a party that started at 9 is still a pick
      const over = isToday(date) && t < now - 30 && !(now >= PICKS_TOMORROW_FROM && t >= 20 * 60 && isLiveNow(a));
      return t < 24 * 60 && !(a.holidayNote && a.source === "curated") && !over;
    })
    .map((a) => ({ a, s: pickScore(a, date) }))
    .filter((x) => x.s >= 4)
    .sort((x, y) => y.s - x.s || timeSortKey(x.a) - timeSortKey(y.a));
  const out = [], venues = new Set(), cats = new Set(), names = new Set();
  for (const distinctCat of [true, false]) {
    for (const { a } of scored) {
      if (out.length === PICKS_MAX) break;
      const venue = (displayArea(a.area) || a.area || "").toLowerCase();
      const name = a.name.toLowerCase();
      if (out.includes(a) || venues.has(venue) || names.has(name)) continue;
      if (distinctCat && cats.has(a.cat)) continue;
      out.push(a); venues.add(venue); cats.add(a.cat); names.add(name);
    }
  }
  return out.sort((x, y) => timeSortKey(x) - timeSortKey(y));
}
const PICKS_TOMORROW_FROM = 21 * 60;   // by 9 PM "tonight" is mostly over
let _picksToken = 0;
/* Ends the hold on <main> from index.html: once, after the first real render. */
function settled() {
  document.querySelector("main")?.classList.remove("booting");
}
/* While the feed loads, empty cards the size of the picks, and room for JUMP TO
   TONIGHT: whatever arrives late then lands in its own space. */
function reservePicks() {
  el("picksLabel").textContent = "/ PICKS";
  el("picksRail").onclick = null;
  el("picksRail").innerHTML = `<span class="pick pick-skel" aria-hidden="true"><span class="pick-art"></span>
      <span class="pick-name">&nbsp;</span><span class="pick-meta">&nbsp;</span><span class="pick-meta">&nbsp;</span></span>`.repeat(4);
  el("picks").hidden = false;
  const jump = el("jumpTonight");
  if (jump && isToday(state.date) && !state.weekend) { jump.hidden = false; jump.style.visibility = "hidden"; }
}
function renderPicks(list) {
  const box = el("picks");
  if (!box) return;
  const token = ++_picksToken;
  const past = isoDate(viewDates().slice(-1)[0]) < isoDate(siteToday());
  const calm = !past && !state.search.trim()
    && !state.activeCats.size && !state.vibes.size && !state.freeOnly
    && !state.favesOnly && !state.district && !state.city && state.sort === "time";
  const plain = !state.loadingLive && calm;
  const hide = () => { box.hidden = true; el("picksRail").innerHTML = ""; };
  if (state.loadingLive && calm) return reservePicks();
  if (!plain) { hide(); if (!state.loadingLive) settled(); return; }
  const days = viewDates();
  const date = days.length > 1 ? days[weekendDay] : state.date;
  const weekday = date.toLocaleDateString("en-US", { weekday: "long" }).toUpperCase();
  if (days.length === 1 && isToday(date) && nowMins() >= PICKS_TOMORROW_FROM) {
    measurePickArt(list).then(() => {
      if (token !== _picksToken) return;
      settled();
      const tonight = choosePicks(list, date);
      if (tonight.length >= 3) return showPicks(tonight, "/ TONIGHT'S PICKS");
      hide();
      if (nowMins() >= 24 * 60) return;   // past midnight, "tomorrow" would mislead
      const t = siteToday(); t.setDate(t.getDate() + 1);
      const iso = isoDate(t);
      otherDateList(iso).then((next) => {
        measurePickArt(next).then(() => {
          if (token !== _picksToken) return;
          showPicks(choosePicks(next, t).map((a) => ({ ...a, _day: iso })), "/ TOMORROW'S PICKS");
        });
      });
    });
    return;
  }
  measurePickArt(list).then(() => {
    if (token !== _picksToken) return;
    showPicks(choosePicks(list, date),
      days.length > 1 ? `/ ${weekday}'S PICKS` : isToday(date) ? "/ TONIGHT'S PICKS" : `/ PICKS FOR ${weekday}`);
    settled();
  });
}
function showPicks(picks, label) {
  const box = el("picks");
  if (picks.length < 2) { box.hidden = true; el("picksRail").innerHTML = ""; return; }
  el("picksLabel").textContent = label;
  el("picksRail").innerHTML = picks.map((a, i) => {
    const img = a.image ? thumbUrl(a.image, 520) : "";
    return `<button type="button" class="pick" data-i="${i}">
      <span class="pick-art">${img && img !== "#" ? `<img src="${esc(img)}" alt="" width="320" height="180" loading="lazy" decoding="async" onerror="this.remove()">` : ""}<span>${esc(((CATEGORIES[a.cat] || {}).label || "EVENT").toUpperCase())}</span></span>
      <span class="pick-name">${esc(a.name)}</span>
      <span class="pick-meta">/ ${esc(fmtTime(a.time).toUpperCase())}</span>
      <span class="pick-meta">◎ ${esc((areaLabel(a) || "DFW").toUpperCase())}</span>
    </button>`;
  }).join("");
  el("picksRail").onclick = (e) => {
    const b = e.target.closest(".pick");
    if (b) openDrawer(picks[+b.dataset.i]);
  };
  box.hidden = false;
}

/* ---- ON NOW rail: what's literally happening at this minute --------------- */
function renderOnNow() {
  const box = el("onnow");
  if (!box) return;
  // Same filters as the list below it, and out of the way during a search.
  let live = isToday(state.date) && !state.search.trim()
    ? applyFilters(viewList().concat(viewSponsored())).filter(isLiveNow)
    : [];
  const count = live.length;
  live.sort((a, b) => timeRange(a.time)[1] - timeRange(b.time)[1]); // ending soonest first
  // Used to cap here at 8 -- the label read the true count ("LIVE NOW — 15")
  // while the rail quietly rendered only the first 8, so the number never
  // matched what was actually scrollable. The rail already has a scroll +
  // edge-fade + arrows built for overflow (.onnow-rail.has-more); let it do
  // that job instead of a hidden cap doing it badly.
  if (!live.length) { box.hidden = true; return; }
  box.hidden = false;
  el("onnowLabel").textContent = `${liveWord()} NOW — ${count}`;
  el("onnowRail").innerHTML = live.map((a) => `
    <div class="onnow-card" data-id="${esc(uid(a))}">
      <div class="oc-name">${esc(a.name)}</div>
      <div class="oc-meta">/ ${esc(fmtTime(a.time).toUpperCase())}</div>
      <div class="oc-meta">/ ${esc((displayArea(a.area) || "DFW").toUpperCase())}</div>
    </div>`).join("");
  const byId = new Map(live.map((a) => [uid(a), a]));
  el("onnowRail").querySelectorAll(".onnow-card").forEach((c) => {
    c.onclick = () => {
      const item = byId.get(c.dataset.id);
      if (item) openDrawer(item);
    };
  });
  updateOnNowArrows();
}

/* Shows only the arrow(s) that have somewhere left to go, so a day with few
   enough live events that the rail fits needs no controls at all. Called
   after every render and on scroll/resize, since a window resize can turn a
   scrollable rail into one that fits (or the reverse). */
function updateOnNowArrows() {
  const rail = el("onnowRail"), prev = el("onnowPrev"), next = el("onnowNext");
  if (!rail || !prev || !next) return;
  const overflows = rail.scrollWidth > rail.clientWidth + 1;
  const atStart = rail.scrollLeft <= 1;
  const atEnd = rail.scrollLeft >= rail.scrollWidth - rail.clientWidth - 1;
  prev.hidden = !overflows || atStart;
  next.hidden = !overflows || atEnd;
  // Touch has no hover to reveal the arrows with -- the edge fade is that
  // affordance there, and it's only honest to show it when there's actually
  // more to scroll to.
  rail.classList.toggle("has-more", overflows);
}

/* "Tonight" at 10 AM is wrong: the list under it opens on a story time. */
function todayWord() {
  const h = new Date().getHours();
  return h >= 16 || h < 5 ? "TONIGHT" : "TODAY";
}
function updateQuickButtons() {
  const word = todayWord();
  document.querySelector('.quick [data-quick="today"]').textContent = word;
  if (el("skyTonight")) el("skyTonight").textContent = word;
  const today = siteToday(); today.setHours(0, 0, 0, 0);
  const sel = new Date(state.date); sel.setHours(0, 0, 0, 0);
  const diff = Math.round((sel - today) / 86400000);
  const isWeekend = sel.getDay() === 6 || sel.getDay() === 0;
  document.querySelectorAll(".quick button").forEach((b) => {
    const q = b.dataset.quick;
    // TONIGHT wins when the date is today; WEEKEND only lights on a non-today weekend
    b.classList.toggle("active",
      (q === "today" && diff === 0 && !state.weekend) ||
      (q === "tomorrow" && diff === 1) ||
      (q === "weekend" && (state.weekend || (isWeekend && diff > 0 && diff < 7))));
  });
}

/* ---- SEO: dynamic meta + JSON-LD ----------------------------------------- */
/* Dallas's UTC offset on a date, as a schema.org suffix ("-05:00" on CDT,
   "-06:00" on CST). MIRRORS _dallas_offset() in scripts/fetch_events.py —
   the generated pages and this runtime block describe the same events, so
   both must answer this identically. Change one, change both.

   Both hardcoded "-05:00" until 2026-09-11: right for CDT, an hour wrong for
   every event between early November and mid-March. startDate is an instant,
   so half the year of listings told Google the wrong one.

   Resolved for the DATE, at 12:00 UTC — morning in Dallas, so always the same
   calendar day and safely past the 2 AM switch. An event starting between
   midnight and 2 AM on one of the two transition days a year takes the rest of
   that day's offset; that is the exact, documented cost of keeping the two
   layers comparable instead of re-deriving a per-instant offset in both. */
function dallasOffset(iso) {
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/Chicago", timeZoneName: "longOffset",
    }).formatToParts(new Date(`${iso}T12:00:00Z`));
    const name = (parts.find((p) => p.type === "timeZoneName") || {}).value || "";
    const m = name.match(/GMT([+-])(\d{1,2})(?::(\d{2}))?/);
    if (m) return `${m[1]}${m[2].padStart(2, "0")}:${m[3] || "00"}`;
  } catch (_) { /* fall through */ }
  // Engines without longOffset (pre-2021) get the old constant — no worse
  // than what every browser got before this function existed.
  return "-05:00";
}

/* Mirrors _LISTING_HOSTS / _organizer_url() in scripts/fetch_events.py. An
   event URL on a marketplace says nothing about who runs the event, so only a
   non-marketplace origin (a venue's own calendar, a city's) becomes
   organizer.url. The Python side also falls back to the venue's /venue/ page,
   which this layer cannot know about, so it simply omits the field there. */
const LISTING_HOSTS = [
  "ticketmaster.com", "ticketweb.com", "seatgeek.com", "prekindle.com",
  "universe.com", "seated.com", "axs.com", "eventbrite.com", "dice.fm",
  "etix.com", "tixr.com", "showclix.com", "stubhub.com", "vividseats.com",
  "livenation.com", "bandsintown.com", "songkick.com", "meetup.com",
  "facebook.com", "instagram.com", "allevents.in", "do214.com",
  "dallasites101.com", "whatsupfortworth.com", "speakeasygo.com",
  // Speakeasy's short domain and Punchup's per-club box offices, both seen
  // first in submitted links (2026-12-11). Mirrored in fetch_events.py.
  "spkeasy.com", "punchup.live",
];
/* Mirrors _is_real_venue() + _PLACE_WORDS in fetch_events.py, for the one job
   this layer needs it for: deciding whether splitArea()'s venue can stand in as
   the schema.org organizer. Every curated row in data.js has a neighbourhood or
   city for `area` ("East Dallas", "Oak Cliff, Dallas"), and naming that as an
   Organization is false. Python additionally drops touring shows (_NOT_VENUES),
   which never reach the homepage as curated rows. */
const _STREET_SHAPED = /^\d{1,6}(?:\s*-\s*\d{1,6})?\s+.*\b(st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|pkwy|parkway|ln|lane|way|ct|court|hwy|highway|pl|place|ter|terrace|cir|circle|trl|trail|expy|expressway)\.?$/i;
const _PLACE_WORDS = new Set([
  ...[...DFW_CITIES, ...Object.keys(DISTRICT_CITY), ...DISTRICTS.flatMap((d) => d.match)]
    .flatMap((n) => n.toLowerCase().match(/[a-z]+/g) || []),
  "the", "near", "downtown", "uptown", "midtown", "north", "south", "east",
  "west", "northeast", "northwest", "southeast", "southwest", "central",
  "cultural", "district", "cedars", "lakewood", "texas", "tx", "dfw", "metroplex",
]);
function isPlaceWords(name) {
  const words = String(name || "").toLowerCase().match(/[a-z]+/g) || [];
  return words.length > 0 && words.every((w) => _PLACE_WORDS.has(w));
}
function isRealVenue(name) {
  const n = String(name || "").trim().toLowerCase();
  if (!n || DFW_CITIES.has(n) || _STREET_SHAPED.test(n)) return false;
  if (DISTRICTS.some((d) => d.match.includes(n))) return false;
  return !isPlaceWords(n);
}

function organizerUrl(eventUrl) {
  try {
    const u = new URL(eventUrl);
    const host = u.hostname.toLowerCase();
    if (!/^https?:$/.test(u.protocol) || !host) return undefined;
    if (LISTING_HOSTS.some((h) => host === h || host.endsWith(`.${h}`))) return undefined;
    return `${u.protocol}//${host}/`;
  } catch (_) { return undefined; }
}

/* index.html's own title, read before anything rewrites it. */
const HOME_TITLE = document.title;

function updateSeo(list) {
  const where = state.district
    ? state.district.replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())
    : "Dallas–Fort Worth";
  const when = viewDates().length > 1 ? "This Weekend" : isToday(state.date) ? "Tonight" : fmtDate(state.date);
  /* Only retitle once the view is actually filtered. In the default state this
     used to render "Things to Do in Dallas–Fort Worth Tonight | ...", which is
     character-for-character the <title> of the /tonight/ hub — and since Google
     renders JS, the rewrite reached the index and put the two pages in the same
     query. The static <title> in index.html owns the unfiltered homepage; the
     dynamic one still earns its keep on shared ?district=/?date= URLs. */
  const filtered = state.district || !isToday(state.date);
  document.title = filtered
    ? `Things to Do in ${where} ${when} | Lets Do It Dallas`
    : HOME_TITLE;
  const md = document.querySelector('meta[name="description"]');
  if (md) md.setAttribute("content",
    `Discover live events, music, pop-ups, and nightlife in ${where} for ${fmtDate(state.date)}. Real-time event radar on Lets Do It Dallas.`);

  let tag = el("jsonld");
  if (!tag) {
    tag = document.createElement("script");
    tag.type = "application/ld+json"; tag.id = "jsonld";
    document.head.appendChild(tag);
  }
  const iso = isoDate(state.date);
  // One lookup per render, not per event: every row in `list` is the same day.
  const tz = dallasOffset(iso);
  const fallbackImg = `${location.origin}/og-image.png`;
  const events = list.filter((a) => !a._day || a._day === iso).slice(0, 30).filter((a) => a.url && a.url !== "#" && a.url !== "#advertise").map((a) => {
    const startMins = parseTimeToMinutes(a.time);
    const timed = startMins < 24 * 60;
    // Mirrors _split_area() in scripts/fetch_events.py — both layers emit the
    // same schema.org address for the same event, so keep them in step.
    const [venue, street, city] = splitArea(a.area);
    const pad = (n) => String(n).padStart(2, "0");
    const startDate = timed ? `${iso}T${pad(Math.floor(startMins / 60) % 24)}:${pad(startMins % 60)}:00${tz}` : iso;
    // default a 3-hour run, clamped to the same day
    const endMins = Math.min(startMins + 180, 23 * 60 + 59);
    const endDate = timed ? `${iso}T${pad(Math.floor(endMins / 60))}:${pad(endMins % 60)}:00${tz}` : iso;
    // Mirrors _jsonld_description() in fetch_events.py: a factual one-liner
    // from fields the card already shows, for sources that ship no description.
    let place = venue || (a.area || "").trim();
    if (city && place && !place.toLowerCase().includes(city.toLowerCase())) place = `${place}, ${city}`;
    // Precedence mirrors _jsonld(), which never sees sponsor rows: a sponsor,
    // then a host the SOURCE named (a city calendar's city), then a curated
    // row's hand-set `venue` (data.js; its url unless `venueUrl` says
    // otherwise), then the parsed venue when it really is one.
    const srcOrg = a.sponsor ? null
      : (a.organizer && a.organizer.name) ? a.organizer
      : a.venue ? { name: a.venue, url: a.venueUrl === undefined ? a.url : a.venueUrl }
      : null;
    const orgName = a.sponsor || (srcOrg ? srcOrg.name : (isRealVenue(venue) ? venue : undefined));
    const orgUrl = srcOrg
      ? (/^https?:\/\//.test(srcOrg.url || "") ? srcOrg.url : undefined)
      : (orgName ? organizerUrl(a.url) : undefined);
    return {
      "@type": "Event",
      name: a.name,
      startDate,
      endDate,
      eventStatus: "https://schema.org/EventScheduled",
      eventAttendanceMode: "https://schema.org/OfflineEventAttendanceMode",
      location: { "@type": "Place", name: a.venue || venue || a.area, address: { "@type": "PostalAddress", addressRegion: "TX", ...(street ? { streetAddress: street } : {}), ...(city ? { addressLocality: city } : {}) } },
      image: [a.image || fallbackImg],
      description: a.desc || (place ? `${a.name} at ${place}.` : `${a.name} in Dallas–Fort Worth.`),
      url: a.url,
      organizer: orgName ? { "@type": "Organization", name: orgName, ...(orgUrl ? { url: orgUrl } : {}) } : undefined,
      performer: { "@type": "PerformingGroup", name: a.name },
      offers: {
        "@type": "Offer",
        url: a.url,
        availability: "https://schema.org/InStock",
        validFrom: `${iso}T00:00:00${tz}`,
        ...(a.cost != null ? { price: a.cost, priceCurrency: "USD" } : {}),
      },
    };
  });
  tag.textContent = JSON.stringify({ "@context": "https://schema.org", "@type": "ItemList",
    itemListElement: events.map((e, i) => ({ "@type": "ListItem", position: i + 1, item: e })) });
}

function syncUrl() {
  const p = new URLSearchParams();
  // A shared event link names the event's own day; the weekend view names itself.
  if (state.weekend && !state.openEvent) p.set("view", "weekend");
  else {
    const day = state.openEvent && state.openDay ? state.openDay : isoDate(state.date);
    // An open event always names its day: a link copied tonight without one
    // meant "today" to whoever opened it tomorrow, and the event was gone.
    if (day !== isoDate(siteToday()) || state.openEvent) p.set("date", day);
  }
  if (state.district) p.set("district", state.district);
  if (state.city) p.set("city", state.city);
  if (state.activeCats.size) p.set("cat", [...state.activeCats].join(","));
  if (state.freeOnly) p.set("free", "1");
  if (state.search.trim()) p.set("q", state.search.trim());
  // SHARE used to send location.href, which was the day + filters and not the
  // event — the recipient landed on 91 cards with no idea which one you meant.
  if (state.openEvent) p.set("e", state.openEvent);
  const qs = p.toString();
  // history.state is carried over: {drawer:true} marks the entry openDrawer()
  // pushed, and overwriting it with null would break Back-to-close.
  history.replaceState(history.state, "", qs ? "?" + qs : location.pathname);
}

function readUrl() {
  const p = new URLSearchParams(location.search);
  const d = p.get("date");
  if (d && /^\d{4}-\d{2}-\d{2}$/.test(d)) {
    const [y, m, dd] = d.split("-").map(Number);
    state.date = new Date(y, m - 1, dd);
  }
  const view = p.get("view");
  if (view === "weekend") {
    state.date = nextWeekend(siteToday());
    state.weekend = state.date.getDay() === 6;
  }
  if (view === "tonight") state.date = siteToday();
  if (p.get("free") === "1") state.freeOnly = true;
  const cat = p.get("cat");
  if (cat) cat.split(",").forEach((c) => CATEGORIES[c] && state.activeCats.add(c));
  const dist = p.get("district");
  if (dist && DISTRICTS.some((x) => x.slug === dist)) state.district = dist;
  // Run the param back through cityOf() so ?city=fort%20worth, ?city=FORT
  // WORTH and ?city=Fort+Worth all canonicalize to the same "Fort Worth" the
  // rows carry. Anything unrecognized resolves to null and is ignored, so a
  // junk param shows the full list rather than an empty one.
  const city = p.get("city");
  if (city) state.city = cityOf({ area: city });
  // venue pages' "See all events at ..." button lands here
  const q = (p.get("q") || "").trim();
  if (q) { state.search = q; el("searchInput").value = q; }
  // resolved in render(), once the day's events have actually been built
  state.pendingEvent = p.get("e") || null;
  state.landingEvent = !!state.pendingEvent;
}

/* ---- status bar ---------------------------------------------------------- */
const WMO = { 0: "CLEAR", 1: "CLEAR", 2: "PARTLY CLOUDY", 3: "OVERCAST", 45: "FOG", 48: "FOG",
  51: "DRIZZLE", 53: "DRIZZLE", 55: "DRIZZLE", 61: "RAIN", 63: "RAIN", 65: "HEAVY RAIN",
  80: "SHOWERS", 81: "SHOWERS", 82: "STORMS", 95: "THUNDERSTORMS", 96: "THUNDERSTORMS", 99: "THUNDERSTORMS" };
let weatherTxt = "";

function tickClock() {
  const t = new Date().toLocaleTimeString("en-US", { timeZone: "America/Chicago", hour: "numeric", minute: "2-digit" });
  const box = el("statusClock");
  if (box) box.textContent = `DALLAS — ${t} CT`;
}
async function fetchWeather() {
  try {
    const res = await fetch("https://api.open-meteo.com/v1/forecast?latitude=32.7767&longitude=-96.797&current=temperature_2m,weather_code&temperature_unit=fahrenheit");
    if (!res.ok) return;
    const d = await res.json();
    const c = d.current || {};
    weatherTxt = `${Math.round(c.temperature_2m)}°F ${WMO[c.weather_code] || ""}`.trim();
    const box = el("statusWx");
    if (box) box.textContent = weatherTxt;
  } catch (_) { /* status bar degrades gracefully */ }
}
function updateStatusCount() {
  const box = el("statusLive");
  if (!box) return;
  if (!isToday(state.date)) { box.textContent = ""; return; }
  const n = baseListForDate(state.date).filter(isLiveNow).length;
  box.innerHTML = n ? `<i class="pulse"></i>${n} ${liveWord()} NOW` : "";
}

/* ---- favorites ----------------------------------------------------------- */
function savedDays() {
  try { return JSON.parse(localStorage.getItem("rjdd:favedays") || "{}") || {}; } catch (_) { return {}; }
}
/* SAVED owns a history entry, so Back returns to the list instead of leaving
   the site. _savedLeaving is set between history.back() and its popstate. */
let _savedLeaving = false;
function openSaved() {
  if (!(history.state && history.state.saved)) history.pushState({ saved: true }, "");
  state.favesOnly = true;
  render();
  window.scrollTo(0, 0);
}
function closeSaved() {
  if (history.state && history.state.saved && !_savedLeaving) {
    _savedLeaving = true;
    history.back();
  }
  state.favesOnly = false;
  render();
}
function savedPopped() {
  _savedLeaving = false;
  const onSaved = !!(history.state && history.state.saved);
  closeDrawer(true);
  if (state.favesOnly !== onSaved) {
    state.favesOnly = onSaved;
    render();
  }
  syncUrl();
}
function toggleFav(item) {
  const id = uid(item);
  const days = savedDays();
  if (state.faves.has(id)) {
    const day = days[id];
    state.faves.delete(id); delete days[id];
    // in SAVED the card vanishes under the finger, so the tap can be taken back
    if (state.favesOnly) toast("Removed from saved", { label: "UNDO", run: () => {
      const now = savedDays();
      state.faves.add(id); if (day) now[id] = day;
      localStorage.setItem("rjdd:faves", JSON.stringify([...state.faves]));
      localStorage.setItem("rjdd:favedays", JSON.stringify(now));
      state.savedList = null;
      render();
    } });
  }
  else { state.faves.add(id); days[id] = isoDate(dateOf(item)); }
  localStorage.setItem("rjdd:faves", JSON.stringify([...state.faves]));
  localStorage.setItem("rjdd:favedays", JSON.stringify(days));
  state.savedList = null;
  render();
}
/* SAVED is a plan, not a filter on the day being looked at: find each saved
   event on whichever upcoming date it falls, preferring the date it was saved
   from. A uid carries no date, so a run is shown once. */
let _savedToken = 0;
async function loadSaved() {
  if (state.savedLoading) return;
  state.savedLoading = true;
  const token = ++_savedToken;
  const wanted = new Set(state.faves);
  const nameKey = (name) => uid({ name, area: "", time: "" }).split("|")[0];
  const names = new Set([...wanted].map((id) => id.split("|")[0]));
  const today = isoDate(siteToday()), chosen = savedDays();
  const dates = new Set();
  const found = new Map();
  try {
    if (wanted.size) {
      for (const r of await allFeedRows()) {
        const iso = r.date || r.dateISO;
        if (iso && iso >= today && names.has(nameKey(r.name))) dates.add(iso);
      }
      const d = siteToday();
      for (let i = 0; i < CURATED_SEARCH_DAYS; i++, d.setDate(d.getDate() + 1)) {
        if (ACTIVITIES.some((a) => names.has(nameKey(a.name)) && happensOn(a, d))) dates.add(isoDate(d));
      }
      for (const iso of [...dates].sort()) {
        const [y, m, dd] = iso.split("-").map(Number);
        const list = (await otherDateList(iso)).concat(sponsoredForDate(new Date(y, m - 1, dd)));
        for (const a of list) {
          const id = uid(a);
          if (wanted.has(id) && (!found.has(id) || chosen[id] === iso)) found.set(id, { ...a, _day: iso });
        }
      }
    }
  } finally {
    state.savedLoading = false;
  }
  // a heart tapped while this ran makes the answer stale: go again
  const same = token === _savedToken && wanted.size === state.faves.size && [...wanted].every((id) => state.faves.has(id));
  state.savedList = same ? [...found.values()] : null;
  if (state.favesOnly) render();
}

/* ---- drawer (event detail) -----------------------------------------------
   The drawer used to open with focus left on <body>: a keyboard user pressed
   DETAILS and their next Tab went to the top of the page *behind* the panel,
   and a screen reader announced nothing. It now takes focus, keeps it, and
   hands it back to whatever opened it. -------------------------------------- */
let drawerOpener = null;

function trapFocus(panel, e) {
  if (e.key !== "Tab") return;
  const f = [...panel.querySelectorAll('a[href],button:not([disabled]),input,select,textarea,[tabindex]:not([tabindex="-1"])')]
    .filter((n) => n.offsetParent !== null || n === document.activeElement);
  if (!f.length) return;
  const first = f[0], last = f[f.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}

/* ---- event pages: canonical for ?e= ----------------------------------------

   An open drawer puts ?e= in the URL, and Google indexed those URLs: they
   earned about half of all search clicks (Search Console, 2026-11-25). Since
   then every show has a real page at /event/<slug>/, written by
   write_events() in scripts/fetch_events.py, so the deep link names that page
   as its canonical instead of "/" -- one URL collects the signals, not two.

   eventSlug() MIRRORS _event_slug() there. Change one, change both, and
   rerun the cross-check over live-events.json in the browser preview. It is
   only ever applied when the slug is in /event/pages.json (the list of pages
   that exist): rows that never reach the build -- eventbrite.json, sponsored,
   curated ACTIVITIES -- have no page, and a canonical pointing at a 404 is
   worse than none. */
function _slugPart(s) {
  return String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
}
function _trimSlug(s, n) { return s.slice(0, n).replace(/^-+|-+$/g, ""); }
function eventSlug(a) {
  const [venue, , city] = splitArea(a.area);
  const where = venue && isRealVenue(venue) ? _canonicalVenue(venue) : (city || venue || "dfw");
  const name = _trimSlug(_trimSlug(_slugPart(a.name), 60), 50) || "event";
  return `${name}-${_trimSlug(_trimSlug(_slugPart(where), 60), 30)}`.replace(/^-+|-+$/g, "");
}
let _eventPages = null;   // Promise<Set<slug>>, fetched on the first drawer open
function _eventPageSet() {
  if (!_eventPages) {
    _eventPages = fetch("/event/pages.json")
      .then((r) => (r.ok ? r.json() : { events: {} }))
      .then((j) => new Set(Object.keys(j.events || {})))
      .catch(() => new Set());
  }
  return _eventPages;
}
const _HOME_CANONICAL = "https://letsdoitdallas.com/";
function setCanonical(href) {
  const link = document.querySelector('link[rel="canonical"]');
  if (link) link.setAttribute("href", href);
}
function canonicalForEvent(a) {
  const key = uid(a), slug = eventSlug(a);
  _eventPageSet().then((pages) => {
    // The drawer may have moved on while the list was loading.
    if (state.openEvent === key && pages.has(slug)) {
      setCanonical(`${_HOME_CANONICAL}event/${slug}/`);
    }
  });
}

/* A listing with no description is a title and a black screen. Fill it with
   what else is at that venue and what else is on that night in that city. */
let _drMoreToken = 0;
async function fillThinDrawer(a) {
  const token = ++_drMoreToken;
  const box = el("drMore");
  if (!box) return;
  const venueKey = (area) => {
    const [v] = splitArea(area);
    return v && isRealVenue(v) ? _canonicalVenue(v) : null;
  };
  const venue = venueKey(a.area), here = isoDate(dateOf(a)), today = isoDate(siteToday());
  const [rows, night] = await Promise.all([allFeedRows(), otherDateList(here)]);
  if (token !== _drMoreToken || !document.contains(box)) return;
  const atVenue = [], seen = new Set([a.name.toLowerCase()]);
  if (venue) {
    const upcoming = rows
      .map((r) => ({ r, iso: r.date || r.dateISO }))
      .filter((x) => x.iso && x.iso >= today && venueKey(x.r.area) === venue)
      .sort((x, y) => x.iso.localeCompare(y.iso));
    for (const x of upcoming) {
      const k = String(x.r.name || "").toLowerCase();
      if (seen.has(k) || atVenue.length === 4) continue;
      seen.add(k);
      atVenue.push({ name: x.r.name, iso: x.iso, time: x.r.time });
    }
  }
  const city = cityOf(a);
  const nearby = night
    .filter((b) => b.source !== "curated" && city && cityOf(b) === city && !seen.has(b.name.toLowerCase()))
    .filter((b) => { const t = parseTimeToMinutes(b.time); return t >= 16 * 60 && t < 24 * 60; })
    .sort((x, y) => pickScore(y) - pickScore(x))
    .filter((b) => !seen.has(b.name.toLowerCase()) && seen.add(b.name.toLowerCase()))
    .slice(0, 4)
    .map((b) => ({ name: b.name, iso: here, time: b.time }));
  const short = (iso) => {
    const [y, m, d] = iso.split("-").map(Number);
    return new Date(y, m - 1, d).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }).toUpperCase();
  };
  const all = [...atVenue, ...nearby];
  const row = (x) => `<button type="button" class="dr-row" data-i="${all.indexOf(x)}">
      <span>${short(x.iso)} · ${esc(fmtTime(x.time || "").toUpperCase())}</span>${esc(x.name)}</button>`;
  box.innerHTML =
    (atVenue.length ? `<h3>/ MORE AT THIS VENUE</h3>${atVenue.map(row).join("")}` : "") +
    (nearby.length ? `<h3>/ ALSO THAT NIGHT IN ${esc(city.toUpperCase())}</h3>${nearby.map(row).join("")}` : "");
  box.onclick = (e) => {
    const b = e.target.closest(".dr-row");
    if (!b) return;
    const x = all[+b.dataset.i];
    otherDateList(x.iso).then((list) => {
      const item = list.find((i) => i.name === x.name && i.time === x.time) || list.find((i) => i.name === x.name);
      if (item) openDrawer({ ...item, _day: x.iso });
    });
  };
}

/* A run's other performances, as buttons: "can I go a different night?" */
let _drDatesToken = 0;
const DR_DATES_MAX = 8;
async function fillDrawerDates(a) {
  const token = ++_drDatesToken;
  const box = el("drDates");
  if (!box) return;
  const key = (name, area) => {
    const [v] = splitArea(area);
    return `${String(name || "").trim().toLowerCase()}|${v && isRealVenue(v) ? _canonicalVenue(v) : String(area || "").toLowerCase()}`;
  };
  const mine = key(a.name, a.area), today = isoDate(siteToday()), here = isoDate(dateOf(a));
  const rows = await allFeedRows();
  if (token !== _drDatesToken || !document.contains(box)) return;
  const slots = new Map();
  for (const r of rows) {
    const iso = r.date || r.dateISO;
    if (!iso || iso < today || key(r.name, r.area) !== mine) continue;
    const mins = parseTimeToMinutes(r.time || "");
    slots.set(`${iso}|${mins}`, { iso, mins, time: r.time || "" });
  }
  const all = [...slots.values()].sort((x, y) => x.iso.localeCompare(y.iso) || x.mins - y.mins);
  if (all.length < 2) return;
  const isHere = (x) => x.iso === here && x.mins === parseTimeToMinutes(a.time);
  const short = (iso) => {
    const [y, m, d] = iso.split("-").map(Number);
    return new Date(y, m - 1, d).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }).toUpperCase();
  };
  const chip = (x, i) => `<button type="button" class="dr-date${isHere(x) ? " on" : ""}" data-i="${i}"${isHere(x) ? ` aria-current="true"` : ""}${i >= DR_DATES_MAX ? " hidden" : ""}>
      ${short(x.iso)}${x.mins < 24 * 60 ? `<span>${esc(fmtTime(x.time.split(/\s*[–—-]\s*/)[0]).toUpperCase())}</span>` : ""}</button>`;
  box.innerHTML = `<h3>/ DATES</h3><div class="dr-dates-list">${all.map(chip).join("")}
    ${all.length > DR_DATES_MAX ? `<button type="button" class="dr-date" data-more>+ ${all.length - DR_DATES_MAX} MORE</button>` : ""}</div>`;
  box.hidden = false;
  box.onclick = (e) => {
    const b = e.target.closest(".dr-date");
    if (!b || b.classList.contains("on")) return;
    if ("more" in b.dataset) {
      box.querySelectorAll(".dr-date[hidden]").forEach((c) => { c.hidden = false; });
      return b.remove();
    }
    const x = all[+b.dataset.i];
    otherDateList(x.iso).then((list) => {
      const same = list.filter((i) => key(i.name, i.area) === mine);
      const item = same.find((i) => parseTimeToMinutes(i.time) === x.mins) || same[0];
      if (item && document.contains(box)) openDrawer({ ...item, _day: x.iso });
    });
  };
}

function openDrawer(a) {
  // moving between events inside the drawer keeps the original opener
  if (!el("modal").classList.contains("open")) drawerOpener = document.activeElement;
  const c = CATEGORIES[a.cat] || { label: "Event" };
  const mapQ = encodeURIComponent(a.place ? `${a.place} ${a.area}` : `${a.name} ${a.area}`);
  const outUrl = withAffiliate(a.url);
  const isHouseAd = a.url === "#advertise";
  const live = isLiveNow(a);
  el("modalBody").innerHTML = `
    <div class="dr-tag">/ ${esc(c.label.toUpperCase())} ${live ? `<span class="live-ring"><i></i>${liveWord()} NOW</span>` : ""}</div>
    ${a.image ? `<div class="dr-img"><img src="${esc(thumbUrl(a.image, 800))}" alt="" width="640" height="360" decoding="async" onerror="this.parentElement.remove()"></div>` : ""}
    <h2 id="drawerTitle">${esc(a.name)}</h2>
    <div class="dr-meta">/ ${fmtDate(dateOf(a)).toUpperCase()}</div>
    <div class="dr-meta">/ ${esc(fmtTime(a.time).toUpperCase())}</div>
    ${a.holidayNote ? `<div class="dr-meta holiday">! ${esc(a.holidayNote.toUpperCase())}</div>` : ""}
    <div class="dr-meta">/ ${esc(((a.place ? areaLabel(a) : venueIsTitle(a) || fullArea(a.area)) || "DFW").toUpperCase())}</div>
    ${cardDesc(a) ? `<p class="dr-desc">${esc(cardDesc(a))}</p>` : ""}
    <div class="dr-meta">${costBadge(a)} ${a.sponsor ? `<span class="badge">SPONSORED · ${esc(a.sponsor.toUpperCase())}</span>` : ""}</div>
    <div class="modal-actions">
      ${isHouseAd
        ? `<button class="btn primary" id="advertiseBtn">GET STARTED ↗</button>`
        : (a.url && a.url !== "#" ? `<a class="btn primary" href="${esc(safeUrl(outUrl))}" target="_blank" rel="noopener">${sellsTickets(a) ? "TICKETS & INFO" : "EVENT INFO"} ↗</a>` : "")}
      ${isHouseAd ? "" : `${hasPlace(a) ? `<a class="btn" href="https://www.google.com/maps/search/?api=1&query=${mapQ}" target="_blank" rel="noopener">DIRECTIONS ↗</a>` : ""}
      <button class="btn" id="icsBtn">ADD TO CALENDAR</button>
      <button class="btn" id="shareBtn">SHARE</button>
      <button class="btn ${state.faves.has(uid(a)) ? "primary" : ""}" id="modalFav">${state.faves.has(uid(a)) ? "♥ SAVED" : "♡ SAVE"}</button>`}
    </div>
    ${isHouseAd ? "" : `<div class="dr-dates" id="drDates" hidden></div>`}
    ${isHouseAd || cardDesc(a) ? "" : `<div class="dr-more" id="drMore"></div>`}`;
  fillDrawerDates(a);
  fillThinDrawer(a);
  const modal = el("modal");
  modal.classList.add("open");
  document.body.classList.add("drawer-open");
  // An opened event gets its own history entry, so Back closes the drawer
  // instead of leaving the site. Not for a ?e= link someone arrived on: there
  // is nothing of ours underneath it, and Back should go where they came from.
  if (state.landingEvent) state.landingEvent = false;
  else if (!(history.state && history.state.drawer)) history.pushState({ drawer: true }, "");
  // deep-link the open event so SHARE and a browser reload both land on it
  state.openEvent = uid(a);
  state.openDay = a._day || null;
  syncUrl();
  setCanonical(_HOME_CANONICAL);
  if (!isHouseAd) canonicalForEvent(a);
  const panel = modal.querySelector(".modal-panel");
  panel.scrollTop = 0;
  panel.onkeydown = (e) => trapFocus(panel, e);
  el("modalClose").focus();
  if (isHouseAd) {
    // Send them to the sales page rather than straight to a mailto — the page
    // does the selling, and a blank compose window converts badly.
    el("advertiseBtn").onclick = () => { location.href = "/advertise/"; };
  } else {
    el("icsBtn").onclick = () => downloadIcs(a);
    el("shareBtn").onclick = () => shareEvent(a);
    el("modalFav").onclick = () => { toggleFav(a); openDrawer(a); };
  }
}
/* X, Escape and the backdrop go back through history, so they consume the entry
   openDrawer() pushed. `fromHistory` is the popstate handler, where the browser
   has already moved. */
function closeDrawer(fromHistory) {
  const modal = el("modal");
  if (!modal.classList.contains("open")) return;
  const goBack = fromHistory !== true && history.state && history.state.drawer;
  modal.classList.remove("open");
  document.body.classList.remove("drawer-open");
  state.openEvent = null;
  state.openDay = null;
  // When going back, popstate syncs the URL. Doing it here would strip ?e= from
  // the drawer's own entry, and Forward could no longer reopen it.
  if (goBack) history.back(); else syncUrl();
  setCanonical(_HOME_CANONICAL);
  // back to the card they came from, not the top of the document
  if (drawerOpener && document.contains(drawerOpener)) drawerOpener.focus();
  drawerOpener = null;
}

/* ---- calendar (.ics) ------------------------------------------------------ */
/* DTSTART/DTEND for ADD TO CALENDAR: the listed end where there is one, two
   hours where there is only a start, and an all-day entry where there is no
   time at all (it used to invent 10 AM). Times are Dallas times, whatever the
   visitor's own clock says. */
function icsWhen(a) {
  const iso = isoDate(dateOf(a));
  const mins = parseTimeToMinutes(a.time);
  if (mins >= 24 * 60) {
    const [y, m, d] = iso.split("-").map(Number);
    const day = (n) => isoDate(new Date(y, m - 1, d + n)).replace(/-/g, "");
    return { stamp: day(0), lines: [`DTSTART;VALUE=DATE:${day(0)}`, `DTEND;VALUE=DATE:${day(1)}`] };
  }
  const start = new Date(`${iso}T00:00:00${dallasOffset(iso)}`).getTime() + mins * 60000;
  const last = String(a.time).split(/[–—-]/)[1];
  let endMins = last ? parseTimeToMinutes(last) : 24 * 60;
  if (endMins >= 24 * 60) endMins = mins + 120;
  else if (endMins <= mins) endMins += 24 * 60;          // runs past midnight
  const fmt = (t) => new Date(t).toISOString().replace(/[-:]/g, "").split(".")[0] + "Z";
  return { stamp: fmt(start), lines: [`DTSTART:${fmt(start)}`, `DTEND:${fmt(start + (endMins - mins) * 60000)}`] };
}
function downloadIcs(a) {
  const when = icsWhen(a);
  const now = new Date().toISOString().replace(/[-:]/g, "").split(".")[0] + "Z";
  const ics = [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Lets Do It Dallas//EN",
    "BEGIN:VEVENT", `UID:${uid(a)}-${when.stamp}@letsdoitdallas`,
    `DTSTAMP:${now}`, ...when.lines,
    `SUMMARY:${a.name}`, `LOCATION:${a.area}`,
    `DESCRIPTION:${(a.desc || "").replace(/\n/g, " ")} — via Lets Do It Dallas`,
    a.url && a.url !== "#" ? `URL:${a.url}` : "", "END:VEVENT", "END:VCALENDAR",
  ].filter(Boolean).join("\r\n");
  const blob = new Blob([ics], { type: "text/calendar" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `${a.name.replace(/[^\w]+/g, "-").toLowerCase()}.ics`;
  link.click();
}

/* ---- share ---------------------------------------------------------------- */
/* What SHARE sends. The show's own page where it has one: it outlives the day
   and previews with its name and art, where a ?e= link previews as the
   homepage. Otherwise the deep link, with its date. */
async function shareUrlFor(a) {
  const slug = eventSlug(a);
  if ((await _eventPageSet()).has(slug)) return `${_HOME_CANONICAL}event/${slug}/`;
  const p = new URLSearchParams({ date: isoDate(dateOf(a)), e: uid(a) });
  return `${location.origin}/?${p}`;
}
async function shareEvent(a) {
  const text = `${a.name} — ${fmtTime(a.time)}, ${a.area}. Found on Lets Do It Dallas.`;
  const url = await shareUrlFor(a);
  if (navigator.share) {
    try { await navigator.share({ title: a.name, text, url }); return; } catch (_) {}
  }
  try {
    await navigator.clipboard.writeText(`${text} ${url}`);
    toast("Copied to clipboard");
  } catch (_) { toast("Share not supported here"); }
}

/* ---- affiliate wrapping --------------------------------------------------- */
function withAffiliate(url) {
  if (!url || url === "#" || !CONFIG.affiliateTag) return url;
  try {
    const u = new URL(url);
    u.searchParams.set("aff", CONFIG.affiliateTag);
    return u.toString();
  } catch (_) { return url; }
}

/* ---- toast ---------------------------------------------------------------- */
let toastTimer;
function toast(msg, action) {
  let t = el("toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; t.className = "toast"; t.setAttribute("role", "status"); document.body.appendChild(t); }
  t.textContent = msg; t.classList.add("show");
  t.classList.toggle("has-action", !!action);
  if (action) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = action.label;
    b.onclick = () => { t.classList.remove("show", "has-action"); action.run(); };
    t.appendChild(b);
  }
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show", "has-action"), action ? 6000 : 2200);
}

/* ---- newsletter + submit-event forms -------------------------------------- */
/* Same focus contract as the drawer — take focus, keep it, hand it back. */
let submitOpener = null;
/* The open form owns a history entry, so Back closes it instead of leaving the
   page. Nothing is reset on close: what was typed is there when it reopens. */
let _submitLeaving = false;
function openSubmit() {
  submitOpener = document.activeElement;
  const m = el("submitModal");
  if (!_submitLeaving && !(history.state && history.state.submit)) history.pushState({ submit: true }, "");
  m.classList.add("open");
  document.body.classList.add("drawer-open");
  const date = m.querySelector('input[name="date"]');
  if (date) date.min = isoDate(siteToday());
  const panel = m.querySelector(".modal-panel");
  panel.onkeydown = (e) => trapFocus(panel, e);
  // the first field, not the close button — they came here to type
  (m.querySelector('input[name="name"]') || el("submitClose")).focus();
}
function closeSubmit(fromHistory) {
  const m = el("submitModal");
  if (!m.classList.contains("open")) return;
  if (fromHistory !== true && !_submitLeaving && history.state && history.state.submit) {
    _submitLeaving = true;
    history.back();
  }
  m.classList.remove("open");
  if (!el("modal").classList.contains("open")) document.body.classList.remove("drawer-open");
  if (submitOpener && document.contains(submitOpener)) submitOpener.focus();
  submitOpener = null;
}

/* Both forms post to the Apps Script web app behind the Google Sheet. The body
   must stay URL-encoded with no custom headers: anything else makes the browser
   send a preflight, which Apps Script cannot answer. It also returns 200 for a
   rejected entry, so success is the JSON `ok`, not the status. */
async function postForm(url, fields) {
  const res = await fetch(url, {
    method: "POST",
    body: new URLSearchParams({ ...fields, ajax: "1" }),
  });
  if (!res.ok) throw new Error(res.status);
  if (!(await res.json()).ok) throw new Error("rejected");
}

/* Both signup forms: the section at the bottom and the line inside the list. */
async function subscribe(form) {
  const input = form.querySelector('input[type="email"]');
  const email = input.value.trim();
  if (!email) return;
  if (!CONFIG.newsletterEndpoint) {
    location.href = "mailto:" + CONFIG.contactEmail
      + "?subject=" + encodeURIComponent("Newsletter signup — " + CONFIG.siteName)
      + "&body=" + encodeURIComponent("Please add me to the weekly rundown: " + email);
    toast("Opening your email app to finish signing up…");
    input.value = ""; return;
  }
  const btn = form.querySelector('button[type="submit"]');
  if (btn && btn.disabled) return;            // double-submit guard
  if (btn) { btn.disabled = true; btn.textContent = "SENDING…"; }
  try {
    await postForm(CONFIG.newsletterEndpoint, { email });
    toast("You're on the list! 🎉"); input.value = ""; inlineEmail = "";
    try { localStorage.setItem("rjdd:subscribed", "1"); } catch (_) {}
    document.querySelectorAll("[data-signup]").forEach((f) => f.remove());
  } catch (_) {
    // Keep what they typed so a retry is one click, not a re-type.
    toast("Something went wrong — try again.");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "NOTIFY ME"; }
  }
}

function wireForms() {
  const nl = el("newsletterForm");
  nl.onsubmit = (e) => { e.preventDefault(); subscribe(nl); };

  el("submitEventBtn").onclick = () => openSubmit();
  el("submitClose").onclick = () => closeSubmit();
  el("submitForm").onsubmit = async (e) => {
    e.preventDefault();
    const payload = Object.fromEntries(new FormData(e.target).entries());

    // Spam trap: only a bot fills a field positioned off-screen. Fake success
    // rather than showing an error — telling a bot it failed invites a retry
    // with the field cleared.
    if (payload.company_website) {
      closeSubmit(); e.target.reset();
      toast("Thanks! We'll review your event."); return;
    }
    delete payload.company_website;

    const btn = e.target.querySelector('button[type="submit"]');
    if (btn && btn.disabled) return;          // double-submit guard

    if (!CONFIG.submitEventEndpoint) {
      const body = Object.entries(payload).map(([k, v]) => `${k}: ${v}`).join("\n");
      location.href = "mailto:" + CONFIG.contactEmail
        + "?subject=" + encodeURIComponent("Event submission — " + (payload.name || "untitled"))
        + "&body=" + encodeURIComponent(body + "\n\nSubmitted via " + CONFIG.siteName);
      toast("Opening your email app to send your event…");
      closeSubmit(); e.target.reset(); return;
    }

    if (btn) { btn.disabled = true; btn.textContent = "SENDING…"; }
    try {
      await postForm(CONFIG.submitEventEndpoint, payload);
      toast("Thanks! We'll review your event.");
      closeSubmit(); e.target.reset();
    } catch (_) {
      // Don't lose what they typed — the form stays filled so they can retry
      // or fall back to email.
      toast("Couldn't send — try again, or email " + CONFIG.contactEmail);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "SUBMIT EVENT"; }
    }
  };
}

/* ---- press wire ----------------------------------------------------------- */
async function loadWire() {
  try {
    const res = await fetch("press.json", { cache: "no-cache" });
    if (!res.ok) throw 0;
    const items = await res.json();
    if (!items.length) throw 0;
    el("wireList").innerHTML = items.slice(0, 10).map((p, i) => `
      <a class="wire-row" href="${esc(safeUrl(p.url))}" target="_blank" rel="noopener">
        <span class="idx">(${String(i + 1).padStart(2, "0")})</span>
        <span class="wl-title">${esc(p.title)}</span>
        <span class="wl-src">/ ${esc((p.source || "").toUpperCase())}</span>
      </a>`).join("");
  } catch (_) {
    const sec = el("wireSection");
    if (sec) sec.style.display = "none";
  }
}

/* ---- itineraries ----------------------------------------------------------- */
function renderItineraries() {
  const box = el("itinGrid");
  if (!box || typeof ITINERARIES === "undefined") return;
  box.innerHTML = ITINERARIES.map((it) => `
    <div class="itin">
      <div class="itin-head"><span class="tag">/ ${it.district.toUpperCase()}</span><h3>${it.title}</h3></div>
      ${it.steps.map((s, i) => `
        <div class="itin-step">
          <span class="idx">(${String(i + 1).padStart(2, "0")})</span>
          <span class="itin-time">${s.time}</span>
          <div><div class="itin-title">${s.title}</div><div class="itin-note">${s.note}</div></div>
        </div>`).join("")}
    </div>`).join("");
}

/* ---- bridge scroll-draw ---------------------------------------------------- */
function wireBridge() {
  const sec = el("bridgeDivider");
  if (!sec || !("IntersectionObserver" in window)) { sec && sec.classList.add("drawn"); return; }
  new IntersectionObserver((entries, obs) => {
    entries.forEach((en) => { if (en.isIntersecting) { sec.classList.add("drawn"); obs.disconnect(); } });
  }, { threshold: 0.35 }).observe(sec);
}

/* ---- live loading ---------------------------------------------------------- */
let liveToken = 0;
async function refreshLive() {
  const my = ++liveToken;
  state.loadingLive = true;
  state.live = [];
  state.live2 = [];
  state.liveStamp++;
  render();
  const [events, events2] = await Promise.all(viewDates().map((d) => loadLiveEvents(d)));
  if (my !== liveToken) return;
  state.live = events;
  state.live2 = events2 || [];
  state.liveStamp++;
  state.loadingLive = false;
  render();
}

/* ---- navigation ------------------------------------------------------------ */
function goToDate(d) { state.date = d; state.weekend = false; state.favesOnly = false; refreshLive(); }
/* Saturday and Sunday together. On a Sunday there is only today left. */
function goToWeekend() {
  state.date = nextWeekend(siteToday());
  state.weekend = state.date.getDay() === 6;
  state.favesOnly = false;
  weekendDay = 0; showAllDay = false;
  refreshLive();
}

/* On a phone, filters and districts open as bottom sheets over the page. */
const isPhone = () => window.matchMedia("(max-width: 720px)").matches;
/* An open sheet owns one history entry, so Back closes it. _sheetLeaving is set
   between history.back() and its popstate: Escape reaches two handlers in one
   keypress, and a second back() would leave the site. */
let _sheetLeaving = false;
let _afterSheet = null;
function syncSheets() {
  const open = isPhone() && (document.querySelector(".console").classList.contains("filters-open")
    || !el("districtPanel").hidden);
  el("sheetScrim").hidden = !open;
  document.body.classList.toggle("sheet-open", open);
  if (_sheetLeaving) return;
  const owned = !!(history.state && history.state.sheet);
  if (open && !owned) history.pushState({ sheet: true }, "");
  else if (!open && owned) { _sheetLeaving = true; history.back(); }
}
/* Run `fn` once the sheet's history entry is gone: going back restores that
   entry's scroll position, which would undo a scroll made before it. */
function afterSheet(fn) {
  if (_sheetLeaving) _afterSheet = fn; else fn();
}
function sheetPopped() {
  _sheetLeaving = false;
  document.querySelector(".console").classList.remove("filters-open");
  el("filtersToggle")?.setAttribute("aria-expanded", "false");
  if (isPhone()) {
    el("districtPanel").hidden = true;
    el("radarJump").setAttribute("aria-expanded", "false");
  }
  el("sheetScrim").hidden = true;
  document.body.classList.remove("sheet-open");
  syncUrl();   // the entry underneath predates any filter picked in the sheet
  const fn = _afterSheet;
  _afterSheet = null;
  if (fn) setTimeout(fn, 30);
}
function openFilters(open) {
  document.querySelector(".console").classList.toggle("filters-open", open);
  el("filtersToggle")?.setAttribute("aria-expanded", String(open));
  if (open) el("districtPanel").hidden = true;
  syncSheets();
}
function openDistrictPanel(open) {
  const p = el("districtPanel");
  if (open) {
    document.querySelector(".console").classList.remove("filters-open");
    el("filtersToggle")?.setAttribute("aria-expanded", "false");
  }
  p.hidden = !open;
  el("radarJump").setAttribute("aria-expanded", String(open));
  syncSheets();
  if (open && !isPhone()) p.scrollIntoView({ block: "nearest" });
}
function scrollToResults() {
  const t = document.querySelector(".toolbar");
  if (t) window.scrollTo({ top: t.getBoundingClientRect().top + window.scrollY - 60 });
}

/* "LIVE IN DALLAS — EXPLORE TONIGHT" CTA: clear filters, jump to today,
   and scroll the full event list into view. */
function exploreTonight() {
  state.activeCats.clear();
  state.vibes.clear();
  state.district = null;
  state.freeOnly = false;
  state.favesOnly = false;
  state.search = "";
  const s = el("searchInput"); if (s) s.value = "";
  goToDate(siteToday());
  const main = document.querySelector("main");
  if (main) main.scrollIntoView({ behavior: "smooth", block: "start" });
}
function nextWeekend(from) {
  const d = new Date(from);
  if (d.getDay() === 6 || d.getDay() === 0) return d;
  d.setDate(d.getDate() + ((6 - d.getDay() + 7) % 7));
  return d;
}

function wireControls() {
  el("prevDay").onclick = () => { const d = new Date(state.date); d.setDate(d.getDate() - 1); goToDate(d); };
  el("nextDay").onclick = () => { const d = new Date(state.date); d.setDate(d.getDate() + 1); goToDate(d); };
  el("datePicker").onchange = (e) => {
    if (!e.target.value) return;
    const [y, m, d] = e.target.value.split("-").map(Number);
    goToDate(new Date(y, m - 1, d));
  };
  /* Below 720px #datePicker is visually hidden (see css/styles.css) so the
     friendly "Friday, September 11" label is the only date control a mouse/
     touch visitor sees -- tapping it opens the real native picker.
     showPicker() is the direct way where it exists; .focus() is the fallback
     for engines without it (the OS still surfaces a picker on focus for a
     date input on most of those). A keyboard user tabbing through reaches
     #datePicker itself in document order regardless -- it's visually hidden,
     not removed from the tab order, so this handler is a pointer-only path,
     not the only path in. */
  el("dateDisplay").onclick = () => {
    const dp = el("datePicker");
    if (dp.showPicker) { try { dp.showPicker(); return; } catch (_) { /* fall through */ } }
    dp.focus();
  };
  /* Every keystroke used to rebuild the whole grid, re-serialize the JSON-LD
     block and call history.replaceState — ~5 ms a character on a desktop and
     several times that on a phone, so fast typing visibly stuttered. (Safari
     also rate-limits replaceState and throws once a burst exceeds its cap.)
     Coalesce to one render per input pause instead. */
  let searchTimer;
  el("searchInput").oninput = (e) => {
    const starting = !state.search.trim() && e.target.value.trim();
    state.search = e.target.value;
    if (starting && _phoneScreen.matches) {
      // the keyboard takes the bottom half of the screen: put the box at the top
      // now, so the results under it are in the half that's left
      document.body.classList.add("searching");
      scrollTo(0, scrollY + e.target.getBoundingClientRect().top - 68);
    }
    clearTimeout(searchTimer);
    searchTimer = setTimeout(render, 120);
  };
  el("sort").onchange = (e) => { state.sort = e.target.value; render(); };
  el("citySel").onchange = (e) => { state.city = e.target.value || null; render(); };
  el("freeToggle").onclick = () => { state.freeOnly = !state.freeOnly; render(); };
  el("soonToggle").onclick = () => {
    state.vibes.has("next2h") ? state.vibes.delete("next2h") : state.vibes.add("next2h");
    render();
  };
  el("faveToggle").onclick = () => { state.favesOnly ? closeSaved() : openSaved(); };
  el("savedBack").onclick = closeSaved;
  document.querySelectorAll(".quick button").forEach((b) => {
    b.onclick = () => {
      const q = b.dataset.quick; const t = siteToday();
      if (q === "tomorrow") t.setDate(t.getDate() + 1);
      else if (q === "weekend") return goToWeekend();
      goToDate(t);
    };
  });
  /* ON NOW rail arrows: scroll by ~90% of a viewport-width "page" rather than
     a fixed card count, so the click feels proportionate at any width. The
     rail's own scroll (drag, trackpad, shift+wheel) also needs to keep the
     arrows in sync, hence the scroll listener alongside the click handlers. */
  const onnowRail = el("onnowRail");
  el("onnowPrev").onclick = () => onnowRail.scrollBy({ left: -onnowRail.clientWidth * 0.9 });
  el("onnowNext").onclick = () => onnowRail.scrollBy({ left: onnowRail.clientWidth * 0.9 });
  onnowRail.addEventListener("scroll", updateOnNowArrows, { passive: true });
  let onnowResizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(onnowResizeTimer);
    onnowResizeTimer = setTimeout(updateOnNowArrows, 120);
  });

  /* sticky date bar: slides in once the console scrolls out of view */
  el("skyPrev").onclick = () => el("prevDay").click();
  el("skyNext").onclick = () => el("nextDay").click();
  el("skyTonight").onclick = () => goToDate(siteToday());
  el("skyTop").onclick = () => window.scrollTo({ top: 0, behavior: "smooth" });
  // Scrolls to the controls, not the very top past the hero -- someone tapping
  // this already knows a filter is on and wants to change it, not re-meet the
  // brand.
  const consoleEl = document.querySelector(".console");
  el("filterSheetClose").onclick = () => openFilters(false);
  el("filterShow").onclick = () => { openFilters(false); afterSheet(scrollToResults); };
  // everything that narrows the list, not just what this sheet shows
  el("filterClear").onclick = () => {
    state.activeCats.clear(); state.vibes.clear();
    state.city = null; state.district = null; state.freeOnly = false;
    state.search = ""; el("searchInput").value = "";
    render();
  };
  el("sheetScrim").onclick = () => { openFilters(false); openDistrictPanel(false); };
  _phoneScreen.addEventListener?.("change", () => { syncSheets(); fitLabels(); });
  _tinyScreen.addEventListener?.("change", fitLabels);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !el("sheetScrim").hidden) { openFilters(false); openDistrictPanel(false); }
  });
  const filtersToggle = el("filtersToggle");
  if (filtersToggle) filtersToggle.onclick = () => openFilters(!consoleEl.classList.contains("filters-open"));
  el("skyFilters").onclick = () => {
    if (!consoleEl) return;
    openFilters(true);
    if (!isPhone()) consoleEl.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  /* On a phone the OPEN NOW rail is its heading until tapped: open, it is
     ~190px of cards between the visitor and the day's list. */
  const onnow = el("onnow");
  onnow.querySelector(".onnow-head").onclick = () => {
    if (!window.matchMedia("(max-width: 720px)").matches) return;
    onnow.classList.toggle("open");
    updateOnNowArrows();
  };
  window.addEventListener("scroll", () => {
    const past = consoleEl && consoleEl.getBoundingClientRect().bottom < 0;
    const bar = el("skybar");
    bar.classList.toggle("show", !!past);
    bar.setAttribute("aria-hidden", past ? "false" : "true");
    // Sticky .time-break headers read this custom property for their own
    // `top` offset, so they stick just below the skybar instead of under it.
    document.documentElement.style.setProperty("--sky-h", past ? bar.offsetHeight + "px" : "0px");
  }, { passive: true });

  // A ragged daypart row's filler-cell count depends on the live column
  // count (currentGridCols()), which only ever changes across the 1020px/
  // 660px breakpoints -- re-render only when it actually crosses one, not on
  // every resize tick.
  let lastCols = currentGridCols(), gridResizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(gridResizeTimer);
    gridResizeTimer = setTimeout(() => {
      const cols = currentGridCols();
      if (cols !== lastCols) { lastCols = cols; render(); }
    }, 150);
  });

  el("vibesToggle").textContent = `+ SHOW (${VIBES_COUNT})`;
  el("vibesToggle").onclick = (e) => {
    e.stopPropagation();
    const row = el("vibesRow");
    const collapsed = row.classList.toggle("collapsed");
    el("vibesToggle").textContent = collapsed ? `+ SHOW (${VIBES_COUNT})` : "− HIDE";
    el("vibesToggle").setAttribute("aria-expanded", String(!collapsed));
  };

  /* District quick-filter: used to be a 23,000px smooth-scroll down to the
     DFW Radar section and back -- several seconds of animated flight each
     way to reach the site's one answer to "DFW spans massive distances." It
     now opens the same ranked list in place, right where the toolbar already
     is. The full radar section further down stays as a visual feature. */
  const districtPanel = el("districtPanel");
  el("radarJump").onclick = () => openDistrictPanel(districtPanel.hidden);
  el("districtPanelClose").onclick = () => openDistrictPanel(false);
  document.addEventListener("click", (e) => {
    if (districtPanel.hidden) return;
    if (districtPanel.contains(e.target) || e.target === el("radarJump") || el("radarJump").contains(e.target)) return;
    openDistrictPanel(false);
  });
  // .sb-right used to be wired here too, with copy identical to the hero badge.
  // It's a real link to /this-weekend/ now, so it needs nothing from JS.
  document.querySelectorAll(".hero-badge").forEach((b) => {
    b.setAttribute("role", "button");
    b.setAttribute("tabindex", "0");
    b.onclick = exploreTonight;
    b.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); exploreTonight(); }
    };
  });
  if (history.state && (history.state.sheet || history.state.submit || history.state.saved)) history.replaceState(null, "");   // reloaded with one open
  window.addEventListener("popstate", () => {
    if (history.state && history.state.sheet) { _sheetLeaving = false; return; }   // Forward
    if (history.state && history.state.submit) return;
    if (_submitLeaving || el("submitModal").classList.contains("open")) {
      _submitLeaving = false;
      closeSubmit(true);
      return syncUrl();
    }
    if (_sheetLeaving || !el("sheetScrim").hidden) return sheetPopped();
    if (_savedLeaving || (history.state && history.state.saved)
        || (state.favesOnly && !(history.state && history.state.drawer))) return savedPopped();
    const p = new URLSearchParams(location.search);
    const e = p.get("e");
    if (history.state && history.state.drawer) {
      const day = p.get("date") || isoDate(siteToday());
      const item = e && (gridIndex.get(`${day}|${e}`) || gridIndex.get(e));   // Forward
      if (item && state.openEvent !== e) openDrawer(item);
      return;
    }
    closeDrawer(true);
    // the entry underneath may predate a date change made with the drawer open
    syncUrl();
  });
  el("modalClose").onclick = closeDrawer;
  el("modal").onclick = (e) => { if (e.target.id === "modal") closeDrawer(); };
  el("submitModal").onclick = (e) => { if (e.target.id === "submitModal") closeSubmit(); };
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closeDrawer(); closeSubmit(); openDistrictPanel(false); }
    if (e.key === "ArrowLeft" && !isTyping()) el("prevDay").click();
    if (e.key === "ArrowRight" && !isTyping()) el("nextDay").click();
  });
}
function isTyping() {
  const a = document.activeElement;
  return a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA");
}

/* ---- boot ------------------------------------------------------------------ */
function boot() {
  el("year").textContent = new Date().getFullYear();
  // Full hero on a first visit, slim band on every one after — see .returning
  // in styles.css. Wrapped because Safari private mode throws on localStorage.
  try {
    if (localStorage.getItem("rjdd:seen")) document.body.classList.add("returning");
    else localStorage.setItem("rjdd:seen", "1");
  } catch (_) {}
  // The footer ships with a working mailto so the link survives a JS failure;
  // point it at CONFIG so data.js stays the single source for the address.
  // Footer link now points at /advertise/; the mailto in the markup stays as the
  // no-JS fallback, so this override is no longer needed.
  readUrl();
  RADAR.init({
    getDayList: () => viewList().concat(viewSponsored()),
    onDistrict: (slug) => {
      state.district = slug;
      render();
      // Picking a district from the toolbar's quick panel is meant to get out
      // of the way immediately, same as picking a date quick-button does --
      // the filtered feed is the payoff, not the list it came from. A no-op
      // if it's already closed (e.g. picked from the full radar section).
      const p = el("districtPanel");
      if (p && !p.hidden) {
        openDistrictPanel(false);
        if (isPhone()) afterSheet(scrollToResults);
      }
    },
    activeDistrict: () => state.district,
  });
  wireControls();
  wireGridDelegation();
  wireForms();
  wireBridge();
  renderItineraries();
  loadWire();
  tickClock();
  setInterval(tickClock, 30 * 1000);
  // The weather call is decorative (a line in the status bar) and goes to a
  // third-party host, so keep it off the critical path — it competed with the
  // event feed at boot for ~600ms.
  const startWeather = () => { fetchWeather(); setInterval(fetchWeather, 15 * 60 * 1000); };
  if ("requestIdleCallback" in window) requestIdleCallback(startWeather, { timeout: 3000 });
  else setTimeout(startWeather, 1200);
  setInterval(updateStatusCount, 60 * 1000);
  render();
  refreshLive();
  setTimeout(settled, 900);   // on a slow connection, show the list; reservePicks() holds the space
}
document.addEventListener("DOMContentLoaded", boot);
