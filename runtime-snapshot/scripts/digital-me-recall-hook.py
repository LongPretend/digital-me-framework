#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from digital_me_recall_audit import (  # noqa: E402
    close_session,
    connect,
    register_turn,
    resolve_active_ids,
    resolve_ids,
)


SIMPLE = re.compile(
    r"^\s*(?:翻译|translate|现在几点|当前时间|what time|格式化|format)\b",
    re.IGNORECASE,
)
DISTILL = Path(
    str(Path(__file__).resolve().with_name("digital-me-session-distill.py"))
)


def activated(cwd: str) -> bool:
    for root in (Path(cwd), *Path(cwd).parents):
        agents = root / "AGENTS.md"
        if agents.is_file():
            return "BEGIN DIGITAL ME ACTIVATION" in agents.read_text(
                encoding="utf-8", errors="ignore"
            )
    return False


def wire(data: dict[str, object], *, active: bool = False) -> tuple[str, str]:
    resolver = resolve_active_ids if active else resolve_ids
    return resolver(
        data.get("session_id"),
        data.get("turn_id"),
        str(data.get("task_key", "")),
    )


def receipt_reminder(thread_id: str, turn_id: str) -> str:
    command = " ".join([
        "python3", shlex.quote(str(DISTILL)),
        "record", "--thread-id", shlex.quote(thread_id),
        "--turn-id", shlex.quote(turn_id),
    ])
    display = command.replace(" record ", " display ", 1)
    return (
        "Digital Me：最终回复前，按本轮实际结果写入回执："
        f"{command} --outcome '<actual-outcome>' --project '<project>' "
        "--topic '<topic>' --evidence '<brief-evidence>'。"
        "替换占位符；无变更用 no_change，已修改用 implemented_artifact，"
        "阻塞用 deferred，proposal 使用对应 candidate/pending outcome。"
        f"然后执行 {display}，将返回的状态行附在最终回复。"
    )


def main() -> int:
    kind = sys.argv[1]
    data = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    cwd = str(data.get("cwd") or os.getcwd())
    if not activated(cwd):
        return 0

    if kind == "prompt":
        thread_id, turn_id = wire(data)
        simple = bool(SIMPLE.search(str(data.get("prompt", ""))))
        try:
            register_turn(
                cwd,
                "",
                str(data.get("prompt", "")),
                simple,
                thread_id,
                turn_id,
                source="hook",
            )
        except Exception:
            # Prompt registration must not prevent the user request from reaching the agent.
            return 0
        if not simple:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": receipt_reminder(thread_id, turn_id),
            }}, ensure_ascii=False))
        return 0

    if kind == "end":
        thread_id, _turn_id = wire(data)
        try:
            close_session(thread_id)
        except Exception:
            pass
        return 0

    if kind != "stop":
        return 0

    try:
        thread_id, turn_id = wire(data, active=True)
        with connect() as connection:
            receipt = connection.execute(
                "select 1 from distillations where thread_id=? and turn_id=?",
                (thread_id, turn_id),
            ).fetchone()
            turn = connection.execute(
                "select simple from turns where thread_id=? and turn_id=?",
                (thread_id, turn_id),
            ).fetchone()
            if receipt or (turn and turn[0]):
                return 0
            connection.execute(
                """
                insert or ignore into distillations(
                    receipt_id,thread_id,turn_id,project,topic,target_file,
                    outcome,proposal_path,evidence,created_at,sync_status,sync_error
                )
                select ?,?,?,?,?,?,?,?,?,?,?,?
                where not exists (
                    select 1 from distillations where thread_id=? and turn_id=?
                )
                """,
                (
                    f"missed:{thread_id}:{turn_id}",
                    thread_id,
                    turn_id,
                    "",
                    "",
                    "",
                    "deferred",
                    None,
                    "missed_distillation",
                    time.time(),
                    "not_applicable",
                    None,
                    thread_id,
                    turn_id,
                ),
            )
        return 0
    except Exception as exc:
        print(
            f"Digital Me receipt fallback unavailable: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
