#!/usr/bin/env bash
# Install and start va-wifi-watchdog, a system service (root), which reconnects
# Wi-Fi when NetworkManager has given up on it. Run with sudo; run it again
# after changing scripts/wifi-watchdog.sh.
#   sudo bash scripts/install-wifi-watchdog.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi
REPO="$(cd "$(dirname "$0")/.." && pwd)"

# Copied, not linked: root should not run a script its user can edit.
install -m 0755 "${REPO}/scripts/wifi-watchdog.sh" /usr/local/sbin/va-wifi-watchdog
install -m 0644 "${REPO}/systemd/system/va-wifi-watchdog.service" /etc/systemd/system/va-wifi-watchdog.service
systemctl daemon-reload
systemctl enable va-wifi-watchdog.service
systemctl restart va-wifi-watchdog.service
systemctl --no-pager --lines=0 status va-wifi-watchdog.service | grep -E "●|Active:"
