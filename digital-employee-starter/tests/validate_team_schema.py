#!/usr/bin/env python3
"""Validate skill.yaml against the current bi-agent-skills field contract."""

from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_KEYS = {
    "id",
    "name",
    "summary",
    "owner",
    "status",
    "version",
    "tags",
    "gitlab_path",
    "knowledge_refs",
}


def parse_simple_yaml(path: Path) -> dict[str, object]:
    result: dict[str, object] = {}
    current_list: str | None = None
    for number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line.startswith("  - "):
            if current_list is None:
                raise ValueError(f"orphan_list_item:{number}")
            value = raw_line[4:].strip().strip('"\'')
            assert isinstance(result[current_list], list)
            result[current_list].append(value)
            continue
        match = re.fullmatch(r"([a-z_]+):(?:\s+(.*))?", raw_line)
        if not match:
            raise ValueError(f"unsupported_yaml_line:{number}")
        key, value = match.groups()
        if key in result:
            raise ValueError(f"duplicate_key:{key}")
        if value is None:
            result[key] = []
            current_list = key
        else:
            result[key] = value.strip().strip('"\'')
            current_list = None
    return result


def main() -> int:
    data = parse_simple_yaml(ROOT / "skill.yaml")
    errors: list[str] = []
    if set(data) != SCHEMA_KEYS:
        errors.append(f"schema_keys expected={sorted(SCHEMA_KEYS)} actual={sorted(data)}")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", str(data.get("id", ""))):
        errors.append("id_not_kebab_case")
    summary = str(data.get("summary", ""))
    if not 1 <= len(summary) <= 240:
        errors.append("summary_length_invalid")
    if data.get("status") not in {"draft", "active", "deprecated", "archived"}:
        errors.append("status_invalid")
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(data.get("version", ""))):
        errors.append("version_not_semver")
    tags = data.get("tags")
    if not isinstance(tags, list) or not tags or any(not isinstance(item, str) or not item for item in tags):
        errors.append("tags_invalid")
    elif len(tags) != len(set(tags)):
        errors.append("tags_not_unique")
    if not re.fullmatch(r"skills/.+/SKILL\.md", str(data.get("gitlab_path", ""))):
        errors.append("gitlab_path_invalid")
    if errors:
        for error in errors:
            print(f"FAIL {error}")
        return 1
    print("PASS team_skill_schema")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
