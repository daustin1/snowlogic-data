"""When a resort says its own report was written. Unknown is an answer; nothing is guessed.

Each source has its own pattern, so a forecast date or an event time elsewhere on a page is not
taken for the report's. Times carry no zone and often no year.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

AHEAD = timedelta(minutes=15)   # clock slack; a report "from the future" is not believed
OLDEST = timedelta(days=180)    # older than this, a missing year has been guessed wrong

MON = r"(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
CLOCK = r"(?P<hour>\d{1,2}):(?P<minute>\d\d)\s*(?P<half>[ap])\.?m"
NUMERIC = re.compile(r"updated:?\s+(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4}),?\s+" + CLOCK, re.I)
NAMED = re.compile(r"updated:?\s+(?:[a-z]+day,?\s+)?" + MON + r"\s+(?P<day>\d{1,2})\s*(?:-|at)?\s*" + CLOCK, re.I)
CLOCK_FIRST = re.compile(r"updated:?\s+" + CLOCK + r",\s*" + MON + r"\s+(?P<day>\d{1,2}),\s*(?P<year>\d{4})", re.I)
WEEKDAY = re.compile(r"(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+" + MON + r"\s+(?P<day>\d{1,2})\s+at\s+" + CLOCK, re.I)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()

EASTERN, CENTRAL, MOUNTAIN = -5, -6, -7   # standard-time offsets
STAMPS = {
    "camp_fortune": (NAMED, EASTERN), "cannon": (NAMED, EASTERN), "gunstock": (NUMERIC, EASTERN),
    "jay": (WEEKDAY, EASTERN), "waterville": (CLOCK_FIRST, EASTERN),
    "smugglers_notch_resort": (NUMERIC, EASTERN), "crystalridge": (NAMED, CENTRAL),
    "littleswitzerland": (NAMED, CENTRAL), "nordicmountain": (NAMED, CENTRAL), "snowbasin": (NAMED, MOUNTAIN),
}


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_utc(local: datetime, standard: int) -> datetime:
    """US and Canadian daylight time: second Sunday of March to first Sunday of November, 2 a.m."""
    def sunday(month, nth):
        first = datetime(local.year, month, 1, 2)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))

    offset = standard + (1 if sunday(3, 2) <= local < sunday(11, 1) else 0)
    return (local - timedelta(hours=offset)).replace(tzinfo=timezone.utc)


def believable(t: datetime, now: datetime) -> bool:
    return now - OLDEST <= t <= now + AHEAD


def source_time(rid: str, text: str, now: datetime) -> Optional[str]:
    """The report time printed on the page, in UTC, or None."""
    if rid not in STAMPS:
        return None
    pattern, zone = STAMPS[rid]
    m = pattern.search(text)
    if not m:
        return None
    g = m.groupdict()
    month = int(g["month"]) if g["month"].isdigit() else MONTHS.index(g["month"].lower()) + 1
    hour = int(g["hour"])
    if not 1 <= hour <= 12:
        return None
    hour = hour % 12 + (12 if g["half"].lower() == "p" else 0)
    years = [int(g["year"])] if g.get("year") else [now.year, now.year - 1]
    for year in years:
        try:
            t = to_utc(datetime(year, month, int(g["day"]), hour, int(g["minute"])), zone)
        except ValueError:
            continue
        if believable(t, now):
            return iso(t)
    return None
