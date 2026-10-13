#!/usr/bin/env python3
import importlib.util
import json
import sys
import tempfile
import unittest
import contextlib
import io
import os
import time
from unittest import mock
from pathlib import Path


SCRIPT = Path(__file__).with_name("sync-digital-me-openviking.py")
SPEC = importlib.util.spec_from_file_location("sync_digital_me_openviking", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class SyncContractTest(unittest.TestCase):
    def asset(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False)
        handle.write("# 项目标题\n\n这是项目摘要。\n")
        handle.close()
        return MODULE.Asset(
            source=Path(handle.name),
            relative="context/projects/example-project.md",
            scope="workspace",
            uri=MODULE.target_uri("context/projects/example-project.md", "workspace"),
            sha256="abc",
            size=10,
            tags={"layer": "context-project", "confirmation": "confirmed", "sensitivity": "workspace", "lifecycle": "active", "default_recall": "true"},
            metadata_template_version=2,
        )

    def test_target_uri_uses_direct_project_markdown_file(self):
        self.assertEqual(MODULE.target_uri("context/projects/example-project.md", "workspace"), MODULE.V2_BASE + "/context/projects/example-project/context.md")
        self.assertTrue(MODULE.target_uri("context/distilled/runtime-brief.md", "workspace").endswith("/runtime-brief.md"))
        self.assertTrue(MODULE.target_uri("resources/docs/example.md", "workspace").endswith("/example.md"))

    def test_chinese_abstract_contract(self):
        text = MODULE.abstract_text(self.asset())
        for label in ("Digital Me 纳管的", "来源：", "确认状态：", "敏感性：", "主题：", "摘要："):
            self.assertIn(label, text)
        self.assertLessEqual(len(text), 600)

    def test_legacy_prefixes_are_removed_from_source_excerpt(self):
        asset = self.asset()
        asset.source.write_text("# Topics: Example\n\n- Status: ready\nSummary: done\nDigital Me managed asset\n", encoding="utf-8")
        text = MODULE.abstract_text(asset)
        for legacy in ("Digital Me managed", "Status:", "Topics:", "Summary:"):
            self.assertNotIn(legacy, text)

    def test_metadata_version_forces_update(self):
        asset = self.asset()
        previous = {"status": "active", "sha256": asset.sha256, "uri": asset.uri, "tags": asset.tags, "metadata_template_version": 1, "abstract_sha256": MODULE.abstract_sha256(asset)}
        actions = MODULE.plan_actions([asset], {"items": {asset.relative: previous}}, "all", [], False)
        self.assertEqual(actions[0]["action"], "update")

    def test_abstract_content_change_forces_update_without_version_bump(self):
        asset = self.asset()
        previous = MODULE.active_item(asset)
        previous["abstract_sha256"] = "stale-template-content"
        actions = MODULE.plan_actions([asset], {"items": {asset.relative: previous}}, "all", [], False)
        self.assertEqual(actions[0]["action"], "update")

    def test_hidden_l0_abstract_is_managed_separately(self):
        asset = self.asset()
        self.assertTrue(MODULE.l0_abstract_uri(asset).endswith("/.abstract.md"))
        self.assertNotEqual(MODULE.l0_abstract_uri(asset), MODULE.abstract_uri(asset))

    def test_metadata_wrappers_are_not_created(self):
        asset = self.asset()
        calls = []
        original_json = MODULE.run_ov_json
        original_ov = MODULE.run_ov
        try:
            MODULE.run_ov_json = lambda args, **kwargs: calls.append(args) or {"ok": True}
            MODULE.run_ov = lambda args, **kwargs: type("Result", (), {"returncode": 0})()
            MODULE.write_metadata(asset)
        finally:
            MODULE.run_ov_json = original_json
            MODULE.run_ov = original_ov
        self.assertEqual(calls, [])

    def test_project_uri_drift_contract(self):
        base = MODULE.V2_BASE + "/context/projects/"
        self.assertTrue(MODULE.is_project_uri_rename(base + "example.md", base + "example"))
        self.assertFalse(MODULE.is_project_uri_rename(base + "example.md", base + "other"))
        self.assertFalse(MODULE.is_project_uri_rename(MODULE.V2_BASE + "/context/runtime/example.md", base + "example"))

    def test_queue_status_parser_and_semantic_state(self):
        payload = {"result": {"components": {"queue": {"status": """
| Queue          | Pending | In Progress | Processed | Requeued | Errors | Total |
| Embedding      | 0       | 0           | 10        | 0        | 117    | 10    |
| Semantic       | 2       | 3           | 8         | 0        | 0      | 13    |
| Semantic-Nodes | 0       | 1           | 4         | 0        | 0      | 5     |
"""}}}}
        counters = MODULE.parse_queue_status(payload)
        self.assertEqual(counters["Semantic"]["pending"], 2)
        self.assertEqual(counters["Semantic-Nodes"]["in_progress"], 1)
        diagnostic = MODULE.semantic_diagnostic({"ok": True, "counters": {}}, {"ok": True, "counters": counters})
        self.assertEqual(diagnostic["semantic_status"], "processing")
        self.assertEqual(diagnostic["semantic_pending"], 6)
        self.assertEqual(diagnostic["semantic_new_errors"]["embedding_errors"], 0)

    def test_embedding_error_delta_is_scoped_to_this_run_baseline(self):
        before = {
            "Embedding": {"errors": 117},
            "Semantic": {"errors": 0},
            "Semantic-Nodes": {"errors": 0},
        }
        unchanged = {
            "Embedding": {"errors": 117},
            "Semantic": {"errors": 0},
            "Semantic-Nodes": {"errors": 0},
        }
        increased = {
            "Embedding": {"errors": 118},
            "Semantic": {"errors": 0},
            "Semantic-Nodes": {"errors": 0},
        }
        self.assertEqual(MODULE.queue_error_deltas(before, unchanged)["embedding_errors"], 0)
        self.assertEqual(MODULE.queue_error_deltas(before, increased)["embedding_errors"], 1)
        # A missing run baseline is unknown, not evidence of a new error.
        self.assertEqual(MODULE.queue_error_deltas({}, increased)["embedding_errors"], 0)

    def test_queue_gate_ignores_only_semantic_work_in_vectors_only_mode(self):
        counters = {
            "Embedding": {"pending": 1},
            "Semantic": {"pending": 2, "in_progress": 3},
            "Semantic-Nodes": {"pending": 4},
            "ExternalParse": {"pending": 5},
            "AddResource": {"pending": 6},
            "SessionCommit": {"pending": 7},
        }
        self.assertEqual(MODULE.queue_gate_work(counters, "vectors_only"), 19)
        self.assertEqual(MODULE.queue_gate_work(counters, "semantic_and_vectors"), 28)

    def test_queue_error_deltas_include_non_embedding_delivery_queues(self):
        before = {name: {"errors": 0} for name in MODULE.QUEUE_NAMES}
        after = {name: dict(values) for name, values in before.items()}
        after["ExternalParse"]["errors"] = 1
        after["SessionCommit"]["errors"] = 2

        deltas = MODULE.queue_error_deltas(before, after)

        self.assertEqual(deltas["externalparse_errors"], 1)
        self.assertEqual(deltas["sessioncommit_errors"], 2)

    def test_unrecovered_embedding_error_marks_semantic_run_failed(self):
        before = {
            "Embedding": {"pending": 0, "in_progress": 0, "errors": 117},
            "Semantic": {"pending": 0, "in_progress": 0, "errors": 0},
            "Semantic-Nodes": {"pending": 0, "in_progress": 0, "errors": 0},
        }
        after = {
            "Embedding": {"pending": 0, "in_progress": 0, "errors": 118},
            "Semantic": {"pending": 0, "in_progress": 0, "errors": 0},
            "Semantic-Nodes": {"pending": 0, "in_progress": 0, "errors": 0},
        }
        diagnostic = MODULE.semantic_diagnostic(
            {"ok": True, "counters": before},
            {"ok": True, "counters": after},
            target_results=[{"target_uri": "viking://resources/example.md", "recovered": False}],
        )
        self.assertEqual(diagnostic["semantic_status"], "failed")
        self.assertEqual(diagnostic["embedding_error_delta"], 1)
        self.assertTrue(diagnostic["embedding_unrecovered"])
        self.assertFalse(diagnostic["embedding_recovery_proven"])

    def test_embedding_recovery_requires_target_processing_and_final_readback(self):
        uri = "viking://resources/digital-me/v2/context/projects/example-project/context.md"
        action = {
            "uri": uri,
            "_write_payload": {
                "ok": True,
                "result": {"task_id": "task-1", "status": "completed", "uri": uri},
            },
        }
        before = {"Embedding": {"processed": 10, "requeued": 0}}
        after = {"Embedding": {"processed": 11, "requeued": 0}}

        without_queue_progress = MODULE.target_processing_evidence(
            action, before, before, final_target_verified=True
        )
        without_final_readback = MODULE.target_processing_evidence(
            action, before, after, final_target_verified=False
        )
        complete = MODULE.target_processing_evidence(
            action, before, after, final_target_verified=True
        )

        self.assertFalse(without_queue_progress["recovered"])
        self.assertFalse(without_final_readback["recovered"])
        self.assertTrue(complete["target_task"])
        self.assertTrue(complete["queue_progress"])
        self.assertTrue(complete["final_target_verified"])
        self.assertTrue(complete["recovered"])

    def test_global_queue_progress_without_target_scoped_evidence_fails_closed(self):
        uri = "viking://resources/digital-me/v2/context/projects/example-project/context.md"
        action = {
            "uri": uri,
            "_write_payload": {
                "ok": True,
                "result": {"status": "completed", "uri": uri},
            },
        }
        before = {"Embedding": {"processed": 10, "requeued": 0}}
        after = {"Embedding": {"processed": 11, "requeued": 0}}

        evidence = MODULE.target_processing_evidence(
            action, before, after, final_target_verified=True
        )

        self.assertTrue(evidence["queue_progress"])
        self.assertFalse(evidence["target_request_evidence"])
        self.assertFalse(evidence["recovered"])

    def test_queue_not_drained_marks_submitted_target_failed_for_retry(self):
        asset = self.asset()
        action = {
            "action": "add",
            "relative": asset.relative,
            "scope": asset.scope,
            "uri": asset.uri,
            "sha256": asset.sha256,
            "size": asset.size,
            "reason": None,
            "tags": asset.tags,
            "asset": asset,
        }
        state = {"items": {}}
        idle = {
            "Embedding": {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0},
            "Semantic": {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0},
            "Semantic-Nodes": {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0},
        }
        busy = {
            "Embedding": {"pending": 1, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0},
            "Semantic": {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0},
            "Semantic-Nodes": {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0},
        }

        def fake_run_ov(args, *_, **__):
            if args and args[0] == "stat":
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": "missing"})()
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with mock.patch.object(MODULE, "queue_snapshot", side_effect=[
            {"ok": True, "counters": idle},
            {"ok": True, "counters": busy},
            {"ok": True, "counters": busy},
        ]), \
             mock.patch.object(MODULE.time, "monotonic", side_effect=[0, 600, 600]), \
             mock.patch.object(MODULE, "run_ov", side_effect=fake_run_ov), \
             mock.patch.object(MODULE, "run_ov_json", return_value={"ok": True, "result": {}}), \
             mock.patch.object(MODULE, "ensure_asset_container"), \
             mock.patch.object(MODULE, "recover_metadata"), \
             mock.patch.object(MODULE, "save_state"):
            counts, errors = MODULE.apply_actions([action], state)

        item = state["items"][asset.relative]
        self.assertEqual(item["status"], "failed")
        self.assertTrue(item["needs_retry"])
        self.assertIn("queue_not_drained_needs_retry", item["reason"])
        self.assertEqual(counts["failed"], 1)
        self.assertTrue(any("queue_not_drained_needs_retry" in error for error in errors))

    def test_vectors_only_allows_semantic_backlog_but_requires_checksum_readback(self):
        asset = self.asset()
        action = {
            "action": "add",
            "relative": asset.relative,
            "scope": asset.scope,
            "uri": asset.uri,
            "sha256": asset.sha256,
            "size": asset.size,
            "reason": None,
            "tags": asset.tags,
            "asset": asset,
        }
        semantic_backlog = {
            name: {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0}
            for name in MODULE.QUEUE_NAMES
        }
        semantic_backlog["Semantic"]["pending"] = 2
        semantic_backlog["Semantic-Nodes"]["in_progress"] = 1

        def run_case(readback_matches):
            state = {"items": {}}

            def fake_run_ov(args, *_, **__):
                if args and args[0] == "stat":
                    return type("Result", (), {"returncode": 1, "stdout": "", "stderr": "missing"})()
                return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

            with mock.patch.object(MODULE, "PROCESSING_MODE", "vectors_only"), \
                 mock.patch.object(MODULE, "queue_snapshot", side_effect=[
                     {"ok": True, "counters": semantic_backlog},
                     {"ok": True, "counters": semantic_backlog},
                     {"ok": True, "counters": semantic_backlog},
                 ]), \
                 mock.patch.object(MODULE, "run_ov", side_effect=fake_run_ov), \
                 mock.patch.object(MODULE, "run_ov_json", return_value={"ok": True, "result": {"status": "completed"}}), \
                 mock.patch.object(MODULE, "ensure_asset_container"), \
                 mock.patch.object(MODULE, "recover_metadata"), \
                 mock.patch.object(MODULE, "remote_matches", return_value=readback_matches) as remote_matches, \
                 mock.patch.object(MODULE, "save_state"):
                counts, errors = MODULE.apply_actions([dict(action)], state)

            remote_matches.assert_called_once_with(asset)
            self.assertEqual(state["semantic_pending"], 3)
            self.assertEqual(state["queue_work_after"], 3)
            self.assertEqual(state["queue_gate_work_after"], 0)
            self.assertEqual(state["processing_mode"], "vectors_only")
            return state, counts, errors

        state, counts, errors = run_case(True)
        self.assertEqual(counts["add"], 1)
        self.assertEqual(counts["failed"], 0)
        self.assertEqual(state["items"][asset.relative]["status"], "active")
        self.assertEqual(errors, [])

        state, counts, errors = run_case(False)
        self.assertEqual(counts["add"], 0)
        self.assertEqual(counts["failed"], 1)
        self.assertIn("target_readback_checksum_mismatch_needs_retry", state["items"][asset.relative]["reason"])
        self.assertTrue(any("target_readback_checksum_mismatch_needs_retry" in error for error in errors))

    def test_semantic_and_vectors_still_requires_semantic_queue_drain(self):
        asset = self.asset()
        action = {
            "action": "add",
            "relative": asset.relative,
            "scope": asset.scope,
            "uri": asset.uri,
            "sha256": asset.sha256,
            "size": asset.size,
            "reason": None,
            "tags": asset.tags,
            "asset": asset,
        }
        semantic_backlog = {
            name: {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0}
            for name in MODULE.QUEUE_NAMES
        }
        semantic_backlog["Semantic"]["pending"] = 2
        state = {"items": {}}

        def fake_run_ov(args, *_, **__):
            if args and args[0] == "stat":
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": "missing"})()
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with mock.patch.object(MODULE, "PROCESSING_MODE", "semantic_and_vectors"), \
             mock.patch.object(MODULE, "queue_snapshot", side_effect=[
                 {"ok": True, "counters": semantic_backlog},
                 {"ok": True, "counters": semantic_backlog},
                 {"ok": True, "counters": semantic_backlog},
             ]), \
             mock.patch.object(MODULE, "run_ov", side_effect=fake_run_ov) as run_ov, \
             mock.patch.object(MODULE, "run_ov_json", return_value={"ok": True, "result": {"status": "completed"}}), \
             mock.patch.object(MODULE, "ensure_asset_container"), \
             mock.patch.object(MODULE, "recover_metadata"), \
             mock.patch.object(MODULE, "remote_matches") as remote_matches, \
             mock.patch.object(MODULE, "save_state"):
            counts, errors = MODULE.apply_actions([action], state)

        run_ov.assert_any_call(["wait", "--timeout", "600"], timeout=600.0, check=False)
        remote_matches.assert_not_called()
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(state["processing_mode"], "semantic_and_vectors")
        self.assertGreater(state["queue_gate_work_after"], 0)
        self.assertTrue(any("queue_not_drained_needs_retry" in error for error in errors))

    def test_each_batch_waits_with_shared_600_second_budget(self):
        base_asset = self.asset()
        assets = [base_asset]
        for index in (2, 3):
            relative = f"context/projects/example-project-{index}.md"
            assets.append(MODULE.Asset(
                source=base_asset.source,
                relative=relative,
                scope=base_asset.scope,
                uri=MODULE.target_uri(relative, base_asset.scope),
                sha256=base_asset.sha256,
                size=base_asset.size,
                tags=dict(base_asset.tags),
                metadata_template_version=base_asset.metadata_template_version,
            ))
        actions = [{
            "action": "add",
            "relative": asset.relative,
            "scope": asset.scope,
            "uri": asset.uri,
            "sha256": asset.sha256,
            "size": asset.size,
            "reason": None,
            "tags": asset.tags,
            "asset": asset,
        } for asset in assets]
        idle = {
            name: {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0}
            for name in MODULE.QUEUE_NAMES
        }
        queue_calls = []
        wait_calls = []
        clock = [0.0]

        def fake_run_ov(args, timeout=60, check=True):
            if args and args[0] == "wait":
                wait_calls.append((args, timeout))
                clock[0] += (450, 150)[len(wait_calls) - 1]
                return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            if args and args[0] == "stat":
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": "missing"})()
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        def fake_queue_snapshot():
            queue_calls.append(None)
            return {"ok": True, "counters": idle}

        state = {"items": {}}
        with mock.patch.object(MODULE, "BATCH_SIZE", 1), \
             mock.patch.object(MODULE, "PROCESSING_MODE", "semantic_and_vectors"), \
             mock.patch.object(MODULE, "queue_snapshot", side_effect=fake_queue_snapshot), \
             mock.patch.object(MODULE, "run_ov", side_effect=fake_run_ov), \
             mock.patch.object(MODULE, "run_ov_json", return_value={"ok": True, "result": {"status": "completed"}}), \
             mock.patch.object(MODULE, "ensure_asset_container"), \
             mock.patch.object(MODULE, "recover_metadata"), \
             mock.patch.object(MODULE, "remote_matches", return_value=True), \
             mock.patch.object(MODULE, "save_state"), \
             mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: clock[0]):
            counts, errors = MODULE.apply_actions(actions, state)

        self.assertEqual([args[-1] for args, _ in wait_calls], ["600", "150"])
        self.assertEqual([timeout for _, timeout in wait_calls], [600, 150])
        self.assertEqual(clock[0], MODULE.QUEUE_WAIT_BUDGET_SECONDS)
        self.assertEqual(MODULE._QUEUE_WAIT_BUDGET_REMAINING, 0)
        self.assertEqual(counts["add"], 2)
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(state["items"][assets[0].relative]["status"], "active")
        self.assertEqual(state["items"][assets[1].relative]["status"], "active")
        self.assertEqual(state["items"][assets[2].relative]["status"], "failed")
        self.assertTrue(any("queue_not_drained_needs_retry" in error for error in errors))
        self.assertEqual(len(queue_calls), 4)  # Initial, two post-wait snapshots, final.

    def test_posterior_queue_or_embedding_failure_revokes_success_bucket(self):
        def run_case(action_kind, failure_kind):
            asset = self.asset()
            action = {
                "action": action_kind,
                "relative": asset.relative,
                "scope": asset.scope,
                "uri": asset.uri,
                "sha256": asset.sha256,
                "size": asset.size,
                "reason": None,
                "tags": asset.tags,
                "asset": asset,
            }
            state = {"items": {}}
            idle = {
                name: {"pending": 0, "in_progress": 0, "processed": 0, "requeued": 0, "errors": 0}
                for name in MODULE.QUEUE_NAMES
            }
            idle["Embedding"].update({"processed": 10, "errors": 117})
            final = {name: dict(values) for name, values in idle.items()}
            if failure_kind == "queue":
                final["Embedding"]["pending"] = 1
            elif failure_kind == "embedding_error":
                final["Embedding"]["errors"] = 118
            else:
                final["ExternalParse"]["errors"] = 1

            def fake_run_ov(args, *_, **__):
                if args and args[0] == "stat":
                    return type("Result", (), {"returncode": 0 if action_kind == "update" else 1, "stdout": "", "stderr": ""})()
                return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

            remote_results = [False, True] if action_kind == "update" else [True]

            def fake_run_ov_json(args, *_, **__):
                if args and args[0] == "stat":
                    return {"ok": True, "result": {"isDir": False}}
                return {"ok": True, "result": {"status": "completed", "uri": asset.uri}}

            with mock.patch.object(MODULE, "queue_snapshot", side_effect=[
                {"ok": True, "counters": idle},
                {"ok": True, "counters": idle},
                {"ok": True, "counters": final},
            ]), \
                 mock.patch.object(MODULE, "run_ov", side_effect=fake_run_ov), \
                 mock.patch.object(MODULE, "run_ov_json", side_effect=fake_run_ov_json), \
                 mock.patch.object(MODULE, "ensure_asset_container"), \
                 mock.patch.object(MODULE, "recover_metadata"), \
                 mock.patch.object(MODULE, "remote_matches", side_effect=remote_results), \
                 mock.patch.object(MODULE, "save_state"):
                counts, errors = MODULE.apply_actions([action], state)

            self.assertEqual(counts[action_kind], 0)
            self.assertEqual(counts["failed"], 1)
            self.assertEqual(state["items"][asset.relative]["status"], "failed")
            expected_error = {
                "queue": "queue_not_drained_needs_retry",
                "embedding_error": "embedding_error_unrecovered_needs_retry",
                "other_queue_error": "queue_error_delta_needs_retry",
            }[failure_kind]
            self.assertTrue(any(expected_error in error for error in errors))

        for action_kind in ("add", "update"):
            for failure_kind in (
                "queue_not_drained_needs_retry",
                "embedding_error_unrecovered_needs_retry",
                "queue_error_delta_needs_retry",
            ):
                with self.subTest(action=action_kind, failure=failure_kind):
                    run_case(
                        action_kind,
                        "queue" if failure_kind == "queue_not_drained_needs_retry"
                        else "embedding_error" if failure_kind == "embedding_error_unrecovered_needs_retry"
                        else "other_queue_error",
                    )

    def test_manifest_contains_local_only_source_and_semantic_fields(self):
        import tempfile
        old = MODULE.MANIFEST_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                MODULE.MANIFEST_PATH = Path(directory) / "manifest-v3.json"
                state = {"items": {self.asset().relative: {"status": "active", "reason": None}}, "semantic_status": "processing", "semantic_pending": 3, "queue_counters_after": {"Semantic": {"pending": 3}}}
                MODULE.save_manifest(MODULE.load_policy(), state, [self.asset()])
                data = json.loads(MODULE.MANIFEST_PATH.read_text(encoding="utf-8"))
                self.assertEqual(data["semantic_status"], "processing")
                self.assertEqual(data["semantic_pending"], 3)
                self.assertTrue(data["items"][0]["source_path"].endswith(".md"))
                self.assertEqual(MODULE.MANIFEST_PATH.stat().st_mode & 0o777, 0o600)
        finally:
            MODULE.MANIFEST_PATH = old

    def test_plan_and_status_are_strictly_read_only(self):
        old_lock = MODULE.MIGRATION_LOCK
        old_state = MODULE.STATE_PATH
        old_manifest = MODULE.MANIFEST_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                MODULE.MIGRATION_LOCK = root / "no-lock"
                MODULE.STATE_PATH = root / "state-v3.json"
                MODULE.MANIFEST_PATH = root / "manifest-v3.json"
                MODULE.STATE_PATH.write_text(json.dumps({"version": 3, "items": {}}), encoding="utf-8")
                MODULE.MANIFEST_PATH.write_text("existing", encoding="utf-8")
                os.chmod(MODULE.STATE_PATH, 0o600); os.chmod(MODULE.MANIFEST_PATH, 0o600)
                state_mtime = MODULE.STATE_PATH.stat().st_mtime_ns
                manifest_mtime = MODULE.MANIFEST_PATH.stat().st_mtime_ns
                original_save = MODULE.save_manifest
                MODULE.save_manifest = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("read-only command wrote manifest"))
                try:
                    for command in ("plan", "status"):
                        argv = ["sync-digital-me-openviking.py", command, "--json"]
                        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(MODULE.main(), 0)
                finally:
                    MODULE.save_manifest = original_save
                self.assertEqual(MODULE.STATE_PATH.stat().st_mtime_ns, state_mtime)
                self.assertEqual(MODULE.MANIFEST_PATH.stat().st_mtime_ns, manifest_mtime)
                self.assertEqual(MODULE.MANIFEST_PATH.read_text(encoding="utf-8"), "existing")
        finally:
            MODULE.MIGRATION_LOCK = old_lock
            MODULE.STATE_PATH = old_state
            MODULE.MANIFEST_PATH = old_manifest

    def write_failure_alert(self, path, scope, mtime_ns):
        timestamp = MODULE.datetime.fromtimestamp(
            mtime_ns // 1_000_000_000, MODULE.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"time={timestamp}\nscope={scope}\nexit_code=1\nfailed\n",
            encoding="utf-8",
        )
        os.utime(path, ns=(mtime_ns, mtime_ns))

    def test_only_final_full_reconcile_clears_an_older_scoped_failure_alert(self):
        old_alert = MODULE.MANAGED_SYNC_ALERT_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                MODULE.MANAGED_SYNC_ALERT_PATH = Path(directory) / "last-failure.alert"
                started_at_ns = time.time_ns()
                self.write_failure_alert(
                    MODULE.MANAGED_SYNC_ALERT_PATH,
                    "workspace",
                    started_at_ns - 2_000_000_000,
                )

                cleared = MODULE.clear_resolved_managed_sync_alert(
                    command="reconcile",
                    scope="all",
                    paths=[],
                    errors=[],
                    started_at_ns=started_at_ns,
                )

                self.assertTrue(cleared)
                self.assertFalse(MODULE.MANAGED_SYNC_ALERT_PATH.exists())
                self.assertFalse(
                    MODULE.MANAGED_SYNC_ALERT_PATH.with_name(
                        MODULE.MANAGED_SYNC_ALERT_PATH.name + ".lock"
                    ).exists()
                )
        finally:
            MODULE.MANAGED_SYNC_ALERT_PATH = old_alert

    def test_incremental_partial_failed_and_newer_runs_preserve_failure_alert(self):
        old_alert = MODULE.MANAGED_SYNC_ALERT_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                MODULE.MANAGED_SYNC_ALERT_PATH = Path(directory) / "last-failure.alert"
                started_at_ns = time.time_ns()
                older = started_at_ns - 2_000_000_000
                cases = (
                    ("sync", "all", [], [] , older),
                    ("reconcile", "workspace", [], [], older),
                    ("reconcile", "all", ["context/projects"], [], older),
                    ("reconcile", "all", [], ["candidate detection failed"], older),
                    ("reconcile", "all", [], [], started_at_ns + 1_000_000),
                )
                for command, scope, paths, errors, alert_mtime_ns in cases:
                    with self.subTest(command=command, scope=scope, paths=paths, errors=errors):
                        self.write_failure_alert(
                            MODULE.MANAGED_SYNC_ALERT_PATH, "all", alert_mtime_ns
                        )
                        self.assertFalse(
                            MODULE.clear_resolved_managed_sync_alert(
                                command=command,
                                scope=scope,
                                paths=paths,
                                errors=errors,
                                started_at_ns=started_at_ns,
                            )
                        )
                        self.assertTrue(MODULE.MANAGED_SYNC_ALERT_PATH.is_file())
        finally:
            MODULE.MANAGED_SYNC_ALERT_PATH = old_alert

    def test_main_clears_only_after_final_full_reconcile_success(self):
        old_alert = MODULE.MANAGED_SYNC_ALERT_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                MODULE.MANAGED_SYNC_ALERT_PATH = root / "last-failure.alert"
                ov_bin = root / "ov"
                local_config = root / "ovcli.conf"
                ov_bin.touch()
                local_config.touch()
                for candidate_ok in (True, False):
                    with self.subTest(candidate_detection_ok=candidate_ok):
                        started_at_ns = time.time_ns()
                        self.write_failure_alert(
                            MODULE.MANAGED_SYNC_ALERT_PATH,
                            "workspace",
                            started_at_ns - 2_000_000_000,
                        )
                        with mock.patch.object(
                            MODULE, "MIGRATION_LOCK", root / "migration.lock"
                        ), mock.patch.object(MODULE, "STATE_PATH", root / "state.json"), \
                           mock.patch.object(MODULE, "OV_BIN", ov_bin), \
                           mock.patch.object(MODULE, "LOCAL_CONFIG", local_config), \
                           mock.patch.object(MODULE, "load_policy", return_value={}), \
                           mock.patch.object(MODULE, "load_state", return_value={"items": {}}), \
                           mock.patch.object(MODULE, "discover_assets", return_value=[]), \
                           mock.patch.object(MODULE, "run_ov", return_value=type("R", (), {"returncode": 0})()), \
                           mock.patch.object(MODULE, "apply_actions", return_value=({}, [])), \
                           mock.patch.object(MODULE, "save_manifest"), \
                           mock.patch.object(
                               MODULE,
                               "run_semantic_candidate_detection",
                               return_value={"ok": candidate_ok},
                           ), \
                           mock.patch.object(
                               sys, "argv", ["sync-digital-me-openviking.py", "reconcile", "--scope", "all", "--json"]
                           ), contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(MODULE.main(), 0 if candidate_ok else 1)
                        self.assertEqual(
                            MODULE.MANAGED_SYNC_ALERT_PATH.exists(), not candidate_ok
                        )
        finally:
            MODULE.MANAGED_SYNC_ALERT_PATH = old_alert


if __name__ == "__main__":
    unittest.main()
