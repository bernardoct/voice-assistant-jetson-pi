#!/usr/bin/env bash
# Advertise llm.local on the LAN at this machine's current address, and
# advertise it again if the address changes (it comes from DHCP).
# Needs avahi-publish (avahi-utils, installed by scripts/setup-https.sh).
set -euo pipefail
NAME=llm.local

# The address used for the default route, so never Docker's or the USB bridge's.
lan_address() {
  ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' || true
}

address="$(lan_address)"
if [[ -z "${address}" ]]; then
  echo "No LAN address yet" >&2
  exit 1
fi

# -R: no reverse record, since the address already belongs to this host's name.
avahi-publish -a -R "${NAME}" "${address}" &
publisher=$!
trap 'kill "${publisher}" 2>/dev/null || true' EXIT
trap 'exit 0' TERM INT

# On any change, exit and let systemd start this again.
while kill -0 "${publisher}" 2>/dev/null; do
  sleep 15 &
  wait $! || true
  current="$(lan_address)"
  if [[ "${current}" != "${address}" ]]; then
    echo "Address changed from ${address} to ${current:-none}"
    exit 1
  fi
done
echo "avahi-publish stopped" >&2
exit 1
