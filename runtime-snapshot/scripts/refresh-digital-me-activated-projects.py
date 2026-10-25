#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_ROOT = Path("/Users/operator/Documents")
INSTALLER = Path(__file__).resolve().with_name("activate-digital-me-project.py")
BEGIN = b"<!-- BEGIN DIGITAL ME ACTIVATION -->"
END = b"<!-- END DIGITAL ME ACTIVATION -->"
VERSION_PATTERN = re.compile(rb"DIGITAL ME ACTIVATION VERSION:\s*([0-9]+(?:\.[0-9]+)?)")
V10_9_ADAPTER_REQUIRED = (
    b"Canonical contract: `.digital-me/runtime-manifest.md`",
)
V10_9_MANIFEST_REQUIRED = (
    "Main Agent 默认端到端负责".encode("utf-8"),
    "bounded execution gate".encode("utf-8"),
    "luna_executor".encode("utf-8"),
    "每 turn 最多一个 Luna".encode("utf-8"),
    "source/write/readback".encode("utf-8"),
    "missed_distillation".encode("utf-8"),
    "exit 0".encode("utf-8"),
    "空 stdout".encode("utf-8"),
    "不阻塞任务".encode("utf-8"),
    "Digital Me 更新建议".encode("utf-8"),
    "Session Memory".encode("utf-8"),
    "lifecycle plugin".encode("utf-8"),
)
V10_8_REQUIRED = (
    b"DIGITAL ME ACTIVATION VERSION: 10.8",
    b"GPT-5.6 Sol",
    b"GPT-6 Sol",
    b"GPT-6.1 Sol",
    b"GPT-6 Astra",
    b"GPT-5.6 Luna",
    b"GPT-6 Luna",
    "回退".encode("utf-8"),
    b"DIRECT_EXECUTION",
    "主 Agent 默认端到端负责".encode("utf-8"),
    "scope 清晰".encode("utf-8"),
    "可独立验收".encode("utf-8"),
    "bounded execution gate".encode("utf-8"),
    "必须自动委派".encode("utf-8"),
    "Routing receipt".encode("utf-8"),
    "每个 turn 最多创建一个".encode("utf-8"),
    "独立并行".encode("utf-8"),
    "输出隔离".encode("utf-8"),
    "成熟批量 skill".encode("utf-8"),
    "独立交叉验证".encode("utf-8"),
    "立即阻塞主流程".encode("utf-8"),
    "强耦合".encode("utf-8"),
    "纯问答".encode("utf-8"),
    "同一资产并发写".encode("utf-8"),
    "高风险或不可逆写入".encode("utf-8"),
    b"source/write/readback",
    b"Session Capture",
    b"context-pack",
    b"distillation receipt",
    b"missed_distillation",
    "不阻塞任务".encode("utf-8"),
    "不输出补录命令或伪造 receipt".encode("utf-8"),
    "Digital Me 更新建议".encode("utf-8"),
)
EXCLUDED_PROJECTS = {Path("/Users/operator/Documents/Example Digital Employee")}
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "archive",
    "packages",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def block_bounds(payload: bytes) -> tuple[int, int]:
    if payload.count(BEGIN) != 1 or payload.count(END) != 1:
        raise ValueError("managed_marker_count_invalid")
    start = payload.index(BEGIN)
    end = payload.index(END, start) + len(END)
    if end <= start:
        raise ValueError("managed_marker_order_invalid")
    return start, end


def outside_block(payload: bytes) -> tuple[bytes, bytes]:
    start, end = block_bounds(payload)
    return payload[:start], payload[end:]


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def adapter_unmanaged_digest(path: Path) -> str:
    if not path.is_file():
        return digest(b"")
    payload = path.read_bytes()
    if BEGIN in payload or END in payload:
        before, after = outside_block(payload)
        if not (before + after).strip():
            return digest(b"")
        return digest(before + b"\0" + after)
    return digest(payload)


def hook_unmanaged_digest(path: Path) -> str:
    if not path.is_file():
        return digest(b"")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return digest(path.read_bytes())
    hooks = payload.get("hooks") if isinstance(payload, dict) else None
    if isinstance(hooks, dict):
        for event, entries in list(hooks.items()):
            if not isinstance(entries, list):
                continue
            kept = []
            for entry in entries:
                commands = [
                    hook.get("command", "")
                    for hook in (entry.get("hooks", []) if isinstance(entry, dict) else [])
                    if isinstance(hook, dict)
                ]
                if any(
                    managed in str(command)
                    for command in commands
                    for managed in (
                        "digital-me-session-memory.py",
                        "digital-me-recall-hook.py",
                    )
                ):
                    continue
                kept.append(entry)
            if kept:
                hooks[event] = kept
            else:
                hooks.pop(event, None)
        if not hooks:
            payload.pop("hooks", None)
    if payload == {}:
        return digest(b"")
    normalized = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return digest(normalized)


