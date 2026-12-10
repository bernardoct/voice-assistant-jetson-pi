#!/usr/bin/env bash
# Reconnect Wi-Fi when NetworkManager has given up on it.
#
# When the router drops and an association attempt times out, NetworkManager
# can fail the connection with reason 'no-secrets' (it suspects the password)
# and then stops trying until someone reconnects by hand. The Jetson stays
# offline, without SSH, until it is rebooted. This checks the Wi-Fi device every
# CHECK_SECONDS and, after it has been disconnected for RECONNECT_AFTER checks
# in a row, asks NetworkManager to connect it, which clears that block. While the
# router is still down the attempt fails and is repeated at the same pace.
#
# Runs as root (a system service): an unprivileged user may not activate
# connections. Installed by scripts/install-wifi-watchdog.sh. A Wi-Fi
# disconnected on purpose with `nmcli device disconnect` is reconnected too;
# stop va-wifi-watchdog first to keep it down.
set -u

CHECK_SECONDS="${CHECK_SECONDS:-30}"
RECONNECT_AFTER="${RECONNECT_AFTER:-2}"
CONNECT_WAIT="${CONNECT_WAIT:-60}"
MAX_CHECKS="${MAX_CHECKS:-0}"  # for tests; 0 runs forever

wifi_device() {
  nmcli -t -f DEVICE,TYPE device 2>/dev/null | awk -F: '$2 == "wifi" { print $1; exit }'
}

# NetworkManager's numeric device state: 100 connected, 30 disconnected,
# 40-90 connecting, 20 unavailable (radio off), 10 unmanaged.
device_state() {
  nmcli -g GENERAL.STATE device show "$1" 2>/dev/null | awk '{ print $1 }'
}

down=0
checks=0
while (( MAX_CHECKS == 0 || checks < MAX_CHECKS )); do
  checks=$(( checks + 1 ))
  device="$(wifi_device)"
  state=""
  [[ -n "${device}" ]] && state="$(device_state "${device}")"

  # Only "disconnected": connecting is NetworkManager at work, and unavailable
  # or unmanaged are not something a connect request can fix.
  if [[ "${state}" == 30 ]]; then
    down=$(( down + 1 ))
    if (( down >= RECONNECT_AFTER )); then
      echo "Wi-Fi ${device} has been disconnected for ${down} checks; asking NetworkManager to connect it"
      if output="$(nmcli --wait "${CONNECT_WAIT}" device connect "${device}" 2>&1)"; then
        echo "Wi-Fi ${device} connected: ${output}"
      else
        echo "Wi-Fi ${device} did not connect, will retry: ${output}"
      fi
      down=0
    fi
  else
    if (( down > 0 )); then
      echo "Wi-Fi ${device:-?} is no longer disconnected (state ${state:-unknown})"
    fi
    down=0
  fi

  (( MAX_CHECKS != 0 && checks >= MAX_CHECKS )) || sleep "${CHECK_SECONDS}"
done
