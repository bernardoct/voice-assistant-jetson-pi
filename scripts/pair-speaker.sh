#!/usr/bin/env bash
# Pair the Bluetooth speaker (BT_SPEAKER_MAC in .env): step 3 of 3 on a clean
# install. Put the speaker in pairing mode first. va-speaker connects it and
# makes it the audio output from then on.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
MAC="${BT_SPEAKER_MAC:?Set BT_SPEAKER_MAC in .env}"

has() { grep -q "$1: yes" <<<"$(bluetoothctl info "${MAC}" 2>/dev/null)"; }

bluetoothctl power on >/dev/null
if ! has Paired; then
  echo "Looking for ${MAC}..."
  # Scanning has to stay on while pairing, or BlueZ forgets the speaker.
  bluetoothctl --timeout 60 scan on >/dev/null 2>&1 &
  scan=$!
  trap 'kill "${scan}" 2>/dev/null || true' EXIT
  for _ in $(seq 1 30); do
    if grep -q "Name:" <<<"$(bluetoothctl info "${MAC}" 2>/dev/null)"; then
      break
    fi
    sleep 1
  done
  bluetoothctl pairable on >/dev/null
  bluetoothctl --timeout 20 pair "${MAC}" || true
fi
if ! has Paired; then
  echo "Pairing failed. Check that the speaker is in pairing mode and not connected to another device." >&2
  exit 1
fi
bluetoothctl trust "${MAC}" >/dev/null
bluetoothctl --timeout 15 connect "${MAC}" >/dev/null || true
for _ in $(seq 1 15); do
  if grep -q "bluez_sink.${MAC//:/_}" <<<"$(pactl list short sinks)"; then
    echo "The speaker is paired and ready for audio."
    # Its name only exists now, so restart the satellite to use it directly.
    systemctl --user try-restart va-satellite
    exit 0
  fi
  sleep 1
done
echo "The speaker is paired, but PulseAudio has no output for it. Check: systemctl --user status pulseaudio" >&2
exit 1
