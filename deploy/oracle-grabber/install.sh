#!/usr/bin/env bash
# Sets up the Oracle grabber on the Google VM. Safe to run again: it never
# overwrites your key or settings. It does NOT start the timer.
#
#   sudo bash /opt/movekl/repo/deploy/oracle-grabber/install.sh
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF=/etc/movekl/oracle-grabber
VENV=/opt/movekl/oci-venv
SVC_USER=movekl-oci

[ "$(id -u)" -eq 0 ] || { echo "Run this with sudo."; exit 1; }

echo "1/5 Service user $SVC_USER"
# Separate from the collector's user, so the collector can never read the Oracle key
id -u "$SVC_USER" >/dev/null 2>&1 || \
  useradd --system --home-dir /var/lib/movekl-oracle-grabber --shell /usr/sbin/nologin "$SVC_USER"

echo "2/5 Python environment (the Oracle library is large: allow several minutes)"
[ -x "$VENV/bin/pip" ] || python3 -m venv --clear "$VENV"
"$VENV/bin/pip" install --quiet --no-cache-dir -r "$SRC/requirements.txt"

echo "3/5 Settings folder $CONF"
install -d -m 755 /etc/movekl
install -d -m 750 -o root -g "$SVC_USER" "$CONF"
[ -e "$CONF/grabber.env" ] || install -m 640 -o root -g "$SVC_USER" "$SRC/grabber.env.example" "$CONF/grabber.env"
[ -e "$CONF/oci_config" ]  || install -m 640 -o root -g "$SVC_USER" /dev/null "$CONF/oci_config"

echo "4/5 Oracle API key"
# Made here, so the private key never leaves this server
if [ ! -s "$CONF/api_key.pem" ]; then
  (umask 077; openssl genrsa -out "$CONF/api_key.pem" 2048 2>/dev/null)
fi
chown root:"$SVC_USER" "$CONF/api_key.pem"
chmod 640 "$CONF/api_key.pem"

echo "5/5 systemd files"
install -m 644 "$SRC/movekl-oracle-grabber.service" "$SRC/movekl-oracle-grabber.timer" /etc/systemd/system/
systemctl daemon-reload

echo
echo "Installed. Paste this PUBLIC key into Oracle (API keys -> Add API key -> Paste a public key):"
echo
openssl rsa -in "$CONF/api_key.pem" -pubout 2>/dev/null
