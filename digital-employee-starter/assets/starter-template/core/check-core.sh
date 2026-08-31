#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARGET=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --target) shift; TARGET="${1:-}" ;;
    *) echo "Usage: $0 --target <workspace>" >&2; exit 2 ;;
  esac
  shift
done
[[ -n "$TARGET" ]] || { echo "Missing --target" >&2; exit 2; }
exec python3 "$SCRIPT_DIR/check_core.py" --target "$TARGET"
