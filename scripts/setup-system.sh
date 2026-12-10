#!/usr/bin/env bash
# One-time system setup for the Jetson voice assistant. Run with sudo.
#   sudo bash scripts/setup-system.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi
TARGET_USER="${SUDO_USER:-bernardoct}"

# python3-venv and cmake are for building the virtualenvs and llama.cpp.
echo "==> Installing audio packages and build tools"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  pulseaudio-module-bluetooth libportaudio2 libmpv2 ffmpeg \
  python3-venv cmake

# JetPack ships a drop-in that starts bluetoothd with
# --noplugin=audio,a2dp,avrcp, which makes speakers unconnectable.
# A later-sorting drop-in in /etc restores the stock command line.
echo "==> Enabling Bluetooth audio profiles"
# bluetoothd is in /usr/libexec on Ubuntu 24.04 (JetPack 7) and in /usr/lib on
# earlier releases.
BLUETOOTHD=""
for candidate in /usr/libexec/bluetooth/bluetoothd /usr/lib/bluetooth/bluetoothd; do
  if [[ -x "${candidate}" ]]; then
    BLUETOOTHD="${candidate}"
    break
  fi
done
if [[ -z "${BLUETOOTHD}" ]]; then
  echo "bluetoothd not found; is the bluez package installed?" >&2
  exit 1
fi
install -d /etc/systemd/system/bluetooth.service.d
cat > /etc/systemd/system/bluetooth.service.d/zz-enable-audio.conf <<EOF
[Service]
ExecStart=
ExecStart=${BLUETOOTHD}
EOF
# Scripts that trim services for memory tend to disable and mask Bluetooth.
# Unmasking alone would not bring it back at the next boot, so enable it too.
systemctl unmask bluetooth.service
systemctl daemon-reload
systemctl enable bluetooth.service
systemctl restart bluetooth.service

# The board boots headless, so the user's PulseAudio (and the assistant's
# user services) only start at boot if lingering is on.
echo "==> Enabling lingering for ${TARGET_USER}"
loginctl enable-linger "${TARGET_USER}"

# NetworkManager can give up on Wi-Fi after the router drops, leaving the board
# offline until a reboot.
echo "==> Installing the Wi-Fi watchdog"
bash "$(dirname "$0")/install-wifi-watchdog.sh"

echo "==> Done"