def preservation_snapshot(project: Path) -> dict[str, str]:
    return {
        "AGENTS.md": adapter_unmanaged_digest(project / "AGENTS.md"),
        "CLAUDE.md": adapter_unmanaged_digest(project / "CLAUDE.md"),
        ".workbuddy/digital-me.md": adapter_unmanaged_digest(
            project / ".workbuddy/digital-me.md"
        ),
        ".codex/hooks.json": hook_unmanaged_digest(project / ".codex/hooks.json"),
        ".claude/settings.json": hook_unmanaged_digest(project / ".claude/settings.json"),
    }


def version(payload: bytes) -> str:
    start, end = block_bounds(payload)
    match = VERSION_PATTERN.search(payload[start:end])
    return match.group(1).decode("ascii") if match else "legacy"


def discover(root: Path) -> list[Path]:
    found: list[Path] = []
    for current, dirs, files in os.walk(root):
        current_path = Path(current)
        dirs[:] = [
            name
            for name in dirs
            if name not in SKIP_DIRS and (current_path / name) not in EXCLUDED_PROJECTS
        ]
        if "AGENTS.md" not in files or current_path in EXCLUDED_PROJECTS:
            continue
        agents_path = current_path / "AGENTS.md"
        payload = agents_path.read_bytes()
        if BEGIN in payload or END in payload:
            found.append(agents_path)
    return sorted(found)


def discover_allowlist(path: Path) -> list[Path]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    values = payload.get("projects") if isinstance(payload, dict) else payload
    if not isinstance(values, list):
        raise ValueError("allowlist must be a JSON list or an object with projects")
    found = []
    for item in values:
        value = item.get("project") if isinstance(item, dict) else item
        if not isinstance(value, str):
            continue
        agents_path = Path(value).expanduser().resolve() / "AGENTS.md"
        if not agents_path.is_file():
            raise FileNotFoundError(f"allowlist AGENTS.md missing: {agents_path}")
        payload_bytes = agents_path.read_bytes()
        if BEGIN not in payload_bytes or END not in payload_bytes:
            raise ValueError(f"allowlist project is not activated: {agents_path}")
        found.append(agents_path)
    if len(set(found)) != len(found):
        raise ValueError("allowlist contains duplicate projects")
    return found


def run_installer(project: Path, flag: str) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(INSTALLER), str(project)]
    if flag:
        command.append(flag)
    return subprocess.run(
        command,
        text=True,
        capture_output=True,
        check=False,
    )


def version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def routing_check(payload: bytes, manifest: bytes | None = None) -> tuple[bool, str | None]:
    match = VERSION_PATTERN.search(payload)
    version_text = match.group(1).decode("utf-8") if match else None
    if version_text and version_tuple(version_text) >= (10, 9):
        missing = [
            item.decode("utf-8")
            for item in V10_9_ADAPTER_REQUIRED
            if item not in payload
        ]
        if missing:
            return False, "adapter_tokens_missing:" + ",".join(missing)
        if manifest is None:
            return False, "runtime_manifest_missing"
        required = (
            f"Runtime contract version: `v{version_text}`".encode("utf-8"),
            *V10_9_MANIFEST_REQUIRED,
        )
        missing = [item.decode("utf-8") for item in required if item not in manifest]
        return (
            not missing,
            None if not missing else "routing_tokens_missing:" + ",".join(missing),
        )
    missing = [item.decode("utf-8") for item in V10_8_REQUIRED if item not in payload]
    return (not missing, None if not missing else "routing_tokens_missing:" + ",".join(missing))


