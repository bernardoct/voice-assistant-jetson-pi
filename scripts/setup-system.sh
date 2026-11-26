#!/usr/bin/env bash
# One-time system setup for the Jetson voice assistant. Run with sudo.
#   sudo bash scripts/setup-system.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi
TARGET_USER="${SUDO_USER:-bernardoct}"

echo "==> Installing audio packages"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  pulseaudio-module-bluetooth libportaudio2 libmpv1 ffmpeg

# JetPack ships a drop-in that starts bluetoothd with
# --noplugin=audio,a2dp,avrcp, which makes speakers unconnectable.
# A later-sorting drop-in in /etc restores the stock command line.
echo "==> Enabling Bluetooth audio profiles"
install -d /etc/systemd/system/bluetooth.service.d
cat > /etc/systemd/system/bluetooth.service.d/zz-enable-audio.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/lib/bluetooth/bluetoothd
EOF
systemctl daemon-reload
systemctl restart bluetooth

# The board boots headless, so the user's PulseAudio (and the assistant's
# user services) only start at boot if lingering is on.
echo "==> Enabling lingering for ${TARGET_USER}"
loginctl enable-linger "${TARGET_USER}"

echo "==> Done"
