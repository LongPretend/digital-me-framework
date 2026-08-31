#!/usr/bin/env python3
"""Fail-closed optional Session Memory capture adapter."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from runtime_state import connect, redact, resolve_thread_id


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|client[_-]?secret|password|credential|"
    r"raw chat|raw email|raw transcript|attachment|system prompt|developer message)"
)


def project_config() -> dict[str, object]:
    path = Path.cwd() / ".digital-me/session-memory.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def input_payload() -> dict[str, object]:
    try:
        data = json.load(sys.stdin)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("hook",))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--agent", choices=("codex", "claude", "workbuddy"), required=True)
    parser.add_argument(
        "--event", choices=("session-start", "stop", "pre-compact", "session-end"), required=True
    )
    args = parser.parse_args()
    config = project_config()
    if config.get("enabled") is not True:
        print("SKIP session_memory_disabled")
        return 0
    root = args.root.expanduser().resolve()
    runtime_config = root / "config/runtime.json"
    try:
        openviking_enabled = bool(
            (json.loads(runtime_config.read_text(encoding="utf-8")).get("openviking") or {}).get(
                "enabled"
            )
        )
    except (OSError, json.JSONDecodeError):
        openviking_enabled = False
    if not openviking_enabled:
        print("FAIL session_memory_requires_verified_openviking", file=sys.stderr)
        return 1
    data = input_payload()
    role = str(data.get("role") or "")
    text = str(data.get("prompt") or data.get("message") or data.get("text") or "")
    if role and role not in {"user", "assistant"}:
        print("SKIP role_not_allowed")
        return 0
    if text and FORBIDDEN.search(text):
        print("SKIP sensitive_message_dropped")
        return 0
    thread_id = resolve_thread_id(str(data.get("thread_id") or "") or None)
    with connect(root) as connection:
        connection.execute(
            "INSERT INTO session_messages("
            "thread_id, agent, event, role, content_redacted, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (thread_id, args.agent, args.event, role, redact(text, 4000), time.time()),
        )
        connection.commit()
    print("OK session_memory_buffered")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
