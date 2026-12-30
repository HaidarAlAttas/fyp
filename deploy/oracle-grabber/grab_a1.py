#!/usr/bin/env python3
"""
MoveKL - Oracle ARM server grabber.

Oracle's free ARM servers (VM.Standard.A1.Flex) are often "Out of capacity".
A systemd timer runs this script every 15 minutes. Each run asks for the full
size first, then for the smaller ones, and exits:

    server created      -> alert you, stop for good
    out of capacity     -> try the next size, then all again on the next run
    429 rate limited    -> stay quiet for 30 min, 1 h, 2 h ... (max 6 h)
    temporary problem   -> try again on the next run
    anything else       -> alert you, stop (retrying cannot fix a wrong setting)

"Stop" means writing a STOP file. While it exists, every run does nothing.
Once a day it also sends "still trying", so you can tell "Oracle is full" from "broken".

    python grab_a1.py --check   test the whole setup, create nothing
    python grab_a1.py           make one attempt (this is what the timer runs)
"""

from __future__ import annotations

import argparse
import configparser
import fcntl
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import oci
import requests

CONFIG_DIR = Path(os.environ.get("MOVEKL_GRABBER_CONFIG", "/etc/movekl/oracle-grabber"))
STATE_DIR = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/movekl-oracle-grabber"))
STOP_FILE = STATE_DIR / "STOP"
STATE_FILE = STATE_DIR / "state.json"

SHAPE = "VM.Standard.A1.Flex"
# Oracle's Always Free limits for ARM. The script refuses to ask for more, because
# more would cost money on a paid account.
MAX_OCPUS, MAX_MEMORY_GB, MAX_BOOT_GB = 2, 12, 200

GONE = {"TERMINATING", "TERMINATED"}
WAIT_RUNNING_SEC = 300
POLL_SEC = 15
# Requests close together are what Oracle rate limits, so pause between two sizes
PAUSE_SEC = 60
SMALLER_OFF_HOURS = 6
KL = timezone(timedelta(hours=8))
DAILY_HOUR = 9  # the daily message goes out on the first run after 9 am in KL

log = logging.getLogger("oracle-grabber")


class SetupError(Exception):
    """Something in the settings or the Oracle account must be fixed by a person."""


class Size(NamedTuple):
    ocpus: float
    memory_gb: float

    def __str__(self) -> str:
        return f"{self.ocpus:g} OCPU / {self.memory_gb:g} GB"


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
def parse_sizes(text: str) -> list[Size]:
    """'1:12,1:6' -> [Size(1, 12), Size(1, 6)]"""
    sizes = []
    for part in text.replace(" ", "").split(","):
        if part:
            match = re.fullmatch(r"(\d+):(\d+)", part)
            if not match:
                raise SetupError(f"SMALLER_SIZES must look like 1:12,1:6 (OCPU:memory GB), not {text!r}.")
            sizes.append(Size(int(match[1]), int(match[2])))
    return sizes


def read_settings_file() -> dict:
    """KEY=VALUE lines from grabber.env on top of the defaults. Nothing is checked yet."""
    settings = {
        "SERVER_NAME": "movekl-server", "OCPUS": "2", "MEMORY_GB": "12", "SMALLER_SIZES": "1:12,1:6",
        "BOOT_VOLUME_GB": "150", "VCN_NAME": "movekl-vcn", "UBUNTU_VERSION": "24.04", "SSH_PUBLIC_KEY": "",
        "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "",
    }
    path = CONFIG_DIR / "grabber.env"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            settings[key.strip()] = value.strip().strip("'\"")
    return settings


def load_settings() -> dict:
    """The settings, checked: complete and inside the free limits. Otherwise a SetupError."""
    if not (CONFIG_DIR / "grabber.env").exists():
        raise SetupError(f"{CONFIG_DIR / 'grabber.env'} not found. Run install.sh first.")
    settings = read_settings_file()
    try:
        for key in ("OCPUS", "MEMORY_GB", "BOOT_VOLUME_GB"):
            settings[key] = int(settings[key])
    except ValueError:
        raise SetupError(f"{key} must be a whole number, not {settings[key]!r}.") from None
    settings["SIZES"] = [Size(settings["OCPUS"], settings["MEMORY_GB"]), *parse_sizes(settings["SMALLER_SIZES"])]
    if not (all(1 <= s.ocpus <= MAX_OCPUS and 1 <= s.memory_gb <= MAX_MEMORY_GB for s in settings["SIZES"])
            and 50 <= settings["BOOT_VOLUME_GB"] <= MAX_BOOT_GB):
        raise SetupError(
            f"Size is outside the Always Free limits (1-{MAX_OCPUS} OCPU, 1-{MAX_MEMORY_GB} GB memory, "
            f"50-{MAX_BOOT_GB} GB disk). Refusing, because it could cost money.")
    if not settings["SSH_PUBLIC_KEY"].startswith(("ssh-ed25519 ", "ssh-rsa ")):
        raise SetupError("SSH_PUBLIC_KEY is missing or wrong. Paste the single line from your .pub file; "
                         "without it nobody could log in to the new server.")
    return settings


