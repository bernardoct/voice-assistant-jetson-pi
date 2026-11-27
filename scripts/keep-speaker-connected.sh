#!/usr/bin/env bash
# Keep the Bluetooth speaker connected and selected as the audio output.
#
# One connect attempt at boot is not enough: Bluetooth audio may not be ready
# yet, and the speaker powers itself off when idle and comes back later. Until
# it is connected, PulseAudio plays into the board's unused onboard output.
set -u

MAC="${BT_SPEAKER_MAC:-}"
if [[ -z "${MAC}" ]]; then
  echo "BT_SPEAKER_MAC is not set; nothing to do."
  exec sleep infinity
fi
SINK="bluez_sink.${MAC//:/_}.a2dp_sink"
was_connected=""

while true; do
  if bluetoothctl info "${MAC}" | grep -q "Connected: yes"; then
    connected=yes
  else
    connected=no
    bluetoothctl --timeout 10 connect "${MAC}" >/dev/null 2>&1 && connected=yes
  fi
  if [[ "${connected}" != "${was_connected}" ]]; then
    echo "Speaker ${MAC} connected: ${connected}"
    was_connected="${connected}"
  fi

  if [[ "${connected}" == yes ]]; then
    if ! pactl list short sinks | grep -q "${SINK}"; then
      # Linked but with no audio profile, as happens when PulseAudio restarts
      # underneath the connection. Connecting again brings the profile up.
      echo "Speaker is connected without audio; reconnecting its audio profile"
      bluetoothctl --timeout 10 connect "${MAC}" >/dev/null 2>&1
    elif [[ "$(pactl get-default-sink)" != "${SINK}" ]]; then
      pactl set-default-sink "${SINK}" && echo "Audio output set to the speaker"
    fi
  fi
  sleep 30
done
