#!/usr/bin/env python3
"""Shared SQLite state helpers for the portable Digital Employee runtime."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sqlite3
import time
import uuid
from pathlib import Path


SENSITIVE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|client[_-]?secret|password|credential)"
    r"\s*[:=]\s*\S+"
)


def state_dir(root: Path) -> Path:
    configured = os.environ.get("DIGITAL_ME_STATE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    config_path = root / "config/runtime.json"
    try:
        configured = json.loads(config_path.read_text(encoding="utf-8")).get("state_dir")
    except (OSError, json.JSONDecodeError):
        configured = None
    if configured:
        return Path(str(configured)).expanduser().resolve()
    if platform.system() == "Darwin":
        return Path.home() / "Library/Application Support/Digital Me/state-v4"
    return Path.home() / ".local/state/digital-me/state-v4"


def database_path(root: Path) -> Path:
    return state_dir(root) / "digital-me.sqlite3"


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _ensure_column(
    connection: sqlite3.Connection, table: str, column: str, declaration: str
) -> None:
    if column not in _columns(connection, table):
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def connect(root: Path) -> sqlite3.Connection:
    state = state_dir(root)
    state.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state, 0o700)
    except OSError:
        pass
    database = database_path(root)
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    schema = root / "scripts/local-state-schema.sql"
    if not schema.is_file():
        schema = Path(__file__).with_name("local-state-schema.sql")
    connection.executescript(schema.read_text(encoding="utf-8"))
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
        _ensure_column(connection, "proposals", column, declaration)
    connection.execute(
        "INSERT OR REPLACE INTO metadata(key, value) VALUES ('state_schema_version', '2')"
    )
    connection.commit()
    try:
        os.chmod(database, 0o600)
    except OSError:
        pass
    return connection


def redact(value: str, limit: int = 1000) -> str:
    cleaned = SENSITIVE.sub("[redacted]", value or "")
    cleaned = re.sub(r"(?i)-----BEGIN [A-Z ]+ PRIVATE KEY-----.*", "[redacted]", cleaned)
    cleaned = re.sub(r"/Users/[^ \n]+", "[local-path]", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()[:limit]


def resolve_thread_id(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    for name in (
        "DIGITAL_ME_THREAD_ID",
        "CODEX_THREAD_ID",
        "CLAUDE_SESSION_ID",
        "WORKBUDDY_SESSION_ID",
    ):
        if os.environ.get(name):
            return os.environ[name]
    digest = hashlib.sha256(str(Path.cwd()).encode("utf-8")).hexdigest()[:16]
    return f"local-{digest}"


def active_turn(connection: sqlite3.Connection, thread_id: str) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM turns WHERE thread_id=? AND status='active' "
        "ORDER BY updated_at DESC LIMIT 1",
        (thread_id,),
    ).fetchone()


def start_turn(
    connection: sqlite3.Connection,
    thread_id: str,
    query: str,
    task_key: str = "",
    simple: bool = False,
    explicit_turn_id: str | None = None,
) -> str:
    now = time.time()
    connection.execute(
        "INSERT OR IGNORE INTO sessions(thread_id, workspace, started_at, status) "
        "VALUES (?, ?, ?, 'active')",
        (thread_id, str(Path.cwd()), now),
    )
    current = active_turn(connection, thread_id)
    if current and explicit_turn_id is None:
        return str(current["turn_id"])
    turn_id = explicit_turn_id or str(uuid.uuid4())
    connection.execute(
        "UPDATE turns SET status='closed', updated_at=? "
        "WHERE thread_id=? AND status='active'",
        (now, thread_id),
    )
    connection.execute(
        "INSERT OR REPLACE INTO turns("
        "turn_id, thread_id, task_key, query_redacted, simple, status, stop_attempts, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'active', 0, ?, ?)",
        (turn_id, thread_id, task_key, redact(query), int(simple), now, now),
    )
    connection.commit()
    return turn_id


def ensure_turn(
    connection: sqlite3.Connection,
    thread_id: str,
    query: str,
    task_key: str = "",
    simple: bool = False,
    explicit_turn_id: str | None = None,
) -> str:
    if explicit_turn_id:
        existing = connection.execute(
            "SELECT turn_id FROM turns WHERE turn_id=? AND thread_id=?",
            (explicit_turn_id, thread_id),
        ).fetchone()
        if existing:
            return explicit_turn_id
    current = active_turn(connection, thread_id)
    if current:
        return str(current["turn_id"])
    return start_turn(
        connection,
        thread_id,
        query,
        task_key=task_key,
        simple=simple,
        explicit_turn_id=explicit_turn_id,
    )


def record_recall(
    connection: sqlite3.Connection,
    *,
    thread_id: str,
    turn_id: str,
    task_key: str,
    query: str,
    backend: str,
    scope: str,
    coverage_gap: str,
    candidates: list[dict[str, object]],
    hydrated: list[tuple[str, str]],
    latency_ms: int,
) -> str:
    event_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO recalls(event_id, thread_id, turn_id, task_key, query_redacted, "
        "backend, scope, coverage_gap, latency_ms, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event_id,
            thread_id,
            turn_id,
            task_key,
            redact(query),
            backend,
            scope,
            coverage_gap,
            latency_ms,
            time.time(),
        ),
    )
    for ordinal, item in enumerate(candidates, start=1):
        connection.execute(
            "INSERT INTO recall_candidates("
            "event_id, ordinal, selected, uri, score, title, abstract_redacted) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                ordinal,
                int(ordinal <= 3),
                str(item.get("path") or item.get("uri") or ""),
                float(item.get("score") or 0),
                redact(str(item.get("title") or ""), 200),
                redact(str(item.get("snippet") or item.get("abstract") or ""), 500),
            ),
        )
    for ordinal, (path, content) in enumerate(hydrated, start=1):
        connection.execute(
            "INSERT INTO hydrations(event_id, ordinal, canonical_path, section_sha256) "
            "VALUES (?, ?, ?, ?)",
            (
                event_id,
                ordinal,
                path,
                hashlib.sha256(content.encode("utf-8")).hexdigest(),
            ),
        )
    connection.execute(
        "UPDATE turns SET updated_at=? WHERE turn_id=?", (time.time(), turn_id)
    )
    connection.commit()
    return event_id
