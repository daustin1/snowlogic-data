#!/usr/bin/env python3
"""Collects open trail and lift counts from resort report pages into one JSON file.

Three kinds of source: a parser per resort, one shared feed (MTN Powder), and a strict reader of
"N / M lifts open" text for pages whose wording was checked by hand. Every request goes through
safe_fetch.Fetcher: a site that refuses the collector stays refused. sources.json says which
groups are collected. A resort that fails keeps its previous entry for up to 36 h.

    python tools/scrape_trails.py --out open_trails.json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

import report_time
from safe_fetch import Blocked, Fetcher

OUT = Path(__file__).resolve().parent.parent / "data" / "open_trails.json"
SOURCES = Path(__file__).resolve().parent / "sources.json"
FIELDS = ("openTrails", "totalTrails", "openLifts", "totalLifts")
KEEP_HOURS = 36
WORKERS = 8
# Readers refuse a file over 256 KB, so the optional maps are the first thing to go.
MAX_CHARS = 230_000
# These resorts' maps are the last to be dropped if the file grows too large.
MAP_IDS = {"cannon", "gunstock", "jay", "loveland_ski_area", "ragged_mountain", "sunlight_mountain_resort",
           "wachusett", "waterville", "yawgoo"}


class LayoutChanged(Exception):
    """The page loaded but the numbers were not where we expect."""


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def text_of(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node else ""


def pair(s: str) -> tuple[int, int]:
    """'6 / 82', '1/77' or '13 of 94' -> (6, 82)."""
    m = re.search(r"(\d+)\s*(?:/|of)\s*(\d+)", s)
    if not m:
        raise LayoutChanged(f"no 'a / b' in {s!r}")
    return int(m.group(1)), int(m.group(2))


def result(openT, totT, openL, totL) -> dict:
    return {"openTrails": openT, "totalTrails": totT, "openLifts": openL, "totalLifts": totL}


# ---- per-run and per-lift maps (optional) ------------------------------------------

# When two rows end up with one name, the more cautious status wins.
CAUTION = {"closed": 0, "open": 1, "groomed": 2}


def norm(name: str) -> str:
    """Lowercase, no punctuation, single spaces. Words like "chair" stay: readers decide about them."""
    s = name.lower().replace("&", " and ")
    s = re.sub(r"['\u2019`]", "", s)
    return " ".join(re.sub(r"[^\w]+|_", " ", s).split())[:80]


def status_map(rows) -> dict:
    out: dict = {}
    for name, status in rows:
        key = norm(name)
        if key and status in CAUTION and (key not in out or CAUTION[status] < CAUTION[out[key]]):
            out[key] = status
    return out


def with_maps(counts: dict, trails: Callable, lifts: Optional[Callable] = None) -> dict:
    """Adds the maps that can be read. A broken list never costs a resort its summary counts."""
    for key, rows in (("trails", trails), ("lifts", lifts)):
        if rows is None:
            continue
        try:
            found = status_map(rows())
            if found:
                counts[key] = found
        except Exception as e:
            print(f"  note: no {key} list ({type(e).__name__}: {e})")
    return counts


def propsnow_rows(s: BeautifulSoup, css: str):
    """Jay and Waterville share a snow-report widget: a title and one icon per flag."""
    for item in s.select(css):
        flags = {text_of(x).lower() for x in item.select(".SnowReport-item-status")}
        if "closed" in flags:
            status = "closed"
        elif flags & {"open", "partially open"}:
            status = "groomed" if "groomed" in flags and css.endswith("Trail") else "open"
        else:
            continue
        yield text_of(item.select_one(".SnowReport-feature-title")), status


def propsnow_maps(counts: dict, s: BeautifulSoup) -> dict:
    return with_maps(counts, lambda: propsnow_rows(s, ".SnowReport-Trail"), lambda: propsnow_rows(s, ".SnowReport-Lift"))


# ---- one function per resort: (sourceUrl, parser) ---------------------------------

def loveland(_get) -> dict:
    s = soup(_get("https://skiloveland.com/snow-report/"))
    def count(cls):
        n = s.select_one(f"span.{cls}")
        if not n:
            raise LayoutChanged(cls)
        return int(re.sub(r"\D", "", n.get_text()))
    def total(cls):
        n = s.select_one(f"span.{cls}")
        h5 = n.find_parent("h1").find_next("h5") if n else None
        m = re.search(r"of\s+(\d+)", text_of(h5))
        if not m:
            raise LayoutChanged(f"{cls} total")
        return int(m.group(1))
    counts = result(count("trails-total"), total("trails-total"), count("lifts-total"), total("lifts-total"))

    def runs():
        # A second page has the run tables; it publishes no per-lift status.
        page = soup(_get("https://skiloveland.com/trail-lift-report/"))
        for table in page.select("table"):
            rows = table.find_all("tr")
            head = [text_of(c).upper() for c in rows[0].find_all(["th", "td"])] if rows else []
            if not {"STATUS", "NAME", "GROOMING"} <= set(head):
                continue
            st, nm, gr = head.index("STATUS"), head.index("NAME"), head.index("GROOMING")
            for row in rows[1:]:
                cells = row.find_all("td")
                if len(cells) <= max(st, nm, gr):
                    continue
                icons = " ".join(i.get("src", "") for i in cells[st].find_all("img"))
                if "icon_closed" in icons:
                    yield text_of(cells[nm]), "closed"
                elif "icon_open" in icons:
                    groomed = any("grooming" in i.get("src", "") for i in cells[gr].find_all("img"))
                    yield text_of(cells[nm]), "groomed" if groomed else "open"

    return with_maps(counts, runs)


def sunlight(_get) -> dict:
    s = soup(_get("https://sunlightmtn.com/the-mountain/snow-weather-report"))
    found = {}
    for box in s.select(".elementor-icon-box-content"):
        title = text_of(box.select_one(".elementor-icon-box-title")).lower()
        desc = text_of(box.select_one(".elementor-icon-box-description"))
        if "trail" in title and "trails" not in found:
            found["trails"] = pair(desc)
        elif "lift" in title and "lifts" not in found:
            found["lifts"] = pair(desc)
    if "trails" not in found or "lifts" not in found:
        raise LayoutChanged("trail/lift boxes")
    counts = result(*found["trails"], *found["lifts"])
    page = None

    def status_page():
        nonlocal page
        page = page or soup(_get("https://sunlightmtn.com/explore/mountain-status/"))
        return page

    def runs():
        for li in status_page().select("li"):
            name, state = li.select_one(".trl_nm"), li.select_one(".trl_opn")
            if not name or not state:
                continue
            flag = text_of(name.find("span")).upper()
            label = " ".join(str(x) for x in name.find_all(string=True, recursive=False))
            status = text_of(state).lower()
            yield label, "groomed" if status == "open" and flag == "(GROOMED)" else status

    def lifts():
        for li in status_page().select("li"):
            cells = li.find_all("span", recursive=False)
            if len(cells) == 2 and re.search(r"lift|chair|carpet|tow", text_of(cells[0]), re.I):
                yield text_of(cells[0]), text_of(cells[1]).lower()

    return with_maps(counts, runs, lifts)


def jay(_get) -> dict:
    # The report is an iframe on the resort's own digital.* host.
    s = soup(_get("https://digital.jaypeakresort.com/conditions/snow-report/snow-report/"))
    found = {}
    for dl in s.select("dl.SnowReport-measure"):
        key = text_of(dl.find("dt")).lower()
        if key in ("open trails", "open lifts"):
            found[key] = pair(text_of(dl.find("dd")))
    if len(found) != 2:
        raise LayoutChanged("Open Trails / Open Lifts")
    return propsnow_maps(result(*found["open trails"], *found["open lifts"]), s)


def ragged(_get) -> dict:
    s = soup(_get("https://www.raggedmountainresort.com/mountain-report-cams/"))
    runs = None
    for h6 in s.find_all("h6"):
        if text_of(h6).lower() == "runs open":
            runs = pair(text_of(h6.find_next("h4")))
    sec = s.select_one("section#lifts")
    if runs is None or sec is None:
        raise LayoutChanged("Runs Open / lifts section")
    cells = sec.select('td[data-title="Status"]')
    if not cells:
        raise LayoutChanged("lift rows")
    open_l = sum(1 for c in cells if "open" in c.get("class", []) or text_of(c).lower() == "open")
    def run_rows():
        # The status cell is classed "closed" even for open runs; the tick or cross icon is the status.
        for row in s.select("tr"):
            name = row.select_one('td[data-title="Run Name"]')
            icon = row.select_one('td[data-title="Status"] img')
            if not name or not icon:
                continue
            src = icon.get("src", "")
            if src.endswith("cross.png"):
                yield text_of(name), "closed"
            elif src.endswith("tick.png"):
                groomed = text_of(row.select_one('td[data-title="Conditions"]')).lower() == "groomed"
                yield text_of(name), "groomed" if groomed else "open"

    def lift_rows():
        for row in sec.select("tr"):
            name = row.select_one('td[data-title="Lift Name"]')
            if name:
                yield text_of(name), text_of(row.select_one('td[data-title="Status"]')).lower()

    return with_maps(result(runs[0], runs[1], open_l, len(cells)), run_rows, lift_rows)


def cannon(_get) -> dict:
    live = _get("https://www.cannonmt.com/mountain-report")
    def num(label):
        m = re.search(r">\s*(\d+)\s*</div>\s*<div class=\"label\">\s*" + label, live, re.I)
        if not m:
            raise LayoutChanged(label)
        return int(m.group(1))
    open_t, open_l = num("OPEN TRAILS"), num("OPEN LIFTS")
    # Totals are only published in prose ("has 98 trails, and 10 lifts").
    page = soup(_get("https://www.cannonmt.com/trails-lifts"))
    desc = page.find("meta", attrs={"name": "description"})
    m = re.search(r"has\s+(\d+)\s+trails,?\s+and\s+(\d+)\s+lifts", desc.get("content", "") if desc else "", re.I)
    if not m:
        raise LayoutChanged("trail/lift totals")
    tables = page.select("table")

    def rows(table):
        for row in table.select("tr"):
            cells = row.find_all("td")
            icon = cells[0].find("svg") if cells else None
            label = (icon.get("aria-label") or "").lower() if icon else ""
            # Yellow is "On Hold": neither open nor closed, so it is left out.
            state = "open" if label.startswith("green") else "closed" if label.startswith("red") else None
            if state:
                yield cells, state

    def lift_rows():
        for cells, state in rows(tables[0]):
            yield text_of(cells[1].find("div")), state

    def run_rows():
        for table in tables[1:]:
            for cells, state in rows(table):
                if len(cells) < 4:
                    continue
                groomed = any("groomer" in (x.get("aria-label") or "") for x in cells[1].find_all("svg"))
                yield text_of(cells[3]), "groomed" if groomed and state == "open" else state

    return with_maps(result(open_t, int(m.group(1)), open_l, int(m.group(2))), run_rows, lift_rows)


def waterville(_get) -> dict:
    # The report publishes open counts only, no totals.
    s = soup(_get("https://features.waterville.com/propsnow"))
    found = {}
    for dl in s.select("dl.SnowReport-measure"):
        key = text_of(dl.find("dt")).lower()
        m = re.match(r"\d+", text_of(dl.find("dd")))
        if key in ("open trails", "open lifts") and m:
            found[key] = int(m.group())
    if len(found) != 2:
        raise LayoutChanged("Open Trails / Open Lifts")
    return propsnow_maps(result(found["open trails"], None, found["open lifts"], None), s)


def wachusett(_get) -> dict:
    # The snow-report page fills its trail and lift lists from this public endpoint.
    data = json.loads(_get("https://axiom-api.wachusett.com/api/SnowReport/Status"))

    def rows(key):
        items = data.get(key)
        if not isinstance(items, list) or not items:
            # Empty between openings. Saying "0 of 0" or guessing a total would be made up.
            raise LayoutChanged(f"no {key} listed")
        out = []
        for it in items:
            state = it.get("Status")
            if not isinstance(it.get("Name"), str) or not isinstance(state, dict) or not isinstance(state.get("Open"), bool):
                raise LayoutChanged(f"unexpected {key} entry")
            status = "closed" if not state["Open"] else "groomed" if state.get("Groomed") is True else "open"
            out.append((it["Name"], status))
        return out

    trails, lifts = rows("Trails"), rows("Lifts")
    counts = result(
        sum(s != "closed" for _, s in trails), len(trails),
        sum(s != "closed" for _, s in lifts), len(lifts),
    )
    return with_maps(counts, lambda: trails, lambda: lifts)


def gunstock(_get) -> dict:
    # Same widget as Jay and Waterville, without their summary block, so the rows are counted.
    s = soup(_get("https://www.gunstock.com/winter/snow-report/"))

    def rows(css):
        out = list(propsnow_rows(s, css))
        if not out:
            raise LayoutChanged(f"no {css} rows")
        return out

    trails, lifts = rows(".SnowReport-Trail"), rows(".SnowReport-Lift")
    counts = result(sum(x != "closed" for _, x in trails), len(trails), sum(x != "closed" for _, x in lifts), len(lifts))
    return with_maps(counts, lambda: trails, lambda: lifts)


# Areas in the feed that are not lift-served downhill terrain.
NOT_ALPINE = re.compile(r"uphill|hiking|nordic|cross.?country|terrain park|tubing|snowshoe trail|summer", re.I)


# ---- shared feed: MTN Powder --------------------------------------------------------

FEED_URL = "https://www.mtnpowder.com/feed"
# our id -> (name in the feed, page a person would read)
FEED_RESORTS: dict[str, tuple[str, str]] = {
    "arapahoebasin": ("Arapahoe Basin", "https://www.arapahoebasin.com/"),
    "bigbear": ("Bear Mountain / Snow Summit", "https://www.bigbearmountainresort.com/"),
    "bluemountain_on": ("Blue", "https://www.bluemountain.ca/"),
    "crystalmountain_wa": ("Crystal Mountain", "https://www.crystalmountainresort.com/"),
    "deervalley": ("Deer Valley", "https://www.deervalley.com/"),
    "junemountain": ("June Mountain", "https://www.junemountain.com/"),
    "mammoth": ("Mammoth Mountain", "https://www.mammothmountain.com/"),
    "palisades": ("Palisades Tahoe", "https://www.palisadestahoe.com/"),
    "schweitzer": ("Schweitzer", "https://www.schweitzer.com/"),
    "snowshoe": ("Snowshoe", "https://www.snowshoemtn.com/"),
    "snowvalley": ("Snow Valley", "https://www.snow-valley.com/"),
    "solitude": ("Solitude", "https://www.solitudemountain.com/"),
    "steamboat": ("Steamboat", "https://www.steamboat.com/"),
    "stratton": ("Stratton", "https://www.stratton.com/"),
    "sugarbush": ("Sugarbush", "https://www.sugarbush.com/"),
    "tremblant": ("Tremblant", "https://www.tremblant.ca/"),
    "winterpark": ("Winter Park", "https://www.winterparkresort.com/"),
}
FEED_MAX_AGE = timedelta(hours=48)
# Lifts listed this way early in the day may still open: neither open nor closed.
UNDECIDED = {"scheduled", "expected", "hold", "on_hold", "delayed", "open_ski_ride_school_only"}


def feed_status(row, groom_key: Optional[str] = None) -> Optional[str]:
    s = str(row.get("StatusEnglish") or "").lower()
    if s == "groomers_choice":
        return None  # not a statement that the run is open or closed
    if s in ("open", "upper_open", "lower_open"):  # partly open counts as open, as on the other widgets
        return "groomed" if groom_key and str(row.get(groom_key)).lower() == "yes" else "open"
    if s == "" or s in UNDECIDED:
        return None
    return "closed"


def whole(value) -> Optional[int]:
    s = str(value).strip()
    return int(s) if s.isascii() and s.isdigit() and len(s) <= 4 else None


def official_trails(report: dict, areas: list) -> Optional[tuple]:
    """The resort's own headline totals, used only when its per-area counts add up to the same figures.

    Rows include Nordic and other terrain the resort does not count. Some resorts count park or
    snowshoe areas in their headline and some do not, so either sum may confirm it.
    """
    headline = (whole(report.get("TotalOpenTrails")), whole(report.get("TotalTrails")))
    if None in headline or not headline[1] or headline[0] > headline[1]:
        return None
    for chosen in (areas, [a for a in areas if not NOT_ALPINE.search(a.get("Name") or "")]):
        pairs = [(whole(a.get("OpenTrailsCount")), whole(a.get("TotalTrailsCount"))) for a in chosen]
        if pairs and all(None not in p for p in pairs) and tuple(map(sum, zip(*pairs))) == headline:
            return headline
    return None


def official_lifts(report: dict, lift_rows: list) -> Optional[tuple]:
    """Headline lift totals. There is no per-area figure to confirm them, so they must fit the lift list."""
    open_count, total = whole(report.get("TotalOpenLifts")), whole(report.get("TotalLifts"))
    if open_count is None or not total or open_count > total or total > len(lift_rows):
        return None
    return open_count, total


def feed_entry(entry: dict, now: datetime) -> dict:
    report = entry.get("SnowReport") or {}
    stamp = report.get("LastUpdate")  # the top-level LastUpdate is only when the feed was generated
    try:
        age = now - datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        raise LayoutChanged("no report time")
    if age > FEED_MAX_AGE:
        raise LayoutChanged(f"report is {age.days} days old")
    areas = entry.get("MountainAreas") or []

    def rows(key):
        # "closed_for_season" rows are summer items or retired terrain, not part of today's hill.
        return [r for a in areas if not NOT_ALPINE.search(a.get("Name") or "") for r in (a.get(key) or [])
                if r.get("Name") and str(r.get("StatusEnglish")).lower() != "closed_for_season"]

    def count(key):
        statuses = [feed_status(r) for r in rows(key)]
        if not statuses:
            return None, None
        open_count = sum(s == "open" for s in statuses)
        if open_count == 0 and None in statuses:
            return None, len(statuses)  # cannot say "nothing open" while some are undecided
        return open_count, len(statuses)

    counts = result(*(official_trails(report, areas) or count("Trails")),
                    *(official_lifts(report, rows("Lifts")) or count("Lifts")))
    # Lifts stop for the night while trails stay marked open: "0 lifts" then means outside hours, not shut.
    after_hours = counts["openLifts"] == 0 and bool(counts["openTrails"])
    if after_hours:
        counts["openLifts"] = None
    # 0 and 0 reads as a closed mountain, so the feed's own operating status has to agree.
    if counts["openTrails"] == 0 and counts["openLifts"] == 0 and str(entry.get("OperatingStatus")).lower().startswith("open"):
        raise LayoutChanged("nothing listed open, but the mountain says it is operating")

    def mapped(key, groom_key=None):
        return lambda: [(r["Name"], feed_status(r, groom_key)) for r in rows(key)]

    out = with_maps(counts, mapped("Trails", "Grooming"), None if after_hours else mapped("Lifts"))
    written = datetime.fromisoformat(stamp)
    known = written.tzinfo is not None and report_time.believable(written, now)
    out["sourceUpdatedAt"] = report_time.iso(written) if known else None
    return out


def feed_parsers() -> dict:
    """One download shared by every feed resort; each still fails on its own."""
    cache: dict = {}
    lock = threading.Lock()

    def load(_get):
        with lock:
            if "data" not in cache:
                try:
                    cache["data"] = {r["Name"].strip(): r for r in json.loads(_get(FEED_URL))["Resorts"]}
                except Exception as e:
                    cache["data"] = e
        if isinstance(cache["data"], Exception):
            raise cache["data"]
        return cache["data"]

    def parser(name):
        def parse(_get):
            data = load(_get)
            entry = data.get(name)
            if not entry:
                raise LayoutChanged(f"{name} is not in the feed")
            return feed_entry(entry, datetime.now(timezone.utc))
        return parse

    return {rid: (source, parser(name)) for rid, (name, source) in FEED_RESORTS.items()}


# ---- strict text reader -------------------------------------------------------------

N = r"(\d{1,3})"
OF = r"\s*(?:/|of|out of)\s*"
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def patterns(kind: str) -> list:
    return [
        rf"(?<![\d/]){N}{OF}{N}\s*(?:ski\s+)?(?:{kind})\s*(?:are\s+)?open\b",
        rf"\b(?:{kind})\s*open\s*:?\s*{N}{OF}{N}(?![\d/])",
        rf"\bopen\s*(?:{kind})\s*:?\s*{N}{OF}{N}(?![\d/])",
        rf"(?<![\d/]){N}{OF}{N}\s*open\s*(?:{kind})\b",
    ]


def stale_date(text: str, today: date) -> Optional[str]:
    """A date printed next to "updated" that is more than a few days old, or None."""
    found = re.finditer(r"(?:updated|as of|last update|report for|conditions for)\W{0,12}(?:\w+day\W+)?"
                        r"(?:([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:\D{1,3}(\d{4}))?|(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?)",
                        text, re.I)
    for m in found:
        try:
            if m.group(1):
                month, day, year = MONTHS.index(m.group(1)[:3].lower()) + 1, int(m.group(2)), m.group(3)
            else:
                month, day, year = int(m.group(4)), int(m.group(5)), m.group(6)
            y = int(year) + (2000 if year and len(year) == 2 else 0) if year else today.year
            when = date(y, month, day)
            if not year and when > today + timedelta(days=2):
                when = date(y - 1, month, day)
        except (ValueError, IndexError):
            continue
        if (today - when).days > 4:
            return m.group(0)
    return None


def generic_counts(html: str, today: date) -> tuple[dict, list]:
    s = soup(html)
    for tag in s(["script", "style", "noscript"]):
        tag.decompose()
    text = text_of(s)
    old = stale_date(text, today)
    if old:
        raise LayoutChanged(f"page is dated: {old!r}")
    found, evidence = {}, []
    for key, kind in (("Trails", "trails|runs|slopes"), ("Lifts", "lifts")):
        pairs = set()
        for rx in patterns(kind):
            for m in re.finditer(rx, text, re.I):
                pairs.add((int(m.group(1)), int(m.group(2))))
                evidence.append(text[max(0, m.start() - 40): m.end() + 20])
        if len(pairs) > 1:
            raise LayoutChanged(f"two different {key.lower()} counts: {sorted(pairs)}")
        o, total = pairs.pop() if pairs else (None, None)
        if total == 0:
            o, total = None, None
        found[key] = (o, total)
    counts = result(*found["Trails"], *found["Lifts"])
    if not counts["openTrails"] and not counts["openLifts"]:
        # "0 open" reads as a closed mountain, so it needs more than loose page text.
        raise LayoutChanged("zero or missing counts; not trusted from free text")
    return counts, evidence


# our id -> report page, each checked by hand
GENERIC: dict[str, str] = {
    "beito_resort": "https://beito.com/en/weather-trails/",
    "berkshire_east_mountain_resort": "https://berkshireeast.com/winter/mountain-conditions",
    "black_mountain_ski_area": "https://www.blackmt.com/conditions",
    "bryce_resort": "https://bryceresort.com/",
    "camp_fortune": "https://campfortune.com/en/conditions/",
    "crystalridge": "https://crystalridge.com/mountain-info/snow-report",
    "granitepeak": "https://www.skigranitepeak.com/",
    "littleswitzerland": "https://www.littleswitz.com/mountain-info/snow-report",
    "nordicmountain": "https://www.nordicmountain.com/mountain-info/snow-report-0",
    "norquay": "https://banffnorquay.com/conditions/",
    "silver_mountain": "https://silvermt.com/snow-report/",
    "smugglers_notch_resort": "https://www.smuggs.com/conditions/winter-report/",
    "snowbasin": "https://www.snowbasin.com/",
    "winterplace_ski_resort": "https://winterplace.com/terms-conditions",
}


def generic_parsers() -> dict:
    def parser(url):
        return lambda _get: generic_counts(_get(url), date.today())[0]

    return {rid: (url, parser(url)) for rid, url in GENERIC.items()}


# id -> (human source URL shown to people, parser). Ids are SnowLogic resort ids.
RESORTS: dict[str, tuple[str, Callable]] = {
    "ragged_mountain": ("https://www.raggedmountainresort.com/mountain-report-cams/", ragged),
    "jay": ("https://jaypeakresort.com/skiing-riding/snow-report-maps/snow-report", jay),
    "cannon": ("https://www.cannonmt.com/mountain-report", cannon),
    "waterville": ("https://www.waterville.com/snow-report-maps", waterville),
    "wachusett": ("https://www.wachusett.com/the-mountain/your-visit/snow-report/", wachusett),
    "loveland_ski_area": ("https://skiloveland.com/snow-report/", loveland),
    "sunlight_mountain_resort": ("https://sunlightmtn.com/the-mountain/snow-weather-report", sunlight),
}


def validate(r: dict) -> dict:
    for k in FIELDS:
        v = r[k]
        if v is not None and (not isinstance(v, int) or v < 0 or v > 1000):
            raise LayoutChanged(f"{k}={v!r} out of range")
    for o, t in (("openTrails", "totalTrails"), ("openLifts", "totalLifts")):
        if r[t] is not None and r[o] is not None and r[o] > r[t]:
            raise LayoutChanged(f"{o} {r[o]} > {t} {r[t]}")
    if r["openTrails"] is None and r["openLifts"] is None:
        raise LayoutChanged("no counts")
    return r


def load_previous(path: Path = OUT) -> dict:
    try:
        if path.stat().st_size > 256 * 1024:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def still_good(entry: dict, now: datetime) -> bool:
    try:
        then = datetime.fromisoformat((entry.get("fetchedAt") or entry["updatedAt"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    return now - then <= timedelta(hours=KEEP_HOURS)


def encode(out: dict) -> str:
    """Compact JSON under the app's size limit; maps are shed (listed resorts last) if needed."""
    def dumps():
        return json.dumps(out, sort_keys=True, separators=(",", ":")).replace('},"', '},\n"') + "\n"

    text = dumps()
    order = sorted(out, key=lambda k: (k in MAP_IDS, -len(json.dumps(out[k]))))
    for rid in order:
        if len(text) <= MAX_CHARS:
            break
        out[rid] = {k: v for k, v in out[rid].items() if k not in ("trails", "lifts")}
        text = dumps()
    return text