def refresh_one(agents_path: Path, dry_run: bool) -> dict[str, Any]:
    project = agents_path.parent
    before = agents_path.read_bytes()
    preservation_before = preservation_snapshot(project)
    result: dict[str, Any] = {
        "project": str(project),
        "agents_file": str(agents_path),
        "old_version": None,
        "new_version": None,
        "status": "failed",
        "activation_check": "not_run",
        "routing_check": "not_run",
        "outside_block_unchanged": None,
        "unmanaged_content_unchanged": None,
        "session_memory_enabled": None,
        "reason": None,
    }
    try:
        result["old_version"] = version(before)
        before_outside = outside_block(before)
    except ValueError as exc:
        result["reason"] = str(exc)
        return result

    if dry_run:
        completed = run_installer(project, "--dry-run")
        result["diff"] = completed.stdout
        result["status"] = "dry-run" if completed.returncode == 0 else "failed"
        result["reason"] = None if completed.returncode == 0 else (completed.stderr or completed.stdout).strip()
        return result

    completed = run_installer(project, "")
    if completed.returncode != 0:
        result["reason"] = (completed.stderr or completed.stdout).strip() or "installer_failed"
        return result

    after = agents_path.read_bytes()
    manifest_path = project / ".digital-me/runtime-manifest.md"
    try:
        manifest = manifest_path.read_bytes() if manifest_path.is_file() else None
    except OSError:
        manifest = None
    try:
        after_outside = outside_block(after)
        result["new_version"] = version(after)
    except ValueError as exc:
        agents_path.write_bytes(before)
        result["outside_block_unchanged"] = False
        result["reason"] = f"post_install_{exc}; restored_original"
        return result

    result["outside_block_unchanged"] = before_outside == after_outside
    if not result["outside_block_unchanged"]:
        agents_path.write_bytes(before)
        result["reason"] = "managed_block_boundary_violation; restored_original"
        return result

    checked = run_installer(project, "--check")
    result["activation_check"] = "pass" if checked.returncode == 0 else "fail"
    route_ok, route_reason = routing_check(after, manifest)
    result["routing_check"] = "pass" if route_ok else "fail"
    result["unmanaged_content_unchanged"] = (
        preservation_before == preservation_snapshot(project)
    )
    try:
        session_config = json.loads(
            (project / ".digital-me/session-memory.json").read_text(encoding="utf-8")
        )
        result["session_memory_enabled"] = session_config.get("enabled") is True
    except (OSError, json.JSONDecodeError):
        result["session_memory_enabled"] = False
    if (
        checked.returncode == 0
        and route_ok
        and result["unmanaged_content_unchanged"]
        and result["session_memory_enabled"]
    ):
        result["status"] = "updated" if before != after else "unchanged"
        return result

    if not result["unmanaged_content_unchanged"]:
        result["reason"] = "unmanaged_content_changed"
    elif not result["session_memory_enabled"]:
        result["reason"] = "session_memory_not_enabled"
    else:
        result["reason"] = route_reason or (checked.stderr or checked.stdout).strip() or "activation_check_failed"
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh every centrally activated Digital Me project")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--allowlist", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not INSTALLER.is_file():
        print(f"FAIL installer_missing path={INSTALLER}", file=sys.stderr)
        return 1
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        print(f"FAIL scan_root_missing path={root}", file=sys.stderr)
        return 1

    try:
        targets = (
            discover_allowlist(args.allowlist.expanduser().resolve())
            if args.allowlist
            else discover(root)
        )
    except (OSError, ValueError) as exc:
        print(f"FAIL allowlist_invalid error={exc}", file=sys.stderr)
        return 1
    results = [refresh_one(path, args.dry_run) for path in targets]
    succeeded = sum(item["status"] in {"updated", "unchanged", "dry-run"} for item in results)
    failed = len(results) - succeeded
    payload = {
        "generated_at": now_iso(),
        "mode": "dry-run" if args.dry_run else "apply",
        "scan_root": str(root),
        "allowlist": str(args.allowlist.expanduser().resolve()) if args.allowlist else None,
        "discovered": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "overall_status": "success" if failed == 0 else "partial",
        "projects": results,
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered, encoding="utf-8")
    if args.json:
        print(rendered, end="")
    else:
        print(
            f"Digital Me activation refresh mode={payload['mode']} discovered={len(results)} "
            f"succeeded={succeeded} failed={failed} status={payload['overall_status']}"
        )
        for item in results:
            print(
                f"{item['status'].upper():9} {item['project']} "
                f"version={item['old_version']}->{item['new_version'] or '-'} "
                f"activation={item['activation_check']} routing={item['routing_check']} "
                f"outside_unchanged={item['outside_block_unchanged']} "
                f"unmanaged_unchanged={item['unmanaged_content_unchanged']} "
                f"session_memory_on={item['session_memory_enabled']}"
            )
            if item.get("reason"):
                print(f"  reason={item['reason']}")
            if args.dry_run and item.get("diff"):
                print(item["diff"], end="" if item["diff"].endswith("\n") else "\n")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
