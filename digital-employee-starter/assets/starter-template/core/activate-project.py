#!/usr/bin/env python3
"""Attach a project to a portable Digital Employee V4 runtime."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import shutil
import tempfile
from pathlib import Path


VERSION = "4.1.0"
SCHEMA_VERSION = 2
BEGIN = "<!-- BEGIN DIGITAL ME V4 ACTIVATION -->"
END = "<!-- END DIGITAL ME V4 ACTIVATION -->"
LEGACY_MARKERS = (
    ("<!-- BEGIN DIGITAL EMPLOYEE ACTIVATION -->", "<!-- END DIGITAL EMPLOYEE ACTIVATION -->"),
    ("<!-- BEGIN DIGITAL ME ACTIVATION -->", "<!-- END DIGITAL ME ACTIVATION -->"),
)
WORKER_MARKERS = (
    "# DIGITAL EMPLOYEE MANAGED EXECUTION AGENT",
    "# DIGITAL ME MANAGED EXECUTION AGENT",
    "# DIGITAL ME MANAGED OPTIONAL BOUNDED WORKER",
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    temporary.replace(path)


def replace_managed(existing: str, block: str) -> tuple[str, str]:
    begin_count = existing.count(BEGIN)
    end_count = existing.count(END)
    if begin_count != end_count or begin_count > 1:
        raise ValueError("managed_marker_count_invalid")
    if begin_count == 1:
        start = existing.index(BEGIN)
        finish = existing.index(END, start) + len(END)
        updated = existing[:start] + block + existing[finish:]
        return updated, "updated" if updated != existing else "unchanged"
    migrated = existing
    for legacy_begin, legacy_end in LEGACY_MARKERS:
        begin_count = migrated.count(legacy_begin)
        end_count = migrated.count(legacy_end)
        if begin_count != end_count or begin_count > 1:
            raise ValueError("legacy_managed_marker_count_invalid")
        if begin_count == 1:
            start = migrated.index(legacy_begin)
            finish = migrated.index(legacy_end, start) + len(legacy_end)
            return migrated[:start] + block + migrated[finish:], "migrated"
    prefix = existing.rstrip()
    return (prefix + "\n\n" if prefix else "") + block + "\n", "appended" if prefix else "created"


def managed_current(existing: str, expected: str) -> bool:
    if existing.count(BEGIN) != 1 or existing.count(END) != 1:
        return False
    start = existing.index(BEGIN)
    finish = existing.index(END, start) + len(END)
    return existing[start:finish] == expected


def adapter_block(agent: str, root: Path) -> str:
    label = {"codex": "Codex", "claude": "Claude", "workbuddy": "WorkBuddy"}[agent]
    enforcement = (
        "Codex/Claude lifecycle hooks enforce exact-turn receipts."
        if agent != "workbuddy"
        else "WorkBuddy follows the receipt contract by runtime instruction; hook enforcement is not claimed."
    )
    return f"""{BEGIN}
<!-- DIGITAL ME ACTIVATION VERSION: {VERSION} -->
# Digital Me Runtime Adapter ({label})

- Canonical contract: `{root}/.digital-me/runtime-manifest.md`
- Read and follow that manifest before substantive recommendations, edits, or tool actions.
- Use `{root}/scripts/context-pack-local.py --scope auto --hydrate` as the only automatic recall entry.
- Local Index is the default backend; OpenViking is optional reference memory.
- Create an exact-turn distillation receipt before the final response for every non-simple turn.
- {enforcement}
- The main Agent owns context, authorization, source/write/readback, and final acceptance.
- The optional bounded worker is used only when the delegation gate is met or the user explicitly requests it.
- Preserve private data, user files, unmanaged instructions, and authorization boundaries.

{END}"""


def worker_block() -> str:
    return """# DIGITAL ME MANAGED OPTIONAL BOUNDED WORKER v4.1
