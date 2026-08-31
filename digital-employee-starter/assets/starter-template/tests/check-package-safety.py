#!/usr/bin/env python3
"""Check that the V4 package contains no private payload or external secret."""

from __future__ import annotations

import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {".md", ".py", ".sh", ".json", ".yaml", ".yml", ".sql", ".plist", ".template"}
EXTERNAL_URL = re.compile(
    r"https?://(?!127\.0\.0\.1|localhost|www\.apple\.com/DTDs/)",
    re.I,
)
SECRET_PATTERNS = (
    re.compile(r"(?i)(?:api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*['\"]?[A-Za-z0-9_./+-]{16,}"),
    re.compile(r"(?i)-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:ghp|github_pat|sk)-[A-Za-z0-9_-]{20,}\b"),
)


def main() -> int:
    failures: list[str] = []
    for path in ROOT.rglob("*"):
        relative = path.relative_to(ROOT).as_posix()
        if path.is_symlink():
            failures.append(f"symlink:{relative}")
            continue
        if path.name in {".DS_Store"} or path.name == "__pycache__" or path.suffix == ".pyc":
            failures.append(f"local_artifact:{relative}")
        if path.is_file() and relative.startswith("private/"):
            failures.append(f"private_payload:{relative}")
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if EXTERNAL_URL.search(text):
            failures.append(f"external_url:{relative}")
        for index, pattern in enumerate(SECRET_PATTERNS, start=1):
            if pattern.search(text):
                failures.append(f"secret_pattern_{index}:{relative}")
    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("PASS package_safety")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
