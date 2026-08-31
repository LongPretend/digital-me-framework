#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARGET=""
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target) shift; TARGET="${1:-}" ;;
    --dry-run) DRY_RUN=1 ;;
    *) echo "Usage: $0 --target <workspace> [--dry-run]" >&2; exit 2 ;;
  esac
  shift
done

[[ -n "$TARGET" ]] || { echo "Missing --target" >&2; exit 2; }
ARGS=(--target "$TARGET")
(( DRY_RUN == 1 )) && ARGS+=(--dry-run)
exec python3 "$SCRIPT_DIR/install_core.py" "${ARGS[@]}"