def load_oci_config() -> dict:
    """Read the snippet Oracle shows after you add an API key."""
    path = CONFIG_DIR / "oci_config"
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        raise SetupError(f"{path} is empty. Paste Oracle's 'Configuration file preview' into it.")
    # Not oci.config.from_file(): it rejects Oracle's own snippet, because key_file in it
    # is only a placeholder. Our key is always in the same place, so fill it in here.
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(path.read_text(encoding="utf-8"))
        config = {**oci.config.DEFAULT_CONFIG, **dict(parser["DEFAULT"])}
    except configparser.Error:
        raise SetupError(f"{path} is not in Oracle's format. Paste the whole snippet, "
                         "including the [DEFAULT] line.") from None
    config["key_file"] = str(CONFIG_DIR / "api_key.pem")
    oci.config.validate_config(config)
    return config


# --------------------------------------------------------------------------
# Oracle: small helpers around the SDK
# --------------------------------------------------------------------------
class Oracle:
    def __init__(self, config: dict) -> None:
        # WHY no SDK retries: the timer is our retry. Hidden extra attempts would
        # push us into Oracle's rate limit.
        options = {"retry_strategy": oci.retry.NoneRetryStrategy(), "timeout": (10, 60)}
        self.compartment = config["tenancy"]  # the root compartment
        self.region = config["region"]
        self.compute = oci.core.ComputeClient(config, **options)
        self.network = oci.core.VirtualNetworkClient(config, **options)
        self.identity = oci.identity.IdentityClient(config, **options)

    @staticmethod
    def _all(method, *args, **kwargs) -> list:
        return oci.pagination.list_call_get_all_results(method, *args, **kwargs).data

    def existing_servers(self) -> list:
        servers = self._all(self.compute.list_instances, self.compartment)
        return [s for s in servers if s.shape == SHAPE and s.lifecycle_state not in GONE]

    def availability_domain(self) -> str:
        return self.identity.list_availability_domains(self.compartment).data[0].name

    def public_subnet(self, vcn_name: str):
        vcns = [v for v in self._all(self.network.list_vcns, self.compartment)
                if v.lifecycle_state == "AVAILABLE"]
        match = [v for v in vcns if v.display_name == vcn_name]
        if len(match) != 1:
            names = ", ".join(v.display_name for v in vcns) or "none"
            raise SetupError(f"Expected one network called {vcn_name!r}. Networks found: {names}. Create it with "
                             "the VCN Wizard (Create VCN with Internet Connectivity), or correct VCN_NAME.")
        for subnet in self._all(self.network.list_subnets, self.compartment, vcn_id=match[0].id):
            if subnet.lifecycle_state == "AVAILABLE" and not subnet.prohibit_public_ip_on_vnic:
                return subnet
        raise SetupError(f"Network {vcn_name!r} has no public subnet.")

    def reaches_internet(self, subnet) -> bool:
        rules = self.network.get_route_table(subnet.route_table_id).data.route_rules
        return any(r.destination == "0.0.0.0/0" and r.network_entity_id.startswith("ocid1.internetgateway")
                   for r in rules)

    def ubuntu_image(self, version: str):
        images = self.compute.list_images(
            self.compartment, operating_system="Canonical Ubuntu", operating_system_version=version,
            shape=SHAPE, sort_by="TIMECREATED", sort_order="DESC").data
        images = [i for i in images if "minimal" not in i.display_name.lower()]
        if not images:
            raise SetupError(f"No Canonical Ubuntu {version} image found for {SHAPE}.")
        return images[0]

    def launch(self, settings: dict, size: Size, domain: str, subnet, image):
        m = oci.core.models
        return self.compute.launch_instance(m.LaunchInstanceDetails(
            compartment_id=self.compartment,
            availability_domain=domain,
            display_name=settings["SERVER_NAME"],
            shape=SHAPE,
            shape_config=m.LaunchInstanceShapeConfigDetails(ocpus=size.ocpus, memory_in_gbs=size.memory_gb),
            source_details=m.InstanceSourceViaImageDetails(
                image_id=image.id, boot_volume_size_in_gbs=settings["BOOT_VOLUME_GB"]),
            create_vnic_details=m.CreateVnicDetails(subnet_id=subnet.id, assign_public_ip=True),
            metadata={"ssh_authorized_keys": settings["SSH_PUBLIC_KEY"]},
        )).data

    def wait_until_started(self, server_id: str) -> str:
        """Follow a new server until it runs (or fails). Returns its last known state."""
        state, deadline = "PROVISIONING", time.monotonic() + WAIT_RUNNING_SEC
        while state not in GONE | {"RUNNING"} and time.monotonic() < deadline:
            time.sleep(POLL_SEC)
            try:
                state = self.compute.get_instance(server_id).data.lifecycle_state
            except (oci.exceptions.ServiceError, oci.exceptions.RequestException) as exc:
                log.warning("could not read the new server's state: %s", type(exc).__name__)
        return state

    def public_ip(self, server_id: str) -> str:
        try:
            for link in self._all(self.compute.list_vnic_attachments, self.compartment, instance_id=server_id):
                if link.lifecycle_state == "ATTACHED":
                    ip = self.network.get_vnic(link.vnic_id).data.public_ip
                    if ip:
                        return ip
        except (oci.exceptions.ServiceError, oci.exceptions.RequestException) as exc:
            log.warning("could not read the public IP: %s", type(exc).__name__)
        return "(see the Oracle console)"


