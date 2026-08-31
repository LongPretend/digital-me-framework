#!/usr/bin/env bash
set -euo pipefail

WORKSPACE="${DIGITAL_ME_WORKSPACE:-$HOME/Documents/Digital Employee}"
RUNTIME_DIR="${DIGITAL_ME_OPENVIKING_DIR:-$HOME/Library/Application Support/Digital Me/openviking}"

if [[ "${1:-}" != "--confirm" ]]; then
  echo "This removes only the local OpenViking runtime. Re-run with --confirm." >&2
  exit 2
fi

"$(dirname "$0")/disable-openviking.sh" --workspace "$WORKSPACE" || true
case "$RUNTIME_DIR" in
  "$HOME/Library/Application Support/Digital Me/openviking"|"$HOME/.local/share/digital-me/openviking")
    rm -rf "$RUNTIME_DIR"
    echo "Removed local OpenViking runtime: $RUNTIME_DIR"
    ;;
  *)
    echo "Refusing unexpected runtime path: $RUNTIME_DIR" >&2
    exit 1
    ;;
esac
