# Learn: build the MoveKL collector from scratch

The finished collector lives in `pipeline/collector/`. That is the code the server runs.
This folder is your practice track: six small scripts that build the same collector one
idea at a time. After that you read the real one (Lesson 7) and deploy it (Lesson 8).

**How each lesson works**

1. Read the script from top to bottom. Every `# WHY:` comment explains a decision.
2. Run it and look at the output.
3. Do the **YOUR TURN** exercises at the bottom. Write that code yourself.
4. Send Claude your output, your code or your answers. We discuss, then move on.

**Recommended order: Lesson 1 → Lesson 8 (deploy) → Lessons 2–7.**
Why: the API only ever gives you *now*. A day the collector isn't running is a day of
history you can never get back. Understanding can wait a few days; data can't.
So prove the API works from your Mac (Lesson 1), get the finished collector running on
the server (Lesson 8), then learn the rest while your dataset grows.

---

## Setup (once, on your Mac)

```bash
cd ~/fyp/learn/collector
python3 -m venv .venv
source .venv/bin/activate
pip install -r ../../pipeline/collector/requirements.txt
```

- **Why a virtual environment (venv):** it gives this project its own private set of
  Python packages, so projects don't clash over library versions. You'll see `(.venv)`
  at the start of your terminal line when it's active. In a new terminal, run
  `source .venv/bin/activate` again.
- **Why install from `pipeline/collector/requirements.txt`:** you practise with exactly
  the same libraries the server uses.
- **Why there's a `.gitignore` here:** it keeps `.venv/` (thousands of files that only
  work on your Mac) and `data/` (practice snapshots) out of git.
- If you see `NotOpenSSLWarning ... LibreSSL`: harmless. macOS's built-in Python uses
  LibreSSL, but requests still works.

**Rate-limit rule while practising:** data.gov.my allows **4 requests per minute** for
GTFS Realtime. Lessons 1–3 make one request per run, so don't spam them. Lessons 4–6 loop
at exactly 4 per minute, so **run only one loop at a time**.

Practice data goes into `learn/collector/data/` with times in **UTC** (KL = UTC+8).
To look at it: `find data -type f | sort | tail`

---

## The lessons

| # | File | What you learn |
|---|---|---|
| 1 | `step1_fetch.py` | HTTP request, status codes, timeouts, binary vs text |
| 2 | `step2_decode.py` | GTFS-Realtime protobuf, Unix time and time zones, does the feed have `trip_id`? |
| 3 | `step3_save.py` | Raw-first storage, UTC file names, daily folders, gzip, atomic writes |
| 4 | `step4_loop.py` | Polling loop, rate-limit maths, monotonic clock, Ctrl+C |
| 5 | `step5_errors.py` | Network errors, HTTP 429 and exponential backoff, duplicates via SHA-256, sessions, a unit test |
| 6 | `step6_manifest.py` | Logging, JSON Lines manifest, measuring completeness, inheritance |
| 7 | *(reading)* `pipeline/collector/collector.py` | What a production version adds |
| 8 | *(deploy)* Oracle Cloud and systemd | Server setup, least privilege, services |

---

## Lesson 7: read the real collector

Open `pipeline/collector/collector.py` side by side with your `step6_manifest.py`.
Find where it does each of the six things below, and write **one sentence on why**:

1. Settings come from environment variables (`os.environ.get(...)`) instead of constants.
2. It handles the SIGTERM signal, not only Ctrl+C.
3. It sleeps in 1-second steps instead of one long `time.sleep`.
4. It checks free disk space before saving.
5. It has a `--once` option.
6. It can send an `Authorization` header.

Run it on your Mac and check the result. `MOVEKL_DATA_DIR=data` overrides the server path:

```bash
MOVEKL_DATA_DIR=data python ../../pipeline/collector/collector.py --once
MOVEKL_DATA_DIR=data python ../../pipeline/collector/check.py
```

---

## Lesson 8: deploy on Oracle Cloud, with the why for each step

### 8.1 Commit and push (on your Mac)

```bash
cd ~/fyp
git status                 # pipeline/ and learn/ should show as new
git add pipeline/collector learn/collector
git status                 # .venv and data must NOT be listed - that's .gitignore working
git commit -m "Add GTFS-RT collector and practice lessons"
git push
```

**Why:** the server gets its code with `git clone` / `git pull`. GitHub is the single
source of truth, so the server always runs a known version and you never copy files by hand.

### 8.2 Create the Oracle Cloud account (Free Tier)

Choose **Singapore (ap-singapore-1)** as your home region.
**Why:** free servers can only be created in your home region, you can't change it later,
and Singapore is the region closest to KL.

The free ARM allowance is now **2 OCPU and 12 GB RAM** in total (Oracle halved it in
2026). Don't create anything bigger, or it gets disabled when the trial ends.