# --------------------------------------------------------------------------
# Deciding what an error means
# --------------------------------------------------------------------------
def classify(exc: Exception) -> str:
    """Returns 'capacity', 'throttled', 'temporary' or 'fatal'."""
    if isinstance(exc, oci.exceptions.ServiceError):
        # Capacity errors arrive as a generic HTTP 500, so the message is the only clue.
        if re.search(r"out of (host )?capacity", str(exc.message), re.IGNORECASE):
            return "capacity"
        if exc.status == 429:
            return "throttled"
        if exc.status == 409 or exc.status >= 500:
            return "temporary"
        return "fatal"  # 400, 401, 404: wrong setting, key, permission or limit
    if isinstance(exc, (oci.exceptions.RequestException, requests.RequestException)):
        return "temporary"  # network trouble
    return "fatal"


def explain(exc: Exception) -> str:
    if isinstance(exc, oci.exceptions.ServiceError):
        hint = {
            401: " -> Oracle does not accept the API key. Check oci_config and that the public key was added.",
            404: " -> Usually a missing permission. Check the policy and that the user is in the group.",
        }.get(exc.status, "")
        return f"HTTP {exc.status} {exc.code}: {exc.message}{hint}"
    return f"{type(exc).__name__}: {exc}" if not isinstance(exc, SetupError) else str(exc)


# --------------------------------------------------------------------------
# Memory between runs, and alerts
# --------------------------------------------------------------------------
def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def telegram(settings: dict, text: str, tries: int = 3, wait_sec: int = 5) -> bool:
    if not (settings.get("TELEGRAM_BOT_TOKEN") and settings.get("TELEGRAM_CHAT_ID")):
        return False
    url = f"https://api.telegram.org/bot{settings['TELEGRAM_BOT_TOKEN']}/sendMessage"
    for number in range(tries):
        try:
            reply = requests.post(url, json={"chat_id": settings["TELEGRAM_CHAT_ID"], "text": text}, timeout=20)
            if reply.ok:
                return True
            problem = f"HTTP {reply.status_code}"
        except requests.RequestException as exc:
            problem = type(exc).__name__  # never log the full error: it contains the bot token
        log.warning("Telegram message failed (%s)", problem)
        if number < tries - 1:
            time.sleep(wait_sec)
    return False


