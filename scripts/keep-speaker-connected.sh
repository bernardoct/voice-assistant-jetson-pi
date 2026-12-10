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
# Log the battery level this often while connected, so the log shows whether
# the battery was running down before a drop.
BATTERY_LOG_INTERVAL=1800
last_battery=""
last_battery_at=""
last_battery_log=-${BATTERY_LOG_INTERVAL}

is_connected() {
  bluetoothctl info "${MAC}" | grep -q "Connected: yes"
}

# Prints the speaker's battery percentage, or nothing if it does not report one.
battery_level() {
  bluetoothctl info "${MAC}" | sed -n 's/.*Battery Percentage: .*(\([0-9]*\)).*/\1/p'
}

while true; do
  # bluetoothctl exits 0 even when the connection fails (a page timeout while
  # the speaker is off, for instance), so ask for the link state afterwards
  # instead of trusting its exit status.
  is_connected || bluetoothctl --timeout 10 connect "${MAC}" >/dev/null 2>&1
  if is_connected; then
    connected=yes
  else
    connected=no
  fi
  if [[ "${connected}" != "${was_connected}" ]]; then
    echo "Speaker ${MAC} connected: ${connected}"
    if [[ "${connected}" == no && -n "${last_battery}" ]]; then
      echo "Last battery reading before the drop: ${last_battery}% at ${last_battery_at}"
    fi
    was_connected="${connected}"
    last_battery_log=-${BATTERY_LOG_INTERVAL}
  fi

  if [[ "${connected}" == yes ]]; then
    level="$(battery_level)"
    if [[ -n "${level}" ]]; then
      last_battery="${level}"
      last_battery_at="$(date '+%b %d %H:%M:%S')"
      if (( SECONDS - last_battery_log >= BATTERY_LOG_INTERVAL )); then
        echo "Speaker battery: ${level}%"
        last_battery_log=${SECONDS}
      fi
    fi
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
