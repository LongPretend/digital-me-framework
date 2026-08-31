#!/usr/bin/env python3
"""Install or upgrade the portable Digital Employee Core workspace."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parent.parent
CORE_ROOT = PACKAGE_ROOT / "core"
RUNTIME_VERSION = "4.1.0"
WORKSPACE_BEGIN = "<!-- BEGIN DIGITAL ME V4 WORKSPACE -->"
WORKSPACE_END = "<!-- END DIGITAL ME V4 WORKSPACE -->"

PACKAGE_FILES = [
    ("core/templates/context/distilled/runtime-brief.md", "context/distilled/runtime-brief.md"),
    ("core/templates/context/distilled/communication-brief.md", "context/distilled/communication-brief.md"),
    ("core/templates/context/distilled/bootstrap-context.md", "context/distilled/bootstrap-context.md"),
    ("core/templates/context/index.md", "context/index.md"),
    ("core/templates/skills/index.md", "skills/index.md"),
    ("core/runtime-manifest.template.md", "scripts/runtime-manifest.template.md"),
    ("core/local-state-schema.sql", "scripts/local-state-schema.sql"),
    ("core/runtime_state.py", "scripts/runtime_state.py"),
    ("core/context-pack-local.py", "scripts/context-pack-local.py"),
    ("core/local-index-builder.py", "scripts/local-index-builder.py"),
    ("core/activate-project.py", "scripts/activate-project.py"),
    ("core/session-distill.py", "scripts/session-distill.py"),
    ("core/recall-hook.py", "scripts/recall-hook.py"),
    ("core/session-memory.py", "scripts/session-memory.py"),
    ("core/proposal-gate/proposal_gate.py", "scripts/proposal_gate.py"),
    ("core/skill-registry/registry.py", "scripts/skill-registry.py"),
    (
        "core/templates/skills/bootstrap-digital-employee/SKILL.md",
        "skills/bootstrap-digital-employee/SKILL.md",
    ),
    (
        "core/templates/skills/load-my-digital-employee/SKILL.md",
        "skills/load-my-digital-employee/SKILL.md",
    ),
    ("core/templates/skills/materials-ingest/SKILL.md", "skills/materials-ingest/SKILL.md"),
    (
        "core/templates/skills/meeting-materials-ingest/SKILL.md",
        "skills/meeting-materials-ingest/SKILL.md",
    ),
]
PRESERVE_FILES = [
    ("core/templates/private/persona/runtime-core.md", "private/persona/runtime-core.md"),
    ("core/templates/private/persona/current.md", "private/persona/current.md"),
    (
        "core/templates/private/context/distilled/master-context.md",
        "private/context/distilled/master-context.md",
    ),
    ("core/templates/team-staging/README.md", "team-staging/README.md"),
    ("core/templates/team-staging/manifest.json", "team-staging/manifest.json"),
]


def state_root() -> Path:
    configured = os.environ.get("DIGITAL_ME_STATE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if platform.system() == "Darwin":
        return Path.home() / "Library/Application Support/Digital Me/state-v4"
    return Path.home() / ".local/state/digital-me/state-v4"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        handle.write(text)
        temporary = Path(handle.name)
    temporary.replace(path)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def known_checksums() -> dict[str, set[str]]:
    payload = json.loads((CORE_ROOT / "legacy-checksums.json").read_text(encoding="utf-8"))
    return {
        path: set(values)
        for path, values in payload["known_package_owned_sha256"].items()
    }


def managed_file_plan(
    source: Path, target: Path, relative: str, known: dict[str, set[str]]
) -> tuple[str, bytes | None]:
    if not target.exists():
        return "installed", source.read_bytes()
    current = sha256(target)
    desired = sha256(source)
    if current == desired:
        return "preserved", None
    if current in known.get(relative, set()):
        return "updated", source.read_bytes()
    raise ValueError(f"managed_file_conflict:{relative}")


def preserve_file(source: Path, target: Path) -> tuple[str, bytes | None]:
    if target.exists():
        return "preserved", None
    return "installed", source.read_bytes()


def ensure_dirs(target: Path) -> None:
    for relative in (
        "context/projects",
        "resources/docs",
        "resources/meetings",
        "runs",
        "proposals/candidates",
        "proposals/pending",
        "proposals/deferred",
        "proposals/implemented",
        "private/raw-materials",
        "private/transcripts",
        "private/recordings",
        "private/credentials",
        "private/drafts",
        "team-staging/approved",
    ):
        (target / relative).mkdir(parents=True, exist_ok=True)


def workspace_block(target: Path) -> str:
    return f"""{WORKSPACE_BEGIN}
<!-- DIGITAL ME WORKSPACE VERSION: {RUNTIME_VERSION} -->
# Digital Employee Core Workspace

