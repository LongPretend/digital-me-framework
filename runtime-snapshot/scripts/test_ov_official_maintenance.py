"""Mock-only regression tests for the bounded OpenViking maintenance adapter."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("ov-official-maintenance.py")
SPEC = importlib.util.spec_from_file_location("ov_official_maintenance_test", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


@dataclass
class Asset:
    source: Path
    relative: str
    uri: str
    sha256: str
    tags: dict[str, str]
    scope: str = "workspace"
    blocked_reason: str | None = None


class Policy:
    def __init__(self, assets):
        self.assets = assets
        self.selected_scopes = []

    def load_policy(self):
        return {}

    def discover_assets(self, _policy):
        return self.assets

    def select_assets(self, assets, scope, _paths):
        self.selected_scopes.append(scope)
        return [asset for asset in assets if scope == "all" or asset.scope == scope]

    def active_item(self, asset):
        return {
            "scope": asset.scope,
            "uri": asset.uri,
            "content_uri": asset.uri,
            "sha256": asset.sha256,
            "status": "active",
            "reason": None,
            "needs_retry": False,
            "tags": asset.tags,
            "updated_at": "2026-10-24T00:00:00+00:00",
        }


class FakeRemote:
    def __init__(self):
        self.write_calls = []
        self.write_responses = []
        self.files = {}
        self.tasks = {}
        self.task_pages = {}
        self.task_page_calls = []
        self.task_reads = []
        self.resource_task_pages = {}
        self.directory_pages = {}
        self.optional_reads = []
        self.read_calls = []
        self.closed = False
        self.on_write = None

    def write(self, uri, content, **kwargs):
        self.write_calls.append((uri, content, kwargs))
        self.files[uri] = content
        if self.on_write:
            self.on_write()
        if self.write_responses:
            return self.write_responses.pop(0)
        return {"status": "completed", "vector_status": "complete"}

    def read_raw(self, uri):
        self.read_calls.append(uri)
        if uri not in self.files:
            raise RuntimeError("not_found")
        return self.files[uri]

    def get_task(self, task_id):
        self.task_reads.append(task_id)
        return self.tasks.get(task_id)

    def list_task_page(self, cursor, limit):
        self.task_page_calls.append((cursor, limit))
        return self.task_pages[cursor]

    def list_resource_tasks_page(self, session_id, cursor, limit):
        return self.resource_task_pages[(session_id, cursor)]

    def list_directory_page(self, uri, offset, limit):
        return self.directory_pages[(uri, offset)]

    def read_optional(self, uri):
        self.optional_reads.append(uri)
        value = self.optional_reads_map.get(uri) if hasattr(self, "optional_reads_map") else None
        if isinstance(value, BaseException):
            raise value
        return value

    def close(self):
        self.closed = True


class OfficialMaterialsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state_dir = self.root / "runtime"
        self.state_dir.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def asset(self, relative="context/distilled/example.md", content="# Current\n", scope="workspace"):
        source = self.root / "source" / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(content, encoding="utf-8")
        return Asset(
            source=source,
            relative=relative,
            uri=f"viking://user/default/resources/{relative}",
            sha256=hashlib.sha256(content.encode()).hexdigest(),
            tags={"layer": "context", "sensitivity": scope},
            scope=scope,
        )

    def save_compat(self, items, **extra):
        payload = {"schema_version": 3, "items": items, **extra}
        (self.state_dir / "materials-state.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        return payload

    def test_plan_and_sync_skip_compat_active_sha_in_default_all_scope(self):
        assets = [
            self.asset("context/a.md", "A"),
            self.asset("private/persona/b.md", "B", scope="private"),
        ]
        policy = Policy(assets)
        legacy_item = policy.active_item(assets[0])
        legacy_item["unowned_extension"] = {"keep": True}
        self.save_compat({assets[0].relative: legacy_item})
        plan = MODULE._plan_output(
            MODULE.default_state(), 10, state_dir=self.state_dir, policy_module=policy
        )
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["scope"], "all")
        self.assertEqual(plan["eligible_count"], 2)
        self.assertEqual(plan["unchanged_count"], 1)
        self.assertEqual(plan["planned_count"], 1)
        self.assertEqual(plan["planned"][0]["relative"], assets[1].relative)

        remote = FakeRemote()
        state = MODULE.default_state()
        result = MODULE.sync_materials(
            remote, state, max_items=10, policy_module=policy, state_dir=self.state_dir
        )
        self.assertEqual(policy.selected_scopes, ["all", "all"])
        self.assertEqual(len(remote.write_calls), 1)
        self.assertEqual(result["status"], "ok")
        compat = MODULE.load_material_compat_state(self.state_dir)
        self.assertEqual(compat["items"][assets[0].relative]["unowned_extension"], {"keep": True})
        self.assertEqual(compat["items"][assets[0].relative]["status"], "active")
        self.assertEqual(compat["items"][assets[1].relative]["status"], "active")
        self.assertTrue(compat.get("last_success_epoch"))

    def test_successful_write_updates_compat_item_and_preserves_unknown_fields(self):
        asset = self.asset(content="# New source\n")
        policy = Policy([asset])
        old = policy.active_item(asset)
        old.update({"sha256": "old-hash", "unowned": "keep-me"})
        self.save_compat({asset.relative: old}, unknown_root_field={"x": 1})
        remote = FakeRemote()
        before_write = []
        remote.on_write = lambda: before_write.append(
            json.loads((self.state_dir / "official-maintenance-state.json").read_text())
        )

        state = MODULE.default_state()
        result = MODULE.sync_materials(
            remote, state, max_items=10, policy_module=policy, state_dir=self.state_dir
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(state["materials"][asset.relative]["status"], "active")
        self.assertEqual(before_write[0]["materials"][asset.relative]["status"], "pending")
        self.assertNotIn("_state_dir", before_write[0])
        uri, content, kwargs = remote.write_calls[0]
        self.assertEqual((uri, content), (asset.uri, "# New source\n"))
        self.assertEqual(kwargs["mode"], "replace")
        self.assertTrue(kwargs["wait"])
        self.assertEqual(kwargs["options"]["processing_mode"], "vectors_only")
        compat = MODULE.load_material_compat_state(self.state_dir)
        updated = compat["items"][asset.relative]
        self.assertEqual(updated["sha256"], asset.sha256)
        self.assertEqual(updated["unowned"], "keep-me")
        self.assertEqual(compat["unknown_root_field"], {"x": 1})
        self.assertTrue(compat["index_version"])

    def test_pending_task_survives_restart_and_is_polled_without_resubmission(self):
        asset = self.asset(content="# Updated once\n")
        policy = Policy([asset])
        old = policy.active_item(asset)
        old["sha256"] = "previous"
        self.save_compat({asset.relative: old})
        remote = FakeRemote()
        remote.write_responses.append({"task_id": "vector-job", "status": "accepted"})
        remote.tasks["vector-job"] = {"task_id": "vector-job", "status": "processing"}
        first = MODULE.default_state()
        result = MODULE.sync_materials(
            remote, first, max_items=10, policy_module=policy, state_dir=self.state_dir
        )
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["pending"], 1)
        persisted = MODULE.load_state(self.state_dir)
        self.assertEqual(persisted["materials"][asset.relative]["task_id"], "vector-job")
        self.assertEqual(len(remote.write_calls), 1)

        remote.tasks["vector-job"] = {
            "task_id": "vector-job",
            "status": "completed",
            "result": {"vector_status": "complete"},
        }
        second = MODULE.load_state(self.state_dir)
        result = MODULE.sync_materials(
            remote, second, max_items=10, policy_module=policy, state_dir=self.state_dir
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(remote.write_calls), 1)
        self.assertEqual(second["materials"][asset.relative]["status"], "active")
        self.assertEqual(MODULE.load_material_compat_state(self.state_dir)["items"][asset.relative]["status"], "active")

    def test_missing_task_id_does_not_permanently_block_same_source_retry(self):
        asset = self.asset(content="# Retry\n")
        policy = Policy([asset])
        old = policy.active_item(asset)
        old["sha256"] = "previous"
        self.save_compat({asset.relative: old})
        remote = FakeRemote()
        remote.write_responses.extend([
            {"status": "accepted", "vector_status": "pending"},
            {"status": "completed", "vector_status": "complete"},
        ])
        state = MODULE.default_state()
        first = MODULE.sync_materials(
            remote, state, max_items=10, policy_module=policy, state_dir=self.state_dir
        )
        self.assertEqual(first["status"], "needs_review")
        self.assertEqual(state["materials"][asset.relative]["reason"], "vector_status_unverified")
        second = MODULE.sync_materials(
            remote, state, max_items=10, policy_module=policy, state_dir=self.state_dir
        )
        self.assertEqual(second["status"], "ok")
        self.assertEqual(len(remote.write_calls), 2)
        self.assertEqual(state["materials"][asset.relative]["status"], "active")

    def test_source_change_during_remote_write_prevents_active_mark(self):
        asset = self.asset(content="# Before\n")
        policy = Policy([asset])
        old = policy.active_item(asset)
        old["sha256"] = "previous"
        original_compat = self.save_compat({asset.relative: old})
        remote = FakeRemote()
        remote.on_write = lambda: asset.source.write_text("# Changed mid-write\n", encoding="utf-8")
        result = MODULE.sync_materials(
            remote, MODULE.default_state(), max_items=10, policy_module=policy, state_dir=self.state_dir
        )
        self.assertEqual(result["status"], "needs_review")
        current_compat = MODULE.load_material_compat_state(self.state_dir)
        self.assertEqual(current_compat["items"][asset.relative]["sha256"], "previous")
        self.assertNotIn("last_success", current_compat)


class TaskAndRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.temp.name) / "runtime"
        self.state_dir.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def task(self, task_id, status, **extra):
        return {"task_id": task_id, "status": status, **extra}

    def test_task_baseline_paginates_200_and_polls_known_active_terminal(self):
        remote = FakeRemote()
        remote.task_pages = {
            None: {
                "items": [self.task("top", "completed"), self.task("older-active", "processing")],
                "has_more": True,
                "next_cursor": "c1",
            },
            "c1": {"items": [self.task("older", "completed")], "has_more": False},
        }
        remote.tasks["older-active"] = self.task("older-active", "completed")
        state = MODULE.default_state()
        result = MODULE.sync_task_history(remote, state, max_items=1, state_dir=self.state_dir)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["pages"], 2)
        self.assertTrue(state["task_sync"]["baseline_complete"])
        self.assertEqual(state["task_sync"]["checkpoint_task_id"], "top")
        self.assertEqual(remote.task_page_calls, [(None, 200), ("c1", 200)])
        self.assertIn("older-active", remote.task_reads)
        self.assertEqual(state["tasks"]["older-active"]["status"], "completed")

    def test_incremental_task_scan_stops_at_prior_checkpoint(self):
        remote = FakeRemote()
        remote.task_pages = {
            None: {
                "items": [self.task("new-1", "completed"), self.task("new-2", "completed")],
                "has_more": True,
                "next_cursor": "c1",
            },
            "c1": {
                "items": [self.task("checkpoint", "completed"), self.task("older", "completed")],
                "has_more": True,
                "next_cursor": "c2",
            },
        }
        state = MODULE.default_state()
        state["task_sync"].update({"baseline_complete": True, "checkpoint_task_id": "checkpoint"})
        result = MODULE.sync_task_history(remote, state, max_items=1)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["processed"], 3)
        self.assertEqual(state["task_sync"]["checkpoint_task_id"], "new-1")
        self.assertNotIn("older", state["tasks"])
        self.assertEqual(remote.task_page_calls, [(None, 200), ("c1", 200)])

    def test_page_limit_persists_resume_cursor(self):
        remote = FakeRemote()
        remote.task_pages = {
            None: {"items": [self.task("a", "completed")], "has_more": True, "next_cursor": "resume"},
            "resume": {"items": [self.task("b", "completed")], "has_more": False},
        }
        state = MODULE.default_state()
        with patch.object(MODULE, "MAX_TASK_SCAN_PAGES", 1):
            first = MODULE.sync_task_history(remote, state, max_items=1, state_dir=self.state_dir)
        self.assertEqual(first["status"], "needs_review")
        self.assertEqual(state["task_sync"]["baseline_cursor"], "resume")
        persisted = MODULE.load_state(self.state_dir)
        with patch.object(MODULE, "MAX_TASK_SCAN_PAGES", 2):
            second = MODULE.sync_task_history(remote, persisted, max_items=1, state_dir=self.state_dir)
        self.assertEqual(second["status"], "ok")
        self.assertTrue(persisted["task_sync"]["baseline_complete"])
        self.assertEqual(remote.task_page_calls[-1], ("resume", 200))

    def test_all_known_active_tasks_are_polled(self):
        remote = FakeRemote()
        remote.task_pages = {None: {"items": [], "has_more": False}}
        state = MODULE.default_state()
        state["task_sync"].update({"baseline_complete": True, "checkpoint_task_id": "checkpoint"})
        for task_id in ("active-a", "active-b"):
            state["tasks"][task_id] = {
                "task_id": task_id,
                "status": "processing",
                "classification": "active",
                "first_seen_epoch": 1,
            }
            remote.tasks[task_id] = self.task(task_id, "completed")
        MODULE.sync_task_history(remote, state, max_items=1)
        self.assertEqual(set(remote.task_reads), {"active-a", "active-b"})

    def test_resolved_recovery_classification_survives_task_rescan(self):
        remote = FakeRemote()
        remote.task_pages = {None: {"items": [self.task("failed-source", "failed")], "has_more": False}}
        state = MODULE.default_state()
        state["task_sync"].update({"baseline_complete": True})
        state["recoveries"]["failed-source"] = {"task_id": "failed-source", "status": "completed"}
        MODULE.sync_task_history(remote, state, max_items=1)
        self.assertEqual(state["tasks"]["failed-source"]["status"], "failed")
        self.assertEqual(state["tasks"]["failed-source"]["classification"], "resolved_by_recovery")
        report = MODULE.status_report(state, self.state_dir)
        self.assertEqual(report["tasks"]["needs_review"], 0)
        self.assertEqual(report["tasks"]["resolved_by_recovery"], 1)

    def test_failure_signature_numeric_epoch_and_empty_evidence_are_strict(self):
        self.assertEqual(
            MODULE._failure_kind({"error": "Final response could not be parsed (failure_kind=parse_error)"}),
            "parse_error",
        )
        self.assertIsNone(MODULE._failure_kind({"error": "failure_kind=parse_error"}))
        self.assertEqual(MODULE._parse_epoch(1_800_000_000), 1_800_000_000)
        self.assertEqual(MODULE._parse_epoch(1_800_000_000_000), 1_800_000_000)
        self.assertTrue(MODULE._empty_completion_field({"completed_memory_steps": {}}, "completed_memory_steps"))
        self.assertFalse(MODULE._empty_completion_field({"completed_memory_steps": {"step": None}}, "completed_memory_steps"))
        self.assertFalse(MODULE._empty_completion_field({"completed_memory_steps": None}, "completed_memory_steps"))

    def test_preflight_accepts_real_archive_schema_and_qualifies_source_ids(self):
        task_id = "source-task-1"
        session_id = "session-42"
        archive_uri = f"viking://user/default/sessions/{session_id}/history/archive_010"
        messages = {"id": "msg-1", "role": "user", "created_at": "2026-10-24T00:00:00Z", "content": "hello"}
        remote = FakeRemote()
        remote.tasks[task_id] = {
            "task_id": task_id,
            "task_type": "session_commit",
            "status": "failed",
            "resource_id": session_id,
            "error": "Final response could not be parsed (failure_kind=parse_error)",
            "result": {"archive_uri": archive_uri},
        }
        remote.directory_pages[(f"viking://user/default/sessions/{session_id}/history/", 0)] = {
            "result": ["archive_010"], "has_more": False
        }
        remote.optional_reads_map = {
            f"{archive_uri}/.meta.json": json.dumps({
                "phase1": {"queue_message": {
                    "task_id": task_id,
                    "memory_policy": {"peer": {"enabled": False}},
                }}
            }),
            f"{archive_uri}/.failed.json": json.dumps({
                "stage": "memory_extraction", "completed_memory_steps": {}
            }),
            f"{archive_uri}/.done": None,
            f"{archive_uri}/memory_diff.json": None,
            f"{archive_uri}/messages.jsonl": json.dumps(messages),
        }
        plan = MODULE.preflight_recovery(remote, task_id)
        self.assertEqual(plan["status"], "ready", plan)
        self.assertEqual(len(plan["messages"]), 1)
        self.assertEqual(plan["source_message_ids"], ["session-42:archive_010:msg-1"])
        self.assertEqual(
            plan["messages"][0]["source_message_ids"], ["session-42:archive_010:msg-1"]
        )

    def test_preflight_rejects_nonempty_archive_completion_evidence(self):
        task_id = "source-task-2"
        session_id = "session-43"
        archive_uri = f"viking://user/default/sessions/{session_id}/history/archive_001"
        remote = FakeRemote()
        remote.tasks[task_id] = {
            "task_id": task_id, "task_type": "session_commit", "status": "failed",
            "resource_id": session_id,
            "error": "Could not parse (failure_kind=parse_error)",
        }
        remote.directory_pages[(f"viking://user/default/sessions/{session_id}/history/", 0)] = {
            "result": ["archive_001"], "has_more": False
        }
        remote.optional_reads_map = {
            f"{archive_uri}/.meta.json": json.dumps({
                "phase1": {"queue_message": {
                    "task_id": task_id, "memory_policy": {"peer": False}
                }},
                "completed_memory_steps": {"extract": True},
            }),
            f"{archive_uri}/.failed.json": json.dumps({
                "stage": "memory_extraction", "completed_memory_steps": {}
            }),
        }
        result = MODULE.preflight_recovery(remote, task_id)
        self.assertEqual(result["reason"], "archive_completion_evidence_present_or_missing")

    def test_completed_repair_allows_valid_nonempty_diff_and_resolves_source(self):
        source_id = "source-task-3"
        diff_uri = "viking://user/default/sessions/repair-session/history/archive_001/memory_diff.json"
        remote = FakeRemote()
        remote.tasks["repair-task"] = {
            "task_id": "repair-task",
            "status": "completed",
            "result": {"memory_diff_uri": diff_uri},
        }
        remote.optional_reads_map = {
            diff_uri: json.dumps({"operations": {"adds": [{"uri": "viking://user/default/memories/x"}], "updates": [], "deletes": []}})
        }
        state = MODULE.default_state()
        state["tasks"][source_id] = {
            "task_id": source_id, "status": "failed", "classification": "historical_needs_review"
        }
        state["recoveries"][source_id] = {
            "task_id": source_id, "status": "pending", "repair_task_id": "repair-task",
            "repair_session_id": "repair-session", "attempt_count": 1,
        }
        result = MODULE._poll_repair_task(remote, self.state_dir, state, source_id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(state["tasks"][source_id]["status"], "failed")
        self.assertEqual(state["tasks"][source_id]["classification"], "resolved_by_recovery")
        self.assertIn(diff_uri, remote.optional_reads)

    def test_completed_repair_rejects_malformed_memory_diff(self):
        source_id = "source-task-4"
        diff_uri = "viking://user/default/sessions/repair-session/history/archive_002/memory_diff.json"
        remote = FakeRemote()
        remote.tasks["repair-task"] = {
            "task_id": "repair-task", "status": "completed", "result": {"memory_diff_uri": diff_uri}
        }
        remote.optional_reads_map = {diff_uri: json.dumps({"operations": {"adds": [{"x": 1}], "updates": "bad", "deletes": []}})}
        state = MODULE.default_state()
        state["recoveries"][source_id] = {
            "task_id": source_id, "status": "pending", "repair_task_id": "repair-task",
            "repair_session_id": "repair-session", "attempt_count": 1,
        }
        result = MODULE._poll_repair_task(remote, self.state_dir, state, source_id)
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["reason"], "repair_memory_diff_unverified")

    def test_dry_run_recover_cli_uses_read_client_and_writes_no_local_state_or_alert(self):
        remote = FakeRemote()
        remote.tasks["source-task-5"] = None
        output = io.StringIO()
        argv = [
            "recover", "--task-id", "source-task-5", "--dry-run",
            "--state-dir", str(self.state_dir),
        ]
        with patch.object(MODULE, "OfficialClient", return_value=remote), contextlib.redirect_stdout(output):
            code = MODULE.main(argv)
        self.assertEqual(code, 1)
        self.assertTrue(remote.closed)
        self.assertEqual(remote.task_reads, ["source-task-5"])
        self.assertEqual(remote.write_calls, [])
        self.assertFalse((self.state_dir / "official-maintenance-state.json").exists())
        self.assertFalse((self.state_dir / "last-failure.alert").exists())
        self.assertEqual(json.loads(output.getvalue())["reason"], "source_task_not_found")

    def test_global_options_are_accepted_before_or_after_subcommand(self):
        before = MODULE.parse_args(["--dry-run", "--state-dir", str(self.state_dir), "tasks"])
        after = MODULE.parse_args(["tasks", "--dry-run", "--state-dir", str(self.state_dir)])
        self.assertTrue(before.dry_run)
        self.assertTrue(after.dry_run)
        self.assertEqual(before.state_dir, self.state_dir)
        self.assertEqual(after.state_dir, self.state_dir)


if __name__ == "__main__":
    unittest.main()
