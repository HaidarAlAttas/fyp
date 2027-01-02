"""
Lesson 2 - Look inside the feed
Goal: decode the protobuf, see what one bus looks like, and answer an open FYP
question: does this feed include trip_id?

Run:  python step2_decode.py
"""
from collections import Counter  # you will need this in YOUR TURN 1
from datetime import datetime, timedelta, timezone

import requests
from google.transit import gtfs_realtime_pb2

URL = "https://api.data.gov.my/gtfs-realtime/vehicle-position/prasarana/?category=rapid-bus-kl"
KL = timezone(timedelta(hours=8))  # Malaysia is UTC+8 all year (no daylight saving)

response = requests.get(URL, timeout=20)

# WHY raise_for_status(): in a small script, failing loudly is best. If the request
# failed there is nothing to decode. (The 24/7 collector handles errors instead of
# crashing - that is lesson 5.)
response.raise_for_status()

# WHY a FeedMessage object: protobuf bytes contain no field names, only field numbers.
# gtfs-realtime-bindings contains the official GTFS-Realtime schema (a .proto file)
# compiled to Python, so it knows that field 1 is the header, field 2 is an entity, etc.
feed = gtfs_realtime_pb2.FeedMessage()
feed.ParseFromString(response.content)

# WHY the timestamp is a big number like 1796...: GTFS-Realtime uses Unix time, the
# number of seconds since 1 Jan 1970 UTC. One number, no time zone confusion.
# Convert it to KL time only when a human needs to read it.
ts = feed.header.timestamp
print("GTFS-RT version:     ", feed.header.gtfs_realtime_version)
print("Feed timestamp (UTC):", datetime.fromtimestamp(ts, timezone.utc))
print("Feed timestamp (KL): ", datetime.fromtimestamp(ts, KL))
print("Entities in feed:    ", len(feed.entity))

if feed.entity:
    print("\n--- the first entity: this is how the feed describes ONE bus ---")
    print(feed.entity[0])
else:
    print("\nNo vehicles right now - are the buses running at this hour?")

vehicles = [e.vehicle for e in feed.entity if e.HasField("vehicle")]

# WHY "if v.trip.trip_id" and not "is None": protobuf fields are never None.
# A missing text field comes back as "" and a missing number as 0.
# So "not filled in" means empty or zero.

with_trip = sum(1 for v in vehicles if v.trip.trip_id)

with_route = sum(1 for v in vehicles if v.trip.route_id)

total = max(len(vehicles), 1)  # avoid dividing by zero when the feed is empty

print("--- summary ---")
print(f"Vehicles:        {len(vehicles)}")
print(f" vehicles with trip_id: {with_trip} ({with_trip / total:.0%})")
print(f"  with route_id: {with_route} ({with_route / total:.0%})")

# WHY trip_id matters for MoveKL: your delay = where the bus is vs where the TIMETABLE
# says it should be. To know which timetable row a bus is following, you need its
# trip_id, which links to trips.txt and stop_times.txt in GTFS static. With only
# route_id you would have to guess the trip from the time and direction.

# ---------------------------------------------------------------------------------
# YOUR TURN
# 1. Buses per route: build Counter(v.trip.route_id for v in vehicles) and print
#    the 5 busiest routes with .most_common(5).
# 2. How fresh is each position? Every vehicle has its own v.timestamp.
#    For every bus compute (feed timestamp - vehicle timestamp) and print the oldest
#    one in minutes. Are some buses reporting old positions? Why is that a problem
#    for a "live" map?
# 3. Look at the printout of the first entity and list every field you see
#    (position.latitude, vehicle.license_plate, ...). Which ones does MoveKL need?
# 4. Write down your trip_id percentage. It answers "Does the GTFS-RT feed include
#    trip_id?" in your project's "Still to verify" list.

print("---------------------")
print (Counter(v.trip.route_id for v in vehicles).most_common(5))
print("---------------------")
ts = feed.header.timestamp
ages = [ts - v.timestamp for v in vehicles if v.timestamp]
if ages:
    print(f"Oldest position: {max(ages) / 60:.1f} minutes")    

