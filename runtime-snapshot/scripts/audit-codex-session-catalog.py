#!/usr/bin/env python3
"""Read-only audit for duplicate active Codex sidebar threads."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_STATE_DB = Path.home() / ".codex/state_5.sqlite"
DEFAULT_CATALOG_DB = Path.home() / ".codex/sqlite/codex-dev.db"
DEFAULT_GLOBAL_STATE = Path.home() / ".codex/.codex-global-state.json"
DEFAULT_OUTPUT_DIR = (
    Path.home()
    / "Library/Application Support/Digital Me/codex-session-catalog-audit"
)
UUID_SUFFIX = re.compile(
    r"-(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$",
    re.I,
)


def read_only_db(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def load_global_metadata(path: Path) -> tuple[dict[str, str], list[Path]]:
    if not path.is_file():
        return {}, []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}, []
    state = payload.get("electron-persisted-atom-state") or {}
    if isinstance(state, str):
        try:
            state = json.loads(state)
        except json.JSONDecodeError:
            return {}, []
    if not isinstance(state, dict):
        return {}, []
    assignments = (
        payload.get("thread-project-assignments")
        or state.get("thread-project-assignments")
        or {}
    )
    result: dict[str, str] = {}
    for thread_id, value in assignments.items():
        if isinstance(value, dict) and isinstance(value.get("projectId"), str):
            result[str(thread_id)] = value["projectId"]
    project_roots: list[Path] = []
    projects = payload.get("local-projects") or state.get("local-projects") or {}
    if isinstance(projects, dict):
        for project in projects.values():
            if not isinstance(project, dict):
                continue
            for root in project.get("rootPaths") or []:
                if isinstance(root, str) and root.strip():
                    project_roots.append(Path(root).expanduser())
    return result, project_roots


def normalize_preview(value: str | None) -> str:
    text = value or ""
    text = re.sub(r"(?s)<environment_context>.*?</environment_context>", " ", text)
    text = re.sub(r"(?s)<in-app-browser-context.*?</in-app-browser-context>", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text[:1200]


def preview_hash(value: str | None) -> str:
    normalized = normalize_preview(value)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest() if normalized else ""


def rollout_origin(path: str | None) -> str:
    name = Path(path or "").name
    return UUID_SUFFIX.sub(".jsonl", name)


def state_threads(path: Path, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not path.is_file() or not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    sql = f"""
        SELECT id, rollout_path, created_at, updated_at, created_at_ms,
               updated_at_ms, cwd, title, name, preview, archived,
               history_mode, thread_source, project_id
        FROM threads
        WHERE id IN ({placeholders})
    """
    with read_only_db(path) as connection:
        return {row["id"]: dict(row) for row in connection.execute(sql, ids)}


def active_catalog_rows(path: Path) -> list[dict[str, Any]]:
    with read_only_db(path) as connection:
        rows = connection.execute(
            """
            SELECT host_id, thread_id, display_title, cwd, source_kind,
                   source_detail, thread_source, project_id,
                   conversation_origin, source_created_at,
                   source_updated_at, source_recency_at
            FROM local_thread_catalog
            WHERE missing_candidate = 0
              AND host_id = 'local'
              AND trim(display_title) <> ''
              AND cwd IS NOT NULL
              AND trim(cwd) <> ''
            ORDER BY cwd, display_title, source_recency_at DESC, thread_id
            """
        ).fetchall()
    return [dict(row) for row in rows]


def epoch_ms(thread: dict[str, Any], prefix: str) -> int:
    value = thread.get(f"{prefix}_at_ms")
    if value:
        return int(value)
    seconds = thread.get(f"{prefix}_at")
    return int(seconds or 0) * 1000


def canonical_score(
    row: dict[str, Any],
    thread: dict[str, Any],
    project_assignments: dict[str, str],
    current_thread_id: str,
) -> tuple[int, list[str]]:
    score = 0
    reasons: list[str] = []
    thread_id = row["thread_id"]
    if thread_id == current_thread_id:
        score += 100
        reasons.append("current_thread")
    if project_assignments.get(thread_id):
        score += 30
        reasons.append("explicit_project_assignment")
    if thread.get("project_id"):
        score += 20
        reasons.append("state_project_id")
    if thread_id.startswith(("019", "01a")):
        score += 10
        reasons.append("native_time_ordered_id")
    if row.get("source_recency_at"):
        score += min(9, int(float(row["source_recency_at"])) % 10)
    return score, reasons


def compare_group(
    rows: list[dict[str, Any]],
    thread_map: dict[str, dict[str, Any]],
    project_assignments: dict[str, str],
    project_roots: list[Path],
    current_thread_id: str,
    include_projectless: bool,
) -> dict[str, Any] | None:
    enriched = []
    for row in rows:
        thread = thread_map.get(row["thread_id"], {})
        if int(thread.get("archived") or 0) == 1:
            continue
        preview = normalize_preview(thread.get("preview"))
        enriched.append(
            {
                **row,
                "state": thread,
                "preview_normalized": preview,
                "preview_sha256": preview_hash(thread.get("preview")),
                "rollout_origin": rollout_origin(thread.get("rollout_path")),
                "created_at_ms": epoch_ms(thread, "created"),
                "updated_at_ms": epoch_ms(thread, "updated"),
                "project_assignment": project_assignments.get(row["thread_id"]),
            }
        )
    if len(enriched) < 2:
        return None
    cwd_path = Path(str(enriched[0]["cwd"])).expanduser()
    within_saved_project = any(
        cwd_path == root or root in cwd_path.parents for root in project_roots
    )
    has_project_mapping = any(
        item.get("project_id")
        or item["state"].get("project_id")
        or item.get("project_assignment")
        for item in enriched
    )
    if not include_projectless and not (within_saved_project or has_project_mapping):
        return None

    preview_hashes = {
        item["preview_sha256"] for item in enriched if item["preview_sha256"]
    }
    rollout_origins = {
        item["rollout_origin"] for item in enriched if item["rollout_origin"]
    }
    created_values = [
        item["created_at_ms"] for item in enriched if item["created_at_ms"] > 0
    ]
    same_preview = len(preview_hashes) == 1 and bool(preview_hashes)
    same_rollout_origin = len(rollout_origins) == 1 and bool(rollout_origins)
    close_created_at = (
        len(created_values) == len(enriched)
        and max(created_values) - min(created_values) <= 24 * 60 * 60 * 1000
    )
    if not (same_preview and (same_rollout_origin or close_created_at)):
        return None

    scored = []
    for item in enriched:
        score, reasons = canonical_score(
            item, item["state"], project_assignments, current_thread_id
        )
        scored.append((score, item["updated_at_ms"], item["thread_id"], reasons, item))
    scored.sort(reverse=True)
    keep = scored[0]
    archive = [item[2] for item in scored[1:]]
    confidence = "high" if same_preview and same_rollout_origin else "medium"
    return {
        "cwd": enriched[0]["cwd"],
        "display_title": enriched[0]["display_title"],
        "project_scope": "saved-project" if within_saved_project else "assigned-project",
        "confidence": confidence,
        "evidence": {
            "same_preview": same_preview,
            "same_rollout_origin": same_rollout_origin,
            "created_within_24h": close_created_at,
        },
        "recommended_keep": keep[2],
        "keep_reasons": keep[3],
        "recommended_archive": archive,
        "threads": [
            {
                "thread_id": item["thread_id"],
                "rollout_path": item["state"].get("rollout_path"),
                "rollout_origin": item["rollout_origin"],
                "preview_sha256": item["preview_sha256"],
                "created_at_ms": item["created_at_ms"],
                "updated_at_ms": item["updated_at_ms"],
                "catalog_project_id": item.get("project_id"),
                "state_project_id": item["state"].get("project_id"),
                "project_assignment": item.get("project_assignment"),
                "thread_source": item["state"].get("thread_source"),
                "history_mode": item["state"].get("history_mode"),
            }
            for item in enriched
        ],
    }


def audit(
    state_db: Path,
    catalog_db: Path,
    global_state: Path,
    current_thread_id: str,
    include_projectless: bool = False,
) -> dict[str, Any]:
    rows = active_catalog_rows(catalog_db)
    thread_ids = sorted({row["thread_id"] for row in rows})
    thread_map = state_threads(state_db, thread_ids)
    assignments, project_roots = load_global_metadata(global_state)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[(row["cwd"], row["display_title"])].append(row)
    candidates = []
    duplicate_groups = 0
    for group_rows in grouped.values():
        if len(group_rows) < 2:
            continue
        duplicate_groups += 1
        candidate = compare_group(
            group_rows,
            thread_map,
            assignments,
            project_roots,
            current_thread_id,
            include_projectless,
        )
        if candidate:
            candidates.append(candidate)
    candidates.sort(key=lambda item: (item["cwd"], item["display_title"]))
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "candidates_found" if candidates else "clean",
        "candidate_count": len(candidates),
        "same_title_group_count": duplicate_groups,
        "current_thread_id": current_thread_id or None,
        "include_projectless": include_projectless,
        "saved_project_root_count": len(project_roots),
        "sources": {
            "state_db": str(state_db),
            "catalog_db": str(catalog_db),
            "global_state": str(global_state),
        },
        "candidates": candidates,
        "boundary": {
            "read_only": True,
            "auto_archive": False,
            "title_only_match_allowed": False,
            "openviking_involved": False,
            "projectless_default_excluded": True,
        },
    }


def markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# Codex Session Catalog Audit",
        "",
        f"Generated: {payload['generated_at']}",
        f"Status: `{payload['status']}`",
        f"Candidates: `{payload['candidate_count']}`",
        "",
        "This report is read-only. It does not archive or modify threads.",
    ]
    for candidate in payload["candidates"]:
        lines.extend(
            [
                "",
                f"## {candidate['display_title']}",
                "",
                f"- cwd: `{candidate['cwd']}`",
                f"- confidence: `{candidate['confidence']}`",
                f"- recommended keep: `{candidate['recommended_keep']}`",
                f"- recommended archive: `{', '.join(candidate['recommended_archive'])}`",
                f"- evidence: `{json.dumps(candidate['evidence'], sort_keys=True)}`",
                f"- keep reasons: `{', '.join(candidate['keep_reasons']) or 'none'}`",
            ]
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-db", type=Path, default=DEFAULT_STATE_DB)
    parser.add_argument("--catalog-db", type=Path, default=DEFAULT_CATALOG_DB)
    parser.add_argument("--global-state", type=Path, default=DEFAULT_GLOBAL_STATE)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--current-thread-id",
        default=os.environ.get("CODEX_THREAD_ID", ""),
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--include-projectless", action="store_true")
    parser.add_argument("--fail-on-candidates", action="store_true")
    args = parser.parse_args()

    for path in (args.state_db, args.catalog_db):
        if not path.is_file():
            print(json.dumps({"status": "blocked", "error": f"missing:{path}"}))
            return 1
    payload = audit(
        args.state_db.expanduser().resolve(),
        args.catalog_db.expanduser().resolve(),
        args.global_state.expanduser().resolve(),
        args.current_thread_id,
        args.include_projectless,
    )
    output_dir = args.output_dir.expanduser().resolve()
    json_text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    atomic_write(output_dir / "latest.json", json_text)
    atomic_write(output_dir / "latest.md", markdown(payload))
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    atomic_write(output_dir / f"audit-{stamp}.json", json_text)
    alert = output_dir / "last-candidates.alert"
    if payload["candidate_count"]:
        atomic_write(
            alert,
            f"Codex session duplicate candidates={payload['candidate_count']}; "
            f"report={output_dir / 'latest.md'}\n",
        )
    elif alert.exists():
        alert.unlink()
    if args.json:
        print(json_text, end="")
    else:
        print(
            f"status={payload['status']} candidates={payload['candidate_count']} "
            f"report={output_dir / 'latest.md'}"
        )
    if args.fail_on_candidates and payload["candidate_count"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
