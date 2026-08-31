#!/usr/bin/env python3
"""Build and query a privacy-bounded local SQLite / FTS5 index."""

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


DEFAULT_DB_NAME = "digital-me.sqlite3"
EXCLUDED_PARTS = {
    ".git",
    ".codex",
    ".claude",
    ".workbuddy",
    "private",
    "credentials",
    "transcripts",
    "recordings",
    "raw-materials",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
}
INDEX_ROOTS = ("context", "skills", "resources", "proposals", "runs", "team-staging/approved")
SECRET_PATTERNS = (
    re.compile(r"(?i)(?:api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*['\"]?[A-Za-z0-9_./+-]{16,}"),
    re.compile(r"(?i)-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:ghp|github_pat|sk)-[A-Za-z0-9_-]{20,}\b"),
)


def default_state_dir() -> Path:
    configured = os.environ.get("DIGITAL_ME_STATE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if platform.system() == "Darwin":
        return Path.home() / "Library/Application Support/Digital Me/state-v4"
    return Path.home() / ".local/state/digital-me/state-v4"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db_path(state_dir: Path) -> Path:
    return state_dir / DEFAULT_DB_NAME


def schema_path(root: Path) -> Path:
    local = root / "scripts/local-state-schema.sql"
    if local.is_file():
        return local
    return Path(__file__).resolve().parent / "local-state-schema.sql"


def connect(root: Path, state_dir: Path) -> sqlite3.Connection:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = db_path(state_dir)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    schema = schema_path(root).read_text(encoding="utf-8")
    connection.executescript(schema)
    connection.execute(
        "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
        ("workspace_root", str(root)),
    )
    connection.commit()
    return connection


def fts_available(connection: sqlite3.Connection) -> bool:
    try:
        connection.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(path UNINDEXED, title, content)"
        )
        connection.commit()
        return True
    except sqlite3.OperationalError:
        return False


def safe_content(path: Path) -> str | None:
    try:
        if path.stat().st_size > 1024 * 1024:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if any(pattern.search(text) for pattern in SECRET_PATTERNS):
        return None
    return text


def eligible(path: Path, root: Path) -> bool:
    if not path.is_file() or path.is_symlink() or path.suffix.lower() not in {".md", ".txt", ".json"}:
        return False
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    if any(part.lower() in EXCLUDED_PARTS for part in relative.parts):
        return False
    return any(str(relative) == item or str(relative).startswith(item + "/") for item in INDEX_ROOTS)


def iter_documents(root: Path):
    for base in INDEX_ROOTS:
        path = root / base
        if not path.exists():
            continue
        for candidate in path.rglob("*"):
            if eligible(candidate, root):
                yield candidate


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def title_for(path: Path, text: str) -> str:
    match = re.search(r"(?m)^#\s+(.+?)\s*$", text)
    return match.group(1).strip() if match else path.stem.replace("-", " ")


def index(root: Path, state_dir: Path, rebuild: bool) -> dict[str, int | bool]:
    with connect(root, state_dir) as connection:
        fts = fts_available(connection)
        if rebuild:
            connection.execute("DELETE FROM documents")
            if fts:
                connection.execute("DELETE FROM documents_fts")
        seen: set[str] = set()
        added = skipped = 0
        for path in iter_documents(root):
            relative = path.relative_to(root).as_posix()
            seen.add(relative)
            text = safe_content(path)
            if text is None:
                skipped += 1
                continue
            checksum = hash_text(text)
            existing = connection.execute(
                "SELECT checksum FROM documents WHERE path=?", (relative,)
            ).fetchone()
            if existing and existing["checksum"] == checksum:
                continue
            title = title_for(path, text)
            connection.execute(
                "INSERT OR REPLACE INTO documents(path, title, checksum, content, updated_at) VALUES (?, ?, ?, ?, ?)",
                (relative, title, checksum, text, now()),
            )
            if fts:
                connection.execute("DELETE FROM documents_fts WHERE path=?", (relative,))
                connection.execute(
                    "INSERT INTO documents_fts(path, title, content) VALUES (?, ?, ?)",
                    (relative, title, text),
                )
            added += 1
        stale = connection.execute(
            "SELECT path FROM documents"
        ).fetchall()
        removed = 0
        for row in stale:
            if row["path"] not in seen:
                connection.execute("DELETE FROM documents WHERE path=?", (row["path"],))
                if fts:
                    connection.execute("DELETE FROM documents_fts WHERE path=?", (row["path"],))
                removed += 1
        connection.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
            ("index_updated_at", now()),
        )
        connection.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
            ("fts5_enabled", "true" if fts else "false"),
        )
        connection.commit()
    return {"fts5": fts, "indexed": added, "skipped": skipped, "removed": removed}


def search(root: Path, state_dir: Path, query: str, limit: int) -> list[dict[str, object]]:
    with connect(root, state_dir) as connection:
        fts = fts_available(connection)
        if fts:
            tokens = " ".join(re.findall(r"[\w\u4e00-\u9fff]+", query))
            rows = connection.execute(
                "SELECT path, title, snippet(documents_fts, 2, '[', ']', '...', 30) AS snippet, bm25(documents_fts) AS rank "
                "FROM documents_fts WHERE documents_fts MATCH ? ORDER BY rank LIMIT ?",
                (tokens or query, limit),
            ).fetchall()
        else:
            needle = f"%{query}%"
            rows = connection.execute(
                "SELECT path, title, substr(content, 1, 500) AS snippet, 0 AS rank "
                "FROM documents WHERE content LIKE ? OR title LIKE ? LIMIT ?",
                (needle, needle, limit),
            ).fetchall()
        return [dict(row) for row in rows]


def status(root: Path, state_dir: Path) -> dict[str, object]:
    with connect(root, state_dir) as connection:
        count = connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        skills = connection.execute("SELECT COUNT(*) FROM skills").fetchone()[0]
        proposals = connection.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]
        metadata = {
            row["key"]: row["value"]
            for row in connection.execute("SELECT key, value FROM metadata")
        }
    return {
        "workspace": str(root),
        "database": str(db_path(state_dir)),
        "documents": count,
        "skills": skills,
        "proposals": proposals,
        "fts5": metadata.get("fts5_enabled") == "true",
        "index_updated_at": metadata.get("index_updated_at"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    index_parser = sub.add_parser("index")
    index_parser.add_argument("--rebuild", action="store_true")
    search_parser = sub.add_parser("search")
    search_parser.add_argument("query")
    search_parser.add_argument("--limit", type=int, default=5)
    sub.add_parser("status")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    state_dir = args.state_dir.expanduser().resolve()
    if not root.is_dir():
        print(json.dumps({"ok": False, "error": "workspace_missing"}, ensure_ascii=False))
        return 1
    if args.command == "init":
        with connect(root, state_dir) as connection:
            fts = fts_available(connection)
            connection.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
                ("fts5_enabled", "true" if fts else "false"),
            )
            connection.commit()
        print(json.dumps({"ok": True, "database": str(db_path(state_dir))}, ensure_ascii=False))
        return 0
    if args.command == "index":
        print(json.dumps(index(root, state_dir, args.rebuild), ensure_ascii=False, sort_keys=True))
        return 0
    if args.command == "search":
        print(json.dumps(search(root, state_dir, args.query, args.limit), ensure_ascii=False))
        return 0
    print(json.dumps(status(root, state_dir), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
