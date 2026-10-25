#!/usr/bin/env bash
set -euo pipefail

LABEL="com.example.digitalme.openviking"
DOMAIN="gui/$(id -u)"
PLIST_FILE="${HOME}/Library/LaunchAgents/${LABEL}.plist"

if ! launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
  launchctl bootstrap "${DOMAIN}" "${PLIST_FILE}"
fi
launchctl kickstart -k "${DOMAIN}/${LABEL}"

for _ in {1..15}; do
  if curl -fsS --max-time 3 "http://127.0.0.1:1933/health" >/dev/null 2>&1; then
    "$(dirname "$0")/status-openviking.sh"
    exit 0
  fi
  sleep 1
done

echo "OpenViking did not become healthy. Inspect: launchctl print ${DOMAIN}/${LABEL}" >&2
exit 1
