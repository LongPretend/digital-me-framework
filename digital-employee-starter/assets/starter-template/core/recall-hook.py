#!/usr/bin/env python3
"""Portable lifecycle hook for exact-turn registration and receipt enforcement."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from runtime_state import active_turn, connect, resolve_thread_id, start_turn


ROOT = Path(__file__).resolve().parents[1]


def payload() -> dict[str, object]:
    try:
        value = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError):
        return {}
    return value if isinstance(value, dict) else {}


def prompt(root: Path, data: dict[str, object]) -> int:
    thread_id = resolve_thread_id(str(data.get("thread_id") or "") or None)
    query = str(data.get("prompt") or data.get("message") or "")
    with connect(root) as connection:
        turn_id = start_turn(connection, thread_id, query)
    print(json.dumps({"thread_id": thread_id, "turn_id": turn_id}))
    return 0


def stop(root: Path, data: dict[str, object]) -> int:
    thread_id = resolve_thread_id(str(data.get("thread_id") or "") or None)
    with connect(root) as connection:
        turn = active_turn(connection, thread_id)
        if not turn:
            return 0
        receipt = connection.execute(
            "SELECT receipt_id FROM distillations WHERE thread_id=? AND turn_id=?",
            (thread_id, turn["turn_id"]),
        ).fetchone()
        if receipt:
            return 0
        attempts = int(turn["stop_attempts"] or 0) + 1
        connection.execute(
            "UPDATE turns SET stop_attempts=?, updated_at=? WHERE turn_id=?",
            (attempts, time.time(), turn["turn_id"]),
        )
        if attempts >= 2:
            connection.execute(
                "INSERT INTO distillations("
                "receipt_id, thread_id, turn_id, project, topic, target_file, outcome, "
                "proposal_path, evidence_redacted, created_at) "
                "VALUES (lower(hex(randomblob(16))), ?, ?, '', '', '', 'deferred', NULL, "
                "'missed_distillation', ?)",
                (thread_id, turn["turn_id"], time.time()),
            )
            connection.execute(
                "UPDATE turns SET status='distilled', updated_at=? WHERE turn_id=?",
                (time.time(), turn["turn_id"]),
            )
            connection.commit()
            return 0
        connection.commit()
    print("BLOCKED missing exact-turn Digital Me distillation receipt", file=sys.stderr)
    return 2


def end(root: Path, data: dict[str, object]) -> int:
    thread_id = resolve_thread_id(str(data.get("thread_id") or "") or None)
    with connect(root) as connection:
        connection.execute(
            "UPDATE turns SET status='closed', updated_at=? "
            "WHERE thread_id=? AND status='active'",
            (time.time(), thread_id),
        )
        connection.execute(
            "UPDATE sessions SET status='closed', ended_at=? WHERE thread_id=?",
            (time.time(), thread_id),
        )
        connection.commit()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", choices=("prompt", "stop", "end"))
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    data = payload()
    return {"prompt": prompt, "stop": stop, "end": end}[args.event](root, data)


if __name__ == "__main__":
    raise SystemExit(main())
