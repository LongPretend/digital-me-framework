#!/usr/bin/env python3
"""Check a Core-only Digital Employee workspace."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
from pathlib import Path


REQUIRED = (
    "AGENTS.md",
    ".digital-me/runtime-manifest.md",
    "config/runtime.json",
    "context/distilled/runtime-brief.md",
    "context/distilled/communication-brief.md",
    "context/index.md",
    "private/persona/runtime-core.md",
    "scripts/context-pack-local.py",
    "scripts/local-index-builder.py",
    "scripts/activate-project.py",
    "scripts/runtime_state.py",
    "scripts/session-distill.py",
    "scripts/recall-hook.py",
    "scripts/session-memory.py",
    "scripts/proposal_gate.py",
    "scripts/skill-registry.py",
)
TABLES = {
    "metadata",
    "skills",
    "proposals",
    "runs",
    "documents",
    "recall_audit",
    "sessions",
    "turns",
    "recalls",
    "recall_candidates",
    "hydrations",
    "distillations",
    "session_messages",
}


def state_root() -> Path:
    configured = os.environ.get("DIGITAL_ME_STATE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if platform.system() == "Darwin":
        return Path.home() / "Library/Application Support/Digital Me/state-v4"
    return Path.home() / ".local/state/digital-me/state-v4"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True)
    args = parser.parse_args()
    root = args.target.expanduser().resolve()
    failures: list[str] = []
    for relative in REQUIRED:
        if not (root / relative).is_file():
            failures.append(f"missing:{relative}")
    config_path = root / "config/runtime.json"
    if config_path.is_file():
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if config.get("schema_version") != 2:
            failures.append("runtime_config_schema_not_2")
        if config.get("runtime_version") != "4.1.0":
            failures.append("runtime_version_not_4_1_0")
        if config.get("recall_backend") != "local":
            failures.append("core_backend_not_local")
        if (config.get("openviking") or {}).get("enabled"):
            failures.append("core_only_openviking_enabled")
        if config.get("session_memory_default") is not False:
            failures.append("session_memory_default_not_off")
    db_path = state_root() / "digital-me.sqlite3"
    if not db_path.is_file():
        failures.append(f"state_db_missing:{db_path}")
    else:
        with sqlite3.connect(db_path) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'virtual table')"
                )
            }
        failures.extend(f"state_table_missing:{name}" for name in sorted(TABLES - tables))
    for relative in (
        "private/raw-materials",
        "private/transcripts",
        "private/recordings",
        "private/credentials",
    ):
        if not (root / relative).is_dir():
            failures.append(f"private_boundary_dir_missing:{relative}")
    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print(f"PASS core_workspace path={root}")
    print(f"PASS local_state path={db_path}")
    print("PASS core_only_openviking_disabled")
    print("PASS session_memory_default_off")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
