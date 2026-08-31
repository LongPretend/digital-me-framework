#!/usr/bin/env bash
set -euo pipefail

WORKSPACE="${DIGITAL_ME_WORKSPACE:-$HOME/Documents/Digital Employee}"
CONFIG="$WORKSPACE/config/runtime.json"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

[[ -f "$CONFIG" ]] || { echo "Core workspace config missing: $CONFIG" >&2; exit 1; }
python3 - "$CONFIG" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8"))
data.setdefault("openviking", {})["semantic_mode"] = "low-load"
data["openviking"]["processing_mode"] = "vectors_only"
data["openviking"]["enabled"] = True
data["recall_backend"] = "openviking"
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
if [[ -f "$HOME/Library/LaunchAgents/${DIGITAL_ME_OV_LAUNCHD_LABEL:-com.digitalme.openviking}.plist" ]]; then
  "$SCRIPT_DIR/set-semantic-mode.sh" low-load
fi
echo "OpenViking enabled in low-load; normal ingest mode=vectors_only"
