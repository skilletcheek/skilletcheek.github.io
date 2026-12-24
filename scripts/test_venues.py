#!/usr/bin/env python3
"""Tests for the dormant-venue rules in write_venues() (fetch_events.py).

    python3 scripts/test_venues.py

Stdlib only, no network. Everything is written into a temp directory standing
in for the repo root, so the real venue/ pages and venue/pages.json are never
touched. Covers `venue_keep_indexed`: a venue page people search for by name
that must stay indexable, in the sitemap and undeleted while it lists nothing.
"""

import json
import pathlib
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_events as F                                        # noqa: E402

FAILURES = []
TODAY = F._now()
LONG_AGO = (TODAY - timedelta(days=F.VENUE_GRACE_DAYS + 30)).strftime("%Y-%m-%d")
RECENT = (TODAY - timedelta(days=10)).strftime("%Y-%m-%d")
SOON = (TODAY + timedelta(days=5)).strftime("%Y-%m-%d")


def check(label, got, want):
    if got == want:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}\n          got:  {got!r}\n          want: {want!r}")
        FAILURES.append(label)


def reg(name, last):
    return {"name": name, "city": "Dallas", "street": None, "district": None, "last": last}


def run(registry, pinned, events=(), redirects=None):
    """Run write_venues() against a temp root; return (urls, root, log)."""
    root = pathlib.Path(tempfile.mkdtemp())
    (root / "venue").mkdir()
    feeds = root / "feeds.json"
    feeds.write_text(json.dumps({"venue_keep_indexed": pinned,
                                 "venue_redirects": redirects or {}}))
    (root / "venue" / "pages.json").write_text(json.dumps({"venues": registry}))
    saved = (F.ROOT, F.FEEDS_FILE, F.VENUE_REGISTRY)
    F.ROOT, F.FEEDS_FILE, F.VENUE_REGISTRY = root, feeds, root / "venue" / "pages.json"
    F._PAGE_CHANGED.clear()
    for slug in redirects or {}:        # a stub left by an earlier run
        if re.fullmatch(r"[a-z0-9-]+", slug):
            (root / "venue" / slug).mkdir(exist_ok=True)
            (root / "venue" / slug / "index.html").write_text("old")
    try:
        urls = F.write_venues(list(events))
    finally:
        F.ROOT, F.FEEDS_FILE, F.VENUE_REGISTRY = saved
    return urls, root


def head(root, slug):
    f = root / "venue" / slug / "index.html"
    return f.read_text().split("</head>")[0] if f.exists() else None


def test_venue_facts():
    print("venue_facts: hand-checked address on the page")
    saved = F._venue_facts
    F._venue_facts = lambda: {"pinned-hall": {"street": "1 Main St", "zip": "75001",
                                              "url": "javascript:alert(1)"}}
    try:
        _urls, root = run({"pinned-hall": reg("Pinned Hall", RECENT),
                           "plain-hall": reg("Plain Hall", RECENT)}, ["pinned-hall"])
    finally:
        F._venue_facts = saved
    page = (root / "venue" / "pinned-hall" / "index.html").read_text()
    top, body = page.split("</head>")
    check("shows the address and a directions link",
          ("1 Main St, Dallas, TX 75001" in body, "Directions ↗" in body), (True, True))
    check("puts it in the description and the Place markup",
          ('content="Pinned Hall, 1 Main St' in top, '"postalCode": "75001"' in top),
          (True, True))
    check("a non-https url is not linked", "Official site" in body, False)
    check("a venue without facts gets none",
          "Directions" in (root / "venue" / "plain-hall" / "index.html").read_text(), False)
    print()


def test_venue_aka():
    print("venue_facts aka: the searched-for name leads the title")
    saved = F._venue_facts
    F._venue_facts = lambda: {"long-performance-hall": {"aka": "Short Hall"}}
    try:
        _urls, root = run({"long-performance-hall": reg("Long Performance Hall", RECENT),
                           "plain-hall": reg("Plain Hall", RECENT)}, [])
    finally:
        F._venue_facts = saved
    page = (root / "venue" / "long-performance-hall" / "index.html").read_text()
    check("title and markup carry it",
          ("<title>Short Hall Schedule" in page, '"alternateName": "Short Hall"' in page),
          (True, True))
    check("the full name stays the heading", "<h1>Long Performance Hall</h1>" in page, True)
    check("another venue's title is unchanged",
          "<title>Plain Hall Schedule &" in (root / "venue" / "plain-hall" / "index.html").read_text(),
          True)
    print()