def page_time(rid: str, pages: list, now: datetime) -> Optional[str]:
    if rid not in report_time.STAMPS:
        return None
    for html in pages:
        s = soup(html)
        for tag in s(["script", "style", "noscript"]):
            tag.decompose()
        written = report_time.source_time(rid, text_of(s), now)
        if written:
            return written
    return None


def scrape_all(resorts: dict, previous: dict, now: datetime, get: Callable) -> tuple[dict, list]:
    fetched = report_time.iso(now)

    def one(item):
        rid, (source, parse) = item
        try:
            pages: list = []

            def tracked(url):
                pages.append(get(url))
                return pages[-1]

            counts = validate(parse(tracked))
            written = counts.get("sourceUpdatedAt") or page_time(rid, pages, now)
            # updatedAt is what installed apps read: the report's own time whenever it has one.
            entry = {**counts, "sourceUrl": source, "sourceUpdatedAt": written, "fetchedAt": fetched,
                     "updatedAt": written or fetched}
            kind = "per-trail" if "trails" in counts or "lifts" in counts else "summary"
            return rid, entry, kind, ""
        except Exception as e:  # network, HTTP, layout: all handled the same way, one resort at a time
            why = f"{type(e).__name__}: {e}"[:110]
            old = previous.get(rid)
            if old and still_good(old, now):
                held = {k: v for k, v in old.items() if k != "publishedAt"}
                held.setdefault("sourceUpdatedAt", None)  # written before these fields existed
                held.setdefault("fetchedAt", held["updatedAt"])
                return rid, held, "kept", why
            return rid, None, "failed", why

    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        rows = list(pool.map(one, resorts.items()))
    return {rid: entry for rid, entry, _, _ in rows if entry}, rows


