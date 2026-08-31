#!/usr/bin/env bash
set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORKSPACE="${DIGITAL_ME_WORKSPACE:-$HOME/Documents/Digital Employee}"
STATE_DIR="${DIGITAL_ME_STATE_DIR:-$HOME/Library/Application Support/Digital Me/state-v4}"
OV="${OPENVIKING_CLI:-$(command -v ov 2>/dev/null || true)}"
MAX_HOURS=6
INTERVAL_SECONDS=300
LOCK="${STATE_DIR}/semantic-maintenance.lock"
RUN_DIR="${WORKSPACE}/runs/$(date '+%Y-%m-%d')-openviking-semantic-maintenance-$(date '+%H%M%S')"
TRACE="${RUN_DIR}/retrieval-trace.md"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --max-hours) shift; MAX_HOURS="${1:-6}" ;;
    --interval-seconds) shift; INTERVAL_SECONDS="${1:-300}" ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

[[ -n "$OV" && -x "$OV" ]] || { echo "BLOCKED OpenViking CLI unavailable" >&2; exit 1; }
mkdir -p "$STATE_DIR" "$RUN_DIR"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "BLOCKED semantic maintenance lock exists: $LOCK" >&2
  exit 1
fi
trap 'rm -rf "$LOCK"; "$SCRIPT_DIR/set-semantic-mode.sh" low-load >/dev/null 2>&1 || true' EXIT INT TERM

printf '# OpenViking Semantic Maintenance\n\n' > "$TRACE"
printf '%s\n' "- started=$(date '+%Y-%m-%d %H:%M:%S')" >> "$TRACE"
printf '%s\n' "- max_hours=$MAX_HOURS" >> "$TRACE"
printf '%s\n' "- interval_seconds=$INTERVAL_SECONDS" >> "$TRACE"

if ! "$SCRIPT_DIR/set-semantic-mode.sh" drain >> "$TRACE" 2>&1; then
  echo "BLOCKED unable to enter drain mode" >&2
  exit 1
fi

start="$(date +%s)"
last_processed=-1
stalled=0
while :; do
  status_json="$("$OV" status -o json 2>/dev/null || true)"
  if [[ -z "$status_json" ]]; then
    echo "- status=failed" >> "$TRACE"
    break
  fi
  snapshot="$(printf '%s' "$status_json" | python3 "$SCRIPT_DIR/queue-snapshot.py" 2>/dev/null || true)"
  echo "$(date '+%Y-%m-%d %H:%M:%S') $snapshot" >> "$TRACE"
  pending="$(printf '%s' "$snapshot" | python3 -c 'import json,sys; print(sum(json.load(sys.stdin).get(k,0) for k in ("semantic_pending","semantic_processing","nodes_pending","nodes_processing","embedding_pending","embedding_processing"))) ' 2>/dev/null || echo 1)"
  processed="$(printf '%s' "$snapshot" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(sum(d.get(k,0) for k in ("semantic_processed","nodes_processed","embedding_processed"))) ' 2>/dev/null || echo 0)"
  if [[ "$pending" == "0" ]]; then
    echo "- stop_reason=queue_drained" >> "$TRACE"
    break
  fi
  if [[ "$processed" -le "$last_processed" ]]; then
    stalled=$((stalled + 1))
  else
    stalled=0
  fi
  last_processed="$processed"
  if (( stalled >= 3 )); then
    echo "- stop_reason=no_progress" >> "$TRACE"
    break
  fi
  if (( $(date +%s) - start >= MAX_HOURS * 3600 )); then
    echo "- stop_reason=max_runtime" >> "$TRACE"
    break
  fi
  sleep "$INTERVAL_SECONDS"
done

echo "OpenViking semantic maintenance finished: $RUN_DIR"
