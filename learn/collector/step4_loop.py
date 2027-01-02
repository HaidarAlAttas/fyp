"""
Lesson 4 - Keep collecting
Goal: poll both bus feeds forever, at exactly the rate data.gov.my allows.

Run:  python step4_loop.py
Stop: Ctrl+C
"""
import gzip
import time
from datetime import datetime, timezone

import requests

from step3_save import DATA_DIR, snapshot_path, write_atomic  # reuse lesson 3

BASE = "https://api.data.gov.my/gtfs-realtime/vehicle-position"

# WHY a dict from feed name to URL: the name used for the folders and the URL now live
# together, so they can never get out of sync (lesson 3, YOUR TURN 3).
# The "/" before "?" matters: without it data.gov.my answers 301 (a redirect) and each
# request becomes two. See the redirect check you did on the server.

# this is an array so its like "key : value"
FEEDS = {
    "rapid-bus-kl": BASE + "/prasarana/?category=rapid-bus-kl",
    "rapid-bus-mrtfeeder": BASE + "/prasarana/?category=rapid-bus-mrtfeeder",
    # adding this adds another 15 sec to the counter makes it 45 seconds for each cycle losing a lot of details
    "ktmb" : BASE + "/ktmb"
}

# WHY 15 seconds: the GTFS Realtime API allows 4 requests per minute IN TOTAL.
# 60 s / 4 = one request every 15 s. Taking turns between 2 feeds means each feed is
# fetched every 30 s, the same rate the feeds update. More often would waste requests;
# less often would miss snapshots.
REQUEST_GAP_SEC = 15


def fetch_and_save(feed: str, url: str):
    """ ni untuk dapatkan file and then save it as path and panjang dia """
    fetched_at = datetime.now(timezone.utc)
    response = requests.get(url, timeout=20)
    response.raise_for_status()  # lesson 5 replaces this crash with proper handling
    path = snapshot_path(feed, fetched_at)
    write_atomic(path, gzip.compress(response.content))
    return path, len(response.content)

# none means void macam dalam java and c/c++, no return value
def main() -> None:
    names = list(FEEDS)
    count = 0
    print(f"Polling {names}, one request every {REQUEST_GAP_SEC}s. Ctrl+C to stop.")
    try:
        while True:
            # WHY time.monotonic(): it measures durations and never jumps. The wall clock
            # (time.time) can jump when your computer syncs its clock, which would break
            # the sleep calculation below.
            # Wall clock = WHEN something happened (file names).
            # Monotonic clock = HOW LONG something took.
            start = time.monotonic()

            # WHY take turns instead of "fetch both feeds, then sleep 30 s": two requests
            # back-to-back is a burst, and bursts are what rate limiters punish.
            # Evenly spaced requests stay safely inside the limit.
            feed = names[count % len(names)]
            feedcount = count % len(names)
            path, size = fetch_and_save(feed, FEEDS[feed])
            count += 1
            # (local time here, only for your screen - the file names stay in UTC)
            print(f"{feedcount} {datetime.now():%H:%M:%S} {feed:<20} {size / 1024:6.1f} KB  -> {path.name}")

            # WHY subtract how long the request took: if a request takes 3 s and we then
            # sleep 15 s, every round is 18 s and we slowly fall behind. Sleeping only
            # the REST of the 15 s keeps a steady rhythm.
            elapsed = time.monotonic() - start
            time.sleep(max(0.0, REQUEST_GAP_SEC - elapsed))
    except KeyboardInterrupt:
        # WHY catch this: Ctrl+C raises KeyboardInterrupt. Catching it lets us exit with
        # a clean message instead of a scary traceback. (A server stops programs in a
        # different way, with a signal called SIGTERM - see lesson 7.)
        print(f"\nStopped by you. Saved {count} snapshots into {DATA_DIR}")


if __name__ == "__main__":
    main()

# ---------------------------------------------------------------------------------
# YOUR TURN
# 1. Let it run for 2 minutes. Work out how many files each feed SHOULD have, then
#    check:  find data -name "*.pb.gz" | grep -c rapid-bus-kl_
#    Does the real number match your calculation?
# 2. Think, don't run: add "ktmb": BASE + "/ktmb" to FEEDS. How often would each feed
#    be fetched now? Still inside the limit? What do you lose?
# 3. Think, don't run: what happens with REQUEST_GAP_SEC = 5? How many requests per
#    minute is that, and what will the API answer?
# 4. While it runs, turn your Wi-Fi off for 20 seconds. What happens? Why is that
#    unacceptable for a program that must run for 6 months? (Lesson 5 fixes it.)
