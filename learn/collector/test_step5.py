from step5_errors import backoff_seconds

assert backoff_seconds(1) == 60
assert backoff_seconds(2) == 120
assert backoff_seconds(3) == 240