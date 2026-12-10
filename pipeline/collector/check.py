#!/usr/bin/env python3
"""
Quick health check for the MoveKL collector.

    python check.py              # today (UTC)
    python check.py 2026-12-07   # a given UTC day

Reads the daily manifest and prints, per feed: how many polls were saved,
duplicate, rate-limited (429) or failed, the last successful save, average
vehicles per snapshot and how many vehicles carried a trip_id.
"""
import json
import os
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(os.environ.get("MOVEKL_DATA_DIR", "/data/movekl/raw"))
day = sys.argv[1] if len(sys.argv) > 1 else datetime.now(timezone.utc).strftime("%Y-%m-%d")
manifest = DATA_DIR / "manifest" / f"{day}.jsonl"

if not manifest.exists():
    sys.exit(f"No manifest for {day} at {manifest}")

status = defaultdict(Counter)
last_saved, vehicles, trip_ids = {}, defaultdict(list), defaultdict(int)
for line in manifest.read_text(encoding="utf-8").splitlines():
    r = json.loads(line)
    f = r["feed"]
    status[f][r["status"]] += 1
    if r["status"] == "saved":
        last_saved[f] = r["fetched_at"]
        if "vehicles" in r:
            vehicles[f].append(r["vehicles"])
            trip_ids[f] += r.get("with_trip_id", 0)

print(f"Manifest {manifest}  (times are UTC; KL = UTC+8)\n")
for f in sorted(status):
    c = status[f]
    v = vehicles[f]
    avg = sum(v) / len(v) if v else 0
    pct = 100 * trip_ids[f] / sum(v) if v and sum(v) else 0
    print(f"{f}")
    print(f"  saved={c['saved']} duplicate={c['duplicate']} rate_limited={c['rate_limited']} "
          f"http_error={c['http_error']} network_error={c['network_error']} disk_full={c['disk_full']}")
    print(f"  last saved: {last_saved.get(f, '-')}")
    print(f"  avg vehicles/snapshot: {avg:.0f}   vehicles with trip_id: {pct:.1f}%\n")

usage = shutil.disk_usage(DATA_DIR)
size = sum(p.stat().st_size for p in (DATA_DIR / "vehicle_positions").rglob("*.pb.gz"))
print(f"Raw data so far: {size / 1e9:.2f} GB   disk free: {usage.free / 1e9:.1f} GB")
