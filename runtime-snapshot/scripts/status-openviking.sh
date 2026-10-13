#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${DIGITAL_ME_PYTHON:-python3}"
_ov05_rc=0
PYTHONPATH="${SCRIPT_DIR}${PYTHONPATH:+:${PYTHONPATH}}" "$PYTHON" -c 'import sys; from ov_v05_router import dispatch; r=dispatch("status",sys.argv[1:]); sys.exit(42 if r is None else r)' "$@" || _ov05_rc=$?
if [[ "$_ov05_rc" -ne 42 ]]; then exit "$_ov05_rc"; fi
set -euo pipefail

LABEL="org.digitalme.openviking"
DOMAIN="gui/$(id -u)"
HEALTH_URL="http://127.0.0.1:1933/health"
STATE_DIR="${HOME}/Library/Application Support/Digital Me/openviking-sync"
WORKER_PROOF="${STATE_DIR}/semantic-worker-runtime.json"
QUEUE_MANAGER="${HOME}/Library/Application Support/Digital Me/openviking/venv/lib/python3.12/site-packages/openviking/storage/queuefs/queue_manager.py"

echo "LaunchAgent:"
if launchctl print "${DOMAIN}/${LABEL}" >/dev/null 2>&1; then
  echo "  loaded ${LABEL}"
else
  echo "  not loaded ${LABEL}"
fi

echo
echo "Semantic worker:"
runtime_info="$(launchctl print "${DOMAIN}/${LABEL}" 2>/dev/null || true)"
runtime_pid="$(printf '%s\n' "${runtime_info}" | sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\)$/\1/p' | head -1)"
runtime_flag="$(printf '%s\n' "${runtime_info}" | sed -n 's/^[[:space:]]*DIGITAL_ME_DISABLE_SEMANTIC_WORKER => \([01]\)$/\1/p' | head -1)"
if [[ -f "${QUEUE_MANAGER}" ]] &&
   grep -Fq 'os.environ.get("DIGITAL_ME_DISABLE_SEMANTIC_WORKER") == "1"' "${QUEUE_MANAGER}"; then
  patch_sha256="$(shasum -a 256 "${QUEUE_MANAGER}" | awk '{print $1}')"
else
  patch_sha256=""
fi
proof_pid="$(jq -r '.pid // empty' "${WORKER_PROOF}" 2>/dev/null || true)"
proof_mode="$(jq -r '.mode // empty' "${WORKER_PROOF}" 2>/dev/null || true)"
proof_sha256="$(jq -r '.patch_sha256 // empty' "${WORKER_PROOF}" 2>/dev/null || true)"
if [[ -n "${patch_sha256}" && "${runtime_pid}" == "${proof_pid}" &&
      "${patch_sha256}" == "${proof_sha256}" && "${proof_mode}" == "low-load" &&
      "${runtime_flag}" == "1" ]]; then
  echo "  disabled (verified low-load runtime)"
elif [[ -n "${patch_sha256}" && "${runtime_pid}" == "${proof_pid}" &&
        "${patch_sha256}" == "${proof_sha256}" && "${proof_mode}" == "drain" &&
        "${runtime_flag}" != "1" ]]; then
  echo "  enabled (verified drain runtime)"
else
  echo "  unverified (configuration or source does not prove current worker state)"
  [[ -n "${patch_sha256}" ]] || echo "  installed worker guard: missing"
  [[ -n "${runtime_pid}" ]] || echo "  OpenViking process: unavailable"
fi

echo
echo "Port:"
if command -v lsof >/dev/null 2>&1; then
  if lsof -nP -iTCP:1933 -sTCP:LISTEN; then
    :
  else
    echo "  no listener on 127.0.0.1:1933"
  fi
else
  echo "  lsof not available"
fi

echo
echo "Health:"
if curl -fsS --max-time 3 "${HEALTH_URL}"; then
  echo
else
  echo "  not healthy at ${HEALTH_URL}"
  exit 1
fi