def all_parsers() -> dict:
    gunstock_source = ("https://www.gunstock.com/winter/snow-report/", gunstock)
    return {**RESORTS, "gunstock": gunstock_source, **feed_parsers(), **generic_parsers()}


def enabled_sources(config: dict) -> tuple[dict, set]:
    """Parsers and allowed hosts of the groups that are switched on. Anything not listed is off."""
    groups = [g for g in config["groups"].values() if g.get("enabled") is True]
    ids = {rid for g in groups for rid in g["resorts"]}
    hosts = {h for g in groups for h in g["hosts"]}
    return {rid: p for rid, p in all_parsers().items() if rid in ids}, hosts


def host_limits(config: dict) -> dict:
    return {h: g["maxBytes"] for g in config["groups"].values() if g.get("enabled") is True and "maxBytes" in g
            for h in g["hosts"]}


def run(dry: bool, out_path: Path = OUT) -> int:
    config = json.loads(SOURCES.read_text(encoding="utf-8"))
    resorts, hosts = enabled_sources(config)
    fetcher = Fetcher(hosts, limits=host_limits(config))
    out, rows = scrape_all(resorts, load_previous(out_path), datetime.now(timezone.utc), fetcher.get)
    for rid, entry, kind, why in sorted(rows):
        numbers = {k: entry[k] for k in FIELDS} if entry else ""
        lists = " + ".join(f"{len(entry[k])} {k}" for k in ("trails", "lifts") if entry and k in entry)
        times = f"report={entry.get('sourceUpdatedAt') or 'unknown'} fetched={entry.get('fetchedAt')}" if entry else ""
        print(f"{rid:32} {kind:9} {numbers} {lists} {times} {why}".rstrip())
    for host, n in sorted(fetcher.requests.items()):
        print(f"REQUESTS {host:36} {n} retries {fetcher.retries[host]}")
    print(f"REQUESTS total {sum(fetcher.requests.values())} retries {sum(fetcher.retries.values())} hosts {len(fetcher.requests)}")
    text = encode(out)
    tally = {k: sum(r[2] == k for r in rows) for k in ("per-trail", "summary", "kept", "failed")}
    both = sum(r[2] == "per-trail" and "trails" in r[1] and "lifts" in r[1] for r in rows)
    print(f"\nSUMMARY of {len(rows)} enabled resorts: (a) per-trail/lift {tally['per-trail']} "
          f"({both} with both), (b) summary only {tally['summary']}, (c) kept stale {tally['kept']}, "
          f"(d) failed {tally['failed']}; all others disabled or unsupported. File {len(text)} chars.")
    if not dry:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, out_path)
        print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", type=Path, default=OUT, help="previous file and destination")
    args = ap.parse_args()
    sys.exit(run(args.dry_run, args.out))
