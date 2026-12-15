/* =========================================================================
 *  Lets Do It Dallas — data & configuration
 *  -------------------------------------------------------------------------
 *  Everything a non-coder needs to tweak lives at the top of this file.
 *  ========================================================================= */

/* ---- SITE CONFIG -------------------------------------------------------- */
const CONFIG = {
  // Used only in the mailto subject/body fallbacks — this is the name an
  // advertiser or subscriber sees in their inbox, so keep it on-brand.
  siteName: "Lets Do It Dallas",
  tagline: "Your daily guide to Dallas–Fort Worth",

  /* Live event sources. Ticketmaster & SeatGeek are fetched server-side by the
     nightly GitHub Action (scripts/fetch_events.py, using repo secrets) and
     merged into live-events.json — so no API keys are exposed in the browser. */
  ticketmasterApiKey: "", // pulled nightly via repo secret TICKETMASTER_KEY
  seatgeekClientId: "",   // pulled nightly via repo secret SEATGEEK_CLIENT_ID
  predicthqToken: "",            // optional: https://www.predicthq.com (paid)
  googleSheetCsvUrl: "",         // optional: a "Publish to web -> CSV" URL
  eventsJsonUrl: "events.json",  // simple file you can hand-edit; ships with the site
  aggregatedJsonUrl: "live-events.json", // written nightly by the GitHub Action (see scripts/)
  eventbriteJsonUrl: "eventbrite.json",  // refreshed by hand: scripts/fetch_eventbrite_local.py

  /* Where newsletter signups, event submissions and advertising inquiries go
     when no form endpoint is configured (opens the visitor's email app). */
  contactEmail: "hello@letsdoitdallas.com",

  /* DFW search box for live APIs */
  geo: { lat: 32.7767, lng: -96.7970, radiusMiles: 40 },

  /* Monetization endpoints (optional — forms degrade gracefully if blank) */
  // Both forms post to a Google Apps Script web app that appends each entry to
  // a private Google Sheet (setup and limits: "Submit form" in CLAUDE.md). The
  // URL is public by design. A blank value falls back to a pre-filled mailto.
  // The newsletter sends only an email, which is how the script tells them apart.
  newsletterEndpoint: "https://script.google.com/macros/s/AKfycbxFwe20hX5JEKrvd53mDIxZ1aGGiu-qftwHC2qtXlAtLUEy5HzZuydXRkq0y-ktkMJ1jA/exec",
  // Powers BOTH the on-site modal and the /submit/ page. /submit/ reads this at
  // BUILD time, so regenerate it after a change.
  submitEventEndpoint: "https://script.google.com/macros/s/AKfycbxFwe20hX5JEKrvd53mDIxZ1aGGiu-qftwHC2qtXlAtLUEy5HzZuydXRkq0y-ktkMJ1jA/exec",
  advertiseEndpoint: "",         // Formspree URL for /advertise/ — blank falls back to a
                                 // pre-filled mailto. Read at build time by
                                 // scripts/fetch_events.py, so regenerate after changing it.
  affiliateTag: "",              // appended to outbound ticket links, if your program uses one
  adsEnabled: false,             // flip true once an ad network (AdSense/Ezoic) is approved
};

/* ---- CATEGORIES --------------------------------------------------------- */
const CATEGORIES = {
  music:     { label: "Live Music",       color: "#ff5d8f", emoji: "🎸" },
  comedy:    { label: "Comedy",           color: "#facc15", emoji: "🎤" },
  food:      { label: "Food & Drink",     color: "#ffb020", emoji: "🍽️" },
  arts:      { label: "Arts & Museums",   color: "#a78bfa", emoji: "🎨" },
  outdoors:  { label: "Outdoors & Parks", color: "#22d3a6", emoji: "🌳" },
  sports:    { label: "Sports",           color: "#4f8cff", emoji: "🏟️" },
  family:    { label: "Family & Kids",    color: "#38bdf8", emoji: "🧸" },
  community: { label: "Classes & Community", color: "#94a3b8", emoji: "🤝" },
  market:    { label: "Markets",          color: "#f97316", emoji: "🛍️" },
  nightlife: { label: "Nightlife",        color: "#c084fc", emoji: "🌙" },
  festival:  { label: "Festivals",        color: "#f43f5e", emoji: "🎪" },
};

/* ---- SPONSORED / FEATURED LISTINGS -------------------------------------
 *  These get pinned to the top with a gold "Sponsored" badge. This is your
 *  #1 revenue product — sell a pinned spot to a local venue or event.
 *
 *  HOW TO SELL ONE (copy the template below):
 *    • The price is on /advertise/ (founding_rate in partners.json).
 *    • `sponsorUntil` auto-expires the placement (YYYY-MM-DD) so you never
 *      have to remember to pull it down when their month ends.
 *    • `recur` controls which days it shows (same rules as ACTIVITIES below).
 *
 *  TEMPLATE — duplicate, fill in, and put a paying advertiser here:
 *    { name: "Grand Opening — Trinity Groves Night Market", cat: "market",
 *      area: "West Dallas", recur: { weekly: [5,6] }, time: "5:00 PM – 11:00 PM",
 *      cost: 0, sponsor: "Trinity Groves", sponsorUntil: "2026-09-01",
 *      desc: "60+ vendors, live DJs and skyline views across the bridge.",
 *      url: "https://trinitygroves.com" },
 *
 *  The entry below is a "house ad": it fills the sponsored slot while you have
 *  no paying advertiser, turning empty inventory into a sales pitch. Delete it
 *  the moment a real sponsor takes the spot.
 *
 *  `house: true` marks it as unsold inventory. A PAYING sponsor pins to #1 —
 *  that is the product. The house ad does not: render() drops it to HOUSE_AD_SLOT
 *  so a visitor meets real events first. Leave `house` off any real sale.
 * ------------------------------------------------------------------------ */
