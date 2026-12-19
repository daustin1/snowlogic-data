import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import validate_trails as v  # noqa: E402

NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
CONFIG = {"groups": {"a": {"enabled": True, "resorts": ["jay", "cannon"], "hosts": ["r.example"]},
                     "b": {"enabled": False, "resorts": ["retired"], "hosts": ["v.example"]}}}
IDS = {"jay", "cannon", "retired"}


def entry(**kw):
    at = kw.get("updatedAt", "2026-12-19T11:00:00Z")
    return {"openTrails": 2, "totalTrails": 9, "openLifts": 1, "totalLifts": 3,
            "sourceUrl": "https://r.example/x", "updatedAt": at, "sourceUpdatedAt": None, "fetchedAt": at, **kw}


class Validation(unittest.TestCase):
    def rejects(self, new, previous=None):
        with self.assertRaises(v.Invalid):
            v.validate(new, previous or {}, CONFIG, IDS, NOW)

    def test_accepts_detailed_summary_missing_and_confirmed_zero(self):
        v.validate({"jay": entry(trails={"alpha": "open"}), "cannon": entry(totalTrails=None, openLifts=None)},
                   {}, CONFIG, IDS, NOW)
        v.validate({"jay": entry(openTrails=0, openLifts=0)}, {}, CONFIG, IDS, NOW)

    def test_rejects_bad_entries(self):
        for bad in (entry(openTrails=-1), entry(openTrails=True), entry(openTrails="2"), entry(openTrails=10),
                    entry(openTrails=None, openLifts=None), entry(extra=1), entry(sourceUrl="http://r.example/x"),
                    entry(sourceUrl="https://evil.example/x"), entry(updatedAt="yesterday"),
                    entry(updatedAt="2026-12-17T00:00:00Z"), entry(updatedAt="2026-12-20T00:00:00Z"),
                    entry(trails={"a": "maybe"}), entry(trails={"a" * 81: "open"}), entry(trails=[]), "text"):
            self.rejects({"jay": bad})

    def test_rejects_wrong_datasets(self):
        self.rejects({})
        self.rejects({"../etc": entry()})
        self.rejects({"nobody": entry()})
        self.rejects({"retired": entry()})  # disabled source
        self.rejects({"jay": entry(updatedAt="2026-12-19T01:00:00Z")}, {"jay": entry()})  # rollback

    def test_guards_the_published_set_but_lets_disabled_sources_go(self):
        v.validate({"jay": entry()}, {"jay": entry(), "retired": entry()}, CONFIG, IDS, NOW)
        config = {"groups": {"a": {"enabled": True, "resorts": ["jay", "cannon", "x"], "hosts": ["r.example"]}}}
        with self.assertRaises(v.Invalid):
            v.validate({"jay": entry()}, {r: entry() for r in ("jay", "cannon", "x")}, config, IDS | {"x"}, NOW)

    def test_rejects_malformed_json(self):
        for raw in (b"", b"[]", b"{", b'{"a":1,"a":2}', b'{"a":NaN}', b"\xff", b" " * (v.MAX_BYTES + 1),
                    b"[" * 100_000):
            with self.assertRaises(v.Invalid, msg=raw[:20]):
                v.parse(raw)

    def test_a_rejected_file_leaves_the_published_one_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            new, old = Path(d, "new.json"), Path(d, "old.json")
            new.write_text("{", encoding="utf-8")
            old.write_text("keep me", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(1, v.main(["--new", str(new), "--previous", str(old), "--out", str(old)]))
            self.assertEqual("keep me", old.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
