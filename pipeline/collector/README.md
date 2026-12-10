# MoveKL collector (raw history path)

Continuous polling collector for data.gov.my GTFS-Realtime vehicle positions
(Rapid KL bus + MRT feeder bus). Runs as a systemd service on the OCI VM
(Ubuntu 24.04, Ampere A1 / aarch64) and stores every response unchanged.

| File | Purpose |
|---|---|
| `collector.py` | The collector. One request every 15 s, rotating feeds (4 req/min = data.gov.my limit) |
| `check.py` | Health check: saved / duplicate / 429 / errors per feed, trip_id coverage, disk use |
| `collector.env.example` | Settings → copy to `/etc/movekl/collector.env` |
| `movekl-collector.service` | systemd unit → copy to `/etc/systemd/system/` |
| `requirements.txt` | `requests`, `gtfs-realtime-bindings` |

## Output layout (`/data/movekl/raw`, times in UTC)

```
vehicle_positions/<feed>/YYYY/MM/DD/<feed>_YYYYMMDDTHHMMSSZ.pb.gz   raw protobuf, gzip
manifest/YYYY-MM-DD.jsonl                                           one line per request
```

Manifest fields: `fetched_at, feed, status (saved|duplicate|rate_limited|http_error|network_error|disk_full),
http_status, latency_ms, bytes, sha256, feed_timestamp, vehicles, with_trip_id, with_route_id, file`.

Identical consecutive responses (feed not refreshed yet) are logged as `duplicate` and not saved.

## Commands

```bash
sudo systemctl status movekl-collector      # is it running?
journalctl -u movekl-collector -f           # live log
sudo -u movekl /opt/movekl/venv/bin/python /opt/movekl/collector/check.py   # today's summary
```
