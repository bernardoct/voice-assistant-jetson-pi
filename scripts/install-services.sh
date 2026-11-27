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
systemctl --user enable --now va-llm va-router va-stt va-tts va-websearch va-speaker va-satellite va-watchdog
systemctl --user --no-pager --lines=0 status 'va-*' | grep -E "●|Active:"