const SPONSORED = [
  { name: "Promote your event right here", cat: "festival", area: "Dallas–Fort Worth",
    recur: { daily: true }, time: "Featured placement", cost: 0,
    sponsor: "Advertise with us", house: true,
    desc: "Own the top of Lets Do It Dallas. Pin your venue, market, or event to the #1 spot with a gold badge — seen by everyone browsing that day. Tap Details to get started.",
    url: "#advertise" },
];

/* ---- CURATED RECURRING ACTIVITIES --------------------------------------
   recur types:
     daily:true                        -> every day
     weekly:[0-6]                      -> weekdays (0=Sun ... 6=Sat)
     monthly:{week,day}                -> e.g. {week:1,day:0} = 1st Sunday
     dateRange:{start,end,weekly?}     -> seasonal "MM-DD" window
     beforeFirstMonday:true            -> the Thu-Sun immediately preceding
                                          the first Monday of the month (can
                                          cross the month boundary -- see
                                          happensOn() in app.js)

   date limits, on any recur type (all optional, "YYYY-MM-DD", inclusive):
     startsOn / endsOn                 -> first and last day it can show
     closed:[[from, to], ...]          -> dated closures (holiday breaks)
   hoursOn:{ "MM-DD": time | null }    -> yearly per-date hours; null = closed

   venue: the room or place that hosts it, named as the schema.org Event's
   organizer and location (updateSeo() in app.js). `area` is a neighbourhood
   and can't do that job. The organizer's url is the entry's `url`, so set
   `venueUrl: null` when that link is not the venue's own site (a district
   association). Leave `venue` off an entry that spans a whole area (a crawl,
   a stroll) rather than inventing one.

   organizer: { name, url } when someone other than the venue hosts it -- a
   team's home games. It wins over `venue` as the organizer; `venue` stays the
   location.
   -------------------------------------------------------------------------- */
