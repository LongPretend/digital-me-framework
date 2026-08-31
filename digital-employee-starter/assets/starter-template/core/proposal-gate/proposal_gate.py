#!/usr/bin/env python3
"""Create and inspect local Digital Employee proposals with deduplication."""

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


def db(root: Path) -> sqlite3.Connection:
    path = state_dir() / "digital-me.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT UNIQUE, title TEXT, status TEXT, path TEXT, source TEXT, created_at TEXT, updated_at TEXT)"
    )
    return connection


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:80] or "proposal"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("--title", required=True)
    create.add_argument("--summary", required=True)
    create.add_argument("--source", default="user-confirmed")
    create.add_argument("--dedup-key")
    create.add_argument("--status", choices=("candidate", "pending"), default="candidate")
    sub.add_parser("list")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    if args.command == "list":
        with db(root) as connection:
            rows = connection.execute(
                "SELECT title, status, path, dedup_key, updated_at FROM proposals ORDER BY updated_at DESC"
            ).fetchall()
        print(json.dumps([dict(zip(("title", "status", "path", "dedup_key", "updated_at"), row)) for row in rows], ensure_ascii=False, indent=2))
        return 0
    dedup = args.dedup_key or hashlib.sha256(f"{slug(args.title)}\n{args.source}".encode()).hexdigest()[:20]
    now = datetime.now(timezone.utc).isoformat()
    directory_name = "candidates" if args.status == "candidate" else args.status
    directory = root / "proposals" / directory_name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{datetime.now().date().isoformat()}-{slug(args.title)}.md"
    content = f"""---
title: {args.title}
status: {args.status}
dedup_key: {dedup}
source: {args.source}
created_at: {now}
---

# {args.title}

## Summary

{args.summary}

## Review Gate

- [ ] source verified
- [ ] scope and owner confirmed
- [ ] sensitive content removed
- [ ] duplicate proposal checked
- [ ] user confirmation received before canonical update
"""
    with db(root) as connection:
        existing = connection.execute(
            "SELECT title, status, path FROM proposals WHERE dedup_key=?", (dedup,)
        ).fetchone()
        if existing:
            print(json.dumps({"ok": False, "duplicate": True, "existing": dict(zip(("title", "status", "path"), existing))}, ensure_ascii=False))
            return 0
        path.write_text(content, encoding="utf-8")
        connection.execute(
            "INSERT INTO proposals(dedup_key, title, status, path, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (dedup, args.title, args.status, str(path), args.source, now, now),
        )
        connection.commit()
    print(json.dumps({"ok": True, "path": str(path), "dedup_key": dedup, "status": args.status}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
