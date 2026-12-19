"""Writes a small synthetic open_trails.json for the workflow test. No network."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

config = json.loads((Path(__file__).resolve().parent.parent / "sources.json").read_text(encoding="utf-8"))
group = config["groups"]["custom"]
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
entry = {"openTrails": 1, "totalTrails": 2, "openLifts": 1, "totalLifts": 1,
         "sourceUrl": f"https://{group['hosts'][0]}/",
         "sourceUpdatedAt": None, "fetchedAt": NOW, "updatedAt": NOW}
Path(sys.argv[1]).write_text(json.dumps({r: entry for r in group["resorts"]}, separators=(",", ":")), encoding="utf-8")