def stop_for_good(settings: dict, text: str) -> None:
    # The STOP file comes first: even if the alert fails, no second server is ever created.
    STOP_FILE.write_text(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n{text}\n", encoding="utf-8")
    telegram(settings, text, tries=6, wait_sec=60)  # sent only once, so it must not get lost


def daily_message(settings: dict) -> None:
    """One message a day. WHY: otherwise "Oracle is still full" and "broken" both look like silence."""
    state, now = load_state(), datetime.now(KL)
    today, last = now.date().isoformat(), state.get("last_daily")
    # The very first message does not wait for the hour, so you see at once that it works
    if last == today or (last and now.hour < DAILY_HOUR):
        return
    since = datetime.fromisoformat(state["first_attempt"]).astimezone(KL)
    tries = f"Tries so far: {state['attempts']} (since {since:%d %b})."
    if state.get("tally", {}).get("capacity"):
        text = f"Oracle grabber: still trying, no free server yet. {tries} Nothing for you to do."
    else:
        text = (f"Oracle grabber: still running, but Oracle gave no normal answer since the last message. {tries} "
                "Check the log: journalctl -u movekl-oracle-grabber -n 20")
    if telegram(settings, text):
        log.info("sent the daily message")
        state.update(last_daily=today, tally={})
        save_state(state)


# --------------------------------------------------------------------------
# The two modes
# --------------------------------------------------------------------------
def server_message(oracle: Oracle, server, state: str, full_size: Size) -> str:
    ip = oracle.public_ip(server.id)
    config = server.shape_config
    size = Size(config.ocpus, config.memory_in_gbs) if config else "size not reported"
    note = ""
    if config and size != full_size:
        note = (f"It is smaller than the full {full_size}: see 'If you get a smaller server' "
                "in deploy/oracle-grabber/README.md. ")
    return (f"Oracle ARM server ready: {server.display_name} ({state}, {size}), public IP {ip}. {note}"
            f"Log in from your Mac: ssh -i ~/.ssh/movekl_oci ubuntu@{ip}")


def launch_first_fit(oracle: Oracle, settings: dict, state: dict, now: datetime, *place):
    """Ask for the full size, then for each smaller one. Returns the server Oracle accepts.

    If there is no room for any of them, raises Oracle's last 'out of capacity' error.
    """
    sizes = settings["SIZES"]
    full_only_until = state.get("full_size_only_until")
    if full_only_until and now < datetime.fromisoformat(full_only_until):
        sizes = sizes[:1]

    refused = None
    for size in sizes:
        if refused:
            time.sleep(PAUSE_SEC)
        try:
            return oracle.launch(settings, size, *place)
        except oci.exceptions.ServiceError as exc:
            kind = classify(exc)
            if kind == "throttled" and refused:
                # The extra requests were too many. Leave them out for a while: the full size
                # keeps its attempt every 15 minutes, so asking for less never costs us chances.
                state["full_size_only_until"] = (now + timedelta(hours=SMALLER_OFF_HOURS)).isoformat(
                    timespec="seconds")
                log.warning("rate limited on a smaller size, only asking for the full size for %d hours",
                            SMALLER_OFF_HOURS)
                raise refused from None
            # WHY only "capacity" moves on to the next size: it is a clear no. After a lost reply
            # or another 5xx the server may exist anyway, and asking again could create two.
            if kind != "capacity":
                raise
            log.info("no room for %s", size)
            refused = exc
    raise refused


def attempt(settings: dict) -> int:
    state, now = load_state(), datetime.now(timezone.utc)
    quiet_until = state.get("quiet_until")
    if quiet_until and now < datetime.fromisoformat(quiet_until):
        log.info("rate limited earlier, staying quiet until %s", quiet_until)
        return 0

    result, code = "", 0
    try:
        oracle = Oracle(load_oci_config())

        # Always look before creating. If an earlier attempt worked but its reply got
        # lost, the server shows up here, and we must not create a second one.
        servers = oracle.existing_servers()
        if servers:
            text = server_message(oracle, servers[0], servers[0].lifecycle_state, settings["SIZES"][0])
            log.info(text)
            stop_for_good(settings, text)
            result = "server exists"
        else:
            domain = oracle.availability_domain()
            subnet = oracle.public_subnet(settings["VCN_NAME"])
            image = oracle.ubuntu_image(settings["UBUNTU_VERSION"])
            server = launch_first_fit(oracle, settings, state, now, domain, subnet, image)
            log.info("Oracle accepted the request, waiting for the server to start")
            started = oracle.wait_until_started(server.id)
            if started in GONE:
                result = "capacity"
                log.info("Oracle accepted the request, then dropped it. Will try again")
            else:
                text = server_message(oracle, server, started, settings["SIZES"][0])
                log.info(text)
                stop_for_good(settings, text)
                result = "server created"
    except Exception as exc:
        result = classify(exc)
        if result == "capacity":
            log.info("still out of capacity (attempt %d)", state.get("attempts", 0) + 1)
        elif result in ("throttled", "temporary"):
            log.warning("%s: %s", result, explain(exc))
        else:
            text = f"Oracle grabber stopped, it needs you to fix something. {explain(exc)}"
            log.error(text)
            stop_for_good(settings, text)
            code = 1

    if result == "throttled":
        state["throttles"] = state.get("throttles", 0) + 1
        wait = min(30 * 2 ** (state["throttles"] - 1), 360)
        state["quiet_until"] = (now + timedelta(minutes=wait)).isoformat(timespec="seconds")
    else:
        state["throttles"] = 0
        state.pop("quiet_until", None)
    state["attempts"] = state.get("attempts", 0) + 1
    state.setdefault("first_attempt", now.isoformat(timespec="seconds"))
    state.update(last_attempt=now.isoformat(timespec="seconds"), last_result=result)
    tally = state.setdefault("tally", {})  # results since the last daily message
    tally[result] = tally.get(result, 0) + 1
    save_state(state)
    return code


def check(settings: dict) -> int:
    """Test every step except the last one (creating the server)."""
    print(f"[ok] settings: {settings['SERVER_NAME']}, {settings['BOOT_VOLUME_GB']} GB disk "
          "(inside the Always Free limits)")
    print(f"[ok] sizes to try, best first: {', then '.join(map(str, settings['SIZES']))}")
    oracle = Oracle(load_oci_config())
    domain = oracle.availability_domain()
    print(f"[ok] Oracle login works: region {oracle.region}, availability domain {domain}")
    servers = oracle.existing_servers()
    if servers:
        print(f"[!!] an ARM server already exists: {servers[0].display_name} ({servers[0].lifecycle_state}). "
              "The grabber would stop instead of creating another")
    else:
        print("[ok] no ARM server exists yet")
    subnet = oracle.public_subnet(settings["VCN_NAME"])
    print(f"[ok] network: {settings['VCN_NAME']} -> {subnet.display_name}")
    if oracle.reaches_internet(subnet):
        print("[ok] the network has a route to the internet")
    else:
        print("[!!] this network has NO route to an internet gateway, so you could not log in. "
              "Create a new one with the VCN Wizard and put its name in VCN_NAME")
    print(f"[ok] image: {oracle.ubuntu_image(settings['UBUNTU_VERSION']).display_name}")

    if not settings["TELEGRAM_BOT_TOKEN"]:
        print("[--] Telegram is not set up. The grabber still works, but only writes to the log")
    elif not settings["TELEGRAM_CHAT_ID"]:
        print_chat_ids(settings["TELEGRAM_BOT_TOKEN"])
    elif telegram(settings, "MoveKL Oracle grabber: test message. Alerts will arrive here."):
        print("[ok] Telegram: test message sent, check your phone")
    else:
        print("[!!] Telegram did not accept the message. Check the token and chat ID")
    print("\nCheck finished. Nothing was created. If every line says [ok], start the timer.")
    return 0


def print_chat_ids(token: str) -> None:
    try:
        reply = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20)
        chats = {u["message"]["chat"]["id"] for u in reply.json().get("result", []) if "message" in u}
    except (requests.RequestException, ValueError) as exc:
        print(f"[!!] could not reach Telegram ({type(exc).__name__})")
        return
    if not reply.ok:
        print("[!!] Telegram does not accept TELEGRAM_BOT_TOKEN. Copy it again from BotFather")
    elif chats:
        print(f"[--] put this in grabber.env: TELEGRAM_CHAT_ID={sorted(chats)[0]}")
    else:
        print("[--] no messages yet. Open your bot in Telegram, send it 'hi', then run --check again")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create the free Oracle ARM server when capacity appears.")
    parser.add_argument("--check", action="store_true", help="test the setup without creating anything")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)s %(message)s")
    logging.getLogger("oci").setLevel(logging.ERROR)

    if args.check:
        try:
            return check(load_settings())
        except Exception as exc:
            print(f"[!!] {explain(exc)}")
            return 1

    if STOP_FILE.exists():
        log.info("stopped earlier, doing nothing. Reason:\n%s", STOP_FILE.read_text(encoding="utf-8"))
        return 0
    # One run at a time, even if you start it by hand while the timer fires.
    with open(STATE_DIR / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info("another run is still busy")
            return 0
        try:
            settings = load_settings()
        except SetupError as exc:
            text = f"Oracle grabber stopped, it needs you to fix something. {exc}"
            log.error(text)
            # The Telegram lines may be fine even if another line is wrong, so still use them
            stop_for_good(read_settings_file(), text)
            return 1
        code = attempt(settings)
        if not STOP_FILE.exists():  # stopping sends its own message
            daily_message(settings)
        return code


if __name__ == "__main__":
    sys.exit(main())