### 8.3 (Recommended) Upgrade to Pay As You Go and set a USD 1 budget alert

**Why:** Oracle may take back free servers that look idle: CPU, network *and* memory all
under 20% for 7 days. A collector on its own looks exactly like that. Always Free usage
stays free after upgrading, and the budget alert emails you if anything starts costing
money. Oracle's page doesn't say whether upgrading protects you from the idle rule, so
the backups in 8.10 matter either way.

### 8.4 Make an SSH key

```bash
ssh-keygen -t ed25519 -f ~/.ssh/movekl_oci
cat ~/.ssh/movekl_oci.pub          # paste this into the Oracle console
```

**Why:** you log in with a key instead of a password. The private key never leaves your
Mac, so password guessing (which every public server gets within minutes) is useless.
`ed25519` is a modern, short and fast key type.

### 8.5 Create the server

Compute → Instances → Create instance:

- Image: **Canonical Ubuntu 24.04**
- Shape: **Ampere `VM.Standard.A1.Flex`**, 2 OCPU, 12 GB
- Networking: new network with a public subnet; tick "assign a public IPv4 address"
- SSH key: paste your `.pub` key
- Boot volume: **150 GB**

**Why these choices:**
- Ubuntu 24.04 is an LTS release, supported for years.
- Ampere (ARM) is the free shape. Python and PostgreSQL run natively on it.
- 150 GB leaves room for months of raw files while staying under the 200 GB free storage.

If you get "Out of host capacity", try another availability domain, try again later, or
start with 1 OCPU / 6 GB and resize later.

### 8.6 Log in

```bash
ssh -i ~/.ssh/movekl_oci ubuntu@<PUBLIC_IP>
```

### 8.7 Set up the server

```bash
sudo apt update && sudo apt -y upgrade
sudo apt -y install python3-venv git
sudo useradd --system --home /opt/movekl --shell /usr/sbin/nologin movekl
sudo mkdir -p /opt/movekl /data/movekl/raw /etc/movekl
sudo git clone https://github.com/HaidarAlAttas/fyp.git /opt/movekl/repo
sudo ln -s /opt/movekl/repo/pipeline/collector /opt/movekl/collector
sudo python3 -m venv /opt/movekl/venv
sudo /opt/movekl/venv/bin/pip install -r /opt/movekl/collector/requirements.txt
sudo cp /opt/movekl/collector/collector.env.example /etc/movekl/collector.env
sudo chown -R movekl:movekl /data/movekl
```

**Why each line:**

- `apt upgrade`: install security patches before the server runs anything.
- A system user `movekl` with no login shell: the collector gets only the permissions it
  needs. If it were ever compromised, it can't log in or touch anything else. This is
  called *least privilege*.
- `/opt` for code, `/data` for data, `/etc` for settings: the standard Linux layout. Code
  can be replaced, data is precious, settings belong to this machine. You can wipe and
  redeploy `/opt` without touching `/data`.
- `git clone` plus a symlink: updating is just `git pull`, and the symlink gives systemd
  a stable path.
- A venv in `/opt/movekl/venv`: Ubuntu 24.04 blocks `pip install` into the system Python
  (it's "externally managed"), and a venv is the clean way anyway.
- The settings file in `/etc`: settings and your future API token live outside git.
  Never commit secrets.
- `chown`: only the collector user can write the data.

### 8.8 Test before you automate

```bash
curl -s -o /tmp/t.pb -w "HTTP %{http_code}, %{size_download} bytes\n" \
  "https://api.data.gov.my/gtfs-realtime/vehicle-position/prasarana?category=rapid-bus-kl"
sudo -u movekl /opt/movekl/venv/bin/python /opt/movekl/collector/collector.py --once
```

**Why test as `movekl`:** it's the same user the service runs as, so permission problems
show up now instead of at 3 am.

### 8.9 Turn it into a service

```bash
sudo cp /opt/movekl/collector/movekl-collector.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now movekl-collector
journalctl -u movekl-collector -f        # Ctrl+C stops watching, not the collector
```

**Why systemd:**
- It starts the collector on boot and restarts it after crashes (`Restart=always`).
- It keeps the logs (journald).
- It sandboxes the process: with `ProtectSystem=strict` the collector can only write to
  `/data/movekl`.

What the commands do: `daemon-reload` makes systemd re-read the service files, `enable`
starts the collector on every boot, and `--now` also starts it right away.

### 8.10 Check it, and back it up

```bash
sudo -u movekl /opt/movekl/venv/bin/python /opt/movekl/collector/check.py
```

In the console, give the boot volume a **weekly backup policy that keeps 4 backups** (the
free tier allows 5 volume backups).
**Why:** a collector you never check is one you can't trust, and this data can't be
downloaded again.

To update the code later:

```bash
cd /opt/movekl/repo && sudo git pull && sudo systemctl restart movekl-collector
```
