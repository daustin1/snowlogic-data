"""sourceUpdatedAt, fetchedAt and publishedAt stay three different things."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import report_time as rt  # noqa: E402
import scrape_trails as st  # noqa: E402
import validate_trails as v  # noqa: E402

NOW = datetime(2026, 12, 19, 18, tzinfo=timezone.utc)
URL = "https://www.gunstock.com/winter/snow-report/"


def collect(text, now=NOW, previous=None):
    def parse(get):
        get(URL)
        return st.result(2, 9, 1, 3)

    out, _ = st.scrape_all({"gunstock": (URL, parse)}, previous or {}, now, lambda u: f"<p>{text}</p>")
    return out["gunstock"]


class ReportTimes(unittest.TestCase):
    def test_every_source_format(self):
        cases = {"gunstock": ("Updated 12/17/2026 04:00pm", "2026-12-17T21:00:00Z"),
                 "cannon": ("Last Updated: Saturday Dec 19 at 8:40 a.m.", "2026-12-19T13:40:00Z"),
                 "jay": ("Saturday December 19 at 7:37 AM", "2026-12-19T12:37:00Z"),
                 "waterville": ("Updated: 07:39am, December 19, 2026", "2026-12-19T12:39:00Z"),
                 "camp_fortune": ("Updated Friday, Dec 18 at 3:55 PM", "2026-12-18T20:55:00Z"),
                 "crystalridge": ("Updated: December 17 - 10:10am", "2026-12-17T16:10:00Z"),
                 "littleswitzerland": ("Updated: December 18 - 10:01pm", "2026-12-19T04:01:00Z"),
                 "nordicmountain": ("Updated: December 19 - 6:32am", "2026-12-19T12:32:00Z"),
                 "smugglers_notch_resort": ("Last Updated: 12/19/2026 6:10 am", "2026-12-19T11:10:00Z"),
                 "snowbasin": ("Last Updated: Dec 19 5:29 AM MT", "2026-12-19T12:29:00Z")}
        self.assertEqual(set(cases), set(rt.STAMPS))
        for rid, (text, expected) in cases.items():
            self.assertEqual(expected, rt.source_time(rid, text, NOW), rid)

    def test_daylight_time_and_the_year_boundary(self):
        april = datetime(2027, 4, 2, 20, tzinfo=timezone.utc)
        self.assertEqual("2027-04-02T12:00:00Z", rt.source_time("cannon", "Updated: Apr 2 at 8:00 am", april))
        january = datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
        self.assertEqual("2026-12-31T13:00:00Z", rt.source_time("cannon", "Updated: Dec 31 at 8:00 am", january))

    def test_a_stale_report_keeps_its_own_time(self):
        e = collect("Updated 12/17/2026 04:00pm")
        self.assertEqual("2026-12-17T21:00:00Z", e["sourceUpdatedAt"])
        self.assertEqual("2026-12-17T21:00:00Z", e["updatedAt"])
        self.assertEqual("2026-12-19T18:00:00Z", e["fetchedAt"])

    def test_missing_future_and_invalid_times_are_unknown(self):
        for text in ("Snow report", "Updated 12/20/2026 04:00pm", "Updated 02/30/2026 04:00pm",
                     "Updated 12/19/2026 29:00pm", "Updated: December 20 - 6:00am"):
            e = collect(text)
            self.assertIsNone(e["sourceUpdatedAt"], text)
            self.assertEqual(e["fetchedAt"], e["updatedAt"], text)

    def test_fetching_an_unchanged_report_again_does_not_freshen_it(self):
        first = collect("Updated 12/17/2026 04:00pm")
        later = collect("Updated 12/17/2026 04:00pm", NOW + timedelta(days=1), {"gunstock": first})
        self.assertEqual(first["updatedAt"], later["updatedAt"])
        self.assertGreater(later["fetchedAt"], first["fetchedAt"])

    def test_a_kept_entry_is_not_restamped(self):
        def broken(get):
            raise st.LayoutChanged("down")

        old = {"openTrails": 1, "totalTrails": 2, "openLifts": 1, "totalLifts": 1,
               "sourceUrl": URL, "updatedAt": "2026-12-19T03:00:00Z", "publishedAt": "2026-12-19T03:01:00Z"}
        out, _ = st.scrape_all({"gunstock": (URL, broken)}, {"gunstock": old}, NOW, lambda u: "")
        self.assertEqual("2026-12-19T03:00:00Z", out["gunstock"]["fetchedAt"])
        self.assertIsNone(out["gunstock"]["sourceUpdatedAt"])
        self.assertNotIn("publishedAt", out["gunstock"])

    def test_feed_times(self):
        def feed(stamp):
            return {"OperatingStatus": "Open", "SnowReport": {"LastUpdate": stamp},
                    "MountainAreas": [{"Name": "Front", "Trails": [{"Name": "A", "StatusEnglish": "open"}]}]}

        self.assertEqual("2026-12-19T11:00:00Z", st.feed_entry(feed("2026-12-19T06:00:00-05:00"), NOW)["sourceUpdatedAt"])
        self.assertIsNone(st.feed_entry(feed("2026-12-21T06:00:00-05:00"), NOW)["sourceUpdatedAt"])
        for bad in ("soon", None):
            with self.assertRaises(st.LayoutChanged):
                st.feed_entry(feed(bad), NOW)


class Publishing(unittest.TestCase):
    CONFIG = {"groups": {"a": {"enabled": True, "resorts": ["gunstock"], "hosts": ["www.gunstock.com"]}}}

    def check(self, entry, previous=None):
        v.validate({"gunstock": entry}, previous or {}, self.CONFIG, {"gunstock"}, NOW + timedelta(minutes=5))

    def test_the_validator_refuses_a_freshened_or_invented_time(self):
        good = collect("Updated 12/17/2026 04:00pm")
        self.check(good)
        for bad in (dict(good, updatedAt=good["fetchedAt"]), dict(good, sourceUpdatedAt="2026-12-21T00:00:00Z"),
                    dict(good, sourceUpdatedAt="today"), dict(good, fetchedAt="2026-12-15T00:00:00Z")):
            with self.assertRaises(v.Invalid):
                self.check(bad)

    def test_a_first_true_timestamp_is_not_a_rollback(self):
        old = {"updatedAt": "2026-12-19T15:00:00Z"}  # published by the old collector: collection time
        self.check(collect("Updated 12/17/2026 04:00pm"), {"gunstock": old})

    def test_published_at_is_added_by_the_publisher(self):
        now = datetime.now(timezone.utc)
        config = json.loads(v.SOURCES.read_text(encoding="utf-8"))
        entry = {**st.result(1, 2, 1, 1), "sourceUrl": "https://" + config["groups"]["custom"]["hosts"][0] + "/",
                 "sourceUpdatedAt": None, "fetchedAt": rt.iso(now), "updatedAt": rt.iso(now)}
        with tempfile.TemporaryDirectory() as d:
            new, out = Path(d, "new.json"), Path(d, "out.json")
            new.write_text(json.dumps({"jay": entry}), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, v.main(["--new", str(new), "--previous", str(new), "--out", str(out)]))
            done = json.loads(out.read_text(encoding="utf-8"))["jay"]
        self.assertGreaterEqual(done["publishedAt"], done["fetchedAt"])


if __name__ == "__main__":
    unittest.main()
