"""
Lesson 6 - Keep records you can trust
Goal: log properly, and write one manifest line for EVERY request (success or not),
so you can measure how complete your dataset is.

Run:  python step6_manifest.py
Stop: Ctrl+C
Then: open data/manifest/<UTC date>.jsonl
"""
import gzip
import hashlib
import json
import logging
import time
from datetime import datetime, timezone

import requests
from google.transit import gtfs_realtime_pb2

from step3_save import DATA_DIR, snapshot_path, write_atomic
from step4_loop import FEEDS
from step5_errors import Collector as BasicCollector
from step5_errors import backoff_seconds

# NEW: logging instead of print.
# WHY: every line automatically gets a timestamp and a level (INFO / WARNING / ERROR).
# On the server, systemd's journal keeps this output, and you can filter it, e.g.
# "show only warnings from last night".
log = logging.getLogger("collector")


def append_manifest(record: dict) -> None:
    """Add one line to data/manifest/YYYY-MM-DD.jsonl (UTC date)."""
    # WHY a manifest: the snapshot files only show what WORKED. The manifest records
    # every attempt, failures included, so you can prove how complete your data is:
    # "97% of expected snapshots on 12 Dec; 20 failed during a data.gov.my outage at
    # 3 am". That is your data quality report, and a result for your FYP report.
    # WHY JSON Lines (one JSON object per line): we only ever APPEND, never rewrite the
    # file; a crash can damage at most the last line; pandas reads it in one call:
    # pd.read_json(path, lines=True).
    # WHY one file per day: small files that match daily processing jobs.
    path = DATA_DIR / "manifest" / f"{record['fetched_at'][:10]}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")



def feed_stats(raw: bytes) -> dict:
    """Decode just enough to describe the snapshot in the manifest."""
    # WHY try/except here: the RAW file is the source of truth. If decoding ever fails
    # (an unusual or broken response), we still want the raw bytes saved, so a decode
    # problem must never stop the save.
    try:
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.ParseFromString(raw)
        vehicles = [e.vehicle for e in feed.entity if e.HasField("vehicle")]
        return {
            "feed_timestamp": feed.header.timestamp,
            "vehicles": len(vehicles),
            "with_trip_id": sum(1 for v in vehicles if v.trip.trip_id),
        }
    except Exception as exc:
        return {"decode_error": str(exc)}


# WHY "class Collector(BasicCollector)": inheritance. __init__ and run() are exactly the
# same as lesson 5, so we inherit them and only replace fetch_once().
class Collector(BasicCollector):
    def fetch_once(self, feed: str) -> float:
        fetched_at = datetime.now(timezone.utc)
        # NEW: every outcome fills in this record, and every path ends in append_manifest.
        record = {"fetched_at": fetched_at.isoformat(timespec="seconds"), "feed": feed}
        start = time.monotonic()

        try:
            response = self.session.get(FEEDS[feed], timeout=20)
        except requests.RequestException as exc:
            record.update(status="network_error", error=type(exc).__name__)
            append_manifest(record)
            # WHY log.warning("%s ...", feed) instead of an f-string: logging only builds
            # the message if it is actually shown, and tools can group identical templates.
            log.warning("%s network error: %s", feed, exc)
            return 0
        record["latency_ms"] = round((time.monotonic() - start) * 1000)
        record["http_status"] = response.status_code

        if response.status_code == 429:
            self.consecutive_429s += 1
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                pause = float(retry_after)
            else:
                pause = backoff_seconds(self.consecutive_429s)
            record.update(status="rate_limited", pause_sec=pause)
            append_manifest(record)
            log.warning("%s HTTP 429 - pausing everything for %.0fs", feed, pause)
            return pause
        self.consecutive_429s = 0

        if response.status_code != 200 or not response.content:
            record["status"] = "http_error"
            append_manifest(record)
            log.warning("%s HTTP %s", feed, response.status_code)
            return 0

        raw = response.content
        digest = hashlib.sha256(raw).hexdigest()
        record.update(bytes=len(raw), sha256=digest, **feed_stats(raw))

        if self.last_hash.get(feed) == digest:
            record["status"] = "duplicate"
            append_manifest(record)
            log.info("%s duplicate - not saved", feed)
            return 0

        path = snapshot_path(feed, fetched_at)
        write_atomic(path, gzip.compress(raw))
        self.last_hash[feed] = digest
        record.update(status="saved", file=str(path.relative_to(DATA_DIR)))
        append_manifest(record)
        log.info("%s saved %.1f KB, %s vehicles (%s with trip_id)", feed, len(raw) / 1024,
                 record.get("vehicles", "?"), record.get("with_trip_id", "?"))
        return 0


if __name__ == "__main__":
    # WHY set up logging here and not at the top of the file: the program that RUNS
    # decides where logs go. A file that is only imported should not.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s")
    Collector().run()

# ---------------------------------------------------------------------------------
# YOUR TURN
# 1. Run it for 2-3 minutes, then open data/manifest/<date>.jsonl (the date is UTC, so
#    before 8 am KL time it is still "yesterday"). Compare a "saved" line with a
#    "duplicate" line, if you got one. Which fields differ, and why?
# 2. Write summarize.py: read a manifest and print, per feed, how many lines have each
#    status, plus the % of vehicles with trip_id.
#    (Hints: json.loads on each line, collections.Counter.)
#    Then compare your version with pipeline/collector/check.py.
# 3. Completeness: if each feed is polled every 30 s, how many "saved" + "duplicate"
#    lines should ONE feed have in a full day? Write a formula for "% complete".
# 4. Optional (pip install pandas matplotlib): load the manifest with
#    pd.read_json(path, lines=True) and plot vehicles over time for rapid-bus-kl.
#    When is the peak?
