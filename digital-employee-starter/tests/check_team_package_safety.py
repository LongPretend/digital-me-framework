#!/usr/bin/env python3
"""Reject private payloads, generated artifacts, secrets, local paths, and symlinks."""

from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "assets" / "starter-template"
BLOCKED_NAMES = {".DS_Store", "__pycache__", "state", "cache", "credentials", "credential"}
BLOCKED_SUFFIXES = {".pyc", ".pyo", ".zip"}
SECRET_PATTERNS = {
    "private_key": re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?" + "PRIVATE KEY-----"
    ),
    "api_key_assignment": re.compile(
        r"(?i)(?:api[_-]?key|access[_-]?" + r"token|secret)\s*[:=]\s*['\"][^'\"]{8,}"
    ),
    "bearer_token": re.compile(r"(?i)authorization\s*:\s*bearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    "absolute_user_path": re.compile(r"/(?:Users|home)/[^/\s]+/"),
}


def main() -> int:
    failures: list[str] = []
    for path in ROOT.rglob("*"):
        relative = path.relative_to(ROOT)
        if path.is_symlink():
            failures.append(f"symlink:{relative}")
            continue
        if any(part in BLOCKED_NAMES for part in relative.parts) or path.suffix.lower() in BLOCKED_SUFFIXES:
            failures.append(f"blocked_artifact:{relative}")
            continue
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                failures.append(f"binary_file:{relative}")
                continue
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(text):
                    failures.append(f"{label}:{relative}")
    if (TEMPLATE / "private").exists():
        failures.append("private_payload_directory_present")
    required_templates = (
        "core/templates/private/persona/runtime-core.md",
        "core/templates/private/persona/current.md",
        "core/templates/private/context/distilled/master-context.md",
    )
    for item in required_templates:
        if not (TEMPLATE / item).is_file():
            failures.append(f"safe_private_template_missing:{item}")
    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("PASS team_package_safety")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
