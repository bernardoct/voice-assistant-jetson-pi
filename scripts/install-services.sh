#!/usr/bin/env bash
# Install and start the voice assistant's systemd user services.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR="${HOME}/.config/systemd/user"
mkdir -p "${UNIT_DIR}"
for unit in "${REPO}"/systemd/va-*.service; do
  ln -sf "${unit}" "${UNIT_DIR}/$(basename "${unit}")"
done
systemctl --user daemon-reload
# The services need PulseAudio itself (bluez_sink.* names). On Ubuntu 24.04,
# PipeWire's replacement takes the same socket and WirePlumber can claim the
# Bluetooth speaker, so keep both out of this user's session.
systemctl --user mask --now pipewire-pulse.socket pipewire-pulse.service wireplumber.service
# PulseAudio quits 20 s after its last client goes. On a headless board the
# satellite is usually its only client, so restarting the satellite took
# PulseAudio, and with it the Bluetooth speaker's connection, down too. Keep it
# running. A user daemon.conf replaces the system one, so start from a copy.
PULSE_CONF="${HOME}/.config/pulse/daemon.conf"
mkdir -p "$(dirname "${PULSE_CONF}")"
[[ -f "${PULSE_CONF}" ]] || cp /etc/pulse/daemon.conf "${PULSE_CONF}"
if grep -q '^[[:space:]]*exit-idle-time' "${PULSE_CONF}"; then
  sed -i 's/^[[:space:]]*exit-idle-time.*/exit-idle-time = -1/' "${PULSE_CONF}"
else
  echo "exit-idle-time = -1" >> "${PULSE_CONF}"
fi
systemctl --user enable --now pulseaudio.socket pulseaudio.service
systemctl --user enable --now va-llm va-router va-stt va-tts va-websearch va-speaker va-satellite va-watchdog va-mdns
systemctl --user --no-pager --lines=0 status 'va-*' | grep -E "●|Active:"
