"""
Lesson 3 - Save one snapshot the right way
Goal: store the raw response so that nothing is ever lost or changed.

Run:  python step3_save.py
Then: find data -type f
"""
import gzip
import os
from datetime import datetime, timezone
from pathlib import Path
from google.transit import gtfs_realtime_pb2

import requests

# we did this to make sure that we use the same name to prevent silent error if the FEED input is wrong (very dangerous error) and to ensure
# single source of truth
FEED = "rapid-bus-kl"
URL = f"https://api.data.gov.my/gtfs-realtime/vehicle-position/prasarana/?category={FEED}"

# WHY Path(__file__).parent: the "data" folder is always next to this script,
# no matter which folder you run the command from.
DATA_DIR = Path(__file__).parent / "data"


# to create a name for the file
def snapshot_path(feed: str, fetched_at: datetime) -> Path:
    """data/vehicle_positions/<feed>/YYYY/MM/DD/<feed>_YYYYMMDDTHHMMSSZ.pb.gz"""
    # WHY UTC: one clock for everything. Servers, PostgreSQL and Python all default to
    # UTC, and mixing time zones is one of the most common data bugs. "Z" means UTC.
    # WHY this stamp format: sorting file names alphabetically = sorting them by time.

    # this is for each second and the "Z" is for UTC
    stamp = fetched_at.strftime("%Y%m%dT%H%M%SZ")

    # WHY one folder per day: 2 feeds x 2 snapshots a minute = ~5,760 files a day,
    # about a million in 6 months. One giant folder gets slow to list. Daily folders
    # make "process yesterday" (your Airflow job), backups and clean-up easy.

    # this is for the folders by each day so that queries is much more faster
    day_folder = fetched_at.strftime("%Y/%m/%d")
    return DATA_DIR / "vehicle_positions" / feed / day_folder / f"{feed}_{stamp}.pb.gz"

 # to save the file
def write_atomic(path: Path, data: bytes) -> None:
    """Write a file so that it is either complete or not there at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # WHY a .tmp file and then os.replace: if the program dies halfway through writing
    # (reboot, crash, power cut) you would be left with a half-written file that has a
    # perfectly normal name - a corrupt snapshot hiding in your dataset. Renaming a file
    # on the same disk is "atomic": it happens completely or not at all.
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)

def load_snapshot(path):
    with gzip.open(path, "rb") as file:
        data = file.read()
        assert data, "File is empty"

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(data)

    return feed


def main() -> None:
    # WHY note the time BEFORE the request: it is the moment we asked for the data.
    # (The feed's own timestamp is stored inside the file anyway.)
    fetched_at = datetime.now(timezone.utc)
    response = requests.get(URL, timeout=20)
    response.raise_for_status()
    raw = response.content

    # WHY store the RAW bytes and not decoded or cleaned data: your FYP rule is "keep
    # raw data unchanged, so everything downstream can be rebuilt". If you find a bug in
    # your cleaning code later, or need a field you ignored, you re-run from the raw
    # files. You can never re-download yesterday: the API only gives you "now".
    # WHY gzip: protobuf repeats a lot (route ids, trip ids), so it compresses well,
    # and disk space on the server is limited.
    compressed = gzip.compress(raw)
    path = snapshot_path(FEED, fetched_at)
    write_atomic(path, compressed)

    print("Saved:", path.relative_to(DATA_DIR))
    print(f"Raw {len(raw):,} bytes -> gzip {len(compressed):,} bytes "
          f"({len(compressed) / max(len(raw), 1):.0%} of the original)")

    # WHY read it back: trust, but verify. This proves the stored file is byte-for-byte
    # what the API sent.
    with gzip.open(path, "rb") as fh:
        assert fh.read() == raw, "saved file differs from the response!"
    print("Read-back check OK: the saved file is identical to what the API sent.")

    feed = load_snapshot(path)
    print(" Amount of vehicles contained in the file: ", len(feed.entity))

# WHY this "if": lesson 4 IMPORTS snapshot_path() and write_atomic() from this file.
# Without the "if", importing would also run main() and make an extra request.
if __name__ == "__main__":
    main()

# ---------------------------------------------------------------------------------
# YOUR TURN
# 1. Write load_snapshot(path) that opens a saved .pb.gz file and returns the decoded
#    gtfs_realtime_pb2.FeedMessage (gzip.open + ParseFromString, like lesson 2).
#    Use it to print how many vehicles your saved file contains.
#    This is exactly what your Airflow processing job will do later.
# 2. Run the script twice, ~30 s apart, then:  find data -type f | sort
#    Why does the second file always sort after the first one?
# 3. Bug hunt: change FEED to "rapid-bus-mrtfeeder" but leave URL alone. What goes
#    wrong in your dataset, and why would nothing warn you? How could the code make
#    this mistake impossible? (Lesson 4 shows one way.) Change it back afterwards.