const ACTIVITIES = [
  /* Winter hours from galleriaiceskatingcenter.com, read 2026-12-15. Some days
     have two public sessions, so those are two entries. */
  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [1] } }, time: "10:00 AM – 5:30 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [1] } }, time: "7:45 PM – 9:30 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [2] } }, time: "10:00 AM – 9:00 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [3] } }, time: "10:00 AM – 5:45 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [3] } }, time: "7:45 PM – 9:30 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [4] } }, time: "10:00 AM – 5:00 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [4] } }, time: "8:00 PM – 9:30 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [5] } }, time: "10:00 AM – 10:00 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [6] } }, time: "12:00 PM – 10:00 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  { name: "Ice Skating at Galleria Dallas", cat: "sports", area: "Dallas", venue: "Galleria Dallas Ice Skating Center",
    recur: { dateRange: { start: "11-23", end: "01-17", weekly: [0] } }, time: "12:00 PM – 6:00 PM", cost: 14,
    hoursOn: { "12-25": null },
    desc: "Public ice skating on the indoor ice rink inside the Galleria. $14 admission, $5 skate rental. Sessions can change, so check before you go.",
    url: "https://galleriaiceskatingcenter.com/" },

  // Markets
  { name: "Dallas Farmers Market", cat: "market", area: "Downtown Dallas", venue: "Dallas Farmers Market",
    recur: { weekly: [6] }, time: "9:00 AM – 5:00 PM", cost: 0,
    desc: "The Shed's open-air stalls plus The Market food hall — produce, tacos, coffee and local makers.",
    url: "https://dallasfarmersmarket.org" },

  { name: "Dallas Farmers Market", cat: "market", area: "Downtown Dallas", venue: "Dallas Farmers Market",
    recur: { weekly: [0] }, time: "10:00 AM – 5:00 PM", cost: 0,
    desc: "The Shed's open-air stalls plus The Market food hall — produce, tacos, coffee and local makers.",
    url: "https://dallasfarmersmarket.org" },
  { name: "Cowtown Farmers Market", cat: "market", area: "Fort Worth", venue: "Cowtown Farmers Market",
    recur: { weekly: [6] }, time: "8:00 AM – 12:00 PM", cost: 0,
    desc: "Year-round Saturday market with Texas-grown produce, grass-fed meats and fresh eggs.",
    url: "https://cowtownfarmersmarket.org" },
  { name: "Coppell Farmers Market", cat: "market", area: "Coppell", venue: "Coppell Farmers Market",
    recur: { dateRange: { start: "04-01", end: "11-30", weekly: [6] } }, time: "8:00 AM – 12:00 PM", cost: 0,
    desc: "Seasonal producers-only market with live music and a kids' corner most Saturdays.",
    url: "https://coppellfarmersmarket.org" },
  { name: "Sundance Square Makers Market", cat: "market", area: "Fort Worth", venue: "Sundance Square",
    recur: { weekly: [0] }, time: "11:00 AM – 4:00 PM", cost: 0,
    desc: "Sunday makers market in Sundance Square with artisans, vintage and street food.",
    url: "https://www.sundancesquare.com" },
  // Canton is ~65 miles east of Dallas and not in DFW_CITIES / any DISTRICTS
  // match -- outside the site's normal DFW-only scope. Kept in on request as
  // a one-off exception (submitted 2026-09-19); cityOf()/districtOf() both
  // correctly resolve it to neither, so it appears in the all-DFW listing
  // but not under any city or district filter. Don't "fix" that by adding
  // Canton to DFW_CITIES.
  { name: "First Monday Trade Days", cat: "market", area: "Canton, TX", venue: "First Monday Trade Days",
    recur: { beforeFirstMonday: true }, time: "8:00 AM", cost: 0,
    desc: "The world's largest flea market — thousands of vendors across 100+ acres, held the Thursday through Sunday before the first Monday of every month in Canton, about an hour east of Dallas.",
    url: "https://www.visitfirstmonday.com" },

  // Arts & Museums
  { name: "Dallas Museum of Art", cat: "arts", area: "Arts District, Dallas", venue: "Dallas Museum of Art",
    recur: { weekly: [3,4,5,6,0] }, time: "11:00 AM – 5:00 PM", cost: 0,
    hoursOn: { "12-25": null, "01-01": null },
    desc: "General admission is free. Rotating special exhibitions and a great café.",
    url: "https://dma.org" },
  { name: "Kimbell Art Museum", cat: "arts", area: "Fort Worth Cultural District", venue: "Kimbell Art Museum",
    recur: { weekly: [2,3,4,6] }, time: "10:00 AM – 5:00 PM", cost: 0,
    hoursOn: { "12-25": null, "01-01": null },
    desc: "Louis Kahn masterpiece building; free permanent collection, ticketed special shows.",
    url: "https://kimbellart.org" },

  { name: "Kimbell Art Museum", cat: "arts", area: "Fort Worth Cultural District", venue: "Kimbell Art Museum",
    recur: { weekly: [5] }, time: "12:00 PM – 8:00 PM", cost: 0,
    hoursOn: { "12-25": null, "01-01": null },
    desc: "Louis Kahn masterpiece building; free permanent collection, ticketed special shows.",
    url: "https://kimbellart.org" },

  { name: "Kimbell Art Museum", cat: "arts", area: "Fort Worth Cultural District", venue: "Kimbell Art Museum",
    recur: { weekly: [0] }, time: "12:00 PM – 5:00 PM", cost: 0,
    hoursOn: { "12-25": null, "01-01": null },
    desc: "Louis Kahn masterpiece building; free permanent collection, ticketed special shows.",
    url: "https://kimbellart.org" },
  { name: "The Modern — Free Fridays", cat: "arts", area: "Fort Worth Cultural District", venue: "Modern Art Museum of Fort Worth",
    recur: { weekly: [5] }, time: "10:00 AM – 8:00 PM", cost: 0,
    desc: "Admission is free every Friday at the Modern Art Museum, open late until 8.",
    url: "https://themodern.org" },
  { name: "Nasher Sculpture Center", cat: "arts", area: "Arts District, Dallas", venue: "Nasher Sculpture Center",
    recur: { weekly: [3,4,5,6,0] }, time: "11:00 AM – 5:00 PM", cost: 10,
    hoursOn: { "12-25": null, "01-01": null },
    desc: "Indoor galleries opening onto a sculpture garden in the heart of the Arts District.",
    url: "https://nashersculpturecenter.org" },

  // Outdoors
  { name: "Klyde Warren Park", cat: "outdoors", area: "Downtown Dallas", venue: "Klyde Warren Park",
    recur: { daily: true }, time: "6:00 AM – 11:00 PM", cost: 0,
    desc: "Deck park over the freeway — food trucks, free fitness classes, games and a kids' zone.",
    url: "https://klydewarrenpark.org" },
  // Two entries: the garden closes at 4 from Oct 1 to Feb 28.
  { name: "Fort Worth Botanic Garden", cat: "outdoors", area: "Fort Worth", venue: "Fort Worth Botanic Garden",
    recur: { dateRange: { start: "10-01", end: "02-29" } }, time: "8:00 AM – 4:00 PM", cost: 12,
    hoursOn: { "12-25": null }, holidayOpen: ["01-01"],
    desc: "Texas' oldest botanic garden — Japanese Garden, rose gardens and a rainforest conservatory.",
    url: "https://fwbg.org" },
  { name: "Fort Worth Botanic Garden", cat: "outdoors", area: "Fort Worth", venue: "Fort Worth Botanic Garden",
    recur: { dateRange: { start: "03-01", end: "09-30" } }, time: "8:00 AM – 6:00 PM", cost: 12,
    desc: "Texas' oldest botanic garden — Japanese Garden, rose gardens and a rainforest conservatory.",
    url: "https://fwbg.org" },
  { name: "Katy Trail Walk & Ride", cat: "outdoors", area: "Uptown Dallas", venue: "Katy Trail",
    recur: { daily: true }, time: "Sunrise – Sunset", cost: 0,
    holidayOpen: ["12-24", "12-25", "12-31", "01-01"],
    desc: "3.5-mile urban rail-trail for walking, running and biking through Uptown.",
    url: "https://katytraildallas.org" },
  { name: "White Rock Lake Loop", cat: "outdoors", area: "East Dallas", venue: "White Rock Lake Park",
    recur: { daily: true }, time: "Sunrise – Sunset", cost: 0,
    holidayOpen: ["12-24", "12-25", "12-31", "01-01"],
    desc: "9.3-mile lakeside trail with skyline views, the Bath House arts center and a spillway.",
    url: "https://whiterocklake.org" },
  { name: "Trinity River Kayaking", cat: "outdoors", area: "Fort Worth",
    recur: { dateRange: { start: "04-15", end: "10-15", weekly: [5,6,0] } }, time: "10:00 AM – 6:00 PM", cost: 35,
    desc: "Paddle the Trinity through the greenbelt — rentals available on weekends in season.",
    url: "https://trinityrivervision.org" },

  // Live music & nightlife
  { name: "Live Jazz at Sandaga 813", cat: "music", area: "Deep Ellum, Dallas", venue: "Sandaga 813", venueUrl: null,
    recur: { weekly: [4] }, time: "8:00 PM – 11:00 PM", cost: 10,
    desc: "Thursday-night jazz sessions in Deep Ellum's arts corridor.",
    url: "https://deepellumtexas.com" },
  { name: "The Balcony Club — Live Jazz & Blues", cat: "music", area: "Lakewood, East Dallas", venue: "The Balcony Club",
    recur: { weekly: [1,2,3,4] }, time: "6:00 PM – 12:00 AM", cost: null,
    desc: "Live jazz and blues in the moody little listening room beside the Lakewood Theater. Cover varies by night — often none.",
    url: "https://www.balconyclub.com" },

  { name: "The Balcony Club — Live Jazz & Blues", cat: "music", area: "Lakewood, East Dallas", venue: "The Balcony Club",
    recur: { weekly: [5,6] }, time: "6:00 PM – 1:00 AM", cost: null,
    desc: "Live jazz and blues in the moody little listening room beside the Lakewood Theater. Cover varies by night — often none.",
    url: "https://www.balconyclub.com" },

  { name: "The Balcony Club — Live Jazz & Blues", cat: "music", area: "Lakewood, East Dallas", venue: "The Balcony Club",
    recur: { weekly: [0] }, time: "4:00 PM – 12:00 AM", cost: null,
    desc: "Live jazz and blues in the moody little listening room beside the Lakewood Theater. Cover varies by night — often none.",
    url: "https://www.balconyclub.com" },
  { name: "Adair's Saloon — Honky-Tonk", cat: "music", area: "Deep Ellum, Dallas", venue: "Adair's Saloon",
    recur: { weekly: [2] }, time: "5:00 PM – 2:00 AM", cost: 0,
    desc: "Free live country and outlaw honky-tonk at the graffiti-covered Deep Ellum dive, with famous burgers. Closed Mondays.",
    url: "https://www.adairssaloon.com" },

  { name: "Adair's Saloon — Honky-Tonk", cat: "music", area: "Deep Ellum, Dallas", venue: "Adair's Saloon",
    recur: { weekly: [3,4,0] }, time: "12:00 PM – 12:00 AM", cost: 0,
    desc: "Free live country and outlaw honky-tonk at the graffiti-covered Deep Ellum dive, with famous burgers. Closed Mondays.",
    url: "https://www.adairssaloon.com" },

  { name: "Adair's Saloon — Honky-Tonk", cat: "music", area: "Deep Ellum, Dallas", venue: "Adair's Saloon",
    recur: { weekly: [5,6] }, time: "12:00 PM – 2:00 AM", cost: 0,
    desc: "Free live country and outlaw honky-tonk at the graffiti-covered Deep Ellum dive, with famous burgers. Closed Mondays.",
    url: "https://www.adairssaloon.com" },
  { name: "The Free Man — Live Jazz & Funk", cat: "music", area: "Deep Ellum, Dallas", venue: "The Free Man",
    recur: { daily: true }, time: "7:00 PM – 2:00 AM", cost: 0,
    desc: "Cajun kitchen with live jazz, funk and brass bands nightly — no cover, two stages on weekends.",
    url: "https://freemandallas.com" },
  { name: "Revelers Hall — Live Jazz Daily", cat: "music", area: "Bishop Arts, Oak Cliff", venue: "Revelers Hall",
    recur: { daily: true }, time: "Sets daily — see calendar", cost: null,
    desc: "New Orleans-style jazz bar in Bishop Arts with live bands every single day — small per-seat band fee goes straight to the musicians.",
    url: "https://www.revelershall.com" },
  { name: "Swing Night at Sons of Hermann Hall", cat: "music", area: "Deep Ellum, Dallas", venue: "Sons of Hermann Hall",
    recur: { weekly: [3] }, time: "8:00 PM – 11:00 PM", cost: 10,
    desc: "Beginner swing lesson then open dancing on the spring-loaded floor of the 1910 fraternal hall — a Dallas institution.",
    url: "https://www.sonsofhermann.com" },
  { name: "Billy Bob's Texas — Live Country", cat: "music", area: "Fort Worth Stockyards", venue: "Billy Bob's Texas",
    recur: { weekly: [5,6] }, time: "7:00 PM – late", cost: 20,
    desc: "The world's largest honky-tonk: live country acts and pro bull riding on weekends.",
    url: "https://billybobstexas.com" },
  { name: "Sundance Square Live", cat: "music", area: "Downtown Fort Worth", venue: "Sundance Square",
    recur: { weekly: [5,6] }, time: "6:00 PM – 10:00 PM", cost: 0,
    desc: "Free outdoor concerts on the plaza most weekend evenings, weather permitting.",
    url: "https://www.sundancesquare.com" },
  { name: "Deep Ellum Live Music Crawl", cat: "nightlife", area: "Deep Ellum, Dallas",
    recur: { weekly: [5,6] }, time: "9:00 PM – 2:00 AM", cost: 0,
    desc: "Dozens of live-music venues, breweries and murals within a few walkable blocks.",
    url: "https://deepellumtexas.com" },
  { name: "Trivia Night at Community Beer Co.", cat: "nightlife", area: "Design District, Dallas", venue: "Community Beer Co.",
    recur: { weekly: [3] }, time: "7:00 PM – 9:00 PM", cost: 0,
    desc: "Wednesday pub trivia with local brews in the Design District taproom.",
    url: "https://communitybeer.com" },

  // Night clubs. Hours are each club's own posted hours, read from its site
  // on 2026-11-15, shown Thu-Sat only (a club that opens at noon on Sunday is
  // not a club night). One entry per distinct set of hours, because `time` is
  // one string. cost is null where the club publishes no cover; Round-Up
  // (free) and Cowboys ($9, 21+) state theirs. `area` is plain "Dallas" where
  // the club's site names no neighbourhood -- don't guess one. No Fort Worth
  // club is here because none of the sites tried gave standing hours.
  // Candleroom and CTRL Room are deliberately NOT here: their dated nights
  // arrive in live-events.json (club_pages in feeds.json), and a standing
  // entry beside those would list the same Saturday twice.
  // Recheck the hours by hand when a club changes them -- nothing refreshes
  // these.
  { name: "Green Light Social", cat: "nightlife", area: "Dallas", venue: "Green Light Social",
    recur: { weekly: [4,5] }, time: "6:00 PM – 2:00 AM", cost: null,
    desc: "Bar and dance club at 2625 Floyd St. Next Gen Thursdays; local DJs going late on Fridays.",
    url: "https://greenlightsocial.com/dallas/" },
  { name: "Green Light Social", cat: "nightlife", area: "Dallas", venue: "Green Light Social",
    recur: { weekly: [6] }, time: "12:00 PM – 2:00 AM", cost: null,
    desc: "Bar and dance club at 2625 Floyd St. Open-format DJs on Saturday nights.",
    url: "https://greenlightsocial.com/dallas/" },
  { name: "Bottled Blonde", cat: "nightlife", area: "Deep Ellum, Dallas", venue: "Bottled Blonde",
    recur: { weekly: [4] }, time: "6:00 PM – 12:00 AM", cost: null,
    desc: "Deep Ellum bar and nightclub at 505 N Good Latimer Expy.",
    url: "https://www.bottledblondepizzeria.com/dallas/" },
  { name: "Bottled Blonde", cat: "nightlife", area: "Deep Ellum, Dallas", venue: "Bottled Blonde",
    recur: { weekly: [5] }, time: "8:00 PM – 2:00 AM", cost: null,
    desc: "Deep Ellum bar and nightclub at 505 N Good Latimer Expy.",
    url: "https://www.bottledblondepizzeria.com/dallas/" },
  { name: "Bottled Blonde", cat: "nightlife", area: "Deep Ellum, Dallas", venue: "Bottled Blonde",
    recur: { weekly: [6] }, time: "6:00 PM – 2:00 AM", cost: null,
    desc: "Deep Ellum bar and nightclub at 505 N Good Latimer Expy.",
    url: "https://www.bottledblondepizzeria.com/dallas/" },
  { name: "Station 4", cat: "nightlife", area: "Oak Lawn, Dallas", venue: "Station 4",
    recur: { weekly: [4,5,6] }, time: "9:00 PM – 4:00 AM", cost: null,
    desc: "Dance club at 3911 Cedar Springs Rd, with drag shows in the Rose Room inside. 18+ with physical ID; after-hours from 2 AM.",
    url: "https://station4dallas.com/" },
  { name: "Sue Ellen's", cat: "nightlife", area: "Oak Lawn, Dallas", venue: "Sue Ellen's",
    recur: { weekly: [4,5] }, time: "5:00 PM – 2:00 AM", cost: null,
    desc: "Texas' oldest lesbian bar, on Cedar Springs since 1989: two floors of DJs, drag downstairs and a patio. 21+.",
    url: "https://sueellensdallas.com/" },
  { name: "Sue Ellen's", cat: "nightlife", area: "Oak Lawn, Dallas", venue: "Sue Ellen's",
    recur: { weekly: [6] }, time: "3:00 PM – 2:00 AM", cost: null,
    desc: "Texas' oldest lesbian bar, on Cedar Springs since 1989: two floors of DJs, drag downstairs and a patio. 21+.",
    url: "https://sueellensdallas.com/" },
  { name: "Round-Up Saloon", cat: "nightlife", area: "Oak Lawn, Dallas", venue: "Round-Up Saloon",
    recur: { weekly: [4,5] }, time: "3:00 PM – 2:00 AM", cost: 0,
    desc: "Gay saloon and dance hall at 3912 Cedar Springs Rd. 21+, free cover and free parking.",
    url: "https://roundupsaloon.com/" },
  { name: "Round-Up Saloon", cat: "nightlife", area: "Oak Lawn, Dallas", venue: "Round-Up Saloon",
    recur: { weekly: [6] }, time: "12:00 PM – 2:00 AM", cost: 0,
    desc: "Gay saloon and dance hall at 3912 Cedar Springs Rd. 21+, free cover and free parking.",
    url: "https://roundupsaloon.com/" },
  { name: "Stars and Spirits", cat: "nightlife", area: "Dallas", venue: "Stars and Spirits",
    recur: { weekly: [5,6] }, time: "10:00 PM – 2:00 AM", cost: null,
    desc: "Nightclub at 2505 Pacific Ave with VIP tables, open Friday and Saturday.",
    url: "https://www.starsandspirits.com/" },
  { name: "Club Vivo", cat: "nightlife", area: "Dallas", venue: "Club Vivo",
    recur: { weekly: [5,6] }, time: "10:00 PM – 2:00 AM", cost: null,
    desc: "Nightclub at 1930 Pacific Ave, open Friday and Saturday.",
    url: "https://vivodallas.com/" },
  { name: "Cowboys Dancehall", cat: "nightlife", area: "Dallas", venue: "Cowboys Dancehall",
    recur: { weekly: [4] }, time: "7:00 PM – 3:00 AM", cost: 9,
    desc: "Country dancehall at 10310 Technology Blvd. Ladies' Night: free entry for ladies 21+. Free dance lessons 7–8 PM, then live music. 18+.",
    url: "https://cowboysdancehall.com/dallas/" },
  { name: "Cowboys Dancehall", cat: "nightlife", area: "Dallas", venue: "Cowboys Dancehall",
    recur: { weekly: [5,6] }, time: "7:00 PM – 3:00 AM", cost: 9,
    desc: "Country dancehall at 10310 Technology Blvd. Free entry until 8 PM and free dance lessons 7–8 PM, then live music. 18+; $30 cover for ages 18–20.",
    url: "https://cowboysdancehall.com/dallas/" },

  // Food & drink
  { name: "Truck Yard Beer Garden", cat: "food", area: "Lower Greenville, Dallas", venue: "Truck Yard",
    recur: { daily: true }, time: "4:00 PM – 12:00 AM", cost: 0,
    desc: "Rotating food trucks, a treehouse bar and live music — dog- and kid-friendly.",
    url: "https://thetruckyard.com" },
  { name: "Bishop Arts Food Stroll", cat: "food", area: "Oak Cliff, Dallas",
    recur: { weekly: [5,6,0] }, time: "11:00 AM – 9:00 PM", cost: 0,
    desc: "Walkable district of indie restaurants, bakeries and patios in North Oak Cliff.",
    url: "https://bishopartsdistrict.com" },

  // No standing entries for pro teams. "Mavericks, 7:30 PM, Mon/Wed/Fri/Sat/Sun"
  // listed a game on 18 nights out of 21 that had none (2026-12-15), and the
  // Rangers and FC Dallas entries were built the same way. Home games arrive
  // dated, in live-events.json.

  // Family
  { name: "Dallas Zoo", cat: "family", area: "Oak Cliff, Dallas", venue: "Dallas Zoo",
    recur: { daily: true }, time: "9:00 AM – 4:00 PM", cost: 20,
    hoursOn: { "12-25": null }, holidayOpen: ["01-01"],
    desc: "106-acre zoo with a giraffe feeding deck and the Wilds of Africa monorail.",
    url: "https://dallaszoo.com" },
  { name: "Fort Worth Stockyards Cattle Drive", cat: "family", area: "Fort Worth Stockyards",
    recur: { daily: true }, time: "11:30 AM & 4:00 PM", cost: 0,
    desc: "Twice-daily longhorn cattle drive down Exchange Avenue — free to watch.",
    url: "https://fortworthstockyards.org" },
  { name: "Story Time at Half Price Books Flagship", cat: "family", area: "Northwest Dallas", venue: "Half Price Books Flagship",
    recur: { weekly: [6] }, time: "11:00 AM", cost: 0,
    desc: "Free Saturday children's story time at the enormous flagship bookstore.",
    url: "https://hpb.com" },
  { name: "LEGOLAND Discovery Center", cat: "family", area: "Grapevine", venue: "LEGOLAND Discovery Center Dallas/Fort Worth",
    recur: { daily: true }, time: "10:00 AM – 6:00 PM", cost: 25,
    desc: "Indoor LEGO play zones, rides and a 4D cinema at Grapevine Mills.",
    url: "https://legolanddiscoverycenter.com/dallas-fort-worth" },

  // Recreation & attractions (added 2026-07-20)
  { name: "Dallas Arboretum & Botanical Garden", cat: "outdoors", area: "East Dallas", venue: "Dallas Arboretum and Botanical Garden",
    recur: { daily: true }, time: "9:00 AM – 5:00 PM", cost: 20,
    // Closed by day on Christmas and New Year's Day, open 5-10 PM for Holiday
    // at Night (per the Arboretum's PR contact, 2026-12-10; the holiday page
    // lists both dates as 5-10 PM "Holiday Cheer Nights").
    hoursOn: { "12-25": "5:00 PM – 10:00 PM", "01-01": "5:00 PM – 10:00 PM" },
    desc: "66 acres of display gardens on the shore of White Rock Lake, with seasonal shows (Dallas Blooms in spring, Autumn at the Arboretum's pumpkin village in fall).",
    url: "https://www.dallasarboretum.org" },
  // Deep Ellum Community Center, 2528 Elm St Suite A. Submitted by the Deep
  // Ellum Foundation 2026-12-10; hours, closure and the Jan 6 restart checked
  // on deepellum.community 2026-12-11. The closure is that year's -- a dated
  // range, so it can't silently repeat; recheck next December.
  { name: "When You Go Down in Deep Ellum — Free History Exhibit", cat: "arts", area: "Deep Ellum, Dallas",
    venue: "Deep Ellum Community Center",
    recur: { weekly: [0, 3, 4, 5, 6] }, time: "12:00 PM – 7:00 PM", cost: 0,
    closed: [["2026-12-23", "2027-01-05"]],
    desc: "The Deep Ellum Community Center's free permanent exhibit: 150+ years of neighborhood history, from 1873 on, made with Dr. Alan Govenar. Open Wednesday–Sunday, noon–7 PM.",
    url: "https://deepellum.community/" },
  // No end date published for this one -- drop it when the gallery changes.
  { name: "Dallas Amplified: Top 25 — Upstairs Gallery", cat: "arts", area: "Deep Ellum, Dallas",
    venue: "Deep Ellum Community Center",
    recur: { weekly: [0, 3, 4, 5, 6] }, time: "12:00 PM – 7:00 PM", cost: 0,
    closed: [["2026-12-23", "2027-01-05"]],
    desc: "A free photography exhibit inspired by D Magazine's list of the 25 most influential Dallas recording artists of the last 25 years — Erykah Badu, Old 97's, St. Vincent, Leon Bridges and more — shot by Mike Brooks, Jason Janik, Erin Nicole Parisi and Andrew Sherman. Upstairs at the Deep Ellum Community Center, Wednesday–Sunday, noon–7 PM.",
    url: "https://deepellum.community/" },
  { name: "Free Guitar Lessons with Swan Strings", cat: "music", area: "Deep Ellum, Dallas",
    venue: "Deep Ellum Community Center",
    recur: { weekly: [3, 5] }, time: "6:00 PM – 7:00 PM", cost: 0,
    startsOn: "2027-01-06",
    desc: "Free guitar lessons from Swan Strings at the Deep Ellum Community Center, Wednesdays and Fridays. Bring a guitar if you have one; loaners are first come, first served.",
    url: "https://deepellum.community/free-guitar-lessons-with-swan-strings/" },
  { name: "Perot Museum of Nature and Science", cat: "family", area: "Victory Park, Dallas", venue: "Perot Museum of Nature and Science",
    recur: { weekly: [1,2,3,4,5,6] }, time: "10:00 AM – 5:00 PM", cost: 25,
    hoursOn: { "12-24": "10:00 AM – 3:00 PM", "12-25": null },
    desc: "Five floors of hands-on science — dinosaurs, a shake-table earthquake, and a birding-to-space sweep — in the striking cube downtown.",
    url: "https://www.perotmuseum.org" },

  { name: "Perot Museum of Nature and Science", cat: "family", area: "Victory Park, Dallas", venue: "Perot Museum of Nature and Science",
    recur: { weekly: [0] }, time: "11:00 AM – 5:00 PM", cost: 25,
    hoursOn: { "12-24": "10:00 AM – 3:00 PM", "12-25": null },
    desc: "Five floors of hands-on science — dinosaurs, a shake-table earthquake, and a birding-to-space sweep — in the striking cube downtown.",
    url: "https://www.perotmuseum.org" },
  { name: "Dallas World Aquarium", cat: "family", area: "Downtown Dallas", venue: "Dallas World Aquarium",
    recur: { daily: true }, time: "8:30 AM – 5:00 PM", cost: 30,
    hoursOn: { "12-25": null }, holidayOpen: ["01-01"],
    desc: "A walk-through rainforest and tunnel aquarium downtown — sloths, manatees, sharks and a free-flight aviary under one roof.",
    url: "https://dwazoo.com" },
  { name: "Fort Worth Zoo", cat: "family", area: "Fort Worth", venue: "Fort Worth Zoo",
    recur: { daily: true }, time: "10:00 AM – 4:00 PM", cost: 18,
    hoursOn: { "12-25": "12:00 PM – 4:00 PM" }, holidayOpen: ["01-01"],
    desc: "Consistently ranked among the nation's best zoos — the African Savanna, Elephant Springs and a walkable Texas Wild! section.",
    url: "https://www.fortworthzoo.org" },
  { name: "Cedar Ridge Preserve Hiking", cat: "outdoors", area: "Cedar Hill", venue: "Cedar Ridge Preserve",
    recur: { daily: true }, time: "6:30 AM – Sunset", cost: 0,
    desc: "600 acres of Escarpment hills with 9+ miles of rugged trails, a butterfly garden and skyline overlooks — free, managed by Audubon Dallas.",
    url: "https://audubondallas.org/cedar-ridge-preserve" },
  { name: "Arbor Hills Nature Preserve", cat: "outdoors", area: "Plano", venue: "Arbor Hills Nature Preserve",
    recur: { daily: true }, time: "Sunrise – Sunset", cost: 0,
    desc: "200 acres of prairie, forest and creek in Plano with paved and mountain-bike trails and a stone lookout tower — free to roam.",
    url: "https://www.plano.gov/168/Arbor-Hills-Nature-Preserve" },
  { name: "Trinity River Audubon Center", cat: "outdoors", area: "Southeast Dallas", venue: "Trinity River Audubon Center",
    recur: { weekly: [3,4,5,6,0] }, time: "9:00 AM – 4:00 PM", cost: 6,
    desc: "A LEED-platinum nature center in the Great Trinity Forest — boardwalks, wetlands, birding blinds and family programs.",
    url: "https://trinityriver.audubon.org" },
  { name: "Topgolf The Colony", cat: "sports", area: "The Colony", venue: "Topgolf The Colony",
    recur: { daily: true }, time: "9:00 AM – 12:00 AM", cost: null,
    desc: "Climate-controlled hitting bays, food and drinks — target golf that's fun whether or not you play. Bay pricing rises later in the day.",
    url: "https://topgolf.com/us/the-colony" },
  { name: "Epic Waters Indoor Waterpark", cat: "family", area: "Grand Prairie", venue: "Epic Waters Indoor Waterpark",
    recur: { daily: true }, time: "11:00 AM – 7:00 PM", cost: 30,
    desc: "80,000 sq ft of retractable-roof waterpark in Grand Prairie — slides, a wave pool and a lazy river, open rain or shine.",
    url: "https://epicwatersgp.com" },
  { name: "Six Flags Over Texas", cat: "family", area: "Arlington", venue: "Six Flags Over Texas",
    recur: { dateRange: { start: "03-01", end: "11-30", weekly: [5,6,0] } }, time: "11:00 AM – 8:00 PM", cost: null,
    desc: "The original Six Flags — coasters, thrill rides and family attractions in Arlington, open weekends through the season.",
    url: "https://www.sixflags.com/overtexas" },
  { name: "Grapevine Vintage Railroad", cat: "family", area: "Grapevine", venue: "Grapevine Vintage Railroad",
    recur: { weekly: [5,6] }, time: "Departures — see schedule", cost: 28,
    desc: "Ride a restored early-1900s train from historic Grapevine to the Fort Worth Stockyards and back behind a vintage locomotive.",
    url: "https://www.grapevinetexasusa.com/grapevine-vintage-railroad" },
];

