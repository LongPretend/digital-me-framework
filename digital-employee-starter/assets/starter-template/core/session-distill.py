#!/usr/bin/env python3
"""Record and verify exact-turn Digital Employee distillation receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from runtime_state import connect, ensure_turn, redact, resolve_thread_id


ROOT = Path(__file__).resolve().parents[1]
OUTCOMES = {
    "no_change",
    "candidate_created",
    "candidate_updated",
    "pending_created",
    "pending_updated",
    "implemented_artifact",
    "deferred",
}


def display_line(outcome: str, path: str | None = None) -> str:
    if outcome == "no_change":
        return "Digital Me 更新建议：无新增"
    if outcome.startswith("candidate"):
        return f"Digital Me 更新建议：candidate - {Path(path).name if path else 'proposal'}"
    if outcome.startswith("pending"):
        return f"Digital Me 更新建议：pending - {Path(path).name if path else 'proposal'}"
    if outcome == "implemented_artifact":
        return "Digital Me 更新建议：implemented"
    return "Digital Me 更新建议：deferred"


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:72] or "proposal"


def record(args: argparse.Namespace) -> int:
    root = args.root.expanduser().resolve()
    thread_id = resolve_thread_id(args.thread_id)
    with connect(root) as connection:
        turn_id = ensure_turn(
            connection,
            thread_id,
            args.topic or args.evidence or "distillation",
            explicit_turn_id=args.turn_id,
        )
        outcome = args.outcome
        proposal_path: Path | None = None
        if outcome is None:
            outcome = "candidate_created" if args.evidence else "no_change"
        if outcome.startswith(("candidate", "pending")):
            dedup = args.dedup_key or hashlib.sha256(
                f"{args.project}\n{args.topic}\n{args.target}".encode("utf-8")
            ).hexdigest()[:24]
            row = connection.execute(
                "SELECT * FROM proposals WHERE dedup_key=?", (dedup,)
            ).fetchone()
            requested_stage = "pending" if outcome.startswith("pending") else "observed"
            if row and row["stage"] == "pending":
                requested_stage = "pending"
                outcome = "pending_updated"
            elif row:
                outcome = "pending_updated" if requested_stage == "pending" else "candidate_updated"
            directory = "pending" if requested_stage == "pending" else "candidates"
            proposal_path = root / "proposals" / directory / (
                f"{time.strftime('%Y-%m-%d')}-{slug(args.topic or args.project)}.md"
            )
            proposal_path.parent.mkdir(parents=True, exist_ok=True)
            if row and row["path"] and Path(row["path"]).is_file():
                old_path = Path(row["path"])
                if old_path != proposal_path:
                    old_path.replace(proposal_path)
            source_sessions = set(json.loads(row["source_sessions"] or "[]")) if row else set()
            source_sessions.add(thread_id)
            source_count = max(int(row["source_count"]) if row else 0, len(source_sessions))
            proposal_path.write_text(
                f"# {args.topic or 'Digital Me Update'}\n\n"
                f"- stage: {requested_stage}\n"
                f"- project: {args.project}\n"
                f"- target: {args.target}\n"
                f"- evidence: {redact(args.evidence)}\n"
                f"- source_count: {source_count}\n",
                encoding="utf-8",
            )
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if row:
                connection.execute(
                    "UPDATE proposals SET status=?, stage=?, path=?, source=?, "
                    "project=?, topic=?, target_file=?, session_count=session_count+1, "
                    "source_count=?, source_sessions=?, evidence=?, updated_at=? "
                    "WHERE dedup_key=?",
                    (
                        requested_stage,
                        requested_stage,
                        str(proposal_path),
                        args.source,
                        args.project,
                        args.topic,
                        args.target,
                        source_count,
                        json.dumps(sorted(source_sessions)),
                        redact(args.evidence),
                        now,
                        dedup,
                    ),
                )
            else:
                connection.execute(
                    "INSERT INTO proposals("
                    "dedup_key, title, status, path, source, created_at, updated_at, "
                    "stage, project, topic, target_file, session_count, source_count, "
                    "source_sessions, evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                    (
                        dedup,
                        args.topic or "Digital Me Update",
                        requested_stage,
                        str(proposal_path),
                        args.source,
                        now,
                        now,
                        requested_stage,
                        args.project,
                        args.topic,
                        args.target,
                        source_count,
                        json.dumps(sorted(source_sessions)),
                        redact(args.evidence),
                    ),
                )
        receipt_id = str(uuid.uuid4())
        connection.execute(
            "INSERT INTO distillations("
            "receipt_id, thread_id, turn_id, project, topic, target_file, outcome, "
            "proposal_path, evidence_redacted, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                receipt_id,
                thread_id,
                turn_id,
                args.project,
                args.topic,
                args.target,
                outcome,
                str(proposal_path) if proposal_path else None,
                redact(args.evidence),
                time.time(),
            ),
        )
        connection.execute(
            "UPDATE turns SET status='distilled', updated_at=? WHERE turn_id=?",
            (time.time(), turn_id),
        )
        connection.commit()
    print(
        json.dumps(
            {
                "receipt_id": receipt_id,
                "thread_id": thread_id,
                "turn_id": turn_id,
                "outcome": outcome,
                "path": str(proposal_path) if proposal_path else None,
                "display": display_line(outcome, str(proposal_path) if proposal_path else None),
            },
            ensure_ascii=False,
        )
    )
    return 0


def verify(args: argparse.Namespace) -> int:
    root = args.root.expanduser().resolve()
    thread_id = resolve_thread_id(args.thread_id)
    with connect(root) as connection:
        if args.turn_id:
            row = connection.execute(
                "SELECT * FROM distillations WHERE thread_id=? AND turn_id=? "
                "ORDER BY created_at DESC LIMIT 1",
                (thread_id, args.turn_id),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM distillations WHERE thread_id=? "
                "ORDER BY created_at DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
    valid = bool(row)
    if row and row["proposal_path"]:
        valid = Path(row["proposal_path"]).is_file()
    print(json.dumps({"valid": valid, "receipt": dict(row) if row else None}, ensure_ascii=False))
    return 0 if valid else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("record")
    create.add_argument("--thread-id")
    create.add_argument("--turn-id")
    create.add_argument("--project", default="")
    create.add_argument("--topic", default="")
    create.add_argument("--target", default="")
    create.add_argument("--evidence", default="")
    create.add_argument("--source", default="current-turn")
    create.add_argument("--dedup-key")
    create.add_argument("--outcome", choices=sorted(OUTCOMES))
    check = sub.add_parser("verify")
    check.add_argument("--thread-id")
    check.add_argument("--turn-id")
    args = parser.parse_args()
    return record(args) if args.command == "record" else verify(args)


if __name__ == "__main__":
    raise SystemExit(main())
