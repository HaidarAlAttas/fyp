"""
Lesson 5 - Survive the real world
Goal: a loop that never dies on errors, backs off when rate-limited, and does not
save the same snapshot twice.

Run:  python step5_errors.py
Stop: Ctrl+C
"""
import gzip
import hashlib
import time
from datetime import datetime, timezone

import requests

from step3_save import snapshot_path, write_atomic
from step4_loop import FEEDS, REQUEST_GAP_SEC

FEEDS["broken"] = FEEDS["rapid-bus-kl"].replace("rapid-bus-kl", "does-not-exist")

MAX_BACKOFF_SEC = 600


def backoff_seconds(consecutive_429s: int) -> float:
    """How long to pause after the Nth HTTP 429 in a row: 60, 120, 240, ... max 600."""
    # WHY exponential backoff: if we are over the limit (or the server is struggling),
    # retrying straight away makes it worse. Doubling the wait each time backs off fast,
    # and the cap means we still recover by ourselves within 10 minutes.
    return min(60 * 2 ** (consecutive_429s - 1), MAX_BACKOFF_SEC)


class Collector:
    def __init__(self) -> None:
        # WHY a Session: it keeps the connection to data.gov.my open between requests
        # (no new TLS handshake every 15 s, so faster and lighter for both sides), and
        # headers set here are sent with every request.
        self.session = requests.Session()
        # WHY a User-Agent: being polite - the API owner can see who is calling.
        self.session.headers["User-Agent"] = "MoveKL-FYP-collector-practice/1.0"
        self.last_hash = {}  # feed name -> SHA-256 of the last snapshot we saved
        self.consecutive_429s = 0

    def fetch_once(self, feed: str) -> float:
        """Fetch one feed once. Returns extra seconds to pause (normally 0)."""
        fetched_at = datetime.now(timezone.utc)

        # WHY try/except around the request: Wi-Fi drops, DNS fails, the server times
        # out... A 6-month collector WILL see all of these. Report it and try again next
        # round instead of crashing.
        try:
            response = self.session.get(FEEDS[feed], timeout=20)
        except requests.RequestException as exc:
            print(f"  {feed}: network error ({type(exc).__name__}) - will retry next round")
            return 0

        # WHY treat 429 specially: the rate limit is SHARED by all feeds, so we pause
        # everything, not just this feed. If the server says how long to wait (the
        # Retry-After header), we obey it.
        if response.status_code == 429:
            self.consecutive_429s += 1
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                pause = float(retry_after)
            else:
                pause = backoff_seconds(self.consecutive_429s)
            print(f"  {feed}: HTTP 429 (rate limited) - pausing everything for {pause:.0f}s")
            return pause
        self.consecutive_429s = 0

        if response.status_code != 200 or not response.content:
            print(f"  {feed}: HTTP {response.status_code} - skipped, will retry next round")
            return 0

        raw = response.content

        # WHY a hash: the feed refreshes every 30 s and we also poll every 30 s, so
        # sometimes we receive the SAME snapshot twice. Saving it twice wastes disk and
        # would count those buses twice in your delay statistics. A SHA-256 hash is a
        # 64-character fingerprint of the bytes: same bytes -> same hash.
        # WHY hash the raw bytes and not the .gz file: gzip writes the current time into
        # its header, so two identical snapshots give two DIFFERENT .gz files.
        digest = hashlib.sha256(raw).hexdigest()
        if self.last_hash.get(feed) == digest:
            print(f"  {feed}: same as last time (duplicate) - not saved")
            return 0

        path = snapshot_path(feed, fetched_at)
        write_atomic(path, gzip.compress(raw))
        # WHY remember the hash only AFTER a successful save: if saving had failed, the
        # next identical response must still be saved.
        self.last_hash[feed] = digest
        print(f"  {feed}: saved {len(raw) / 1024:.1f} KB -> {path.name}")
        return 0

    def run(self) -> None:
        names = list(FEEDS)
        i = 0
        print(f"Polling {names}, one request every {REQUEST_GAP_SEC}s. Ctrl+C to stop.")
        try:
            while True:
                start = time.monotonic()
                pause = self.fetch_once(names[i % len(names)])
                i += 1
                elapsed = time.monotonic() - start
                time.sleep(max(0.0, REQUEST_GAP_SEC - elapsed) + pause)
        except KeyboardInterrupt:
            print("\nStopped by you.")


if __name__ == "__main__":
    Collector().run()

# ---------------------------------------------------------------------------------
# YOUR TURN
# 1. Run it, turn Wi-Fi off for 20 s, then on again. Compare with lesson 4.
# 2. Add a broken feed to see the error path. Just below the imports, add:
#        FEEDS["broken"] = FEEDS["rapid-bus-kl"].replace("rapid-bus-kl", "does-not-exist")
#    What does the API answer, and what does the loop do? (Remove the line afterwards.)
#    Notice: with 3 feeds it is still 4 requests per minute in total. Why?
# 3. Unit test (Software Construction skills!). Create test_step5.py:
#        from step5_errors import backoff_seconds
#        assert backoff_seconds(1) == 60
#        ...
#        print("all tests passed")
#    Test 1, 2, 3 and a big number like 10 (it should be capped at 600).
#    Run:  python test_step5.py
#    WHY is this function so easy to test? (No network, no files, no clock: input -> output.)
# 4. Don't trigger a real 429 on purpose. Instead explain: why do we reset
#    consecutive_429s to 0 after a normal response?
