"""Saved, synthetic fixtures: no test touches a resort website."""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
import scrape_trails as st  # noqa: E402

CONFIG = json.loads((TOOLS / "sources.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)


class AdaptersParse(unittest.TestCase):
    def test_feed(self):
        entry = {"OperatingStatus": "Open", "SnowReport": {"LastUpdate": "2026-12-19T11:00:00+00:00"},
                 "MountainAreas": [{"Name": "Front", "Trails": [{"Name": "Alpha", "StatusEnglish": "open"}],
                                    "Lifts": [{"Name": "Summit", "StatusEnglish": "open"}]}]}
        self.assertEqual((1, 1, 1, 1), tuple(st.feed_entry(entry, NOW)[k] for k in st.FIELDS))

    @staticmethod
    def feed(report, rows, area_counts=("1", "1")):
        return {"OperatingStatus": "Open",
                "SnowReport": {"LastUpdate": "2026-12-19T11:00:00+00:00", **report},
                "MountainAreas": [{"Name": "Front", "OpenTrailsCount": area_counts[0], "TotalTrailsCount": area_counts[1],
                                   "Trails": [{"Name": n, "StatusEnglish": s} for n, s in rows],
                                   "Lifts": [{"Name": "Summit", "StatusEnglish": "open"}]}]}

    def test_feed_prefers_confirmed_official_totals_and_keeps_every_run(self):
        rows = [("Alpha", "open"), ("Ski track", "open")]
        c = st.feed_entry(self.feed({"TotalOpenTrails": "1", "TotalTrails": "1"}, rows), NOW)
        self.assertEqual((1, 1), (c["openTrails"], c["totalTrails"]))
        self.assertEqual(2, len(c["trails"]))

    def test_feed_counts_rows_when_the_headline_is_not_confirmed(self):
        rows = [("Alpha", "open"), ("Beta", "upper_open"), ("Gamma", "groomers_choice")]
        for report in ({"TotalOpenTrails": "9", "TotalTrails": "9"}, {"TotalOpenTrails": "--"}, {}):
            c = st.feed_entry(self.feed(report, rows), NOW)
            self.assertEqual((2, 3), (c["openTrails"], c["totalTrails"]), report)

    def test_feed_needs_its_own_report_time(self):
        entry = self.feed({}, [("Alpha", "open")])
        del entry["SnowReport"]["LastUpdate"]
        entry["LastUpdate"] = "2026-12-19T11:00:00+00:00"
        with self.assertRaises(st.LayoutChanged):
            st.feed_entry(entry, NOW)

    def test_empty_or_broken_is_an_error_never_a_closure(self):
        for html in ("", "<html></html>"):
            with self.assertRaises(st.LayoutChanged):
                st.generic_counts(html, NOW.date())
        with self.assertRaises(st.LayoutChanged):
            st.generic_counts("<p>0 of 9 lifts open</p>", NOW.date())


class SourceSwitches(unittest.TestCase):
    def test_exactly_the_reviewed_resorts_are_collected(self):
        parsers, _ = st.enabled_sources(CONFIG)
        ids = json.loads((TOOLS / "resort_ids.json").read_text(encoding="utf-8"))
        self.assertEqual(39, len(parsers))
        self.assertEqual(set(ids), set(parsers))
        self.assertEqual(17, len(CONFIG["groups"]["mtnpowder"]["resorts"]))
        self.assertTrue({"gunstock", "jay", "waterville"} <= set(parsers))

    def test_the_feed_has_room_to_grow(self):
        self.assertEqual({"www.mtnpowder.com": 8_000_000}.items() <= st.host_limits(CONFIG).items(), True)

    def test_every_parser_is_listed_in_exactly_one_group(self):
        listed = [r for g in CONFIG["groups"].values() for r in g["resorts"]]
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual(set(st.all_parsers()), set(listed))

    def test_every_source_url_is_allowed_by_its_own_group(self):
        parsers = st.all_parsers()
        for group in CONFIG["groups"].values():
            for rid in group["resorts"]:
                self.assertIn(st.urlsplit(parsers[rid][0]).netloc, group["hosts"], rid)

    def test_anything_not_explicitly_enabled_is_off(self):
        self.assertEqual(({}, set()), st.enabled_sources({"groups": {"x": {"resorts": ["jay"], "hosts": ["a"]}}}))


class Collection(unittest.TestCase):
    def test_last_good_entry_survives_a_failure_and_disabled_ones_are_dropped(self):
        old = {"openTrails": 1, "totalTrails": 2, "openLifts": 1, "totalLifts": 1,
               "sourceUrl": "https://a", "updatedAt": "2026-12-19T00:00:00Z"}

        def fail(_get):
            raise st.Blocked("no")

        out, rows = st.scrape_all({"jay": ("https://a", fail)}, {"jay": old, "retired": old}, NOW, None)
        self.assertEqual({"jay": {**old, "sourceUpdatedAt": None, "fetchedAt": old["updatedAt"]}}, out)
        self.assertEqual("kept", rows[0][2])


if __name__ == "__main__":
    unittest.main()
