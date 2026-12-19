#!/usr/bin/env python3
"""Checks a collected open_trails.json before it is published. Standard library only.

The collected file is data from an untrusted step: it is parsed as JSON, every field is
checked, and what gets published is re-written from the parsed values. On any failure nothing
is written, so the last published file stays.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "tools" / "sources.json"
CATALOG = ROOT / "tools" / "resort_ids.json"   # a second, separate list of the ids that may appear
MAX_BYTES = 230_000            # readers refuse more than 256 KB
COUNTS = ("openTrails", "totalTrails", "openLifts", "totalLifts")
KEYS = {*COUNTS, "sourceUrl", "updatedAt", "sourceUpdatedAt", "fetchedAt", "trails", "lifts"}
STATUSES = {"open", "groomed", "closed"}
MAX_AGE = timedelta(hours=36)
ID = re.compile(r"[a-z0-9_]{1,64}")
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


class Invalid(Exception):
    pass


def require(ok: bool, why: str) -> None:
    if not ok:
        raise Invalid(why)


def unique(pairs):
    d = dict(pairs)
    require(len(d) == len(pairs), "duplicate key")
    return d


def parse(raw: bytes) -> dict:
    require(len(raw) <= MAX_BYTES, f"{len(raw)} bytes, limit {MAX_BYTES}")

    def constant(c):
        raise Invalid(f"non-standard number {c}")

    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise Invalid(f"not valid JSON: {type(e).__name__}")
    require(isinstance(data, dict), "root is not an object")
    return data


def when(stamp) -> datetime:
    require(isinstance(stamp, str) and STAMP.fullmatch(stamp) is not None, f"bad timestamp {stamp!r}"[:60])
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        raise Invalid("impossible date")


def check_entry(rid: str, e, hosts: set, now: datetime) -> None:
    require(isinstance(e, dict) and set(e) <= KEYS, f"{rid}: unexpected fields")
    require(all(k in e for k in (*COUNTS, "sourceUrl", "updatedAt", "sourceUpdatedAt", "fetchedAt")),
            f"{rid}: missing fields")
    for k in COUNTS:
        v = e[k]
        require(v is None or (type(v) is int and 0 <= v <= 1000), f"{rid}: {k} out of range")
    for o, t in (("openTrails", "totalTrails"), ("openLifts", "totalLifts")):
        require(e[o] is None or e[t] is None or e[o] <= e[t], f"{rid}: {o} exceeds {t}")
    require(e["openTrails"] is not None or e["openLifts"] is not None, f"{rid}: no counts")
    url = e["sourceUrl"]
    require(isinstance(url, str) and len(url) <= 300, f"{rid}: bad sourceUrl")
    o = urlsplit(url)
    require(o.scheme == "https" and o.netloc in hosts, f"{rid}: sourceUrl not an approved https host")
    fetched = when(e["fetchedAt"])
    require(now - MAX_AGE <= fetched <= now + timedelta(minutes=10), f"{rid}: fetchedAt out of range")
    # An old report is publishable: its true age is what makes readers stop trusting it.
    written = e["sourceUpdatedAt"]
    require(written is None or when(written) <= fetched + timedelta(minutes=15), f"{rid}: report time in the future")
    require(e["updatedAt"] == (written or e["fetchedAt"]), f"{rid}: updatedAt is not the report's time")
    for key in ("trails", "lifts"):
        names = e.get(key, {})
        require(isinstance(names, dict) and len(names) <= 500, f"{rid}: bad {key}")
        for name, status in names.items():
            require(0 < len(name) <= 80 and name.isprintable() and isinstance(status, str) and status in STATUSES,
                    f"{rid}: bad {key} entry")


def validate(new: dict, previous: dict, config: dict, catalog: set, now: datetime) -> None:
    groups = [g for g in config["groups"].values() if g.get("enabled") is True]
    enabled = {r for g in groups for r in g["resorts"]}
    hosts = {h for g in groups for h in g["hosts"]}
    require(bool(new), "empty dataset")
    for rid, e in new.items():
        require(ID.fullmatch(rid) is not None and rid in catalog, f"unknown resort id {rid[:64]!r}")
        require(rid in enabled, f"{rid}: its source is not enabled")
        check_entry(rid, e, hosts, now)

    # Compare with what is published, counting only enabled sources: dropping a disabled one is intended.
    had = {}
    for rid, e in previous.items():
        if rid in enabled and isinstance(e, dict):
            try:
                had[rid] = when(e.get("fetchedAt") or e.get("updatedAt"))
            except Invalid:
                pass
    fresh = {r for r, at in had.items() if now - at <= MAX_AGE}
    require(len(fresh & set(new)) * 2 >= len(fresh), "more than half of the current resorts disappeared")
    for rid, at in had.items():
        require(rid not in new or when(new[rid]["fetchedAt"]) >= at, f"{rid}: older than what is published")


def encode(data: dict) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).replace('},"', '},\n"') + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--new", type=Path, required=True)
    ap.add_argument("--previous", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        require(a.new.is_file() and not a.new.is_symlink(), "collected file missing")
        require(a.new.stat().st_size <= MAX_BYTES, "collected file too large")
        data = parse(a.new.read_bytes())
        try:
            previous = json.loads(a.previous.read_text(encoding="utf-8"))
            previous = previous if isinstance(previous, dict) else {}
        except (OSError, ValueError):
            previous = {}
        config = json.loads(SOURCES.read_text(encoding="utf-8"))
        catalog = set(json.loads(CATALOG.read_text(encoding="utf-8")))
        now = datetime.now(timezone.utc)
        validate(data, previous, config, catalog, now)
        published = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        data = {rid: {**e, "publishedAt": published} for rid, e in data.items()}
        text = encode(data)
        require(len(text.encode("utf-8")) <= MAX_BYTES, "published form too large")
    except Invalid as e:
        print(f"REJECTED: {e}", file=sys.stderr)
        return 1
    tmp = a.out.with_name(a.out.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, a.out)
    print(f"accepted {len(data)} resorts, {len(text)} chars")
    return 0


if __name__ == "__main__":
    sys.exit(main())
