#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import time
import urllib.error
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch


PATH = Path(__file__).with_name("digital-me-session-memory.py")
SPEC = importlib.util.spec_from_file_location("session_memory", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(MODULE)


class FakeClient:
    def __init__(self):
        self.messages = []
        self.commits = []

    def add_messages(self, session_id, messages):
        self.messages.extend(messages)
        return len(messages)

    def commit(self, session_id, wait=True, wait_seconds=None, on_created=None):
        self.commits.append(session_id)
        result = {
            "status": "completed",
            "task_id": "task-1",
            "archive_uri": "viking://user/default/sessions/x/history/archive_001",
            "memory_diff_uri": "viking://user/default/sessions/x/history/archive_001/memory_diff.json",
            "memories_extracted": 1,
        }
        if on_created:
            on_created(result)
        return result


class ReconcileClient:
    def __init__(self, message_count=0):
        self.message_count = message_count
        self.commit_calls = 0
        self.archive_uris = [
            "viking://user/default/sessions/x/history/archive_001",
            "viking://user/default/sessions/x/history/archive_002",
        ]

    def get_task(self, task_id):
        raise RuntimeError("OpenViking HTTP 404: missing")

    def get_session(self, session_id):
        history_uri = f"viking://user/default/sessions/{session_id}/history"
        self.archive_uris = [history_uri + "/archive_001", history_uri + "/archive_002"]
        return {
            "message_count": self.message_count,
            "latest_archive_uri": self.archive_uris[-1],
        }

    def read_content(self, uri):
        if uri.endswith("/messages.jsonl"):
            archive_uri = uri[: -len("/messages.jsonl")]
            if archive_uri.endswith("archive_001"):
                messages = [{"role": "user", "content": "Older unrelated archive content."}]
            else:
                messages = [{"role": "user", "content": "Pending stable recovery content."}]
            return "".join(json.dumps(item) + "\n" for item in messages)
        return json.dumps({"summary": {"total_adds": 1, "total_updates": 0, "total_deletes": 0}})

    def list_content(self, uri):
        if uri.endswith("/history"):
            return [{"uri": item} for item in self.archive_uris]
        return [
            {"uri": uri.rstrip("/") + "/messages.jsonl"},
            {"uri": uri.rstrip("/") + "/memory_diff.json"},
        ]

    def commit(self, session_id, wait=True, wait_seconds=None, on_created=None):
        self.commit_calls += 1
        result = {"status": "completed", "task_id": "task-2", "archive_uri": "viking://user/default/sessions/x/history/archive_002"}
        if on_created:
            on_created(result)
        self.message_count = 0
        return result

    def reindex_memories(self, *, wait_seconds=None, on_created=None):
        if on_created:
            on_created({"status": "accepted", "task_id": "reindex-task-1", "mode": "vectors_only"})
        return {"status": "completed"}


class StaleRunningClient(ReconcileClient):
    def __init__(self):
        super().__init__(message_count=0)
        self.task_reads = 0

    def get_task(self, task_id):
        self.task_reads += 1
        return {"task_id": task_id, "status": "running"}


class LegacyArchiveClient(ReconcileClient):
    """Configurable readback client for legacy empty-session recovery tests."""

    def __init__(self, *, message_count=0, archive_messages=None, missing_files=False, reindex_result=None):
        super().__init__(message_count=message_count)
        self.archive_messages = archive_messages or {
            "archive_001": [{"role": "user", "content": "Older unrelated archive content."}],
            "archive_002": [{"role": "user", "content": "Pending stable recovery content."}],
        }
        self.missing_files = missing_files
        self.reindex_result = reindex_result or {"status": "completed"}

    def read_content(self, uri):
        if uri.endswith("/messages.jsonl"):
            name = uri.rstrip("/").split("/")[-2]
            messages = self.archive_messages.get(name, [])
            return "".join(json.dumps(item) + "\n" for item in messages)
        return json.dumps({"summary": {"total_adds": 1, "total_updates": 0, "total_deletes": 0}})

    def list_content(self, uri):
        if uri.endswith("/history"):
            return [{"uri": item} for item in self.archive_uris]
        files = [{"uri": uri.rstrip("/") + "/messages.jsonl"}]
        if not self.missing_files:
            files.append({"uri": uri.rstrip("/") + "/memory_diff.json"})
        return files

    def reindex_memories(self, *, wait_seconds=None, on_created=None):
        if on_created:
            on_created({"status": "accepted", "task_id": "reindex-task-1", "mode": "vectors_only"})
        return self.reindex_result


class UATClient:
    """Small in-memory client for distinct-session UAT tests."""

    def __init__(self, *, fail_session=None, timeout_sessions=None, running_commit_sessions=None):
        self.fail_session = fail_session
        self.timeout_sessions = set(timeout_sessions or ())
        self.running_commit_sessions = set(running_commit_sessions or ())
        self.messages = {}
        self.archives = {}
        self.task_statuses = {}
        self.task_archives = {}
        self.commit_calls = []
        self.post_calls = []

    def get_session(self, session_id):
        if session_id in self.timeout_sessions:
            raise RuntimeError(
                "OpenViking request failed: method=GET endpoint=/api/v1/sessions/:session_id "
                "attempts=3 elapsed_ms=1 final_cause=TimeoutError"
            )
        return {"message_count": len(self.messages.get(session_id, []))}

    def get_task(self, task_id):
        return {
            "task_id": task_id,
            "status": self.task_statuses.get(task_id, "completed"),
            "archive_uri": self.task_archives.get(task_id),
        }

    def list_content(self, uri):
        if uri.endswith("/history"):
            return [{"uri": uri.rstrip("/") + "/archive_001"}]
        return [
            {"uri": uri.rstrip("/") + "/messages.jsonl"},
            {"uri": uri.rstrip("/") + "/memory_diff.json"},
        ]

    def read_content(self, uri):
        if uri.endswith("/messages.jsonl"):
            archive_uri = uri[: -len("/messages.jsonl")]
            messages = self.archives.get(archive_uri, [])
            return "".join(json.dumps(item) + "\n" for item in messages)
        return json.dumps({"summary": {"total_adds": 1, "total_updates": 0, "total_deletes": 0}})

    def ensure_session(self, session_id):
        self.messages.setdefault(session_id, [])

    def add_messages(self, session_id, messages):
        self.post_calls.append(("add_messages", session_id))
        self.messages.setdefault(session_id, []).extend(messages)
        return len(messages)

    def commit(self, session_id, wait=True, wait_seconds=None, on_created=None):
        self.post_calls.append(("commit", session_id))
        self.commit_calls.append(session_id)
        task_id = "task-" + session_id
        archive_uri = "viking://user/default/sessions/" + session_id + "/history/archive_001"
        self.task_archives[task_id] = archive_uri
        self.archives[archive_uri] = list(self.messages.get(session_id, []))
        self.messages[session_id] = []
        status = (
            "failed" if session_id == self.fail_session
            else "running" if session_id in self.running_commit_sessions
            else "completed"
        )
        self.task_statuses[task_id] = status
        result = {
            "status": status,
            "task_id": task_id,
            "archive_uri": archive_uri,
            "memory_diff_uri": archive_uri + "/memory_diff.json",
            "memories_extracted": 1,
        }
        if on_created:
            on_created(result)
        return result

    def reindex_memories(self, *, wait_seconds=None, on_created=None):
        self.post_calls.append(("reindex", "memories"))
        if on_created:
            on_created({"status": "accepted", "task_id": "reindex-task-1", "mode": "vectors_only"})
        return {"status": "completed", "mode": "vectors_only"}


class SessionMemoryTest(unittest.TestCase):
    def test_uat_recovery_accepts_stable_cursor_but_not_rewind(self):
        acceptance = {
            "session_verified": True,
            "messages_verified": True,
            "archive_verified": True,
            "memory_diff_verified": True,
            "memory_reindex_verified": True,
            "source_unchanged": True,
            "canonical_unchanged": True,
            "memory_reindex_mode": "vectors_only",
            "task_status": "completed",
            "queue_error_delta": {"SessionCommit": 0, "Embedding": 0},
            "queue_work_after": 0,
            "cursor_before": 1279719,
            "cursor_after": 1279719,
        }
        self.assertTrue(MODULE._uat_acceptance_ok({
            "recovery": True,
            "state_needs_commit": False,
            "acceptance": acceptance,
        }))
        self.assertFalse(MODULE._uat_acceptance_ok({
            "recovery": False,
            "state_needs_commit": False,
            "acceptance": acceptance,
        }))
        self.assertFalse(MODULE._uat_acceptance_ok({
            "recovery": True,
            "state_needs_commit": False,
            "acceptance": {**acceptance, "cursor_after": 1279718},
        }))

    def observed_record(self, **overrides):
        record = {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "agent": "codex",
            "event": "stop",
            "status": "captured",
            "reason": None,
            "project_activated": True,
            "entered_session_memory": True,
            "source_class": "user",
        }
        record.update(overrides)
        return record

    def legacy_fixture(self, root, *, client=None, transcript_rows=None, last_archive=None):
        project = root / "project"
        project.mkdir()
        path = root / "legacy-rollout.jsonl"
        rows = transcript_rows or [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Pending stable recovery content."}],
                },
            }
        ]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        old_mtime = time.time() - 3600
        os.utime(path, (old_mtime, old_mtime))
        native_id = "legacy-pending"
        state = MODULE.load_state("codex", native_id)
        state.update({
            "cursor": path.stat().st_size + 100,
            "needs_commit": True,
            "in_flight_task_id": "missing",
            "in_flight_archive_uri": "viking://user/default/sessions/x/history/archive_001",
            "last_commit": {"task_id": "missing", "archive_uri": "viking://user/default/sessions/x/history/archive_001"},
        })
        if last_archive is not None:
            state["last_archive_uri"] = last_archive
        MODULE.save_state(state)
        source = {
            "path": path,
            "native_id": native_id,
            "mtime": old_mtime,
            "project": project,
            "cwd": str(project),
        }
        args = Namespace(
            dry_run=False,
            scan_root=root,
            allowlist=None,
            since_date="2026-08-20",
            chunk_size=100,
            max_chunks=25,
            max_messages=2500,
            max_runtime=7200,
            idle_seconds=1800,
            uat_chunks=0,
        )
        return path, project, native_id, source, args, client or LegacyArchiveClient()

    def uat_fixture(self, root, count=5):
        project = root / "project"
        (project / ".digital-me").mkdir(parents=True)
        (project / ".digital-me/session-memory.json").write_text(
            json.dumps({"enabled": True, "agents": {"codex": {"capture": True}}}),
            encoding="utf-8",
        )
        old = time.time() - 3600
        sources = []
        for index in range(count):
            native_id = f"uat-{index}"
            path = root / f"rollout-{index}.jsonl"
            row = {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"UAT message {index}"}],
                },
            }
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            os.utime(path, (old, old))
            sources.append({
                "path": path,
                "native_id": native_id,
                "mtime": old,
                "project": project,
                # Keep the synthetic cwd independent of TemporaryDirectory's
                # `tmp...` component so the production scratch bypass guard
                # does not make this fixture timing/name dependent.
                "cwd": "/project",
                "started_at": datetime.now(timezone.utc),
            })
        return project, sources

    def run_uat_command(
        self,
        root,
        project,
        sources,
        client,
        *,
        uat_sessions=5,
        uat_chunks=0,
        manual_uat=False,
        max_chunks=25,
        max_messages=2500,
        max_runtime=7200,
        window_seconds_value=7200,
    ):
        args = Namespace(
            dry_run=False,
            scan_root=root,
            allowlist=None,
            since_date="2026-08-20",
            chunk_size=100,
            max_chunks=max_chunks,
            max_messages=max_messages,
            max_runtime=max_runtime,
            idle_seconds=1800,
            uat_chunks=uat_chunks,
            uat_sessions=uat_sessions,
            manual_uat=manual_uat,
        )
        output = StringIO()
        with patch.object(MODULE, "load_allowlist", return_value=[project]), \
             patch.object(MODULE, "reconcile_sources", return_value=sources), \
             patch.object(MODULE, "OVClient", return_value=client), \
             patch.object(MODULE, "window_seconds", return_value=window_seconds_value), \
             patch.object(
                 MODULE,
                 "_queue_snapshot",
                 return_value={
                     "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                     "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                 },
             ), redirect_stdout(output):
            code = MODULE.reconcile_command(args)
        return code, json.loads(output.getvalue())

    def test_valid_activated_codex_lifecycle_event_is_observed(self):
        self.assertTrue(MODULE.is_observed_codex_hook(self.observed_record()))

    def test_workbuddy_bypass_is_not_observed(self):
        record = self.observed_record(
            agent="workbuddy", status="bypassed", reason="not_activated",
            project_activated=False, entered_session_memory=False,
            source_class=None,
        )
        self.assertFalse(MODULE.is_observed_codex_hook(record))

    def test_unactivated_codex_bypass_is_not_observed(self):
        record = self.observed_record(
            status="bypassed", reason="not_activated",
            project_activated=False, entered_session_memory=False,
        )
        self.assertFalse(MODULE.is_observed_codex_hook(record))

    def test_bypassed_skipped_filtered_and_entry_only_events_are_not_observed(self):
        for status in ("bypassed", "skipped", "filtered", "deferred"):
            with self.subTest(status=status):
                self.assertFalse(
                    MODULE.is_observed_codex_hook(
                        self.observed_record(status=status, reason=status)
                    )
                )
        self.assertFalse(
            MODULE.is_observed_codex_hook(
                self.observed_record(event="session-start", entered_session_memory=False)
            )
        )

    def test_subagent_and_automation_are_not_observed(self):
        for source_class in ("subagent", "automation"):
            with self.subTest(source_class=source_class):
                self.assertFalse(
                    MODULE.is_observed_codex_hook(
                        self.observed_record(source_class=source_class)
                    )
                )

    def test_old_valid_codex_event_is_not_observed(self):
        now = datetime(2026, 9, 11, 10, 0, tzinfo=timezone.utc)
        record = self.observed_record(
            observed_at=(now - timedelta(hours=25)).isoformat()
        )
        self.assertFalse(MODULE.is_observed_codex_hook(record, now=now))

    def test_configured_without_valid_event_is_not_observed(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            (project / ".digital-me").mkdir(parents=True)
            (project / ".digital-me/session-memory.json").write_text(
                json.dumps({"enabled": True, "agents": {"codex": {"capture": True}}}),
                encoding="utf-8",
            )
            (project / ".codex").mkdir()
            (project / ".codex/hooks.json").write_text(
                'digital-me-session-memory.py SessionStart Stop PreCompact',
                encoding="utf-8",
            )
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "hook-audit.jsonl").write_text(
                json.dumps(self.observed_record(
                    agent="workbuddy", status="bypassed", reason="not_activated",
                    project_activated=False, entered_session_memory=False,
                    source_class=None,
                )) + "\n",
                encoding="utf-8",
            )
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(state_dir)
            args = Namespace(
                allowlist=None, scan_root=root, refresh=False,
                idle_seconds=1800, since_date="2026-08-20",
                hook_freshness_seconds=86400, json=True,
            )
            try:
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.status_command(args), 0)
                result = json.loads(output.getvalue())
                self.assertTrue(result["configured"])
                self.assertFalse(result["observed"])
                self.assertFalse(result["uat_run_passed"])
                self.assertEqual(result["uat_checkpoint"], "not_required")
                self.assertIsNone(result["last_hook"])
                self.assertEqual(result["last_audit_event"]["agent"], "workbuddy")
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_sanitizer_rejects_forbidden_sources(self):
        rejected = [
            "<environment_context>secret</environment_context>",
            "From: a@example.com\nTo: b@example.com\nSubject: raw email",
            "A: hello\nB: hi\nA: next\nB: done",
            "token=sk-" + "a" * 30,
            "read /Users/me/.codex/attachments/file.txt",
            "meeting transcript follows",
        ]
        for text in rejected:
            self.assertIsNone(MODULE.sanitize_text(text)[0], text)
        accepted, reason = MODULE.sanitize_text("项目已完成 pilot，下一步执行 readback。")
        self.assertEqual(reason, "accepted")
        self.assertIn("pilot", accepted)

    def test_codex_parser_only_accepts_user_assistant_text(self):
        tool = {"type": "response_item", "payload": {"type": "function_call", "role": "assistant"}}
        system = {
            "type": "response_item",
            "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "x"}]},
        }
        user = {
            "timestamp": "2026-08-17T00:00:00Z",
            "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Remember the approved project decision."}]},
        }
        self.assertEqual(MODULE.parse_codex(tool), [])
        self.assertEqual(MODULE.parse_codex(system), [])
        self.assertEqual(MODULE.parse_codex(user)[0]["role"], "user")

    def test_incremental_capture_and_commit(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            config = project / ".digital-me/session-memory.json"
            config.parent.mkdir(parents=True)
            config.write_text(
                json.dumps({"enabled": True, "agents": {"codex": {"capture": True}}}),
                encoding="utf-8",
            )
            transcript = root / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-08-17T00:00:00Z",
                    "type": "response_item",
                    "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Stable project decision for memory."}]},
                },
                {
                    "timestamp": "2026-08-17T00:00:01Z",
                    "type": "response_item",
                    "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Decision recorded with evidence."}]},
                },
                {
                    "timestamp": "2026-08-17T00:00:02Z",
                    "type": "response_item",
                    "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "never capture"}]},
                },
            ]
            transcript.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                client = FakeClient()
                result = MODULE.capture_transcript(
                    "codex", "session-1", transcript, project, str(project), commit=True, client=client
                )
                self.assertEqual(result["accepted"], 2)
                self.assertEqual(result["added"], 2)
                self.assertTrue(result["committed"])
                self.assertNotIn("peer_id", client.messages[0])
                self.assertNotIn("peer_id", client.messages[1])
                again = MODULE.capture_transcript(
                    "codex", "session-1", transcript, project, str(project), client=client
                )
                self.assertEqual(again["accepted"], 0)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_incremental_chunk_advances_without_duplicate_messages(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            path = Path(temporary) / "rollout.jsonl"
            rows = []
            for i in range(205):
                rows.append({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": f"message number {i}"}]}})
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            first, cursor1, _, available1 = MODULE.read_incremental_chunk(path, "codex", 0, max_messages=100)
            second, cursor2, _, available2 = MODULE.read_incremental_chunk(path, "codex", cursor1, max_messages=100)
            third, cursor3, _, available3 = MODULE.read_incremental_chunk(path, "codex", cursor2, max_messages=100)
            self.assertEqual((len(first), len(second), len(third)), (100, 100, 5))
            self.assertEqual((available1, available2, available3), (205, 105, 5))
            self.assertEqual(cursor3, path.stat().st_size)

    def test_incremental_cursor_reads_only_appended_transcript(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            path = Path(temporary) / "rollout.jsonl"
            first_row = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "first durable message"}]}}
            second_row = {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "second durable message"}]}}
            path.write_text(json.dumps(first_row) + "\n", encoding="utf-8")
            first, cursor, _, _ = MODULE.read_incremental_chunk(path, "codex", 0, max_messages=100)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(second_row) + "\n")
            appended, final_cursor, _, _ = MODULE.read_incremental_chunk(path, "codex", cursor, max_messages=100)
            self.assertEqual([item["content"] for item in first], ["first durable message"])
            self.assertEqual([item["content"] for item in appended], ["second durable message"])
            self.assertEqual(final_cursor, path.stat().st_size)

    def test_truncated_or_rotated_cursor_recovers_by_fingerprint_without_duplicates(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            path = Path(temporary) / "rollout.jsonl"

            def message(text):
                return {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": text}],
                    },
                }

            ignored = {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "developer",
                    "content": [{"type": "input_text", "text": "x" * 1200}],
                },
            }
            original = [message("captured 0"), message("captured 1"), message("captured 2"), ignored]
            path.write_text("".join(json.dumps(row) + "\n" for row in original), encoding="utf-8")
            fingerprints = []
            _messages, cursor, _drops, _available = MODULE.read_incremental_chunk(
                path, "codex", 0, max_messages=100, fingerprints_out=fingerprints
            )
            prefix_hash = MODULE._cursor_prefix_hash(path, cursor)

            rotated = [message("captured 0"), message("captured 1"), message("captured 2"), message("new after rotation")]
            path.write_text("".join(json.dumps(row) + "\n" for row in rotated), encoding="utf-8")
            recovered_fingerprints = []
            appended, new_cursor, _drops, _available = MODULE.read_incremental_chunk(
                path,
                "codex",
                cursor,
                max_messages=100,
                cursor_fingerprints=fingerprints,
                cursor_prefix_hash=prefix_hash,
                fingerprints_out=recovered_fingerprints,
            )
            self.assertEqual([item["content"] for item in appended], ["new after rotation"])
            self.assertEqual(new_cursor, path.stat().st_size)
            self.assertEqual(len(recovered_fingerprints), 4)

    def test_ambiguous_cursor_fingerprint_recovery_fails_closed(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            path = Path(temporary) / "rollout.jsonl"

            def message(text):
                return {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": text}],
                    },
                }

            prior_rows = [message("repeat 0"), message("repeat 1"), message("repeat 2")]
            ignored = {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "developer",
                    "content": [{"type": "input_text", "text": "x" * 3000}],
                },
            }
            path.write_text("".join(json.dumps(row) + "\n" for row in prior_rows + [ignored]), encoding="utf-8")
            fingerprints = []
            _messages, cursor, _drops, _available = MODULE.read_incremental_chunk(
                path, "codex", 0, max_messages=100, fingerprints_out=fingerprints
            )
            prefix_hash = MODULE._cursor_prefix_hash(path, cursor)
            duplicate_history = prior_rows + prior_rows
            path.write_text("".join(json.dumps(row) + "\n" for row in duplicate_history), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "cursor_identity_ambiguous"):
                MODULE.read_incremental_chunk(
                    path,
                    "codex",
                    cursor,
                    max_messages=100,
                    cursor_fingerprints=fingerprints,
                    cursor_prefix_hash=prefix_hash,
                )

    def test_off_hours_window(self):
        self.assertEqual(MODULE.window_seconds(datetime(2026, 9, 10, 4, 0, tzinfo=timezone.utc)), 0)
        self.assertGreater(MODULE.window_seconds(datetime(2026, 9, 9, 16, 0, tzinfo=timezone.utc)), 0)

    def test_reconcile_dry_run_clamps_limits_and_writes_no_state(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(Path(temporary) / "state")
            args = Namespace(
                dry_run=True, scan_root=Path(temporary), allowlist=None,
                since_date="2026-08-20", chunk_size=999, max_chunks=999,
                max_messages=99999, max_runtime=99999, idle_seconds=1,
                uat_chunks=3,
            )
            try:
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[Path(temporary)]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[]), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 0)
                report = json.loads(output.getvalue())
                self.assertEqual(report["limits"], {
                    "chunk_size": 100, "max_chunks": 25, "max_messages": 2500,
                    "max_runtime": 7200, "idle_seconds": 1800,
                })
                self.assertFalse((Path(temporary) / "state/reconcile-state.json").exists())
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_reconcile_dry_run_marks_legacy_cursor_unproven_without_writing_state(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            path = root / "legacy-rollout.jsonl"
            row = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "legacy cursor message"}]}}
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            old_mtime = time.time() - 3600
            os.utime(path, (old_mtime, old_mtime))
            state_dir = root / "state"
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(state_dir)
            try:
                state = MODULE.load_state("codex", "legacy-session")
                state["cursor"] = path.stat().st_size + 100
                MODULE.save_state(state)
                state_file = MODULE.state_path("codex", "legacy-session")
                before = state_file.read_bytes()
                source = {"path": path, "native_id": "legacy-session", "mtime": old_mtime}
                args = Namespace(
                    dry_run=True, scan_root=root, allowlist=None,
                    since_date="2026-08-20", chunk_size=100, max_chunks=25,
                    max_messages=2500, max_runtime=7200, idle_seconds=1800,
                    uat_chunks=0,
                )
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 0)
                report = json.loads(output.getvalue())
                self.assertEqual(report["inventory_before"]["identity_unproven_sessions"], 1)
                self.assertEqual(report["inventory_before"]["pending_sessions"], 0)
                self.assertEqual(report["inventory_before"]["identity_unproven"][0]["reason"], "cursor_identity_unproven")
                self.assertEqual(state_file.read_bytes(), before)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_cursor_migrates_from_unique_archive_sequence(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            path = root / "legacy-rollout.jsonl"
            archived = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Pending stable recovery content."}]}}
            appended = {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "New message after archived checkpoint."}]}}
            archived_line = json.dumps(archived) + "\n"
            path.write_text(archived_line + json.dumps(appended) + "\n", encoding="utf-8")
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                state = MODULE.load_state("codex", "legacy-migrate")
                state["cursor"] = path.stat().st_size + 100
                MODULE.save_state(state)
                client = ReconcileClient(message_count=0)
                migrated = MODULE._recover_legacy_cursor_from_archive(
                    client, state, path, persist_state=True
                )
                self.assertTrue(migrated)
                self.assertEqual(state["cursor"], len(archived_line.encode("utf-8")))
                self.assertTrue(state["cursor_fingerprints"])
                self.assertTrue(state["cursor_prefix_hash"])
                new_messages, _cursor, _drops, _available = MODULE.read_incremental_chunk(
                    path,
                    "codex",
                    state["cursor"],
                    max_messages=100,
                    cursor_fingerprints=state["cursor_fingerprints"],
                    cursor_prefix_hash=state["cursor_prefix_hash"],
                )
                self.assertEqual([item["content"] for item in new_messages], ["New message after archived checkpoint."])
                persisted = MODULE.load_state("codex", "legacy-migrate")
                self.assertEqual(persisted["cursor"], state["cursor"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_completed_single_archive_reuses_prefix_without_faking_commit(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            transcript = root / "rollout.jsonl"
            archived = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Pending stable recovery content."}]}}
            appended = {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "New message after archived checkpoint."}]}}
            first_line = json.dumps(archived) + "\n"
            transcript.write_text(first_line + json.dumps(appended) + "\n", encoding="utf-8")
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                state = MODULE.load_state("codex", "single-archive")
                archive_uri = f"viking://user/default/sessions/{state['ov_session_id']}/history/archive_001"
                original_commit = {"status": "completed", "task_id": "original-task", "archive_uri": archive_uri}
                state.update({"cursor": 1, "last_commit": original_commit, "last_archive_uri": archive_uri})
                MODULE.save_state(state)
                client = LegacyArchiveClient(archive_messages={"archive_001": [{"role": "user", "content": "Pending stable recovery content."}]})
                with patch.object(client, "get_session", return_value={"message_count": 0, "latest_archive_uri": archive_uri}), \
                     patch.object(client, "list_content", side_effect=lambda uri: [{"uri": archive_uri}] if uri.endswith("/history") else [{"uri": uri + "/messages.jsonl"}, {"uri": uri + "/memory_diff.json"}]):
                    identity = MODULE._recover_legacy_cursor_from_archive(
                        client, state, transcript, persist_state=False, apply_state=False, return_details=True
                    )
                self.assertTrue(identity["reused_completed_archive"])
                self.assertEqual(identity["cursor"], len(first_line.encode()))
                self.assertEqual(state["cursor"], 1)
                MODULE._finish_legacy_identity_success(state, identity)
                persisted = MODULE.load_state("codex", "single-archive")
                self.assertEqual(persisted["last_commit"], original_commit)
                self.assertIsNone(persisted["last_success_at"])
                self.assertTrue(persisted["last_acceptance"]["reused_completed_archive"])
                self.assertIsNone(MODULE._latest_state_success())
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_completed_archive_reuse_rejects_pending_nonprefix_and_ambiguous(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            transcript = root / "rollout.jsonl"
            row = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Pending stable recovery content."}]}}
            other = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Other prefix."}]}}
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                state = MODULE.load_state("codex", "guarded-archive")
                archive_uri = f"viking://user/default/sessions/{state['ov_session_id']}/history/archive_001"
                state.update({"cursor": 1, "last_commit": {"status": "completed", "archive_uri": archive_uri}, "last_archive_uri": archive_uri})
                MODULE.save_state(state)
                state_file = MODULE.state_path("codex", "guarded-archive")
                before = state_file.read_bytes()
                client = LegacyArchiveClient(archive_messages={"archive_001": [{"role": "user", "content": "Pending stable recovery content."}]})
                with patch.object(client, "get_session", return_value={"message_count": 0, "latest_archive_uri": archive_uri}), \
                     patch.object(client, "list_content", side_effect=lambda uri: [{"uri": archive_uri}] if uri.endswith("/history") else [{"uri": uri + "/messages.jsonl"}, {"uri": uri + "/memory_diff.json"}]):
                    transcript.write_text(json.dumps(row) + "\n", encoding="utf-8")
                    state["needs_commit"] = True
                    with self.assertRaisesRegex(RuntimeError, "archive_not_newer"):
                        MODULE._recover_legacy_cursor_from_archive(client, state, transcript)
                    state["needs_commit"] = False
                    transcript.write_text(json.dumps(other) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, "archive_not_newer"):
                        MODULE._recover_legacy_cursor_from_archive(client, state, transcript)
                    transcript.write_text((json.dumps(row) + "\n") * 2, encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, "archive_sequence_repeats"):
                        MODULE._recover_legacy_cursor_from_archive(client, state, transcript)
                self.assertEqual(state_file.read_bytes(), before)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_reconcile_apply_migrates_legacy_cursor_from_unique_archive_sequence(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            path = root / "legacy-rollout.jsonl"
            row = {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Pending stable recovery content."}],
                },
            }
            line = json.dumps(row) + "\n"
            path.write_text(line, encoding="utf-8")
            old_mtime = time.time() - 3600
            os.utime(path, (old_mtime, old_mtime))
            state_dir = root / "state"
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(state_dir)
            native_id = "legacy-apply-unique"
            try:
                state = MODULE.load_state("codex", native_id)
                state.update({"cursor": path.stat().st_size + 100, "needs_commit": False})
                MODULE.save_state(state)
                source = {
                    "path": path,
                    "native_id": native_id,
                    "mtime": old_mtime,
                    "project": project,
                    "cwd": str(project),
                }
                args = Namespace(
                    dry_run=False, scan_root=root, allowlist=None,
                    since_date="2026-08-20", chunk_size=100, max_chunks=25,
                    max_messages=2500, max_runtime=7200, idle_seconds=1800,
                    uat_chunks=0,
                )
                client = ReconcileClient(message_count=0)
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 0)
                report = json.loads(output.getvalue())
                persisted = MODULE.load_state("codex", native_id)
                self.assertEqual(report["mode"], "apply")
                self.assertEqual(report["status"], "completed")
                self.assertEqual(len(report["identity_recovered"]), 1)
                self.assertEqual(report["identity_recovered"][0]["session_hash"], MODULE._session_hash(native_id))
                self.assertEqual(report["inventory_before"]["pending_messages"], 0)
                self.assertEqual(report["inventory_after"]["pending_messages"], 0)
                self.assertEqual(persisted["cursor"], len(line.encode("utf-8")))
                self.assertTrue(persisted["cursor_fingerprints"])
                self.assertTrue(persisted["cursor_prefix_hash"])
                self.assertEqual(persisted["last_archive_uri"], client.archive_uris[-1])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_reconcile_apply_blocks_unproven_legacy_cursor_without_pending_or_state_write(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            path = root / "legacy-rollout.jsonl"
            row = {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Transcript content that is not archived."}],
                },
            }
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            old_mtime = time.time() - 3600
            os.utime(path, (old_mtime, old_mtime))
            state_dir = root / "state"
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(state_dir)
            native_id = "legacy-apply-unproven"
            try:
                state = MODULE.load_state("codex", native_id)
                state.update({"cursor": path.stat().st_size + 100, "needs_commit": False})
                MODULE.save_state(state)
                state_file = MODULE.state_path("codex", native_id)
                before = state_file.read_bytes()
                source = {
                    "path": path,
                    "native_id": native_id,
                    "mtime": old_mtime,
                    "project": project,
                    "cwd": str(project),
                }
                args = Namespace(
                    dry_run=False, scan_root=root, allowlist=None,
                    since_date="2026-08-20", chunk_size=100, max_chunks=25,
                    max_messages=2500, max_runtime=7200, idle_seconds=1800,
                    uat_chunks=1,
                )
                client = ReconcileClient(message_count=0)
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                report = json.loads(output.getvalue())
                self.assertEqual(report["status"], "completed_with_blocked")
                self.assertFalse(report["uat_passed"])
                self.assertEqual(report["uat_checkpoint"], "failed")
                self.assertEqual(len(report["blocked"]), 1)
                self.assertEqual(report["blocked"][0]["session_hash"], MODULE._session_hash(native_id))
                self.assertEqual(report["blocked"][0]["reason"], "cursor_identity_unproven:archive_sequence_not_found")
                self.assertNotIn(native_id, json.dumps(report))
                self.assertEqual(report["inventory_before"]["pending_messages"], 0)
                self.assertEqual(report["inventory_after"]["pending_messages"], 0)
                self.assertEqual(state_file.read_bytes(), before)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_without_pending_fingerprints_recovers_from_unique_newer_archive(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                path, project, native_id, source, args, client = self.legacy_fixture(root)
                state_file = MODULE.state_path("codex", native_id)
                idle = {
                    "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                    "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                }
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(MODULE, "_queue_snapshot", return_value=idle), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 0)
                report = json.loads(output.getvalue())
                persisted = MODULE.load_state("codex", native_id)
                self.assertEqual(client.commit_calls, 0)
                self.assertEqual(report["status"], "completed")
                self.assertEqual(len(report["recovered"]), 1)
                self.assertEqual(len(report["identity_recovered"]), 1)
                self.assertFalse(persisted["needs_commit"])
                self.assertEqual(persisted["pending_message_fingerprints"], [])
                self.assertIsNone(persisted["in_flight_archive_uri"])
                self.assertEqual(persisted["retry_count"], 0)
                self.assertIsNone(persisted["last_error"])
                acceptance = persisted["last_acceptance"]
                self.assertEqual(acceptance["identity_source"], "archive_to_transcript_sequence")
                self.assertTrue(acceptance["archive_sequence_unique"])
                self.assertTrue(acceptance["archive_newer_than_last_known"])
                self.assertTrue(acceptance["memory_reindex_verified"])
                self.assertEqual(acceptance["queue_work_after"], 0)
                self.assertTrue(acceptance["canonical_unchanged"])
                self.assertTrue(acceptance["source_unchanged"])
                self.assertEqual(persisted["cursor"], len(path.read_bytes()))
                second_client = LegacyArchiveClient()
                second_output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=second_client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(MODULE, "_queue_snapshot", return_value=idle), \
                     redirect_stdout(second_output):
                    self.assertEqual(MODULE.reconcile_command(args), 0)
                second_report = json.loads(second_output.getvalue())
                self.assertEqual(second_client.commit_calls, 0)
                self.assertEqual(second_report["identity_recovered"], [])
                self.assertEqual(second_report["recovered"], [])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_ambiguous_archive_fails_closed_without_state_write(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                repeated = {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "Pending stable recovery content."}],
                    },
                }
                _path, _project, native_id, _source, _args, client = self.legacy_fixture(
                    root, transcript_rows=[repeated, repeated]
                )
                state = MODULE.load_state("codex", native_id)
                state_file = MODULE.state_path("codex", native_id)
                before = state_file.read_bytes()
                with self.assertRaisesRegex(RuntimeError, "cursor_identity_ambiguous"):
                    MODULE._recover_legacy_cursor_from_archive(
                        client,
                        state,
                        _path,
                        apply_state=False,
                        return_details=True,
                    )
                self.assertEqual(state_file.read_bytes(), before)
                self.assertEqual(state["cursor"], _path.stat().st_size + 100)
                self.assertTrue(state["needs_commit"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_active_messages_fails_closed_without_recommit(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                _path, project, native_id, source, args, client = self.legacy_fixture(
                    root, client=LegacyArchiveClient(message_count=1)
                )
                state_file = MODULE.state_path("codex", native_id)
                before = state_file.read_bytes()
                idle = {
                    "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                    "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                }
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(MODULE, "_queue_snapshot", return_value=idle), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                report = json.loads(output.getvalue())
                self.assertEqual(client.commit_calls, 0)
                self.assertEqual(report["status"], "completed_with_blocked")
                self.assertEqual(report["blocked"][0]["reason"], "cursor_identity_unproven:session_active_messages_remaining")
                self.assertEqual(state_file.read_bytes(), before)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_missing_archive_files_fails_closed_without_state_write(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                _path, project, native_id, source, args, client = self.legacy_fixture(
                    root, client=LegacyArchiveClient(missing_files=True)
                )
                state_file = MODULE.state_path("codex", native_id)
                before = state_file.read_bytes()
                idle = {
                    "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                    "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                }
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(MODULE, "_queue_snapshot", return_value=idle), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                report = json.loads(output.getvalue())
                self.assertEqual(report["status"], "completed_with_blocked")
                self.assertIn("archive_files_missing", report["blocked"][0]["reason"])
                self.assertEqual(state_file.read_bytes(), before)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_failed_queue_acceptance_leaves_state_unchanged(self):
        idle = {
            "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
            "Embedding": {"errors": 0, "pending": 0, "processing": 0},
        }
        for after in (
            {
                "SessionCommit": {"errors": 1, "pending": 0, "processing": 0},
                "Embedding": {"errors": 0, "pending": 0, "processing": 0},
            },
            {
                "SessionCommit": {"errors": 0, "pending": 1, "processing": 0},
                "Embedding": {"errors": 0, "pending": 0, "processing": 0},
            },
        ):
            with self.subTest(after=after):
                with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
                    root = Path(temporary)
                    old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
                    try:
                        _path, project, native_id, source, args, client = self.legacy_fixture(root)
                        state_file = MODULE.state_path("codex", native_id)
                        before = json.loads(state_file.read_text())
                        output = StringIO()
                        with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                             patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                             patch.object(MODULE, "OVClient", return_value=client), \
                             patch.object(MODULE, "window_seconds", return_value=7200), \
                             patch.object(MODULE, "_queue_snapshot", side_effect=[idle, after]), \
                             redirect_stdout(output):
                            self.assertEqual(MODULE.reconcile_command(args), 2)
                        report = json.loads(output.getvalue())
                        self.assertEqual(client.commit_calls, 0)
                        self.assertTrue(report["failed"])
                        after_state = MODULE.load_state("codex", native_id)
                        self.assertTrue(after_state["needs_commit"])
                        self.assertEqual(after_state["cursor"], before["cursor"])
                        self.assertEqual(after_state["pending_message_fingerprints"], before["pending_message_fingerprints"])
                        self.assertEqual(after_state["in_flight_reindex_task_id"], "reindex-task-1")
                    finally:
                        if old is None:
                            os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                        else:
                            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_failed_reindex_leaves_state_unchanged(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                _path, project, native_id, source, args, client = self.legacy_fixture(
                    root, client=LegacyArchiveClient(reindex_result={"status": "failed"})
                )
                state_file = MODULE.state_path("codex", native_id)
                before = json.loads(state_file.read_text())
                idle = {
                    "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                    "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                }
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(MODULE, "_queue_snapshot", return_value=idle), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                report = json.loads(output.getvalue())
                self.assertIn("memory_reindex_failed", report["failed"][0]["reason"])
                after_state = MODULE.load_state("codex", native_id)
                self.assertTrue(after_state["needs_commit"])
                self.assertEqual(after_state["cursor"], before["cursor"])
                self.assertEqual(after_state["pending_message_fingerprints"], before["pending_message_fingerprints"])
                self.assertEqual(after_state["in_flight_reindex_task_id"], "reindex-task-1")
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_source_change_after_readback_fails_without_state_write(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                class MutatingClient(LegacyArchiveClient):
                    def __init__(self):
                        super().__init__()
                        self.transcript = None

                    def reindex_memories(self, *, wait_seconds=None, on_created=None):
                        assert self.transcript is not None
                        if on_created:
                            on_created({"status": "accepted", "task_id": "reindex-task-1", "mode": "vectors_only"})
                        with self.transcript.open("a", encoding="utf-8") as handle:
                            handle.write("\n")
                        return {"status": "completed"}

                client = MutatingClient()
                path, project, native_id, source, args, _ = self.legacy_fixture(
                    root, client=client
                )
                client.transcript = path
                state_file = MODULE.state_path("codex", native_id)
                before = json.loads(state_file.read_text())
                idle = {
                    "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                    "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                }
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(MODULE, "_queue_snapshot", return_value=idle), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                report = json.loads(output.getvalue())
                self.assertIn("source_transcript_changed_during_recovery", report["failed"][0]["reason"])
                after_state = MODULE.load_state("codex", native_id)
                self.assertTrue(after_state["needs_commit"])
                self.assertEqual(after_state["cursor"], before["cursor"])
                self.assertEqual(after_state["pending_message_fingerprints"], before["pending_message_fingerprints"])
                self.assertEqual(after_state["in_flight_reindex_task_id"], "reindex-task-1")
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_legacy_pending_canonical_change_after_readback_fails_without_state_write(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                _path, project, native_id, source, args, client = self.legacy_fixture(root)
                state_file = MODULE.state_path("codex", native_id)
                before = json.loads(state_file.read_text())
                idle = {
                    "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                    "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                }
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=client), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(MODULE, "_queue_snapshot", return_value=idle), \
                     patch.object(MODULE, "canonical_snapshot", side_effect=[{}, {"changed": (1, 1)}]), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                report = json.loads(output.getvalue())
                self.assertIn("canonical_files_changed_during_reconcile", report["failed"][0]["reason"])
                after_state = MODULE.load_state("codex", native_id)
                self.assertTrue(after_state["needs_commit"])
                self.assertEqual(after_state["cursor"], before["cursor"])
                self.assertEqual(after_state["pending_message_fingerprints"], before["pending_message_fingerprints"])
                self.assertEqual(after_state["in_flight_reindex_task_id"], "reindex-task-1")
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_active_session_is_excluded_from_pending_inventory(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            path = Path(temporary) / "rollout.jsonl"
            row = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "active session message"}]}}
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            item = {"path": path, "native_id": "active", "mtime": path.stat().st_mtime}
            inventory = MODULE.reconcile_inventory([item], 1800)
            self.assertEqual(inventory["active_sessions"], 1)
            self.assertEqual(inventory["pending_sessions"], 0)
            self.assertEqual(inventory["pending_messages"], 0)

    def test_404_recovers_from_latest_matching_archive_in_session_history(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = temporary
            try:
                state = MODULE.load_state("codex", "session-stale")
                pending = MODULE._message_fingerprint(
                    {"role": "user", "content": "Pending stable recovery content."},
                    include_timestamp=False,
                )
                state.update({
                    "needs_commit": True,
                    "in_flight_task_id": "missing",
                    "in_flight_archive_uri": "viking://user/default/sessions/x/history/archive_001",
                    "last_commit": {"task_id": "missing", "archive_uri": "viking://user/default/sessions/x/history/archive_001"},
                    "pending_message_fingerprints": [pending],
                })
                client = ReconcileClient(message_count=0)
                idle = {"SessionCommit": {"errors": 0, "pending": 0, "processing": 0}, "Embedding": {"errors": 0, "pending": 0, "processing": 0}}
                with patch.object(MODULE, "_queue_snapshot", return_value=idle):
                    result = MODULE.recover_pending_state(client, state, idle)
                self.assertEqual(result["status"], "recovered")
                self.assertEqual(client.commit_calls, 0)
                self.assertEqual(
                    result["acceptance"]["archive_uri"],
                    "viking://user/default/sessions/dm-codex-session-stale/history/archive_002",
                )
                self.assertEqual(result["acceptance"]["task_status"], "missing")
                self.assertFalse(MODULE.load_state("codex", "session-stale")["needs_commit"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_archive_message_fingerprints_accepts_openviking_parts(self):
        body = json.dumps({
            "id": "message-1",
            "role": "user",
            "parts": [{"type": "text", "text": "Pending stable recovery content."}],
            "created_at": "2026-09-10T00:00:00Z",
        }) + "\n"
        fingerprints = MODULE._archive_message_fingerprints(body)
        self.assertEqual(
            fingerprints,
            [MODULE._message_fingerprint(
                {"role": "user", "content": "Pending stable recovery content."},
                include_timestamp=False,
            )],
        )

    def test_missing_task_with_active_messages_recommits_once(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = temporary
            try:
                state = MODULE.load_state("codex", "session-active")
                state.update({"needs_commit": True, "in_flight_task_id": "missing", "in_flight_archive_uri": "viking://user/default/sessions/x/history/archive_001", "last_commit": {"task_id": "missing"}})
                client = ReconcileClient(message_count=2)
                idle = {"SessionCommit": {"errors": 0, "pending": 0, "processing": 0}, "Embedding": {"errors": 0, "pending": 0, "processing": 0}}
                with patch.object(MODULE, "_queue_snapshot", return_value=idle):
                    result = MODULE.recover_pending_state(client, state, idle)
                self.assertEqual(result["status"], "recovered")
                self.assertEqual(client.commit_calls, 1)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_replacement_task_metadata_is_persisted_before_wait_timeout(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = temporary
            try:
                state = MODULE.load_state("codex", "session-timeout")
                state.update({
                    "needs_commit": True,
                    "in_flight_task_id": "missing",
                    "in_flight_archive_uri": "viking://user/default/sessions/x/history/archive_001",
                    "last_commit": {"task_id": "missing"},
                })
                client = MODULE.OVClient()
                created = {
                    "status": "running",
                    "task_id": "replacement-task",
                    "archive_uri": "viking://user/default/sessions/x/history/archive_009",
                }
                with patch.object(
                    client,
                    "get_task",
                    side_effect=[
                        RuntimeError("OpenViking HTTP 404: missing"),
                        RuntimeError("simulated wait timeout"),
                    ],
                ), patch.object(client, "get_session", return_value={"message_count": 1}), patch.object(
                    client, "request", return_value=created
                ):
                    result = MODULE.recover_pending_state(client, state)
                persisted = MODULE.load_state("codex", "session-timeout")
                self.assertTrue(persisted["needs_commit"])
                self.assertEqual(persisted["in_flight_task_id"], "replacement-task")
                self.assertEqual(result["status"], "pending")
                self.assertEqual(
                    persisted["in_flight_archive_uri"],
                    "viking://user/default/sessions/x/history/archive_009",
                )
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_stale_running_task_is_accepted_only_via_matching_archive_evidence(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = temporary
            try:
                state = MODULE.load_state("codex", "session-running")
                pending = MODULE._message_fingerprint(
                    {"role": "user", "content": "Pending stable recovery content."},
                    include_timestamp=False,
                )
                state.update({
                    "needs_commit": True,
                    "in_flight_task_id": "task-running",
                    "in_flight_archive_uri": "viking://user/default/sessions/x/history/archive_001",
                    "in_flight_started_at_epoch": time.time() - MODULE.STALE_TASK_SECONDS - 5,
                    "last_commit": {"task_id": "task-running", "status": "running"},
                    "pending_message_fingerprints": [pending],
                })
                client = StaleRunningClient()
                idle = {"SessionCommit": {"errors": 0, "pending": 0, "processing": 0}, "Embedding": {"errors": 0, "pending": 0, "processing": 0}}
                with patch.object(MODULE, "_queue_snapshot", return_value=idle), patch.object(MODULE.time, "sleep"):
                    result = MODULE.recover_pending_state(client, state, idle)
                self.assertEqual(client.task_reads, 2)
                self.assertEqual(result["status"], "recovered")
                self.assertEqual(result["acceptance"]["task_status"], "running")
                self.assertEqual(
                    result["acceptance"]["archive_uri"],
                    "viking://user/default/sessions/dm-codex-session-running/history/archive_002",
                )
                persisted = MODULE.load_state("codex", "session-running")
                self.assertEqual(persisted["last_commit"]["status"], "running")
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_commit_acceptance_rejects_new_queue_error(self):
        client = ReconcileClient()
        state = {"ov_session_id": "x", "in_flight_archive_uri": "viking://user/default/sessions/x/history/archive_001"}
        before = {"SessionCommit": {"errors": 0}, "Embedding": {"errors": 0}}
        after = {"SessionCommit": {"errors": 1, "pending": 0, "processing": 0}, "Embedding": {"errors": 0, "pending": 0, "processing": 0}}
        with patch.object(MODULE, "_queue_snapshot", return_value=after):
            with self.assertRaisesRegex(RuntimeError, "queue_error_delta"):
                MODULE._commit_acceptance(client, state, {"status": "completed", "archive_uri": state["in_flight_archive_uri"]}, before, cursor_before=0, cursor_after=10, source_before=(1, 1), source_after=(1, 1))

    def test_get_retry_succeeds_after_transient_failure(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"result":{"status":"ok"}}'

        with patch.object(
            MODULE.urllib.request,
            "urlopen",
            side_effect=[urllib.error.URLError("temporary"), Response()],
        ) as urlopen, patch.object(MODULE.time, "sleep") as sleep:
            client = MODULE.OVClient(read_retry_backoff_seconds=0.01)
            self.assertEqual(client.health(), {"status": "ok"})
            self.assertEqual(urlopen.call_count, 2)
            self.assertEqual(sleep.call_count, 1)

    def test_get_retry_uses_bounded_per_attempt_timeout(self):
        with patch.object(
            MODULE.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("temporary"),
        ) as urlopen, patch.object(MODULE.time, "sleep"):
            with self.assertRaises(RuntimeError):
                MODULE.OVClient().health()
            self.assertEqual(urlopen.call_count, 3)
            self.assertTrue(
                all(
                    call.kwargs.get("timeout")
                    == MODULE.OV_READ_ATTEMPT_TIMEOUT_SECONDS
                    for call in urlopen.call_args_list
                )
            )

    def test_get_retry_does_not_retry_non_transient_http_statuses(self):
        for code in (400, 401, 403, 404):
            with self.subTest(code=code):
                error = urllib.error.HTTPError(
                    "http://127.0.0.1:1933/api/v1/tasks/missing",
                    code,
                    "failure",
                    {},
                    None,
                )
                with patch.object(
                    MODULE.urllib.request,
                    "urlopen",
                    side_effect=error,
                ) as urlopen:
                    with self.assertRaises(RuntimeError) as raised:
                        MODULE.OVClient().get_task("missing")
                self.assertEqual(urlopen.call_count, 1)
                self.assertIn("attempts=1", str(raised.exception))
                self.assertIn(f"final_cause=HTTP {code}", str(raised.exception))

    def test_get_retry_exhaustion_has_bounded_metadata_without_uri(self):
        with patch.object(
            MODULE.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("viking://secret-content"),
        ) as urlopen, patch.object(MODULE.time, "sleep"):
            with self.assertRaises(RuntimeError) as raised:
                MODULE.OVClient().request(
                    "GET",
                    "/api/v1/content/read?uri=viking%3A%2F%2Fsecret-content&raw=true",
                )
            message = str(raised.exception)
            self.assertIn("method=GET", message)
            self.assertIn("endpoint=/api/v1/content/read", message)
            self.assertIn("attempts=3", message)
            self.assertIn("elapsed_ms=", message)
            self.assertIn("final_cause=URLError", message)
            self.assertNotIn("viking://secret-content", message)
            self.assertEqual(urlopen.call_count, 3)

    def test_post_is_never_retried(self):
        with patch.object(
            MODULE.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("temporary"),
        ) as urlopen:
            with self.assertRaises(RuntimeError) as raised:
                MODULE.OVClient().request("POST", "/api/v1/sessions", {"session_id": "s"})
            self.assertIn("method=POST", str(raised.exception))
            self.assertIn("attempts=1", str(raised.exception))
            self.assertEqual(urlopen.call_count, 1)

    def test_async_reindex_persists_task_before_get_poll_and_completes(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = temporary
            try:
                state = MODULE.load_state("codex", "reindex-session")
                state["needs_commit"] = True
                MODULE.save_state(state)
                calls = []

                def request(method, path, payload=None):
                    calls.append((method, path, payload))
                    if method == "POST":
                        self.assertFalse(payload["wait"])
                        return {"status": "accepted", "task_id": "reindex-123", "mode": "vectors_only"}
                    persisted = MODULE.load_state("codex", "reindex-session")
                    self.assertEqual(persisted["in_flight_reindex_task_id"], "reindex-123")
                    return {
                        "status": "completed",
                        "task_id": "reindex-123",
                        "result": {"status": "completed", "mode": "vectors_only"},
                    }

                client = MODULE.OVClient()
                with patch.object(client, "request", side_effect=request):
                    result = client.reindex_memories(
                        on_created=lambda created: MODULE._record_reindex_created(state, created)
                    )
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["task_id"], "reindex-123")
                self.assertEqual([call[0] for call in calls], ["POST", "GET"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_known_reindex_task_is_resumed_without_duplicate_post(self):
        class ResumeClient:
            def __init__(self):
                self.waited = []
                self.submitted = 0

            def wait_reindex_task(self, task_id):
                self.waited.append(task_id)
                return {"status": "completed", "task_id": task_id, "mode": "vectors_only"}

            def reindex_memories(self, **_kwargs):
                self.submitted += 1
                raise AssertionError("must not submit a second reindex")

        client = ResumeClient()
        state = {"in_flight_reindex_task_id": "reindex-existing"}
        result = MODULE._ensure_memory_reindex(client, state, {})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(client.waited, ["reindex-existing"])
        self.assertEqual(client.submitted, 0)

    def test_known_reindex_timeout_preserves_identity_without_duplicate_post(self):
        class TimeoutClient:
            def __init__(self):
                self.submitted = 0

            def wait_reindex_task(self, task_id):
                raise RuntimeError(f"memory_reindex_task_timeout:{task_id}")

            def reindex_memories(self, **_kwargs):
                self.submitted += 1
                raise AssertionError("must not submit a second reindex")

        client = TimeoutClient()
        state = {"in_flight_reindex_task_id": "reindex-slow"}
        with self.assertRaisesRegex(RuntimeError, "memory_reindex_task_timeout"):
            MODULE._ensure_memory_reindex(client, state, {})
        self.assertEqual(state["in_flight_reindex_task_id"], "reindex-slow")
        self.assertEqual(client.submitted, 0)

    def test_read_only_preflight_classifies_ready_and_deferred_without_writes(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                sources = []
                for native_id in ("ready", "timeout"):
                    path = root / f"{native_id}.jsonl"
                    path.write_text("{}\n", encoding="utf-8")
                    mtime = time.time() - 3600
                    os.utime(path, (mtime, mtime))
                    state = MODULE.load_state("codex", native_id)
                    state.update({"needs_commit": True, "in_flight_task_id": "task-" + native_id})
                    MODULE.save_state(state)
                    sources.append({"path": path, "native_id": native_id, "mtime": mtime})

                class ReadOnlyClient:
                    def __init__(self):
                        self.mutations = 0

                    def get_session(self, session_id):
                        if session_id.endswith("timeout"):
                            raise RuntimeError(
                                "OpenViking request failed: method=GET endpoint=/api/v1/sessions/:session_id "
                                "attempts=3 elapsed_ms=1 final_cause=TimeoutError"
                            )
                        return {"message_count": 1}

                    def get_task(self, task_id):
                        raise RuntimeError(
                            "OpenViking request failed: method=GET endpoint=/api/v1/tasks/:task_id "
                            "attempts=3 elapsed_ms=1 final_cause=HTTP 404"
                        )

                    def commit(self, *_args, **_kwargs):
                        self.mutations += 1
                        raise AssertionError("preflight must not commit")

                    def add_messages(self, *_args, **_kwargs):
                        self.mutations += 1
                        raise AssertionError("preflight must not add messages")

                client = ReadOnlyClient()
                before = {
                    native_id: MODULE.state_path("codex", native_id).read_bytes()
                    for native_id in ("ready", "timeout")
                }
                result = MODULE.reconcile_preflight(client, sources, idle_seconds=1800)
                self.assertEqual(result["counts"]["ready"], 1)
                self.assertEqual(result["counts"]["deferred_timeout"], 1)
                self.assertEqual(result["_ready_native_ids"], ["ready"])
                self.assertEqual(client.mutations, 0)
                for native_id, snapshot in before.items():
                    self.assertEqual(MODULE.state_path("codex", native_id).read_bytes(), snapshot)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_hard_preflight_skips_recovery_and_capture_paths(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            (project / ".digital-me").mkdir(parents=True)
            (project / ".digital-me/session-memory.json").write_text(
                json.dumps({"enabled": True, "agents": {"codex": {"capture": True}}}),
                encoding="utf-8",
            )
            transcript = root / "hard.jsonl"
            transcript.write_text(
                json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "pending"}],
                    },
                })
                + "\n",
                encoding="utf-8",
            )
            old_mtime = time.time() - 3600
            os.utime(transcript, (old_mtime, old_mtime))
            source = {
                "path": transcript,
                "native_id": "hard-preflight",
                "mtime": old_mtime,
                "project": project,
                "cwd": str(project),
            }
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                state = MODULE.load_state("codex", "hard-preflight")
                state.update({"needs_commit": True, "in_flight_task_id": "hard-task"})
                MODULE.save_state(state)
                state_file = MODULE.state_path("codex", "hard-preflight")
                before = state_file.read_bytes()

                class HardFailureClient:
                    def get_session(self, _session_id):
                        raise RuntimeError("permanent OpenViking read failure")

                    def commit(self, *_args, **_kwargs):
                        raise AssertionError("hard preflight must not commit")

                    def add_messages(self, *_args, **_kwargs):
                        raise AssertionError("hard preflight must not add messages")

                args = Namespace(
                    dry_run=False,
                    scan_root=root,
                    allowlist=None,
                    since_date="2026-08-20",
                    chunk_size=100,
                    max_chunks=25,
                    max_messages=2500,
                    max_runtime=7200,
                    idle_seconds=1800,
                    uat_chunks=0,
                    uat_sessions=0,
                )
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", return_value=[project]), \
                     patch.object(MODULE, "reconcile_sources", return_value=[source]), \
                     patch.object(MODULE, "OVClient", return_value=HardFailureClient()), \
                     patch.object(MODULE, "window_seconds", return_value=7200), \
                     patch.object(
                         MODULE,
                         "_queue_snapshot",
                         return_value={
                             "SessionCommit": {"errors": 0, "pending": 0, "processing": 0},
                             "Embedding": {"errors": 0, "pending": 0, "processing": 0},
                         },
                     ), \
                     patch.object(MODULE, "capture_transcript", side_effect=AssertionError("capture must not run")) as capture, \
                     patch.object(MODULE, "recover_pending_state", side_effect=AssertionError("recovery must not run")) as recover, \
                     patch.object(MODULE, "save_state", side_effect=AssertionError("state must not be saved")) as save_state, \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                report = json.loads(output.getvalue())
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["preflight_hard_failure_count"], 1)
                self.assertTrue(report["hard_failures"])
                self.assertEqual(capture.call_count, 0)
                self.assertEqual(recover.call_count, 0)
                self.assertEqual(save_state.call_count, 0)
                self.assertEqual(state_file.read_bytes(), before)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_distinct_five_session_uat_processes_one_chunk_each(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                project, sources = self.uat_fixture(root, 5)
                client = UATClient()
                code, report = self.run_uat_command(root, project, sources, client)
                self.assertEqual(code, 0)
                self.assertTrue(report["uat_passed"])
                self.assertEqual(report["uat_distinct_session_count"], 5)
                self.assertEqual(len(report["uat_session_results"]), 5)
                self.assertTrue(all(item["result_type"] == "new_chunk" for item in report["uat_session_results"]))
                self.assertEqual(sorted(client.commit_calls), sorted("dm-codex-" + f"uat-{i}" for i in range(5)))
                self.assertEqual(len(client.commit_calls), len(set(client.commit_calls)))
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_timeout_is_deferred_without_state_mutation_while_ready_session_runs(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                project, sources = self.uat_fixture(root, 2)
                pending = MODULE.load_state("codex", "uat-0")
                pending.update({"needs_commit": True, "in_flight_task_id": "task-timeout"})
                MODULE.save_state(pending)
                state_file = MODULE.state_path("codex", "uat-0")
                before = state_file.read_bytes()
                client = UATClient(timeout_sessions={"dm-codex-uat-0"})
                code, report = self.run_uat_command(
                    root, project, sources, client, uat_sessions=1
                )
                self.assertEqual(code, 0)
                self.assertTrue(report["uat_passed"])
                self.assertEqual(report["preflight_deferred_timeout_count"], 1)
                self.assertEqual(report["uat_distinct_session_count"], 1)
                self.assertEqual(state_file.read_bytes(), before)
                self.assertEqual(client.commit_calls, ["dm-codex-uat-1"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_distinct_uat_passes_with_unrelated_preflight_blocker(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                project, sources = self.uat_fixture(root, 5)
                unrelated = MODULE.load_state("codex", "unrelated-blocked")
                unrelated.update({"needs_commit": True})
                MODULE.save_state(unrelated)
                code, report = self.run_uat_command(
                    root, project, sources, UATClient(), uat_sessions=5
                )
                self.assertEqual(code, 2)
                self.assertTrue(report["uat_passed"])
                self.assertEqual(report["uat_distinct_session_count"], 5)
                self.assertEqual(report["preflight_blocked_identity_count"], 1)
                self.assertEqual(len(report["blocked"]), 1)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_chunk_uat_passes_independently_of_unrelated_identity_blocker(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(Path(temporary) / "state")
            try:
                acceptance = {
                    "session_verified": True, "messages_verified": True,
                    "archive_verified": True, "memory_diff_verified": True,
                    "memory_reindex_verified": True, "memory_reindex_mode": "vectors_only",
                    "source_unchanged": True, "canonical_unchanged": True,
                    "cursor_before": 0, "cursor_after": 100,
                    "task_status": "completed",
                    "queue_error_delta": {"SessionCommit": 0, "Embedding": 0},
                    "queue_work_after": 0,
                }
                report = {
                    "processed": [
                        {"session_hash": f"good-{i}", "acceptance": dict(acceptance),
                         "result_type": "new_chunk", "recovery": False, "needs_commit": False}
                        for i in range(3)
                    ],
                    "blocked": [{"session_hash": "legacy-unrelated", "reason": "archive_sequence_not_found"}],
                    "failed": [], "uat_checkpoint": "pending",
                }
                inventory = {"pending_sessions": 1, "identity_unproven_sessions": 1, "latest_transcript_at": None}
                with redirect_stdout(StringIO()):
                    code = MODULE._finalize_reconcile_run(report, [], inventory, uat_chunks=3, uat_sessions=0)
                self.assertEqual(code, 2)
                self.assertTrue(report["uat_passed"])
                self.assertEqual(report["uat_checkpoint"], "passed")
                self.assertEqual(report["status"], "completed_with_blocked")
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_manual_uat_runs_outside_window_with_bounded_limits(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                project, sources = self.uat_fixture(root, 5)
                code, report = self.run_uat_command(
                    root,
                    project,
                    sources,
                    UATClient(),
                    uat_sessions=5,
                    manual_uat=True,
                    max_chunks=5,
                    max_messages=500,
                    max_runtime=1800,
                    window_seconds_value=0,
                )
                self.assertEqual(code, 0)
                self.assertTrue(report["manual_uat"])
                self.assertTrue(report["uat_passed"])
                self.assertEqual(
                    report["limits"]["max_chunks"], 5
                )
                self.assertEqual(report["limits"]["max_messages"], 500)
                self.assertEqual(report["limits"]["max_runtime"], 1800)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_manual_uat_invalid_limits_return_before_mutation(self):
        base = {
            "dry_run": False,
            "scan_root": Path("/tmp/manual-uat-test"),
            "allowlist": None,
            "since_date": "2026-08-20",
            "chunk_size": 100,
            "max_chunks": 5,
            "max_messages": 500,
            "max_runtime": 1800,
            "idle_seconds": 1800,
            "uat_chunks": 0,
            "uat_sessions": 5,
            "manual_uat": True,
        }
        cases = (
            ({"uat_sessions": 0}, "manual_uat_requires_uat_sessions"),
            ({"max_chunks": 6}, "manual_uat_max_chunks_exceeds_limit"),
            ({"max_messages": 501}, "manual_uat_max_messages_exceeds_limit"),
            ({"max_runtime": 3601}, "manual_uat_max_runtime_exceeds_limit"),
        )
        for overrides, reason in cases:
            with self.subTest(reason=reason):
                args = Namespace(**{**base, **overrides})
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", side_effect=AssertionError("read must not run")) as load_allowlist, \
                     patch.object(MODULE, "reconcile_sources", side_effect=AssertionError("scan must not run")) as reconcile_sources, \
                     patch.object(MODULE, "OVClient", side_effect=AssertionError("client must not run")) as ov_client, \
                     patch.object(MODULE, "save_state", side_effect=AssertionError("state must not save")) as save_state, \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 2)
                result = json.loads(output.getvalue())
                self.assertEqual(result, {"ok": False, "status": "invalid", "reason": reason})
                self.assertEqual(load_allowlist.call_count, 0)
                self.assertEqual(reconcile_sources.call_count, 0)
                self.assertEqual(ov_client.call_count, 0)
                self.assertEqual(save_state.call_count, 0)

    def test_nightly_daytime_apply_remains_deferred_without_manual_uat(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project, sources = self.uat_fixture(root, 5)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                args = Namespace(
                    dry_run=False,
                    scan_root=root,
                    allowlist=None,
                    since_date="2026-08-20",
                    chunk_size=100,
                    max_chunks=25,
                    max_messages=2500,
                    max_runtime=7200,
                    idle_seconds=1800,
                    uat_chunks=3,
                    uat_sessions=5,
                    manual_uat=False,
                )
                output = StringIO()
                with patch.object(MODULE, "load_allowlist", side_effect=AssertionError("scan must not run")) as load_allowlist, \
                     patch.object(MODULE, "OVClient", side_effect=AssertionError("client must not run")) as ov_client, \
                     patch.object(MODULE, "window_seconds", return_value=0), \
                     redirect_stdout(output):
                    self.assertEqual(MODULE.reconcile_command(args), 0)
                result = json.loads(output.getvalue())
                self.assertEqual(result["status"], "deferred")
                self.assertEqual(result["reason"], "outside_window_or_insufficient_time")
                self.assertEqual(load_allowlist.call_count, 0)
                self.assertEqual(ov_client.call_count, 0)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_distinct_uat_fails_when_sessions_are_incomplete_or_duplicate(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                project, sources = self.uat_fixture(root, 4)
                client = UATClient()
                code, report = self.run_uat_command(root, project, sources, client)
                self.assertEqual(code, 2)
                self.assertFalse(report["uat_passed"])
                self.assertEqual(report["uat_distinct_session_count"], 4)
                duplicate_root = root / "duplicate"
                duplicate_root.mkdir()
                duplicate_project, duplicate_base = self.uat_fixture(duplicate_root, 4)
                for index, duplicate in enumerate(duplicate_base):
                    duplicate["native_id"] = f"dup-{index}"
                duplicate_sources = duplicate_base + [dict(duplicate_base[0])]
                code, duplicate_report = self.run_uat_command(
                    duplicate_root, duplicate_project, duplicate_sources, UATClient()
                )
                self.assertEqual(code, 2)
                self.assertFalse(duplicate_report["uat_passed"])
                self.assertEqual(duplicate_report["uat_distinct_session_count"], 4)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_uat_acceptance_failure_stops_apply_immediately(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                project, sources = self.uat_fixture(root, 5)
                client = UATClient(fail_session="dm-codex-uat-0")
                code, report = self.run_uat_command(root, project, sources, client)
                self.assertEqual(code, 2)
                self.assertFalse(report["uat_passed"])
                self.assertTrue(report["failed"])
                self.assertEqual(report["failed"][0]["reason"], "commit_not_completed:failed")
                self.assertEqual(report["deferred"], [])
                self.assertEqual(client.commit_calls, ["dm-codex-uat-0"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_running_commit_timeout_defers_and_later_recovers_without_repost(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root / "state")
            try:
                project, sources = self.uat_fixture(root, 3)
                client = UATClient(running_commit_sessions={"dm-codex-uat-0"})
                code, report = self.run_uat_command(
                    root,
                    project,
                    sources,
                    client,
                    uat_sessions=3,
                    manual_uat=True,
                    max_chunks=2,
                    max_messages=200,
                    max_runtime=1800,
                )

                self.assertEqual(code, 2)
                self.assertEqual(report["status"], "completed")
                self.assertEqual(report["failed"], [])
                self.assertEqual(len(report["deferred"]), 1)
                self.assertEqual(report["deferred"][0]["reason"], "commit_task_pending")
                self.assertEqual(report["deferred"][0]["task_status"], "running")
                self.assertEqual(report["chunks_processed"], 1)
                self.assertEqual(len(report["processed"]), 1)
                self.assertEqual(client.commit_calls, ["dm-codex-uat-0", "dm-codex-uat-1"])

                pending = MODULE.load_state("codex", "uat-0")
                self.assertTrue(pending["needs_commit"])
                self.assertEqual(pending["in_flight_task_id"], "task-dm-codex-uat-0")
                self.assertEqual(pending["last_commit"]["status"], "running")
                self.assertIsNone(pending["last_error"])

                client.task_statuses["task-dm-codex-uat-0"] = "completed"
                recovery_code, recovery_report = self.run_uat_command(
                    root,
                    project,
                    sources,
                    client,
                    uat_sessions=1,
                    manual_uat=True,
                    max_chunks=1,
                    max_messages=100,
                    max_runtime=1800,
                )
                self.assertEqual(recovery_code, 0)
                self.assertTrue(recovery_report["uat_passed"])
                self.assertEqual(len(recovery_report["recovered"]), 1)
                recovered = MODULE.load_state("codex", "uat-0")
                self.assertFalse(recovered["needs_commit"])
                self.assertIsNone(recovered["in_flight_task_id"])
                self.assertEqual(client.commit_calls, ["dm-codex-uat-0", "dm-codex-uat-1"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_parser_keeps_nightly_uat_chunks_and_accepts_distinct_sessions(self):
        args = MODULE.build_parser().parse_args(["reconcile", "--uat-sessions", "5"])
        self.assertEqual(args.uat_sessions, 5)
        self.assertEqual(args.uat_chunks, 3)
        self.assertFalse(args.manual_uat)
        self.assertEqual(args.max_chunks, MODULE.DEFAULT_RECONCILE_CHUNKS)
        self.assertEqual(args.max_messages, MODULE.DEFAULT_RECONCILE_MESSAGES)
        self.assertEqual(args.max_runtime, MODULE.DEFAULT_RECONCILE_RUNTIME)
        manual = MODULE.build_parser().parse_args(
            ["reconcile", "--manual-uat", "--uat-sessions", "5"]
        )
        self.assertTrue(manual.manual_uat)
        self.assertEqual(manual._provided_reconcile_options, set())

    def test_verify_uat_readback_records_separate_receipt_without_rewriting_run(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            native_id = "uat-posthoc-1"
            session_hash = MODULE._session_hash(native_id)
            session_id = "dm-codex-" + native_id
            archive_uri = f"viking://user/default/sessions/{session_id}/history/archive_001"
            acceptance = {
                "session_verified": True, "messages_verified": True,
                "archive_verified": True, "memory_diff_verified": True,
                "memory_reindex_verified": True, "source_unchanged": True,
                "canonical_unchanged": True, "memory_reindex_mode": "vectors_only",
                "cursor_before": 10, "cursor_after": 20, "task_status": "completed",
                "task_id": "commit-1", "archive_uri": archive_uri,
                "memory_diff_uri": archive_uri + "/memory_diff.json",
                "archive_fingerprints": ["fingerprint-1"],
                "queue_error_delta": {"Embedding": 0, "SessionCommit": 0},
                "queue_work_after": 0,
            }
            report = {
                "completed_at": "2026-09-16T03:38:29+00:00",
                "uat_passed": False, "uat_target_sessions": 1,
                "uat_selected_sessions": [session_hash],
                "uat_session_results": [{
                    "session_hash": session_hash, "result_type": "new_chunk",
                    "recovery": False, "state_needs_commit": False,
                    "acceptance": acceptance,
                }],
                "failed": [], "blocked": [],
            }
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root)
            try:
                state_file = root / "reconcile-state.json"
                MODULE.atomic_json(state_file, {"last_run": report, "runs": [report], "uat_passed_at": None})
                state = MODULE.load_state("codex", native_id)
                state.update({
                    "cursor": 20, "needs_commit": False,
                    "last_commit": {"memory_reindex": {"task_id": "reindex-1", "mode": "vectors_only"}},
                })
                MODULE.save_state(state)

                class ReadOnlyClient:
                    def get_task(self, task_id):
                        return {"status": "completed", "result": {"mode": "vectors_only"}}

                    def __getattr__(self, name):
                        raise AssertionError(f"unexpected OV operation: {name}")

                archive = {"memory_diff_uri": archive_uri + "/memory_diff.json"}
                queues = {name: {"pending": 0, "processing": 0} for name in ("SessionCommit", "Embedding")}
                with patch.object(MODULE, "OVClient", return_value=ReadOnlyClient()), \
                     patch.object(MODULE, "_archive_acceptance", return_value=archive), \
                     patch.object(MODULE, "_queue_snapshot", return_value=queues), \
                     redirect_stdout(StringIO()):
                    before = state_file.read_bytes()
                    self.assertEqual(MODULE.verify_uat_command(Namespace(record=False)), 0)
                    self.assertEqual(state_file.read_bytes(), before)
                    self.assertEqual(MODULE.verify_uat_command(Namespace(record=True)), 0)
                saved = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertFalse(saved["last_run"]["uat_passed"])
                self.assertEqual(saved["runs"], [report])
                self.assertTrue(saved["uat_verification"]["passed"])
                self.assertEqual(saved["uat_verification"]["method"], "posthoc_readback")
                self.assertEqual(saved["uat_passed_at"], saved["uat_verification"]["verified_at"])
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_verify_uat_rejects_incomplete_original_acceptance_without_state_write(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            old = os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR")
            os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = str(root)
            try:
                report = {
                    "uat_target_sessions": 1, "uat_selected_sessions": ["hash-1"],
                    "uat_session_results": [{"session_hash": "hash-1", "acceptance": {}}],
                    "failed": [], "blocked": [],
                }
                state_file = root / "reconcile-state.json"
                MODULE.atomic_json(state_file, {"last_run": report, "uat_passed_at": None})
                before = state_file.read_bytes()
                with redirect_stdout(StringIO()):
                    self.assertEqual(MODULE.verify_uat_command(Namespace(record=True)), 2)
                self.assertEqual(state_file.read_bytes(), before)
            finally:
                if old is None:
                    os.environ.pop("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", None)
                else:
                    os.environ["DIGITAL_ME_SESSION_MEMORY_STATE_DIR"] = old

    def test_workbuddy_and_scratch_fail_closed(self):
        config = {
            "enabled": True,
            "agents": {
                "workbuddy": {"capture": False},
                "codex": {"capture": True},
            },
        }
        self.assertEqual(
            MODULE.bypass_reason(config, "workbuddy", "/project", "s"),
            "agent_capture_disabled",
        )
        self.assertEqual(
            MODULE.bypass_reason(config, "codex", "/private/tmp/scratch", "s"),
            "scratch_or_throwaway",
        )

    def test_history_identity_uses_native_timestamp_and_source_class(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            path = Path(temporary) / "rollout.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "timestamp": "2026-08-01T01:02:03Z",
                        "type": "session_meta",
                        "payload": {
                            "id": "session-1",
                            "cwd": "/project",
                            "source": {"subagent": {}},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            session_id, cwd, source_class, started_at = MODULE.history_identity(
                "codex", path
            )
            self.assertEqual(session_id, "session-1")
            self.assertEqual(cwd, "/project")
            self.assertEqual(source_class, "subagent")
            self.assertEqual(started_at.isoformat(), "2026-08-01T01:02:03+00:00")

    def test_explicit_allowlist_only_accepts_activated_projects(self):
        with tempfile.TemporaryDirectory(prefix="dm-test-") as temporary:
            root = Path(temporary)
            project = root / "project"
            config = project / ".digital-me/session-memory.json"
            config.parent.mkdir(parents=True)
            config.write_text("{}", encoding="utf-8")
            allowlist = root / "allowlist.json"
            allowlist.write_text(
                json.dumps({"projects": [str(project)]}), encoding="utf-8"
            )
            self.assertEqual(MODULE.load_allowlist(allowlist, root), [project.resolve()])

    def test_nested_project_matching_prefers_deepest_skr_project(self):
        root = Path("/Users/example/Documents/SKR")
        nested = root / "Example Recorder"
        projects = [root, nested]
        cwd = nested / "Sources" / "Feature"
        self.assertEqual(MODULE.match_project(cwd, projects), nested)


class HookCommandTest(unittest.TestCase):
    def setUp(self):
        # Keep generated temp names clear of the hook's scratch/tmp bypass tokens.
        temporary = tempfile.TemporaryDirectory(prefix="dm-hook-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        config = self.project / ".digital-me/session-memory.json"
        config.parent.mkdir(parents=True)
        config.write_text(
            json.dumps({
                "enabled": True,
                "agents": {
                    "codex": {"capture": True},
                    "claude": {"capture": True},
                    "workbuddy": {"capture": True},
                },
            }),
            encoding="utf-8",
        )
        self.state_dir = self.root / "state"
        environment_patch = patch.dict(
            os.environ,
            {
                "DIGITAL_ME_SESSION_MEMORY": "on",
                "DIGITAL_ME_SESSION_MEMORY_STATE_DIR": str(self.state_dir),
            },
        )
        environment_patch.start()
        self.addCleanup(environment_patch.stop)

    def invoke_hook(self, *, agent="codex", event="session-start", payload=None):
        input_payload = {
            "session_id": "session-1",
            "cwd": str(self.project),
        }
        input_payload.update(payload or {})
        output = StringIO()
        with patch.object(
            MODULE.sys, "stdin", StringIO(json.dumps(input_payload))
        ), redirect_stdout(output):
            exit_code = MODULE.hook_command(Namespace(agent=agent, event=event))
        return exit_code, output.getvalue()

    def audit_records(self):
        path = self.state_dir / "hook-audit.jsonl"
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line
        ]

    def test_codex_unactivated_bypass_has_empty_stdout(self):
        with patch.object(MODULE, "find_project", return_value=None):
            exit_code, stdout = self.invoke_hook(
                payload={"cwd": str(self.root / "unactivated")}
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "")
        self.assertEqual(self.audit_records()[0]["reason"], "not_activated")

    def test_codex_scratch_bypass_has_empty_stdout(self):
        exit_code, stdout = self.invoke_hook(
            payload={"cwd": str(self.project / "scratch")}
        )

        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "")
        record = self.audit_records()[0]
        self.assertEqual(record["status"], "bypassed")
        self.assertEqual(record["reason"], "scratch_or_throwaway")

    def test_codex_session_start_success_has_empty_stdout(self):
        result = {"recovered": [], "skipped_recent": [], "failed": []}
        with patch.object(MODULE, "OVClient", return_value=object()), patch.object(
            MODULE, "recover_orphans", return_value=result
        ):
            exit_code, stdout = self.invoke_hook()

        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "")
        self.assertEqual(self.audit_records()[0]["event"], "session-start")

    def test_codex_stop_without_transcript_has_empty_stdout(self):
        with patch.object(MODULE, "OVClient", return_value=object()):
            exit_code, stdout = self.invoke_hook(event="stop")

        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "")
        record = self.audit_records()[0]
        self.assertEqual(record["status"], "bypassed")
        self.assertEqual(record["reason"], "missing_transcript")

    def test_codex_capture_success_has_empty_stdout_and_is_audited(self):
        transcript = self.root / "transcript.jsonl"
        result = {"status": "captured", "accepted": 1, "added": 1}
        with patch.object(MODULE, "OVClient", return_value=object()), patch.object(
            MODULE,
            "history_identity",
            return_value=("source-id", str(self.project), "user", None),
        ), patch.object(MODULE, "capture_transcript", return_value=result):
            exit_code, stdout = self.invoke_hook(
                event="stop",
                payload={"transcript_path": str(transcript)},
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "")
        record = self.audit_records()[0]
        self.assertEqual(record["status"], "captured")
        self.assertTrue(record["entered_session_memory"])

    def test_codex_deferred_exception_has_empty_stdout_and_is_audited(self):
        with patch.object(MODULE, "OVClient", return_value=object()), patch.object(
            MODULE,
            "recover_orphans",
            side_effect=RuntimeError("private transcript detail"),
        ):
            exit_code, stdout = self.invoke_hook()

        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "")
        record = self.audit_records()[0]
        self.assertEqual(record["status"], "deferred")
        self.assertNotIn("error", record)

    def test_codex_audit_write_failure_is_nonblocking_and_silent(self):
        with patch.object(MODULE, "OVClient", return_value=object()), patch.object(
            MODULE, "recover_orphans", return_value={}
        ), patch.object(MODULE, "append_hook_audit", side_effect=OSError("read-only")):
            exit_code, stdout = self.invoke_hook()

        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "")

    def test_non_codex_hook_output_remains_compatible(self):
        with patch.object(MODULE, "find_project", return_value=None):
            exit_code, stdout = self.invoke_hook(
                agent="claude",
                payload={"cwd": str(self.root / "unactivated")},
            )
        self.assertEqual(exit_code, 0)
        self.assertEqual(
            stdout,
            json.dumps({
                "decision": "approve",
                "status": "bypassed",
                "reason": "not_activated",
            }) + "\n",
        )

        exit_code, stdout = self.invoke_hook(
            agent="claude",
            payload={"session_id": "scratch-session"},
        )
        self.assertEqual(exit_code, 0)
        self.assertEqual(
            stdout,
            json.dumps({
                "decision": "approve",
                "status": "bypassed",
                "reason": "scratch_or_throwaway",
            }) + "\n",
        )

        result = {"status": "ok", "detail": "已恢复"}
        with patch.object(MODULE, "OVClient", return_value=object()), patch.object(
            MODULE, "recover_orphans", return_value=result
        ):
            exit_code, stdout = self.invoke_hook(agent="claude")
        self.assertEqual(exit_code, 0)
        self.assertEqual(
            stdout,
            json.dumps(
                {**result, "decision": "approve"},
                ensure_ascii=False,
            ) + "\n",
        )

        with patch.object(MODULE, "OVClient", return_value=object()), patch.object(
            MODULE, "recover_orphans", return_value=result
        ):
            exit_code, stdout = self.invoke_hook(agent="workbuddy")
        self.assertEqual(exit_code, 0)
        self.assertEqual(
            stdout,
            json.dumps(
                {**result, "decision": "approve"},
                ensure_ascii=False,
            ) + "\n",
        )


if __name__ == "__main__":
    unittest.main()