/* ---- DISTRICTS (radar map + hub pages) ----------------------------------
   Approximate positions on the 800x520 radar canvas; `match` strings are
   tested against each event's `area` (lowercased). Additive config only —
   event content above is untouched.

   The six downtown-core districts (downtown-dallas through lower-greenville)
   used to sit within a ~74x76 unit box with every label drawn 10 units to the
   node's right regardless of neighbors — measured on the live radar, that put
   DOWNTOWN DALLAS/DEEP ELLUM 62x9px into each other and ARTS DISTRICT/DESIGN
   DISTRICT 54x13px into each other. Positions below are that same cluster
   scaled 1.3x from its own center (592.7, 301.3) — a small, uniform spread
   that preserves each district's real compass direction from the others
   (Uptown still north of Downtown, Deep Ellum still east, etc.) rather than
   hand-placed coordinates. `labelDir` (read by radar.js; "right" if absent)
   points each label away from the cluster's center instead of always right,
   which is what actually clears the collisions — verified against all 15
   districts' real measured label widths with zero overlapping boxes left. */
const DISTRICTS = [
  { slug: "downtown-dallas",  label: "Downtown Dallas",   x: 587, y: 323, labelDir: "below", match: ["downtown dallas", "victory park"] },
  { slug: "deep-ellum",       label: "Deep Ellum",        x: 636, y: 328, labelDir: "right", match: ["deep ellum"] },
  { slug: "arts-district",    label: "Arts District",     x: 600, y: 300, labelDir: "right", match: ["arts district"] },
  { slug: "uptown",           label: "Uptown",            x: 574, y: 284, labelDir: "left",  match: ["uptown"] },
  { slug: "bishop-arts",      label: "Bishop Arts",       x: 562, y: 356, match: ["bishop arts"] },
  { slug: "design-district",  label: "Design District",   x: 540, y: 300, labelDir: "left",  match: ["design district"] },
  { slug: "lower-greenville", label: "Lower Greenville",  x: 620, y: 274, labelDir: "right", match: ["lower greenville"] },
  { slug: "fort-worth",       label: "Fort Worth",        x: 150, y: 318, match: ["fort worth", "southside"] },
  { slug: "stockyards",       label: "The Stockyards",    x: 142, y: 258, match: ["stockyards"] },
  { slug: "arlington",        label: "Arlington",         x: 330, y: 352, match: ["arlington"] },
  { slug: "grapevine",        label: "Grapevine",         x: 356, y: 190, match: ["grapevine"] },
  { slug: "irving",           label: "Irving",            x: 440, y: 272, match: ["irving", "las colinas"] },
  { slug: "frisco",           label: "Frisco",            x: 560, y: 96,  match: ["frisco"] },
  { slug: "plano",            label: "Plano",             x: 610, y: 150, match: ["plano"] },
  { slug: "mckinney",         label: "McKinney",          x: 676, y: 78,  match: ["mckinney"] },
];

