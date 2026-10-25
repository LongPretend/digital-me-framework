#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, "/path/to/Digital Me/scripts")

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
    "/path/to/Digital Me/scripts/digital-me-session-distill.py"
)
CONTEXT_PACK = Path(
    os.environ.get(
        "DIGITAL_ME_CONTEXT_PACK",
        "/path/to/Digital Me/scripts/digital-me-context-pack.py",
    )
)
# Hook recall shares the user's wait: OV gets 5s inside context-pack, the
# subprocess is hard-capped at 7s, and long pasted prompts are truncated.
HOOK_RECALL_OV_SECONDS = "5"
HOOK_RECALL_PROCESS_SECONDS = 7
HOOK_RECALL_PROMPT_CHARS = 2000


def hook_recall(cwd: str, prompt: str, thread_id: str, turn_id: str) -> str:
    """Run the single auto-recall entrypoint once per non-simple turn (V10.8)."""
    if os.environ.get("DIGITAL_ME_HOOK_RECALL", "on").lower() == "off":
        return ""
    env = os.environ.copy()
    env["DIGITAL_ME_RECALL_TIMEOUT_SECONDS"] = HOOK_RECALL_OV_SECONDS
    try:
        completed = subprocess.run(
            [
                sys.executable, str(CONTEXT_PACK), "--scope", "auto", "--hydrate",
                "--thread-id", thread_id, "--turn-id", turn_id,
                prompt[:HOOK_RECALL_PROMPT_CHARS],
            ],
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=HOOK_RECALL_PROCESS_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "# Digital Me Recall\n- 本轮 hook recall 超时，回退固定 L1/L2 本地 Context。\n"
    except OSError:
        return ""
    output = completed.stdout.strip()
    if completed.returncode or not output:
        return ""
    return (
        output
        + "\n\n- 本轮 recall 已由 UserPromptSubmit hook 完成并记录审计；"
        "同一任务无需再调用 context-pack，除非主题或 scope 改变。\n"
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
            recall = hook_recall(cwd, str(data.get("prompt", "")), thread_id, turn_id)
            context = receipt_reminder(thread_id, turn_id)
            if recall:
                context = recall + "\n" + context
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": context,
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
