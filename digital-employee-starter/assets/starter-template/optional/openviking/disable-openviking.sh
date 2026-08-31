#!/usr/bin/env bash
set -euo pipefail

WORKSPACE="${DIGITAL_ME_WORKSPACE:-$HOME/Documents/Digital Employee}"
CONFIG="$WORKSPACE/config/runtime.json"
LABEL="${DIGITAL_ME_OV_LAUNCHD_LABEL:-com.digitalme.openviking}"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace) shift; WORKSPACE="${1:-}" ; CONFIG="$WORKSPACE/config/runtime.json" ;;
    *) echo "Usage: $0 [--workspace <workspace>]" >&2; exit 2 ;;
  esac
  shift
done

[[ -f "$CONFIG" ]] || { echo "Core workspace config missing: $CONFIG" >&2; exit 1; }
python3 - "$CONFIG" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8"))
data["recall_backend"] = "local"
data.setdefault("openviking", {})["enabled"] = False
data["openviking"].pop("verified_at", None)
path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
launchctl bootout "gui/$(id -u)" "$PLIST" >/dev/null 2>&1 || true
echo "OpenViking disabled; Digital Employee fallback backend=local"
