# Oracle ARM server grabber

Oracle's free ARM servers are usually "Out of capacity". This job runs on the Google VM
next to the collector and tries to create one every 15 minutes (150 GB disk, Ubuntu 24.04).
When it succeeds it alerts you and stops.

| File | Purpose |
|---|---|
| `grab_a1.py` | Asks for each size once per run. `--check` tests the setup and creates nothing |
| `install.sh` | Creates the service user, Python environment, API key and systemd files |
| `grabber.env.example` | Settings, copied to `/etc/movekl/oracle-grabber/grabber.env` |
| `movekl-oracle-grabber.timer` / `.service` | Runs the script every 15 minutes |

## Messages you get on Telegram

| Message | When |
|---|---|
| `Oracle ARM server ready` | It got a server. Sent once, then the grabber stops |
| `Oracle grabber stopped` | Something needs fixing. Sent once, then the grabber stops |
| `Oracle grabber: still trying` | Once a day, just after 9 am in KL, so you know it is alive |

No message by 9:30 am? Then it is not running: look at the log (see "Everyday commands").

## Which sizes it asks for

| Order | Size | Why |
|---|---|---|
| 1 | 2 OCPU / 12 GB | All of Oracle's free allowance |
| 2 | 1 OCPU / 12 GB | Same memory, which the full stack needs most (about 10-11 GB) |
| 3 | 1 OCPU / 6 GB | Enough to start: database, API and collector (about 5 GB) |

It asks for the next size only after Oracle clearly answers "Out of capacity", 60 seconds
later. Change the list with `SMALLER_SIZES` in `grabber.env`, or leave it empty to only accept
the full size. Don't go below 6 GB: the first server it gets ends the search, so a tiny one
would waste it.

## What it does with each answer from Oracle

| Answer | Action |
|---|---|
| Server created | Alert with the IP address, then stop |
| An ARM server already exists | Same as above. It never creates a second one |
| Out of capacity | Ask for the next smaller size. No room at all: try again on the next run |
| Network trouble, other Oracle 5xx | Try again on the next run |
| 429 Too many requests | Stay quiet for 30 min, then 1 h, 2 h, up to 6 h |
| 429, but only on a smaller size | Skip the smaller sizes for 6 h. The full size carries on as normal |
| Wrong key, permission, setting or limit | Alert and stop, because retrying cannot fix it |

It refuses to ask for more than the Always Free limits (2 OCPU, 12 GB, 200 GB disk).

## Setup

**1. Install (Google VM)**

```bash
sudo git -C /opt/movekl/repo pull
sudo bash /opt/movekl/repo/deploy/oracle-grabber/install.sh
```

It ends by printing a public key. You need it in step 3.

**2. Network (Oracle console).** Networking > Virtual cloud networks. If `movekl-vcn` is not
there: Start VCN Wizard > Create VCN with Internet Connectivity > name `movekl-vcn`.

**3. A limited Oracle user (Oracle console).** Not your own admin account: if this key ever
leaked, it could only touch servers and use the network, not your billing or users.

- Identity & Security > Domains > Default > Users > Create user: `movekl-grabber`
- Same place > Groups > Create group: `movekl-grabber`, and add the user to it
- Identity & Security > Policies > Create policy, root compartment, manual editor:

```
Allow group movekl-grabber to manage instance-family in tenancy
Allow group movekl-grabber to use virtual-network-family in tenancy
Allow group movekl-grabber to inspect compartments in tenancy
```

- Open the user > API keys > Add API key > Paste a public key > paste the key from step 1.
  Oracle then shows a "Configuration file preview". Copy all of it.

**4. Settings (Google VM)**

```bash
sudo nano /etc/movekl/oracle-grabber/oci_config     # paste Oracle's preview, unchanged
sudo nano /etc/movekl/oracle-grabber/grabber.env    # fill in SSH_PUBLIC_KEY (and Telegram)
```

**5. Test, then start (Google VM)**

```bash
sudo -u movekl-oci /opt/movekl/oci-venv/bin/python /opt/movekl/repo/deploy/oracle-grabber/grab_a1.py --check
sudo systemctl enable --now movekl-oracle-grabber.timer
```

## Everyday commands (Google VM)

```bash
journalctl -u movekl-oracle-grabber -n 20                     # recent attempts
systemctl list-timers movekl-oracle-grabber.timer             # when is the next one?
sudo systemctl start movekl-oracle-grabber.service            # one attempt right now (2-3 min)
sudo cat /var/lib/movekl-oracle-grabber/state.json            # attempts so far, last result
sudo cat /var/lib/movekl-oracle-grabber/STOP                  # why did it stop?
sudo rm /var/lib/movekl-oracle-grabber/STOP                   # fixed it, carry on trying
sudo systemctl disable --now movekl-oracle-grabber.timer      # switch it off
```

## When the server arrives

1. Switch the timer off (last command above).
2. Delete the API key in Oracle (user `movekl-grabber` > API keys). It is no longer needed.
3. Start using the server within a few days. Oracle may reclaim free servers that stay
   almost idle for 7 days.

## If you get a smaller server

1 OCPU / 12 GB should run everything, only slower. 1 OCPU / 6 GB is too small for the route
planner and Airflow next to the database, so make it bigger before you add those:

1. Copy anything important off the server. The change restarts it, and Oracle's documentation
   does not say what happens if there is no room for the bigger size.
2. Oracle console > Compute > Instances > your server > Actions > More actions > Edit > Edit shape.
3. Set 2 OCPUs and 12 GB, save, and confirm the reboot. The IP addresses and disks stay the same.

Growing needs free capacity too, so it may take a few tries on different days.