- Canonical contract: `{target}/.digital-me/runtime-manifest.md`
- Non-simple tasks load L1, then use `scripts/context-pack-local.py --scope auto --hydrate`.
- Local Index is the default backend; Optional OpenViking is reference memory only.
- Core-only Session Memory Capture defaults to off.
- Every non-simple turn requires an exact-turn distillation receipt.
- Stable Persona, Context, and Skill changes use proposal-first review.
- External writes, Team GitLab, Team OpenViking, publishing, and deletion require explicit authorization.

{WORKSPACE_END}"""


def legacy_workspace_text(target: Path) -> str:
    return f"""# Digital Employee Core Workspace

处理非简单任务前读取：

1. `{target}/context/distilled/runtime-brief.md`
2. `{target}/private/persona/runtime-core.md`

沟通任务额外读取 `context/distilled/communication-brief.md`。项目、材料和历史背景按需进入 L2/L3。

- 默认使用本地 deterministic routing 和 Local Index。
- OpenViking 只有在 `config/runtime.json` 明确启用后才调用。
- OpenViking 是参考记忆，canonical 本地文件和正式 Source 优先。
- 新稳定信息先进入 resources、runs 或 proposals；核心 Persona / Context / Skill 需人工确认。
- 不写入个人 GitHub；Team GitLab、Team OpenViking 和外部写入需要明确确认。
"""


def workspace_plan(target: Path) -> tuple[str, str]:
    path = target / "AGENTS.md"
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    block = workspace_block(target)
    if existing == legacy_workspace_text(target):
        return "migrated", block + "\n"
    begin_count = existing.count(WORKSPACE_BEGIN)
    end_count = existing.count(WORKSPACE_END)
    if begin_count != end_count or begin_count > 1:
        raise ValueError("workspace_managed_marker_conflict")
    if begin_count == 1:
        start = existing.index(WORKSPACE_BEGIN)
        finish = existing.index(WORKSPACE_END, start) + len(WORKSPACE_END)
        updated = existing[:start] + block + existing[finish:]
        return ("updated" if updated != existing else "preserved"), updated
    legacy_begin = "<!-- BEGIN DIGITAL EMPLOYEE RUNTIME -->"
    legacy_end = "<!-- END DIGITAL EMPLOYEE RUNTIME -->"
    if existing.count(legacy_begin) != existing.count(legacy_end) or existing.count(legacy_begin) > 1:
        raise ValueError("legacy_workspace_managed_marker_conflict")
    if existing.count(legacy_begin) == 1:
        start = existing.index(legacy_begin)
        finish = existing.index(legacy_end, start) + len(legacy_end)
        return "migrated", existing[:start] + block + existing[finish:]
    prefix = existing.rstrip()
    return ("appended" if prefix else "installed"), (
        (prefix + "\n\n" if prefix else "") + block + "\n"
    )


def manifest_content(target: Path) -> str:
    template = (CORE_ROOT / "runtime-manifest.template.md").read_text(encoding="utf-8")
    return (
        template.replace("{{ROOT}}", str(target))
        .replace("{{PROJECT}}", str(target))
        .replace("{{VERSION}}", RUNTIME_VERSION)
    )


def config_content(target: Path, existing: dict[str, object] | None = None) -> str:
    payload = dict(existing or {})
    openviking = dict(payload.get("openviking") or {})
    openviking.setdefault("enabled", False)
    openviking.setdefault("endpoint", "http://127.0.0.1:1933")
    openviking.setdefault("processing_mode", "vectors_only")
    openviking.setdefault("semantic_mode", "low-load")
    remote = dict(payload.get("remote_sync") or {})
    for key in ("personal_github", "team_gitlab", "team_openviking"):
        remote.setdefault(key, False)
    payload.update(
        {
            "schema_version": 2,
            "runtime_version": RUNTIME_VERSION,
            "workspace_root": str(target),
            "state_dir": str(state_root()),
            "recall_backend": "local",
            "session_memory_default": False,
            "openviking": openviking,
            "remote_sync": remote,
        }
    )
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def initialize_database(target: Path) -> None:
    state = state_root()
    state.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state, 0o700)
    except OSError:
        pass
    database = state / "digital-me.sqlite3"
    schema = (target / "scripts/local-state-schema.sql").read_text(encoding="utf-8")
    with sqlite3.connect(database) as connection:
        connection.executescript(schema)
        for key, value in (
            ("runtime_version", RUNTIME_VERSION),
            ("workspace_root", str(target)),
            ("recall_backend", "local"),
            ("state_schema_version", "2"),
        ):
            connection.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)", (key, value)
            )
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(proposals)")
        }
        for column, declaration in (
            ("stage", "TEXT NOT NULL DEFAULT 'observed'"),
            ("project", "TEXT NOT NULL DEFAULT ''"),
            ("topic", "TEXT NOT NULL DEFAULT ''"),
            ("target_file", "TEXT NOT NULL DEFAULT ''"),
            ("session_count", "INTEGER NOT NULL DEFAULT 1"),
            ("source_count", "INTEGER NOT NULL DEFAULT 1"),
            ("source_sessions", "TEXT NOT NULL DEFAULT '[]'"),
            ("evidence", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in columns:
                connection.execute(
                    f"ALTER TABLE proposals ADD COLUMN {column} {declaration}"
                )
        connection.commit()
    try:
        os.chmod(database, 0o600)
    except OSError:
        pass


def install_skills(target: Path) -> list[str]:
    installed = []
    source_root = CORE_ROOT / "templates/skills"
    target_root = target / "skills"
    for source in sorted(source_root.iterdir()):
        if not source.is_dir():
            continue
        destination = target_root / source.name
        if not destination.exists():
            shutil.copytree(source, destination)
            installed.append(source.name)
    return installed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    target = args.target.expanduser().resolve()
    if target.exists() and any(target.iterdir()) and not (
        (target / "config/runtime.json").is_file()
        or (target / ".digital-me/runtime-manifest.md").is_file()
        or (target / "START_HERE.md").is_file()
    ):
        print(f"FAIL refusing_non_digital_employee_directory path={target}")
        return 1
    known = known_checksums()
    plans: list[tuple[Path, str, bytes | None]] = []
    try:
        for source_name, destination in PACKAGE_FILES:
            source = PACKAGE_ROOT / source_name
            action, content = managed_file_plan(
                source, target / destination, destination, known
            )
            plans.append((target / destination, action, content))
        for source_name, destination in PRESERVE_FILES:
            action, content = preserve_file(PACKAGE_ROOT / source_name, target / destination)
            plans.append((target / destination, action, content))
        workspace_action, workspace_after = workspace_plan(target)
    except ValueError as exc:
        print(f"FAIL {exc}")
        return 1
    config_path = target / "config/runtime.json"
    try:
        existing_config = (
            json.loads(config_path.read_text(encoding="utf-8"))
            if config_path.is_file()
            else {}
        )
    except json.JSONDecodeError:
        print(f"FAIL invalid_runtime_config file={config_path}")
        return 1
    config_after = config_content(target, existing_config)
    manifest_path = target / ".digital-me/runtime-manifest.md"
    manifest_after = manifest_content(target)
    if args.dry_run:
        print(f"DRY_RUN target={target} version={RUNTIME_VERSION}")
        for path, action, _content in plans:
            print(f"DRY_RUN {action} {path.relative_to(target)}")
        print(f"DRY_RUN {workspace_action} AGENTS.md")
        print("DRY_RUN update config/runtime.json")
        print("DRY_RUN update .digital-me/runtime-manifest.md")
        print("DRY_RUN migrate local SQLite schema to 2")
        return 0
    target.mkdir(parents=True, exist_ok=True)
    ensure_dirs(target)
    changed = [
        path
        for path, action, content in plans
        if content is not None and path.exists() and action == "updated"
    ]
    backup_root = target / ".digital-me/upgrade-backup/4.0.0-to-4.1.0"
    backup_entries = []
    for path in changed:
        relative = path.relative_to(target)
        backup = backup_root / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        backup_entries.append(
            {"path": relative.as_posix(), "sha256": sha256(path)}
        )
    if backup_entries:
        atomic_write(
            backup_root / "manifest.json",
            json.dumps(
                {
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "from": "4.0.0-or-v3",
                    "to": RUNTIME_VERSION,
                    "files": backup_entries,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
    statuses = {}
    for path, action, content in plans:
        if content is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        statuses[path.relative_to(target).as_posix()] = action
    atomic_write(target / "AGENTS.md", workspace_after)
    atomic_write(config_path, config_after)
    atomic_write(manifest_path, manifest_after)
    installed_skills = sorted(
        {
            path.relative_to(target).parts[1]
            for path, action, _content in plans
            if action in {"installed", "updated"}
            and len(path.relative_to(target).parts) >= 3
            and path.relative_to(target).parts[0] == "skills"
            and path.name == "SKILL.md"
        }
    )
    initialize_database(target)
    print(
        json.dumps(
            {
                "ok": True,
                "workspace": str(target),
                "runtime_version": RUNTIME_VERSION,
                "state_schema_version": 2,
                "recall_backend": "local",
                "session_memory_default": False,
                "installed_skills": installed_skills,
                "backup_manifest": str(backup_root / "manifest.json")
                if backup_entries
                else None,
                "statuses": statuses,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
