#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORKSPACE="$HOME/Documents/Digital Employee"
CHECK_ONLY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace) shift; WORKSPACE="${1:-}" ;;
    --check-only) CHECK_ONLY=1 ;;
    *) echo "Usage: $0 --workspace <workspace> [--check-only]" >&2; exit 2 ;;
  esac
  shift
done

export DIGITAL_ME_WORKSPACE="$WORKSPACE"
export DIGITAL_ME_OPENVIKING_DIR="${DIGITAL_ME_OPENVIKING_DIR:-$HOME/Library/Application Support/Digital Me/openviking}"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "BLOCKED optional local OpenViking installer currently targets macOS."
  exit 1
fi
command -v python3 >/dev/null || { echo "BLOCKED python3_missing"; exit 1; }
command -v curl >/dev/null || { echo "BLOCKED curl_missing"; exit 1; }
disk_available_kb="$(df -Pk "$HOME" | awk 'NR==2 {print $4}')"
if [[ -n "$disk_available_kb" && "$disk_available_kb" -lt 5242880 ]]; then
  echo "BLOCKED disk_space_below_5GB"
  exit 1
fi
if (( CHECK_ONLY == 1 )); then
  command -v ollama >/dev/null && echo "PASS ollama_binary" || echo "WARN ollama_binary_missing"
  [[ -n "${OPENVIKING_CLI:-$(command -v ov 2>/dev/null || true)}" ]] \
    && echo "PASS openviking_cli" \
    || echo "WARN openviking_cli_missing"
  "$SCRIPT_DIR/check-local-openviking.sh"
  exit $?
fi

OV="${OPENVIKING_CLI:-$(command -v ov 2>/dev/null || true)}"
if [[ -z "$OV" || ! -x "$OV" ]]; then
  echo "BLOCKED OpenViking CLI missing. Install OpenViking separately, then rerun this script."
  exit 1
fi
command -v ollama >/dev/null || {
  echo "BLOCKED Ollama missing. Install Ollama and the required models first."
  exit 1
}

mkdir -p "$DIGITAL_ME_OPENVIKING_DIR" "$HOME/Library/Application Support/Digital Me/state-v4"
"$SCRIPT_DIR/enable-low-load.sh"

RUNTIME_BIN="$HOME/Library/Application Support/Digital Me/state-v4/bin"
AGENT_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/Library/Logs/Digital Me"
mkdir -p "$RUNTIME_BIN" "$AGENT_DIR" "$LOG_DIR"
install -m 755 "$SCRIPT_DIR/semantic-maintenance.sh" "$RUNTIME_BIN/semantic-maintenance.sh"
install -m 755 "$SCRIPT_DIR/set-semantic-mode.sh" "$RUNTIME_BIN/set-semantic-mode.sh"
install -m 755 "$SCRIPT_DIR/queue-snapshot.py" "$RUNTIME_BIN/queue-snapshot.py"

for suffix in weeknight sat sun; do
  template="$SCRIPT_DIR/launchagents/${suffix}.plist.template"
  destination="$AGENT_DIR/com.digitalme.openviking-semantic-maintenance-${suffix}.plist"
  sed \
    -e "s|{{RUNTIME_SCRIPT}}|$RUNTIME_BIN/semantic-maintenance.sh|g" \
    -e "s|{{LOG_DIR}}|$LOG_DIR|g" \
    "$template" > "$destination"
  plutil -lint "$destination" >/dev/null
  launchctl bootout "gui/$(id -u)/com.digitalme.openviking-semantic-maintenance-${suffix}" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$(id -u)" "$destination"
done

"$SCRIPT_DIR/check-local-openviking.sh"
echo "OpenViking optional module installed with low-load and scheduled maintenance."
