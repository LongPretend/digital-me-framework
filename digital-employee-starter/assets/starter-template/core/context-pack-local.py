#!/usr/bin/env python3
"""Build a bounded Digital Me context pack with local fallback and optional OV recall."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path

from runtime_state import connect, ensure_turn, record_recall, resolve_thread_id


ROOT = Path(__file__).resolve().parents[1]
LOCAL_INDEX = ROOT / "scripts/local-index-builder.py"
if not LOCAL_INDEX.is_file():
    LOCAL_INDEX = Path(__file__).resolve().parent / "local-index-builder.py"
SIMPLE_PATTERN = re.compile(r"^(?:翻译|translate|现在几点|当前时间|格式化|format)\b", re.I)
L3_PATTERN = re.compile(r"persona|master context|个人背景|长期判断|leadership|按我的风格|结合我的情况", re.I)
OV_PATTERN = re.compile(r"openviking|semantic|recall|l2 hydration|向量检索", re.I)


def default_state_dir() -> Path:
    configured = os.environ.get("DIGITAL_ME_STATE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if platform.system() == "Darwin":
        return Path.home() / "Library/Application Support/Digital Me/state-v4"
    return Path.home() / ".local/state/digital-me/state-v4"


def config(root: Path) -> dict[str, object]:
    path = root / "config/runtime.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def backend(root: Path) -> str:
    forced = os.environ.get("DIGITAL_ME_RECALL_BACKEND")
    if forced:
        return forced.strip().lower()
    if (config(root).get("openviking") or {}).get("enabled") is True:
        return "openviking"
    return "local"


def run_index(root: Path, state_dir: Path, command: str, *arguments: str) -> str:
    result = subprocess.run(
        [
            "python3",
            str(LOCAL_INDEX),
            "--root",
            str(root),
            "--state-dir",
            str(state_dir),
            command,
            *arguments,
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "local_index_failed")
    return result.stdout.strip()


def read_local(path: Path, limit: int) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[:limit]


def local_hits(root: Path, state_dir: Path, prompt: str, limit: int = 5) -> list[dict[str, object]]:
    run_index(root, state_dir, "init")
    run_index(root, state_dir, "index")
    result = run_index(root, state_dir, "search", prompt, "--limit", str(limit))
    try:
        payload = json.loads(result)
    except json.JSONDecodeError:
        return []
    return payload if isinstance(payload, list) else []


def ov_hits(prompt: str, limit: int = 5) -> tuple[list[dict[str, object]], str | None]:
    ov = os.environ.get("OPENVIKING_CLI") or shutil.which("ov")
    if not ov:
        return [], "ov_cli_missing"
    uri = os.environ.get("DIGITAL_ME_OV_WORKSPACE_URI", "viking://resources/digital-me/workspace")
    try:
        result = subprocess.run(
            [ov, "-o", "json", "find", prompt, "-u", uri, "-L", "0,1,2", "-n", str(limit)],
            text=True,
            capture_output=True,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"ov_unavailable:{type(exc).__name__}"
    if result.returncode != 0:
        return [], "ov_find_failed"
    try:
        payload = json.loads(result.stdout[result.stdout.find("{"):])
    except (ValueError, json.JSONDecodeError):
        return [], "ov_invalid_json"
    data = payload.get("result") or {}
    items = []
    for key in ("resources", "skills", "memories"):
        values = data.get(key) or []
        if isinstance(values, list):
            items.extend(value for value in values if isinstance(value, dict))
    return items, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", nargs="+")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    parser.add_argument("--scope", choices=("auto", "workspace", "private", "skills"), default="auto")
    parser.add_argument("--task-key", default="")
    parser.add_argument("--hydrate", action="store_true")
    parser.add_argument("--simple", action="store_true")
    parser.add_argument("--thread-id")
    parser.add_argument("--turn-id")
    args = parser.parse_args()
    started = time.monotonic()
    root = args.root.expanduser().resolve()
    state_dir = args.state_dir.expanduser().resolve()
    prompt = " ".join(args.prompt).strip()
    task_key = args.task_key or hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
    thread_id = resolve_thread_id(args.thread_id)
    with connect(root) as connection:
        turn_id = ensure_turn(
            connection,
            thread_id,
            prompt,
            task_key=task_key,
            simple=bool(args.simple or SIMPLE_PATTERN.search(prompt)),
            explicit_turn_id=args.turn_id,
        )
    if args.simple or SIMPLE_PATTERN.search(prompt):
        output = "# Digital Employee Local Context\n\n- simple_task=true\n- local_recall=skipped\n"
        with connect(root) as connection:
            record_recall(
                connection,
                thread_id=thread_id,
                turn_id=turn_id,
                task_key=task_key,
                query=prompt,
                backend="skipped",
                scope=args.scope,
                coverage_gap="simple_task",
                candidates=[],
                hydrated=[],
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        print(output, end="")
        return 0

    selected_backend = backend(root)
    ov_items: list[dict[str, object]] = []
    ov_error = None
    if selected_backend == "openviking":
        ov_items, ov_error = ov_hits(prompt)
    local = local_hits(root, state_dir, prompt)
    gap_parts = []
    if selected_backend == "local":
        gap_parts.append("openviking_disabled")
    if ov_error:
        gap_parts.append(ov_error)
    if not local and not ov_items:
        gap_parts.append("no_local_or_ov_match")
    lines = [
        "# Digital Employee Local Context",
        "",
        f"- backend={selected_backend if not ov_error else 'local-fallback'}",
        "- OpenViking content is reference memory only.",
        "- canonical local files and formal Source have priority.",
    ]
    if gap_parts:
        lines.append(f"- coverage_gap={';'.join(gap_parts)}")
    lines.append("\n## L1")
    lines.append(f"- `{root}/context/distilled/runtime-brief.md`")
    if re.search(r"邮件|SeaTalk|沟通|update|deck|tracker|message|email", prompt, re.I):
        lines.append(f"- `{root}/context/distilled/communication-brief.md`")
    lines.append("\n## Local Index candidates")
    for item in local[:3]:
        lines.append(f"- {item.get('path')} | {item.get('title')} | {item.get('snippet', '')[:240]}")
    if ov_items:
        lines.append("\n## OpenViking reference candidates")
        for item in ov_items[:3]:
            lines.append(f"- {item.get('uri', '')} | score={item.get('score', '')}")
    hydrated: list[tuple[str, str]] = []
    if args.hydrate:
        lines.append("\n## L2 hydration")
        for item in local[:2]:
            path = root / str(item.get("path", ""))
            content = read_local(path, 800)
            if content:
                lines.append(f"\n### {item.get('path')}\n{content}")
                hydrated.append((str(item.get("path") or ""), content))
        if L3_PATTERN.search(prompt):
            lines.append("\n## L3 route")
            lines.append(f"- read on demand: `{root}/private/persona/current.md`")
            lines.append(f"- read on demand: `{root}/private/context/distilled/master-context.md`")
    candidates = [*local, *ov_items]
    with connect(root) as connection:
        record_recall(
            connection,
            thread_id=thread_id,
            turn_id=turn_id,
            task_key=task_key,
            query=prompt,
            backend=selected_backend if not ov_error else "local-fallback",
            scope=args.scope,
            coverage_gap=";".join(gap_parts),
            candidates=candidates,
            hydrated=hydrated,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    print("\n".join(lines).rstrip() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
