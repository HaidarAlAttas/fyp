"""
Lesson 1 - Fetch the feed once
Goal: see what the data.gov.my GTFS-Realtime API actually sends back.

Run:  python step1_fetch.py
"""
import time

import requests

# The "/" before "?" matters: without it data.gov.my answers 301 (a redirect) and each
# request becomes two. See the redirect check you did on the server.
URL = "https://api.data.gov.my/gtfs-realtime/vehicle-position/prasarana/?category=rapid-bus-mrtfeeder"

start = time.perf_counter()

# WHY timeout=20: without a timeout, requests can wait FOREVER if the server never
# answers. In a collector that runs 24/7 that is the worst kind of bug: no crash, no
# error message, it just silently stops collecting and you find a hole in your dataset
# days later. Every network call in a long-running program needs a timeout.
response = requests.get(URL, timeout=20)

elapsed_ms = (time.perf_counter() - start) * 1000

# WHY check the status code: it is the server telling you how it went.
#   200 = OK, 404 = wrong URL, 429 = too many requests (lesson 5), 5xx = their side broke.
# Never assume a request worked.
print("Status code: ", response.status_code)
print("Content-Type:", response.headers.get("Content-Type"))
print("Size:        ", len(response.content), "bytes")
print("Took:        ", round(elapsed_ms), "ms")

# WHY .content and not .text: .text tries to decode the reply as text (like HTML or
# JSON). This feed is BINARY (protobuf), so we want the raw bytes exactly as they
# arrived. Those exact bytes are what we will store in lesson 3.
print("First 60 bytes:", response.content[:60])

# The messy b'\n\r\n\x032.0...' you see is NOT an error. It is protobuf, a compact
# binary format from Google. GTFS-Realtime uses it because it is much smaller than JSON,
# which matters when thousands of apps download a feed every 30 seconds.
# Lesson 2 decodes it into something readable.

# ---------------------------------------------------------------------------------
# YOUR TURN
# 1. Change the URL to category=rapid-bus-mrtfeeder and run again.
#    Which feed is bigger? Why do you think so?
# MRT feeder is smaller because it has fewer lines and vehicle
# 2. Print every response header:
#        for name, value in response.headers.items():
#            print(name, "=", value)
#    Do you see anything about rate limits, caching or the server?
# 3. Run it 2-3 times, ~10 seconds apart. Does the size change every time?
#    Why might it stay the same for a while? (Hint: how often does the feed update?)
#
# Rule: run this by hand only. The API allows 4 requests per minute.

print ("---------------------------------")
for name, value in response.headers.items():
    print(name, "=", value)
print ("---------------------------------")
