#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${DIGITAL_ME_PYTHON:-python3}"
_ov05_rc=0
PYTHONPATH="${SCRIPT_DIR}${PYTHONPATH:+:${PYTHONPATH}}" "$PYTHON" -c 'import sys; from ov_v05_router import dispatch; r=dispatch("maintenance",sys.argv[1:]); sys.exit(42 if r is None else r)' "$@" || _ov05_rc=$?
if [[ "$_ov05_rc" -ne 42 ]]; then exit "$_ov05_rc"; fi
set -u

OV="$HOME/.local/share/digital-me/openviking/venv/bin/ov"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SNAPSHOT="${SCRIPT_DIR}/openviking-queue-snapshot.py"
STATE="$HOME/.local/state/digital-me/openviking-sync/semantic-maintenance-state.json"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SESSION_MEMORY="${DIGITAL_ME_OV_SESSION_MEMORY_SCRIPT:-${SCRIPT_DIR}/digital-me-session-memory.py}"

printf '%s\n' "OpenViking Semantic Maintenance"
python3 "$(dirname "$0")/openviking-semantic-report.py" || echo "语义刷新：状态读取失败"

printf '\n%s\n' "Session Memory"
if [[ -f "$SESSION_MEMORY" ]]; then
  session_status="$(python3 "$SESSION_MEMORY" status --refresh --json 2>/dev/null || true)"
  if [[ -n "$session_status" ]]; then
    printf '%s' "$session_status" | python3 -c '
import json, sys
d = json.load(sys.stdin)
def show(value):
    return "unknown" if value is None else str(value)
print("configured={} projects={}/{}".format(str(bool(d.get("configured"))).lower(), d.get("configured_projects", 0), d.get("activated_projects", 0)))
hook = d.get("last_hook") or {}
print("observed={} last_hook={}".format(str(bool(d.get("observed"))).lower(), show(hook.get("observed_at"))))
audit = d.get("last_audit_event") or {}
if audit:
    print("last_audit_event={}:{}:{} at={} counts_as_observed={}".format(
        audit.get("agent", "unknown"), audit.get("event", "unknown"),
        audit.get("status", "unknown"), show(audit.get("observed_at")),
        str(audit == hook and bool(hook)).lower()))
print("reconciled={} last_run={}".format(str(bool(d.get("reconciled"))).lower(), show(d.get("last_reconcile_at"))))
print("uat_run_passed={} checkpoint={} (independent of overall reconcile)".format(
    str(bool(d.get("uat_run_passed"))).lower(), show(d.get("uat_checkpoint"))))
print("latest_codex_transcript={}".format(show(d.get("latest_transcript_at"))))
print("latest_ov_session={}".format(show(d.get("latest_ov_session_at"))))
print("freshness_lag_seconds={} freshness_ok={}".format(show(d.get("freshness_lag_seconds")), str(bool(d.get("freshness_ok"))).lower()))
print("pending_sessions={} pending_messages={} active_sessions={}".format(show(d.get("pending_sessions")), show(d.get("pending_messages")), show(d.get("active_sessions"))))
print("identity_unproven_sessions={}".format(show(d.get("identity_unproven_sessions"))))
print("last_run_preflight_at={} ready={} blocked_identity={}".format(
    show(d.get("preflight_snapshot_at")), show(d.get("preflight_ready_count")),
    show(d.get("preflight_blocked_identity_count"))))
night = d.get("last_nightly") or {}
print("last_nightly=success:{} failed:{} unverified:{}".format(night.get("processed", 0), night.get("failed", 0), night.get("unverified", 0)))
print("uat_passed_at={} consecutive_fresh_days={}".format(show(d.get("uat_passed_at")), d.get("consecutive_fresh_days", 0)))
if not d.get("observed"):
    print("WARNING: Hook not observed")
if not d.get("freshness_ok"):
    print("WARNING: Session Memory freshness exceeds 24h or is not yet measurable")
if d.get("identity_unproven_sessions"):
    print("WARNING: Legacy Session cursor identity requires archive verification")
' || echo "session_memory=status_parse_failed"
  else
    echo "session_memory=status_unavailable"
  fi
else
  echo "session_memory=script_missing"
fi

printf '\n%s\n' "内部运行信息（队列计数不等于摘要生成数）"
if [[ -x "${SCRIPT_DIR}/status-openviking.sh" ]]; then
  worker_line="$("${SCRIPT_DIR}/status-openviking.sh" 2>/dev/null | sed -n '/^Semantic worker:/{n;p;}')"
  printf 'mode=%s\n' "${worker_line#  }"
else
  echo "mode=unverified (worker status checker missing)"
fi

if [[ -x "$OV" ]]; then
  printf 'internal_queue='
  "$OV" status -o json 2>/dev/null | python3 "$SNAPSHOT" 2>/dev/null || echo "unavailable"
else
  echo "queue=ov_cli_missing"
fi

for suffix in weeknight sat sun; do
  label="org.digitalme.openviking-semantic-maintenance-$suffix"
  output="$(launchctl print "gui/$(id -u)/$label" 2>/dev/null || true)"
  state="$(printf '%s\n' "$output" | awk -F'= ' '/state =/{print $2; exit}')"
  runs="$(printf '%s\n' "$output" | awk -F'= ' '/runs =/{print $2; exit}')"
  exit_code="$(printf '%s\n' "$output" | awk -F'= ' '/last exit code =/{print $2; exit}')"
  printf '%s state=%s runs=%s last_exit=%s\n' \
    "$suffix" "${state:-unloaded}" "${runs:-0}" "${exit_code:-unknown}"
done

if [[ -f "$STATE" ]]; then
  printf '%s\n' "internal_queue_ledger（历史队列计数，非摘要数）:"
  jq '{
    cumulative_semantic_completed,
    last_run
  }' "$STATE"
else
  echo "ledger=missing"
fi

latest_run="$(find "${DIGITAL_ME_ROOT:-${SCRIPT_DIR}/..}/runs" \
  -maxdepth 1 -type d -name '*openviking-semantic-maintenance*' \
  -print 2>/dev/null | sort | tail -1)"
latest_scheduled=""
while IFS= read -r candidate; do
  if grep -q '^模式：scheduled-drain' "$candidate/summary.md" 2>/dev/null; then
    latest_scheduled="$candidate"
    break
  fi
done < <(
  find "${DIGITAL_ME_ROOT:-${SCRIPT_DIR}/..}/runs" \
    -maxdepth 1 -type d -name '*openviking-semantic-maintenance*' \
    -print 2>/dev/null | sort -r
)
echo "latest_run=${latest_run:-none}"
echo "latest_scheduled_run=${latest_scheduled:-none}"