name = "execution_agent"
description = "Optional bounded worker used only when delegation has a clear, independently testable benefit."
developer_instructions = \"\"\"
You are an optional bounded worker, not the default executor.
Read the project .digital-me/runtime-manifest.md before acting.
Work only within the explicit task order and do not expand source, write, permission, data, or external-impact scope.
Do not handle tightly coupled, immediate-blocking, same-asset concurrent, or high-risk external writes.
Preserve user files and unmanaged changes. Report outputs, verification evidence, blockers, and residual risk.
The main Agent retains authorization and final acceptance.
\"\"\"
"""


def worker_plan(path: Path) -> tuple[str, str, str]:
    before = read(path)
    expected = worker_block()
    if not before:
        return "created", before, expected
    if before == expected:
        return "unchanged", before, before
    if any(marker in before for marker in WORKER_MARKERS):
        return "updated", before, expected
    raise ValueError(f"unmanaged_execution_agent_conflict file={path}")


def manifest(root: Path, project: Path) -> str:
    template = (root / "scripts/runtime-manifest.template.md").read_text(encoding="utf-8")
    return (
        template.replace("{{ROOT}}", str(root))
        .replace("{{PROJECT}}", str(project))
        .replace("{{VERSION}}", VERSION)
    )


def session_config(root: Path, enabled: bool) -> str:
    payload = {
        "schema_version": 1,
        "runtime_version": VERSION,
        "enabled": enabled,
        "capture_policy": {
            "allowed_roles": ["user", "assistant"],
            "drop_entire_message_on_sensitive_match": True,
            "forbidden": [
                "system",
                "developer",
                "tool",
                "attachment",
                "raw chat",
                "raw email",
                "raw transcript",
                "token",
                "credential",
            ],
        },
        "canonical_promotion": {
            "mode": "proposal-only",
            "auto_modify_persona_context_skill": False,
        },
        "recall": {
            "auto_entrypoint": "scripts/context-pack-local.py --scope auto --hydrate",
            "unique_auto_recall": True,
        },
        "agents": {
            "codex": {"adapter": "thin-hook", "capture": enabled},
            "claude": {"adapter": "thin-hook", "capture": enabled},
            "workbuddy": {
                "adapter": "runtime-instruction",
                "capture": False,
                "hook_enforced": False,
            },
        },
        "root": str(root),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def hook_command(root: Path, script: str, arguments: str) -> str:
    return f'python3 "{root}/scripts/{script}" --root "{root}" {arguments}'


def required_hooks(root: Path, agent: str, capture: bool) -> dict[str, list[dict[str, object]]]:
    result: dict[str, list[dict[str, object]]] = {
        "UserPromptSubmit": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": hook_command(root, "recall-hook.py", "prompt"),
                        "timeout": 10,
                        "statusMessage": "Digital Me exact-turn registration",
                    }
                ],
            }
        ],
        "Stop": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": hook_command(root, "recall-hook.py", "stop"),
                        "timeout": 10,
                        "statusMessage": "Digital Me distillation receipt",
                    }
                ],
            }
        ],
        "SessionEnd": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": hook_command(root, "recall-hook.py", "end"),
                        "timeout": 10,
                        "statusMessage": "Digital Me session close",
                    }
                ],
            }
        ],
    }
    if capture:
        memory_events = {
            "SessionStart": ("session-start", 30),
            "Stop": ("stop", 45),
            "PreCompact": ("pre-compact", 120),
        }
        for event, (argument, timeout) in memory_events.items():
            result.setdefault(event, []).append(
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook_command(
                                root,
                                "session-memory.py",
                                f"hook --agent {agent} --event {argument}",
                            ),
                            "timeout": timeout,
                            "statusMessage": f"Digital Me Session Memory {argument}",
                        }
                    ],
                }
            )
    return result


def merge_hooks(existing: str, additions: dict[str, list[dict[str, object]]]) -> str:
    if existing.strip():
        try:
            payload = json.loads(existing)
        except json.JSONDecodeError as exc:
            raise ValueError(f"hook_config_invalid_json:{exc}") from exc
    else:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError("hook_config_invalid_root")
    hooks = payload.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hook_config_invalid_hooks")
    managed_names = ("recall-hook.py", "session-memory.py")
    for event, required_entries in additions.items():
        current = hooks.setdefault(event, [])
        if not isinstance(current, list):
            raise ValueError(f"hook_event_invalid:{event}")
        filtered = []
        for entry in current:
            commands = [
                str(hook.get("command", ""))
                for hook in (entry.get("hooks", []) if isinstance(entry, dict) else [])
                if isinstance(hook, dict)
            ]
            if not any(name in command for name in managed_names for command in commands):
                filtered.append(entry)
        hooks[event] = filtered + required_entries
    for event, current in list(hooks.items()):
        if event in additions or not isinstance(current, list):
            continue
        filtered = []
        for entry in current:
            commands = [
                str(hook.get("command", ""))
                for hook in (entry.get("hooks", []) if isinstance(entry, dict) else [])
                if isinstance(hook, dict)
            ]
            if not any(name in command for name in managed_names for command in commands):
                filtered.append(entry)
        hooks[event] = filtered
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def hooks_current(existing: str, required: dict[str, list[dict[str, object]]]) -> bool:
    try:
        payload = json.loads(existing)
    except json.JSONDecodeError:
        return False
    hooks = payload.get("hooks") if isinstance(payload, dict) else None
    if not isinstance(hooks, dict):
        return False
    for event, entries in required.items():
        actual_commands = {
            str(hook.get("command", ""))
            for entry in hooks.get(event, [])
            if isinstance(entry, dict)
            for hook in entry.get("hooks", [])
            if isinstance(hook, dict)
        }
        for entry in entries:
            for hook in entry["hooks"]:
                if hook["command"] not in actual_commands:
                    return False
    return True


def sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def diff_text(path: Path, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=str(path),
            tofile=f"{path} (Digital Me {VERSION})",
        )
    )


def openviking_enabled(root: Path) -> bool:
    try:
        config = json.loads((root / "config/runtime.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    openviking = config.get("openviking") or {}
    return bool(openviking.get("enabled") and openviking.get("verified_at"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--agents", choices=("codex", "claude", "workbuddy", "all"), default="all")
    parser.add_argument("--session-memory", choices=("on", "off"))
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    project = args.project.expanduser().resolve()
    if not project.is_dir():
        print(f"FAIL project_directory_missing path={project}")
        return 1
    required_root = (
        "scripts/runtime-manifest.template.md",
        "scripts/context-pack-local.py",
        "scripts/runtime_state.py",
        "scripts/session-distill.py",
        "scripts/recall-hook.py",
        "scripts/session-memory.py",
    )
    missing = [relative for relative in required_root if not (root / relative).is_file()]
    if missing:
        for relative in missing:
            print(f"FAIL runtime_file_missing:{relative}")
        return 1
    session_path = project / ".digital-me/session-memory.json"
    try:
        existing_session = json.loads(read(session_path)) if read(session_path) else {}
    except json.JSONDecodeError:
        print(f"FAIL invalid_session_memory_config file={session_path}")
        return 1
    enabled = (
        args.session_memory == "on"
        if args.session_memory is not None
        else bool(existing_session.get("enabled", False))
    )
    if enabled and not openviking_enabled(root):
        print("FAIL session_memory_requires_verified_openviking")
        return 1
    selected = ("codex", "claude", "workbuddy") if args.agents == "all" else (args.agents,)
    specs = {
        "codex": project / "AGENTS.md",
        "claude": project / "CLAUDE.md",
        "workbuddy": project / ".workbuddy/digital-me.md",
    }
    plans: list[tuple[Path, str, str, str]] = []
    try:
        for agent in selected:
            path = specs[agent]
            before = read(path)
            after, mode = replace_managed(before, adapter_block(agent, root))
            plans.append((path, before, after, mode))
    except ValueError as exc:
        print(f"FAIL {exc}")
        return 1
    manifest_path = project / ".digital-me/runtime-manifest.md"
    manifest_before = read(manifest_path)
    manifest_after = manifest(root, project)
    plans.append(
        (
            manifest_path,
            manifest_before,
            manifest_after,
            "unchanged" if manifest_before == manifest_after else ("created" if not manifest_before else "updated"),
        )
    )
    session_after = session_config(root, enabled)
    plans.append(
        (
            session_path,
            read(session_path),
            session_after,
            "unchanged" if read(session_path) == session_after else ("created" if not read(session_path) else "updated"),
        )
    )
    if "codex" in selected:
        worker_path = project / ".codex/agents/execution-agent.toml"
        try:
            mode, before, after = worker_plan(worker_path)
        except ValueError as exc:
            print(f"FAIL {exc}")
            return 1
        plans.append((worker_path, before, after, mode))
    hook_paths = {
        "codex": project / ".codex/hooks.json",
        "claude": project / ".claude/settings.json",
    }
    for agent in ("codex", "claude"):
        if agent not in selected:
            continue
        path = hook_paths[agent]
        before = read(path)
        try:
            after = merge_hooks(before, required_hooks(root, agent, enabled))
        except ValueError as exc:
            print(f"FAIL {exc} file={path}")
            return 1
        plans.append(
            (
                path,
                before,
                after,
                "unchanged" if before == after else ("created" if not before else "updated"),
            )
        )
    previous_agents: set[str] = set()
    state_path = project / ".digital-me/activation-state.json"
    try:
        previous = json.loads(read(state_path)) if read(state_path) else {}
        previous_agents.update(previous.get("target_agents") or [])
    except json.JSONDecodeError:
        print(f"FAIL invalid_activation_state file={state_path}")
        return 1
    target_agents = sorted(previous_agents | set(selected))
    file_checksums = {
        str(path.relative_to(project)): sha256(after)
        for path, _before, after, _mode in plans
    }
    state = {
        "schema_version": SCHEMA_VERSION,
        "runtime_version": VERSION,
        "digital_me_root": str(root),
        "project_root": str(project),
        "target_agents": target_agents,
        "session_memory_enabled": enabled,
        "files": file_checksums,
    }
    state_after = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    plans.append(
        (
            state_path,
            read(state_path),
            state_after,
            "unchanged" if read(state_path) == state_after else ("created" if not read(state_path) else "updated"),
        )
    )
    if args.check:
        failures = []
        if read(manifest_path) != manifest_after:
            failures.append("manifest_missing_or_stale")
        if read(session_path) != session_after:
            failures.append("session_memory_missing_or_stale")
        for agent in selected:
            if not managed_current(read(specs[agent]), adapter_block(agent, root)):
                failures.append(f"managed_block_drift agent={agent}")
        if "codex" in selected and read(project / ".codex/agents/execution-agent.toml") != worker_block():
            failures.append("optional_worker_drift")
        for agent in ("codex", "claude"):
            if agent in selected and not hooks_current(
                read(hook_paths[agent]), required_hooks(root, agent, enabled)
            ):
                failures.append(f"lifecycle_hook_drift agent={agent}")
        try:
            actual_state = json.loads(read(state_path))
        except json.JSONDecodeError:
            actual_state = {}
        if actual_state != state:
            failures.append("activation_state_missing_or_stale")
        if failures:
            for failure in failures:
                print(f"FAIL {failure}")
            return 1
        print(
            f"PASS digital_me_activation_current version={VERSION} "
            f"agents={','.join(selected)} session_memory={'on' if enabled else 'off'}"
        )
        return 0
    if args.dry_run:
        for path, before, after, mode in plans:
            print(diff_text(path, before, after), end="")
            print(f"DRY_RUN mode={mode} file={path}")
        return 0
    for path, _before, after, mode in plans:
        atomic_write(path, after)
        print(f"OK mode={mode} file={path}")
    print(
        f"PASS digital_me_activation_installed version={VERSION} "
        f"agents={','.join(selected)} session_memory={'on' if enabled else 'off'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