def test_keep_indexed():
    print("venue_keep_indexed: a searched-for room stays up and indexable")
    registry = {"pinned-hall": reg("Pinned Hall", RECENT),
                "plain-hall": reg("Plain Hall", RECENT)}
    urls, root = run(registry, ["pinned-hall"])
    check("pinned dormant page is NOT noindexed",
          "noindex" in (head(root, "pinned-hall") or "noindex"), False)
    check("an unpinned dormant page still is",
          "noindex" in (head(root, "plain-hall") or ""), True)
    check("pinned dormant page is in the sitemap, the unpinned one is not",
          sorted(u.rstrip("/").rsplit("/", 1)[-1] for u in urls if "/venue/" in u
                 and u.rstrip("/").rsplit("/", 1)[-1] != "venue"), ["pinned-hall"])
    h = head(root, "pinned-hall") or ""
    check("its description no longer promises upcoming shows",
          ("nothing on the calendar right now" in h, "upcoming shows" in h), (True, False))

    print("\nvenue_keep_indexed: the 90-day grace never deletes it")
    registry = {"pinned-hall": reg("Pinned Hall", LONG_AGO),
                "plain-hall": reg("Plain Hall", LONG_AGO)}
    urls, root = run(registry, ["pinned-hall"])
    check("pinned page survives past VENUE_GRACE_DAYS",
          (root / "venue" / "pinned-hall" / "index.html").exists(), True)
    check("an unpinned one past the grace is not written",
          (root / "venue" / "plain-hall" / "index.html").exists(), False)
    saved = json.loads((root / "venue" / "pages.json").read_text())["venues"]
    check("the registry still carries the pinned page", sorted(saved), ["pinned-hall"])

    print("\nvenue_keep_indexed: a pinned venue with shows renders as any other")
    ev = [{"name": f"Show {i}", "area": "Pinned Hall, Dallas", "category": "music",
           "date": SOON, "time": "8:00 PM", "cost": None, "description": "",
           "url": "https://x.test/e", "image": None, "city": "Dallas"} for i in range(3)]
    urls, root = run({"pinned-hall": reg("Pinned Hall", RECENT)}, ["pinned-hall"], ev)
    h = head(root, "pinned-hall") or ""
    check("with listings: indexable, normal description",
          ("noindex" in h, "upcoming shows and events" in h), (False, True))

    print("\nvenue_keep_indexed: bad data does not break the build")
    for bad in ('{"venue_keep_indexed": "rodeo"}', '{"venue_keep_indexed": [1, null]}', "not json"):
        p = pathlib.Path(tempfile.mkdtemp()) / "feeds.json"
        p.write_text(bad)
        real, F.FEEDS_FILE = F.FEEDS_FILE, p
        try:
            got = F._keep_indexed_venues()
        finally:
            F.FEEDS_FILE = real
        check(f"{bad[:36]!r} -> empty set", got, set())


def test_redirects():
    print("\nvenue_redirects: a retired slug forwards to the current page")
    registry = {"new-hall": reg("New Hall", RECENT), "own-hall": reg("Own Hall", RECENT)}
    urls, root = run(registry, [], redirects={
        "old-hall": "new-hall", "lost-hall": "no-such-hall",
        "own-hall": "new-hall", "../escape": "new-hall"})
    h = head(root, "old-hall") or ""
    check("refreshes and canonicals to the target",
          ('url=/venue/new-hall/"' in h, f'canonical" href="{F.SITE}/venue/new-hall/"' in h),
          (True, True))
    check("not in the sitemap", any("old-hall" in u for u in urls), False)
    check("not in the registry",
          "old-hall" in json.loads((root / "venue" / "pages.json").read_text())["venues"], False)
    check("a target with no page: the stub is removed", head(root, "lost-hall"), None)
    check("a venue with its own page is never overwritten",
          "Own Hall" in (head(root, "own-hall") or ""), True)
    check("a slug that is not a slug writes nothing", (root / "escape").exists(), False)


def main():
    test_venue_facts()
    test_venue_aka()
    test_keep_indexed()
    test_redirects()
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILED: {FAILURES}")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
