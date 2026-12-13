#!/usr/bin/env python3
"""
MoveKL continuous polling collector (HISTORY path).

Polls data.gov.my GTFS-Realtime vehicle-position feeds and keeps every
response unchanged (gzip-compressed .pb files), plus one JSON line per fetch
in a daily manifest. Nothing is decoded into a database here: Airflow will
process these raw files later, so everything downstream can be rebuilt.

Rate limit: data.gov.my allows 4 requests/minute for the GTFS Realtime API
(without a token). The collector makes ONE request every REQUEST_GAP_SEC
seconds, rotating through the configured feeds:
    2 feeds, gap 15 s  ->  each feed every 30 s  (4 req/min total)
    3 feeds, gap 15 s  ->  each feed every 45 s  (4 req/min total)
On HTTP 429 it pauses all requests (the limit is shared) and backs off.

Run:   python collector.py            (forever, used by systemd)
       python collector.py --once     (one request per feed, then exit)
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import os
import shutil
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

try:  # decoding is only used for the manifest stats; raw bytes are saved regardless
    from google.transit import gtfs_realtime_pb2
except ImportError:  # pragma: no cover
    gtfs_realtime_pb2 = None

# --------------------------------------------------------------------------
# Configuration (environment variables, see collector.env.example)
# --------------------------------------------------------------------------
BASE_URL = os.environ.get(
    "MOVEKL_BASE_URL", "https://api.data.gov.my/gtfs-realtime/vehicle-position"
).rstrip("/")

# The "/" before "?" matters: without it data.gov.my answers "301 Moved Permanently"
# and every poll costs two requests against the 4/min limit (checked 14 Dec 2026).
FEED_PATHS = {
    "rapid-bus-kl": "/prasarana/?category=rapid-bus-kl",
    "rapid-bus-mrtfeeder": "/prasarana/?category=rapid-bus-mrtfeeder",
    "ktmb": "/ktmb",  # not checked yet - test for a redirect before enabling it
}

DATA_DIR = Path(os.environ.get("MOVEKL_DATA_DIR", "/data/movekl/raw"))
FEEDS = [f.strip() for f in os.environ.get(
    "MOVEKL_FEEDS", "rapid-bus-kl,rapid-bus-mrtfeeder").split(",") if f.strip()]
REQUEST_GAP_SEC = float(os.environ.get("MOVEKL_REQUEST_GAP_SEC", "15"))
TIMEOUT_SEC = float(os.environ.get("MOVEKL_TIMEOUT_SEC", "20"))
MIN_FREE_GB = float(os.environ.get("MOVEKL_MIN_FREE_GB", "2"))
API_TOKEN = os.environ.get("DATA_GOV_MY_TOKEN", "").strip()
MAX_BACKOFF_SEC = 600

log = logging.getLogger("movekl-collector")
_stop = False


def _handle_stop(signum, _frame):
    global _stop
    _stop = True
    log.info("signal %s received, stopping after current request", signum)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def feed_stats(content: bytes) -> dict:
    """Light decode for the manifest: feed timestamp, vehicle count, trip_id coverage."""
    if gtfs_realtime_pb2 is None:
        return {"decode": "skipped (gtfs-realtime-bindings not installed)"}
    try:
        msg = gtfs_realtime_pb2.FeedMessage()
        msg.ParseFromString(content)
        vehicles = [e.vehicle for e in msg.entity if e.HasField("vehicle")]
        return {
            "feed_timestamp": int(msg.header.timestamp) or None,
            "entities": len(msg.entity),
            "vehicles": len(vehicles),
            "with_trip_id": sum(1 for v in vehicles if v.trip.trip_id),
            "with_route_id": sum(1 for v in vehicles if v.trip.route_id),
        }
    except Exception as exc:  # raw file is still saved
        return {"decode_error": f"{type(exc).__name__}: {exc}"}


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def append_manifest(record: dict) -> None:
    day = record["fetched_at"][:10]
    path = DATA_DIR / "manifest" / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, separators=(",", ":")) + "\n")


class Collector:
    def __init__(self) -> None:
        unknown = [f for f in FEEDS if f not in FEED_PATHS]
        if unknown:
            raise SystemExit(f"Unknown feed(s) {unknown}; choose from {list(FEED_PATHS)}")
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "MoveKL-FYP-collector/1.0 (UNITEN final year project)"
        if API_TOKEN:
            self.session.headers["Authorization"] = f"Token {API_TOKEN}"
        self.last_hash: dict[str, str] = {}
        self.backoff_429 = 0
        self.warned_redirect: set = set()  # feeds we already warned about

    # ------------------------------------------------------------------
    def fetch(self, feed: str) -> float:
        """Fetch one feed once. Returns extra seconds to pause (0 normally)."""
        now = utcnow()
        url = BASE_URL + FEED_PATHS[feed]
        rec: dict = {"fetched_at": now.isoformat(timespec="seconds"), "feed": feed}
        t0 = time.monotonic()
        try:
            resp = self.session.get(url, timeout=TIMEOUT_SEC)
        except requests.RequestException as exc:
            rec.update(status="network_error", error=f"{type(exc).__name__}: {exc}")
            append_manifest(rec)
            log.warning("%s network error: %s", feed, exc)
            return 0
        rec["latency_ms"] = int((time.monotonic() - t0) * 1000)
        rec["http_status"] = resp.status_code

        # requests follows redirects silently; record them, because each one is an
        # extra request against the rate limit and means the API address has moved.
        if resp.history:
            rec["redirects"] = [r.status_code for r in resp.history]
            rec["final_url"] = resp.url
            if feed not in self.warned_redirect:
                self.warned_redirect.add(feed)
                log.warning("%s was redirected %s to %s - update FEED_PATHS to that address "
                            "so each poll is a single request", feed, rec["redirects"], resp.url)

        if resp.status_code == 429:
            self.backoff_429 += 1
            retry_after = resp.headers.get("Retry-After", "")
            pause = float(retry_after) if retry_after.isdigit() else min(
                60 * 2 ** (self.backoff_429 - 1), MAX_BACKOFF_SEC)
            rec.update(status="rate_limited", pause_sec=pause)
            append_manifest(rec)
            log.warning("%s HTTP 429 (rate limited) -> pausing all feeds %.0fs", feed, pause)
            return pause
        self.backoff_429 = 0

        if resp.status_code != 200 or not resp.content:
            rec.update(status="http_error", bytes=len(resp.content),
                       error=resp.text[:200] if resp.content else "empty body")
            append_manifest(rec)
            log.warning("%s HTTP %s (%d bytes)", feed, resp.status_code, len(resp.content))
            return 0

        content = resp.content
        digest = hashlib.sha256(content).hexdigest()
        rec.update(bytes=len(content), sha256=digest, **feed_stats(content))

        if self.last_hash.get(feed) == digest:
            rec["status"] = "duplicate"  # feed not refreshed since last poll; no file kept
            append_manifest(rec)
            log.info("%s unchanged since last poll (duplicate, not saved)", feed)
            return 0

        free_gb = shutil.disk_usage(DATA_DIR).free / 1e9
        if free_gb < MIN_FREE_GB:
            rec.update(status="disk_full", free_gb=round(free_gb, 2))
            append_manifest(rec)
            log.error("only %.1f GB free on %s - NOT saving. Free up space!", free_gb, DATA_DIR)
            return 0

        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        rel = Path("vehicle_positions") / feed / now.strftime("%Y/%m/%d") / f"{feed}_{stamp}.pb.gz"
        write_atomic(DATA_DIR / rel, gzip.compress(content, compresslevel=6))
        self.last_hash[feed] = digest
        rec.update(status="saved", file=str(rel))
        append_manifest(rec)
        log.info("%s saved %.1f KB, %s vehicles (%s with trip_id)", feed, len(content) / 1024,
                 rec.get("vehicles", "?"), rec.get("with_trip_id", "?"))
        return 0

    # ------------------------------------------------------------------
    def run(self, once: bool = False) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        log.info("starting: feeds=%s gap=%.0fs (each feed every %.0fs) data_dir=%s token=%s",
                 FEEDS, REQUEST_GAP_SEC, REQUEST_GAP_SEC * len(FEEDS), DATA_DIR,
                 "yes" if API_TOKEN else "no")
        i = 0
        while not _stop:
            start = time.monotonic()
            feed = FEEDS[i % len(FEEDS)]
            pause = self.fetch(feed)
            i += 1
            if once and i >= len(FEEDS):
                break
            wait = max(0.0, REQUEST_GAP_SEC - (time.monotonic() - start)) + pause
            end = time.monotonic() + wait
            while not _stop and time.monotonic() < end:  # sleep in small steps so stop is quick
                time.sleep(min(1.0, end - time.monotonic()))
        log.info("stopped")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--once", action="store_true", help="fetch each feed once, then exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    Collector().run(once=args.once)


if __name__ == "__main__":
    main()
