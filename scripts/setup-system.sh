#!/usr/bin/env bash
# System setup for the Jetson voice assistant: step 1 of 3 on a clean install.
#   sudo bash scripts/setup-system.sh && sudo reboot
# Safe to run again. Handles Ubuntu 22.04 (JetPack 6) and 24.04 (JetPack 7).
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi
TARGET_USER="${SUDO_USER:-}"
if [[ -z "${TARGET_USER}" || "${TARGET_USER}" == root ]]; then
  echo "Run with sudo from the account that will run the assistant, not as root." >&2
  exit 1
fi
export DEBIAN_FRONTEND=noninteractive

echo "==> Installing packages"
apt-get update -qq
mpv=libmpv2 # 24.04; 22.04 only has libmpv1
apt-cache show "${mpv}" >/dev/null 2>&1 || mpv=libmpv1
# On 24.04 this replaces the pipewire-audio package, which conflicts with
# PulseAudio. The scripts and the microphone name rely on PulseAudio's names.
apt-get install -y --no-install-recommends \
  pulseaudio pulseaudio-utils pulseaudio-module-bluetooth rtkit bluez \
  libportaudio2 "${mpv}" ffmpeg \
  ca-certificates curl git build-essential cmake

if [[ ! -x /usr/local/cuda/bin/nvcc ]]; then
  echo "==> Installing the JetPack components (CUDA compiler); this is a large download"
  apt-get install -y nvidia-jetpack
fi

echo "==> Making PulseAudio the only sound server"
# Masking a unit that is not installed is harmless.
systemctl --global mask pipewire-pulse.socket pipewire-pulse.service wireplumber.service
systemctl --global enable pulseaudio.socket pulseaudio.service

# JetPack 6 ships a drop-in that starts bluetoothd with
# --noplugin=audio,a2dp,avrcp, which makes speakers unconnectable. A
# later-sorting drop-in in /etc restores the plain command line. The path
# differs: /usr/lib on 22.04, /usr/libexec on 24.04.
echo "==> Enabling Bluetooth audio profiles"
bluetoothd=""
for candidate in /usr/libexec/bluetooth/bluetoothd /usr/lib/bluetooth/bluetoothd; do
  if [[ -x "${candidate}" ]]; then
    bluetoothd="${candidate}"
    break
  fi
done
if [[ -z "${bluetoothd}" ]]; then
  echo "bluetoothd was not found, so Bluetooth was left unchanged." >&2
  exit 1
fi
install -d /etc/systemd/system/bluetooth.service.d
cat > /etc/systemd/system/bluetooth.service.d/zz-enable-audio.conf <<CONF
[Service]
ExecStart=
ExecStart=${bluetoothd}
CONF
systemctl daemon-reload
systemctl enable bluetooth
systemctl restart bluetooth

# Without a desktop session, sound and GPU devices are only accessible through
# these groups, and user services only start at boot if lingering is on.
echo "==> Setting up ${TARGET_USER}"
for group in audio video render; do
  if getent group "${group}" >/dev/null; then
    usermod -aG "${group}" "${TARGET_USER}"
  fi
done
loginctl enable-linger "${TARGET_USER}"

# The desktop would take memory the LLM needs.
# To undo: sudo systemctl set-default graphical.target
echo "==> Booting without the desktop"
systemctl set-default multi-user.target

echo "==> Done. Reboot now, then run: bash scripts/install.sh"
