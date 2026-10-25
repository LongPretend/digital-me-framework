#!/usr/bin/env bash
set -euo pipefail

LABEL="com.example.digitalme.openviking"
DOMAIN="gui/$(id -u)"

if curl -fsS --max-time 3 "http://127.0.0.1:1933/health" >/dev/null 2>&1; then
  echo "OpenViking is already healthy at http://127.0.0.1:1933/health"
  exit 0
fi

launchctl kickstart -k "${DOMAIN}/${LABEL}"
for _ in {1..15}; do
  if curl -fsS --max-time 3 "http://127.0.0.1:1933/health" >/dev/null 2>&1; then
    echo "OpenViking started by LaunchAgent at http://127.0.0.1:1933/health"
    exit 0
  fi
  sleep 1
done

echo "OpenViking did not become healthy. Inspect: launchctl print ${DOMAIN}/${LABEL}"
exit 1