/* ---- CURATED DISTRICT ITINERARIES (numbered evening flows) ------------- */
const ITINERARIES = [
  { district: "Deep Ellum", title: "The Deep Ellum Night",
    steps: [
      { time: "6:30 PM", title: "Dinner on Main Street", note: "Pick a patio among the murals — walkable blocks of indie kitchens." },
      { time: "8:00 PM", title: "Live jazz at Sandaga 813", note: "Thursday sessions in the arts corridor (see listing for other nights)." },
      { time: "10:00 PM", title: "Venue-hop the crawl", note: "Dozens of stages, breweries and neon rooms within a few blocks." },
    ] },
  { district: "Bishop Arts", title: "The Oak Cliff Evening",
    steps: [
      { time: "5:30 PM", title: "Bishop Arts food stroll", note: "Bakeries, taquerias and patios in North Oak Cliff." },
      { time: "7:45 PM", title: "Sunset on the Hunt Hill Bridge", note: "Skyline gold hour over the Trinity — bring a camera." },
      { time: "9:30 PM", title: "Dessert + a nightcap", note: "Back to the district for pie and a quiet patio finish." },
    ] },
  { district: "Fort Worth", title: "The Cowtown Classic",
    steps: [
      { time: "4:00 PM", title: "Stockyards cattle drive", note: "The daily longhorn drive down Exchange Avenue — free to watch." },
      { time: "6:00 PM", title: "Taproom hour at Rahr & Sons", note: "Fort Worth's original craft brewery, Near Southside." },
      { time: "8:00 PM", title: "Billy Bob's Texas", note: "Live country and bull riding at the world's largest honky-tonk." },
    ] },
];
