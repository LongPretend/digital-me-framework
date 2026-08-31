#!/usr/bin/env bash
set -u

WORKSPACE="${DIGITAL_ME_WORKSPACE:-$HOME/Documents/Digital Employee}"
CONFIG="$WORKSPACE/config/runtime.json"
OV="${OPENVIKING_CLI:-$(command -v ov 2>/dev/null || true)}"
OLLAMA="${OLLAMA_BIN:-$(command -v ollama 2>/dev/null || true)}"

if [[ ! -f "$CONFIG" ]]; then
  echo "FAIL core_config_missing path=$CONFIG"
  exit 1
fi

enabled="$(python3 - "$CONFIG" <<'PY'
import json, sys
from pathlib import Path
data=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print("true" if (data.get("openviking") or {}).get("enabled") else "false")
PY
)"
if [[ "$enabled" != "true" ]]; then
  echo "PASS openviking_optional_disabled backend=local"
  exit 0
fi

failures=0
if [[ -z "$OV" || ! -x "$OV" ]]; then
  echo "FAIL openviking_cli_missing"
  failures=$((failures + 1))
fi
if [[ -z "$OLLAMA" || ! -x "$OLLAMA" ]]; then
  echo "FAIL ollama_missing"
  failures=$((failures + 1))
fi
if curl -fsS --max-time 5 http://127.0.0.1:1933/health >/tmp/digital-me-v4-openviking-health.json 2>/dev/null; then
  echo "PASS openviking_health"
else
  echo "FAIL openviking_health"
  failures=$((failures + 1))
fi
if [[ -n "$OV" && -x "$OV" ]]; then
  if "$OV" status -o json >/tmp/digital-me-v4-openviking-status.json 2>/dev/null; then
    echo "PASS openviking_queue_status"
  else
    echo "WARN openviking_queue_status_unavailable"
  fi
fi
if [[ -n "$OLLAMA" && -x "$OLLAMA" ]]; then
  models="$("$OLLAMA" list 2>/dev/null || true)"
  grep -q "qwen3-embedding:0.6b" <<<"$models" && echo "PASS embedding_model" || { echo "WARN embedding_model_missing"; }
  grep -q "qwen3.5:4b" <<<"$models" && echo "PASS session_memory_model" || { echo "WARN session_memory_model_missing"; }
fi
if [[ -f "$WORKSPACE/scripts/context-pack-local.py" ]]; then
  if DIGITAL_ME_RECALL_BACKEND=openviking python3 "$WORKSPACE/scripts/context-pack-local.py" \
    --root "$WORKSPACE" --task-key "optional-openviking-check" \
    "OpenViking local recall health and canonical context" >/tmp/digital-me-v4-openviking-recall.txt 2>/dev/null; then
    echo "PASS openviking_recall"
  else
    echo "WARN openviking_recall_unavailable"
  fi
fi
if [[ -f "$WORKSPACE/scripts/configure-openviking-session-memory.py" ]]; then
  python3 "$WORKSPACE/scripts/configure-openviking-session-memory.py" --check \
    && echo "PASS session_memory_check" \
    || echo "WARN session_memory_check_failed"
else
  echo "INFO session_memory_contract_checker_not_bundled"
fi
if [[ "$failures" -gt 0 ]]; then
  echo "BLOCKED openviking_optional_check failures=$failures"
  exit 1
fi
python3 - "$CONFIG" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path
path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8"))
data.setdefault("openviking", {})["verified_at"] = datetime.now(timezone.utc).isoformat()
path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
echo "PASS openviking_optional_runtime"
