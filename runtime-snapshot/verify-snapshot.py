#!/usr/bin/env python3
"""Verify the runtime snapshot payload against SHA256SUMS and PROVENANCE.json."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXCLUDED = {"PROVENANCE.json", "SHA256SUMS"}

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def main() -> int:
    sums_path = ROOT / "SHA256SUMS"
    manifest_path = ROOT / "PROVENANCE.json"
    expected: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or relative in EXCLUDED:
            raise SystemExit(f"invalid checksum path: {relative}")
        expected[relative] = digest
    actual = {
        path.relative_to(ROOT).as_posix()
        for path in ROOT.rglob("*")
        if path.is_file() and path.name not in EXCLUDED and "__pycache__" not in path.parts
    }
    if actual != set(expected):
        missing = sorted(actual - set(expected))
        stale = sorted(set(expected) - actual)
        raise SystemExit(f"payload inventory mismatch; unlisted={missing}; missing={stale}")
    for relative, digest in sorted(expected.items()):
        if sha256(ROOT / relative) != digest:
            raise SystemExit(f"checksum mismatch: {relative}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for record in manifest.get("files", []):
        relative = record.get("export_path")
        digest = record.get("export_sha256")
        if not relative or not digest or sha256(ROOT / relative) != digest:
            raise SystemExit(f"provenance readback mismatch: {relative}")
    print(f"PASS: {len(expected)} payload files and {len(manifest.get('files', []))} provenance entries verified")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
