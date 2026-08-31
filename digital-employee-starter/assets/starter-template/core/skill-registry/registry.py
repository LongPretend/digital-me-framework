#!/usr/bin/env python3
"""Maintain a portable local Skill Registry with checksums and agent status."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def state_dir() -> Path:
    configured = os.environ.get("DIGITAL_ME_STATE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if platform.system() == "Darwin":
        return Path.home() / "Library/Application Support/Digital Me/state-v4"
    return Path.home() / ".local/state/digital-me/state-v4"


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8", errors="replace")[:12000]
    name = re.search(r"(?m)^name:\s*['\"]?(.+?)['\"]?\s*$", text)
    description = re.search(r"(?m)^description:\s*(.+?)\s*$", text)
    return (
        (name.group(1).strip() if name else path.parent.name),
        (description.group(1).strip().strip("'\"") if description else ""),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("refresh")
    sub.add_parser("list")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    skills_root = root / "skills"
    database = state_dir() / "digital-me.sqlite3"
    database.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS skills (name TEXT PRIMARY KEY, purpose TEXT, path TEXT, checksum TEXT, agent_compatibility TEXT, updated_at TEXT)"
        )
        rows = []
        if skills_root.is_dir():
            for skill_file in sorted(skills_root.rglob("SKILL.md")):
                if any(part.startswith(".") for part in skill_file.relative_to(skills_root).parts):
                    continue
                name, purpose = parse(skill_file)
                relative = skill_file.relative_to(root).as_posix()
                rows.append(
                    {
                        "name": name,
                        "purpose": purpose,
                        "path": relative,
                        "checksum": checksum(skill_file),
                        "agent_compatibility": "portable",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
        if args.command == "refresh":
            connection.execute("DELETE FROM skills")
            connection.executemany(
                "INSERT INTO skills(name, purpose, path, checksum, agent_compatibility, updated_at) VALUES (:name, :purpose, :path, :checksum, :agent_compatibility, :updated_at)",
                rows,
            )
            connection.commit()
            registry = root / "skills/registry-local.md"
            registry.parent.mkdir(parents=True, exist_ok=True)
            lines = ["# Local Skill Registry", "", "| Skill | Purpose | Path | Checksum | Agent |", "| --- | --- | --- | --- | --- |"]
            lines.extend(
                f"| {row['name']} | {row['purpose'][:80]} | `{row['path']}` | `{row['checksum'][:12]}` | {row['agent_compatibility']} |"
                for row in rows
            )
            registry.write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(json.dumps({"ok": True, "skills": len(rows), "registry": str(registry)}, ensure_ascii=False))
            return 0
        stored = connection.execute(
            "SELECT name, purpose, path, checksum, agent_compatibility, updated_at FROM skills ORDER BY name"
        ).fetchall()
    print(json.dumps([dict(zip(("name", "purpose", "path", "checksum", "agent_compatibility", "updated_at"), row)) for row in stored], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
