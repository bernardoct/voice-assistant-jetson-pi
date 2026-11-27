#!/usr/bin/env bash
# Start the satellite on the network interface that reaches Home Assistant,
# playing through the Bluetooth speaker.
#
# Left to itself the satellite picks an interface from the default routes, and
# on a Jetson that can be the USB device-mode bridge (l4tbr0, 192.168.55.1)
# instead of Wi-Fi. It then listens where Home Assistant cannot reach it and,
# with a different MAC address, presents itself as a different device.
#
# With BT_SPEAKER_MAC set, the output is that speaker by name, not PulseAudio's
# current default, so nothing is ever played through another output. The
# satellite refuses to start with an output that does not exist, so if the
# speaker has not connected within SPEAKER_WAIT seconds it starts on the
# default output instead (va-speaker makes the speaker the default as soon as
# it connects); voice commands keep working while the speaker is off.
#
# Extra arguments are passed on to linux_voice_assistant.
set -u

host="${HA_URL:?HA_URL is not set}"
host="${host#*://}"
host="${host%%[:/]*}"

waited=0
while true; do
  address="$(getent ahostsv4 "${host}" | awk 'NR==1{print $1}')"
  iface=""
  if [[ -n "${address}" ]]; then
    iface="$(ip -o route get "${address}" 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p')"
  fi
  if [[ -n "${iface}" && "$(cat "/sys/class/net/${iface}/operstate" 2>/dev/null)" == up ]] \
      && ip -4 -o addr show dev "${iface}" | grep -q inet; then
    break
  fi
  (( waited % 30 == 0 )) && echo "Waiting for a network route to Home Assistant (${host})..."
  sleep 2
  waited=$(( waited + 2 ))
done

echo "Home Assistant (${host}) is reached through ${iface}"

SPEAKER_WAIT=60
output=pulse
if [[ -n "${BT_SPEAKER_MAC:-}" ]]; then
  sink="bluez_sink.${BT_SPEAKER_MAC//:/_}.a2dp_sink"
  waited=0
  until pactl list short sinks 2>/dev/null | grep -q "${sink}"; do
    if (( waited >= SPEAKER_WAIT )); then
      echo "Bluetooth speaker ${BT_SPEAKER_MAC} is not connected after ${SPEAKER_WAIT} s; using the default output"
      sink=""
      break
    fi
    (( waited == 0 )) && echo "Waiting for the Bluetooth speaker ${BT_SPEAKER_MAC}..."
    sleep 2
    waited=$(( waited + 2 ))
  done
  [[ -n "${sink}" ]] && output="pulse/${sink}"
fi
echo "Audio output: ${output}"

exec "$(dirname "$0")/../.venv-satellite/bin/python" -m linux_voice_assistant \
  --network-interface "${iface}" --audio-output-device "${output}" "$@"
