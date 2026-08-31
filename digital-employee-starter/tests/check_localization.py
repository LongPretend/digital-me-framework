#!/usr/bin/env python3
"""Validate the Chinese-first documentation entrypoints and their English mapping."""

from __future__ import annotations

import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "BASELINE-MANIFEST.json"


MAPPINGS = (
    ("README.md", "README.en.md"),
    ("docs/README.md", "docs/README.en.md"),
    ("docs/runtime-contract-v10.3.zh-CN.md", "docs/runtime-contract-v10.3.md"),
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def main() -> int:
    failures: list[str] = []
    for chinese, english in MAPPINGS:
        chinese_path = REPO_ROOT / chinese
        english_path = REPO_ROOT / english
        if not chinese_path.is_file():
            failures.append(f"missing_chinese_entry:{chinese}")
        if not english_path.is_file():
            failures.append(f"missing_english_mapping:{english}")
        if chinese_path.is_file() and not any("\u4e00" <= char <= "\u9fff" for char in read(chinese_path)):
            failures.append(f"chinese_entry_has_no_cjk:{chinese}")

    if MANIFEST.is_file():
        manifest = json.loads(read(MANIFEST))
        localization = manifest.get("localization", {})
        if localization.get("default_language") != "zh-CN":
            failures.append("default_language_not_zh_CN")
        if localization.get("available_languages") != ["zh-CN", "en"]:
            failures.append("available_languages_invalid")
        declared = {(item.get("chinese"), item.get("english")) for item in localization.get("mapping", [])}
        if declared != set(MAPPINGS):
            failures.append(f"manifest_mapping_mismatch:{sorted(declared)}")
    else:
        failures.append("manifest_missing")

    root_readme = read(REPO_ROOT / "README.md")
    contract = read(REPO_ROOT / "docs/runtime-contract-v10.3.zh-CN.md")
    required_cli = ("bootstrap", "activate", "openviking-check")
    for command in required_cli:
        if command not in root_readme or command not in contract:
            failures.append(f"public_cli_missing:{command}")
    for path in (REPO_ROOT / "README.md", REPO_ROOT / "docs/README.md"):
        if "README.en.md" not in read(path):
            failures.append(f"language_switch_missing:{path.relative_to(REPO_ROOT)}")

    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("PASS localization_mapping")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
