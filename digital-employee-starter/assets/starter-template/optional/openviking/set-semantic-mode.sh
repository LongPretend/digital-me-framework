#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-}"
LABEL="${DIGITAL_ME_OV_LAUNCHD_LABEL:-com.digitalme.openviking}"
PLIST="${HOME}/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"

case "$MODE" in
  low-load|drain) ;;
  *) echo "Usage: $0 low-load|drain" >&2; exit 2 ;;
esac

if [[ ! -f "$PLIST" ]]; then
  echo "BLOCKED OpenViking LaunchAgent missing: $PLIST" >&2
  exit 1
fi

/usr/libexec/PlistBuddy -c "Delete :EnvironmentVariables:DIGITAL_ME_DISABLE_SEMANTIC_WORKER" "$PLIST" >/dev/null 2>&1 || true
if [[ "$MODE" == "low-load" ]]; then
  /usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:DIGITAL_ME_DISABLE_SEMANTIC_WORKER string 1" "$PLIST"
fi
plutil -lint "$PLIST" >/dev/null
launchctl bootout "$DOMAIN" "$PLIST" >/dev/null 2>&1 || true
launchctl bootstrap "$DOMAIN" "$PLIST"
launchctl kickstart -k "$DOMAIN/$LABEL"
echo "OpenViking semantic mode=$MODE"
