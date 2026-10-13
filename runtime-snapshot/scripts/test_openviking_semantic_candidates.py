import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


SCRIPT = Path(__file__).with_name("openviking-semantic-candidates.py")
SPEC = importlib.util.spec_from_file_location("openviking_semantic_candidates_test_target", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
import sys

sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class SemanticCandidateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.policy = {
            "version": 1,
            "phase": "observe",
            "candidate_threshold": 7,
            "limits": {"observe": 0, "mvp": 2, "stable": 10},
            "auto_allowlist": [
                {"glob": "context/projects/*.md", "class": "project_context", "require_activated_project": True},
                {"path": "resources/docs/openviking-local-runtime-sop.md", "class": "stable_sop"},
            ],
            "confirmation_required": [
                {"glob": "private/persona/**", "reason": "persona"},
                {"glob": "skills/runtime/**", "reason": "runtime_skill"},
            ],
            "high_impact_terms": ["kpi", "target", "owner", "sop"],
            "excluded_path_parts": ["raw", "archive", "transcript", "receipt", "logs"],
            "recall_gap": {"lookback_days": 30, "low_selected_score": 0.45, "trigger_terms": ["gap", "ambiguity", "error"]},
        }
        self.old = {
            key: getattr(MODULE, key)
            for key in ("STATE_DIR", "STATE_PATH", "LEDGER_PATH", "AUDIT_PATH", "LOCK_PATH", "RECALL_DB")
        }
        MODULE.STATE_DIR = self.root
        MODULE.STATE_PATH = self.root / "state-v3.json"
        MODULE.LEDGER_PATH = self.root / "semantic-refresh-candidates.json"
        MODULE.AUDIT_PATH = self.root / "semantic-refresh-audit.jsonl"
        MODULE.LOCK_PATH = self.root / "semantic-refresh-candidates.lock"
        MODULE.RECALL_DB = self.root / "missing.sqlite3"
        self.old_discover_assets = MODULE.discover_assets
        self.assets = []

    def tearDown(self):
        for key, value in self.old.items():
            setattr(MODULE, key, value)
        MODULE.discover_assets = self.old_discover_assets
        self.temp.cleanup()

    def asset(self, relative="context/projects/example.md", text=None, default_recall="true"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            text = "# Example\n\nA stable project context.\n"
        path.write_text(text, encoding="utf-8")
        return SimpleNamespace(
            source=path,
            relative=relative,
            scope="workspace",
            uri="viking://resources/digital-me/v2/context/projects/example/context.md",
            sha256=MODULE.sha256_file(path),
            size=path.stat().st_size,
            tags={"default_recall": default_recall},
            blocked_reason=None,
        )

    def state_for(self, asset, previous_status=None, previous_sha256=None):
        return {
            "items": {
                asset.relative: {
                    "scope": "workspace",
                    "status": "active",
                    "uri": asset.uri,
                    "sha256": asset.sha256,
                    "updated_at": "2026-08-01T00:00:00+00:00",
                }
            },
            "last_sync_changes": [{
                "action": "add" if previous_status is None else "update",
                "relative": asset.relative,
                "uri": asset.uri,
                "sha256": asset.sha256,
                "previous_status": previous_status,
                "previous_sha256": previous_sha256,
            }],
        }

    def high_value_text(self):
        return "# Project Context\n" + ("## Operating detail\n" * 6) + ("- stable item\n" * 12) + ("detail " * 500)

    def test_path_classification_and_exclusions(self):
        project = self.asset()
        self.assertEqual(MODULE.classify_path(project.relative, self.policy, project)["risk"], "auto")
        sop = self.asset("resources/docs/openviking-local-runtime-sop.md", "# SOP\n\nStable runtime procedure\n")
        self.assertEqual(MODULE.classify_path(sop.relative, self.policy, sop)["risk"], "auto")
        persona = self.asset("private/persona/current.md", "# Persona\n\nStable preference\n")
        self.assertEqual(MODULE.classify_path(persona.relative, self.policy, persona)["risk"], "confirmation_required")
        excluded = self.asset("resources/raw/meeting.md", "# Raw\n")
        self.assertFalse(MODULE.classify_path(excluded.relative, self.policy, excluded)["eligible"])

    def test_score_threshold_is_bounded(self):
        asset = self.asset(text=self.high_value_text())
        breakdown = MODULE.score_asset(
            asset,
            trigger="retrieval_gap",
            usage_count=5,
            gap_count=2,
            policy=self.policy,
            now=datetime(2026, 8, 31, tzinfo=timezone.utc),
        )
        self.assertTrue(all(0 <= value <= 2 for value in breakdown.values()))
        self.assertGreaterEqual(sum(breakdown.values()), 7)
        low = MODULE.score_asset(asset, trigger="new_high_value", policy=self.policy, now=datetime(2026, 8, 31, tzinfo=timezone.utc))
        self.assertLess(sum(low.values()), 7)

    def test_same_checksum_is_deduplicated(self):
        asset = self.asset(text=self.high_value_text())
        MODULE.discover_assets = lambda: [asset]
        state = self.state_for(asset)
        ledger = MODULE.default_ledger(self.policy)
        with mock.patch.object(MODULE, "_audit_usage_and_gaps", return_value=({asset.uri: 5}, {})):
            first = MODULE.detect_candidates(self.policy, state, ledger, now=datetime(2026, 8, 31, tzinfo=timezone.utc))
            second = MODULE.detect_candidates(self.policy, state, ledger, now=datetime(2026, 8, 31, 0, 1, tzinfo=timezone.utc))
        self.assertEqual(first["created"], 1)
        self.assertEqual(second["deduplicated"], 1)
        self.assertEqual(len(ledger["candidates"]), 1)

    def test_nightly_official_reindex_discovers_unchanged_managed_asset_once(self):
        asset = self.asset("resources/docs/guide.md", "# Guide\n\nRoutine guidance.\n")
        MODULE.discover_assets = lambda: [asset]
        state = self.state_for(asset)
        state["last_sync_changes"] = []
        policy = {**self.policy, "nightly_official_reindex": True, "candidate_threshold": 0,
                  "auto_allowlist": [{"glob": "resources/docs/**", "class": "managed_resource"}]}
        ledger = MODULE.default_ledger(policy)
        with mock.patch.object(MODULE, "_audit_usage_and_gaps", return_value=({}, {})):
            first = MODULE.detect_candidates(policy, state, ledger)
            second = MODULE.detect_candidates(policy, state, ledger)
        self.assertEqual(first["created"], 1)
        self.assertEqual(second["deduplicated"], 1)
        self.assertEqual(ledger["candidates"][0]["risk"], "auto")

    def test_nightly_official_reindex_keeps_sensitive_approval(self):
        asset = self.asset("private/persona/current.md", "# Persona\n\nPrivate preference.\n")
        MODULE.discover_assets = lambda: [asset]
        state = self.state_for(asset)
        state["last_sync_changes"] = []
        policy = {**self.policy, "nightly_official_reindex": True, "candidate_threshold": 0}
        ledger = MODULE.default_ledger(policy)
        with mock.patch.object(MODULE, "_audit_usage_and_gaps", return_value=({}, {})):
            MODULE.detect_candidates(policy, state, ledger)
        self.assertEqual(ledger["candidates"][0]["risk"], "confirmation_required")
        with mock.patch.dict(os.environ, {"DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH": "1", "DIGITAL_ME_OV_SEMANTIC_PHASE": "stable"}):
            selected, _ = MODULE._select_for_execution(ledger, {**policy, "phase": "stable"}, state)
        self.assertEqual(selected, [])

    def test_sensitive_asset_never_auto_executes_without_approval(self):
        asset = self.asset("private/persona/current.md", self.high_value_text())
        MODULE.discover_assets = lambda: [asset]
        state = self.state_for(asset)
        ledger = MODULE.default_ledger(self.policy)
        with mock.patch.object(MODULE, "_audit_usage_and_gaps", return_value=({asset.uri: 5}, {asset.uri: {"count": 2}})):
            result = MODULE.detect_candidates(self.policy, state, ledger, now=datetime(2026, 8, 31, tzinfo=timezone.utc))
        self.assertEqual(result["created"], 1)
        candidate = ledger["candidates"][0]
        self.assertEqual(candidate["risk"], "confirmation_required")
        os.environ["DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH"] = "1"
        os.environ["DIGITAL_ME_OV_SEMANTIC_PHASE"] = "mvp"
        try:
            selected, reason = MODULE._select_for_execution(ledger, {**self.policy, "phase": "mvp"}, state)
        finally:
            os.environ.pop("DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH", None)
            os.environ.pop("DIGITAL_ME_OV_SEMANTIC_PHASE", None)
        self.assertEqual(reason, "ready")
        self.assertEqual(selected, [])

    def test_explicit_pending_retry_precedes_score_ordered_backlog(self):
        asset = self.asset(text=self.high_value_text())
        retry = {
            "candidate_id": "retry-me",
            "uri": asset.uri,
            "canonical_path": asset.relative,
            "source_sha256": asset.sha256,
            "trigger": "retrieval_gap",
            "score": 3,
            "risk": "auto",
            "status": "failed",
            "policy_version": 1,
            "approved_at": None,
        }
        ledger = {"schema_version": 1, "policy_version": 1, "candidates": [retry]}
        state = self.state_for(asset)
        assets, uri_map = MODULE._unique_asset_map([asset])
        retried = MODULE.retry_failed_candidate(
            retry, self.policy, ledger, state, assets, uri_map, "runtime repaired"
        )
        self.assertEqual(retried["status"], "pending")
        self.assertTrue(retried.get("retry_at"))

        ordinary_high = {
            "candidate_id": "ordinary-high",
            "score": 9,
            "detected_at": "2026-08-01T00:00:00+00:00",
            "risk": "auto",
            "status": "pending",
        }
        ordinary_next = {
            "candidate_id": "ordinary-next",
            "score": 8,
            "detected_at": "2026-08-02T00:00:00+00:00",
            "risk": "auto",
            "status": "pending",
        }
        blocked_pending = {
            "candidate_id": "sensitive-pending",
            "score": 100,
            "risk": "confirmation_required",
            "status": "pending",
            "retry_at": "2026-08-03T00:00:00+00:00",
        }
        ledger["candidates"].extend([ordinary_high, ordinary_next, blocked_pending])
        policy = {**self.policy, "phase": "mvp", "limits": {**self.policy["limits"], "mvp": 3}}
        with mock.patch.dict(os.environ, {
            "DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH": "1",
            "DIGITAL_ME_OV_SEMANTIC_PHASE": "mvp",
        }):
            selected, reason = MODULE._select_for_execution(ledger, policy, state, limit=3)

        self.assertEqual(reason, "ready")
        self.assertEqual(
            [candidate["candidate_id"] for candidate in selected],
            ["retry-me", "ordinary-high", "ordinary-next"],
        )

    def test_source_drift_expires_pending_candidate(self):
        asset = self.asset(text=self.high_value_text())
        MODULE.discover_assets = lambda: [asset]
        candidate = {
            "candidate_id": "candidate",
            "uri": asset.uri,
            "canonical_path": asset.relative,
            "source_sha256": asset.sha256,
            "status": "pending",
            "policy_version": 1,
        }
        asset.source.write_text(asset.source.read_text(encoding="utf-8") + " drift\n", encoding="utf-8")
        state = {"items": {asset.relative: {"status": "active", "uri": asset.uri, "sha256": MODULE.sha256_file(asset.source)}}}
        ledger = {"schema_version": 1, "policy_version": 1, "candidates": [candidate]}
        result = MODULE.detect_candidates(self.policy, state, ledger, now=datetime(2026, 8, 31, tzinfo=timezone.utc))
        self.assertEqual(result["expired"], 1)
        self.assertEqual(candidate["status"], "expired")
        self.assertEqual(candidate["expired_reason"], "source_checksum_drift")

    def test_unrelated_failed_managed_item_does_not_block_valid_target(self):
        target = self.asset()
        unrelated = self.asset("resources/docs/unrelated.md", "# Unrelated\n\nStable.\n")
        unrelated.uri = target.uri + "/unrelated"
        candidate = {
            "candidate_id": "target",
            "uri": target.uri,
            "canonical_path": target.relative,
            "source_sha256": target.sha256,
            "status": "pending",
            "policy_version": 1,
            "risk": "auto",
        }
        state = self.state_for(target)
        state["items"][unrelated.relative] = {
            "scope": "workspace",
            "status": "failed",
            "uri": unrelated.uri,
            "sha256": unrelated.sha256,
        }
        assets, uri_map = MODULE._unique_asset_map([target, unrelated])

        valid, reason, _ = MODULE._validate_candidate(candidate, self.policy, state, assets, uri_map)

        self.assertTrue(valid)
        self.assertEqual(reason, "ok")

    def test_failed_target_managed_item_blocks_candidate(self):
        asset = self.asset()
        candidate = {
            "candidate_id": "target",
            "uri": asset.uri,
            "canonical_path": asset.relative,
            "source_sha256": asset.sha256,
            "status": "pending",
            "policy_version": 1,
            "risk": "auto",
        }
        state = self.state_for(asset)
        state["items"][asset.relative]["status"] = "failed"
        assets, uri_map = MODULE._unique_asset_map([asset])

        valid, reason, _ = MODULE._validate_candidate(candidate, self.policy, state, assets, uri_map)

        self.assertFalse(valid)
        self.assertEqual(reason, "managed_state_not_active")

    def test_managed_preflight_uses_exact_workspace_paths_and_readback(self):
        asset = self.asset()
        initial = {"items": {asset.relative: {
            "scope": "workspace",
            "status": "failed",
            "uri": asset.uri,
            "sha256": asset.sha256,
        }}}
        recovered = {"items": {asset.relative: {
            "scope": "workspace",
            "status": "active",
            "uri": asset.uri,
            "sha256": asset.sha256,
        }}}
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(returncode=0, stdout='{"counts":{"update":1},"errors":[]}', stderr="")

        result = MODULE.preflight_managed_state(
            state=initial,
            assets=[asset],
            runner=runner,
            state_reader=lambda: recovered,
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["recovered_paths"], [asset.relative])
        command, kwargs = calls[0]
        self.assertEqual(command[command.index("--scope") + 1], "workspace")
        self.assertEqual(command[command.index("--paths") + 1], asset.relative)
        self.assertEqual(kwargs["env"]["DIGITAL_ME_OV_SYNC_PROCESSING_MODE"], "vectors_only")

    def test_preflight_recovery_failure_is_fail_closed_and_reports_paths(self):
        asset = self.asset()
        state = {"items": {asset.relative: {
            "scope": "workspace",
            "status": "failed",
            "uri": asset.uri,
            "sha256": asset.sha256,
        }}}

        result = MODULE.preflight_managed_state(
            state=state,
            assets=[asset],
            runner=lambda *_args, **_kwargs: SimpleNamespace(
                returncode=1,
                stdout='{"counts":{"failed":1},"errors":["managed reconcile failed"]}',
                stderr="",
            ),
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "recovery_failed")
        self.assertEqual(result["unresolved_paths"], [asset.relative])

    def test_managed_failure_candidate_requeues_only_after_recovery_and_identity_match(self):
        asset = self.asset()
        candidate = {
            "candidate_id": "old-managed-state-failure",
            "uri": asset.uri,
            "canonical_path": asset.relative,
            "source_sha256": asset.sha256,
            "status": "failed",
            "failure_reason": "managed_state_has_failed_items",
            "policy_version": 1,
            "risk": "auto",
            "approved_at": None,
        }
        ledger = {"schema_version": 1, "policy_version": 1, "candidates": [candidate]}
        state = self.state_for(asset)
        assets, uri_map = MODULE._unique_asset_map([asset])

        before_recovery = MODULE.retry_managed_state_failed_candidates(
            self.policy, ledger, state, assets, uri_map, preflight_ok=False
        )
        self.assertEqual(before_recovery["requeued_candidate_ids"], [])
        self.assertEqual(candidate["status"], "failed")

        recovered = MODULE.retry_managed_state_failed_candidates(
            self.policy, ledger, state, assets, uri_map, preflight_ok=True
        )
        self.assertEqual(recovered["requeued_candidate_ids"], [candidate["candidate_id"]])
        self.assertEqual(candidate["status"], "pending")
        self.assertEqual(candidate["retry_reason"], "managed_state_preflight_recovered")
        self.assertNotIn("failure_reason", candidate)

        other = {
            **candidate,
            "candidate_id": "other-failure",
            "status": "failed",
            "failure_reason": "source_checksum_drift",
        }
        ledger["candidates"].append(other)
        MODULE.retry_managed_state_failed_candidates(
            self.policy, ledger, state, assets, uri_map, preflight_ok=True
        )
        self.assertEqual(other["status"], "failed")

    def test_prewrite_blocker_with_clean_queue_allows_session_but_runtime_failure_skips(self):
        snapshot = {
            "ok": True,
            "queue_pending": 0,
            "queue_processing": 0,
            "queue_errors": 0,
            "semantic_pending": 0,
            "semantic_processing": 0,
            "semantic_processed": 4,
            "semantic_errors": 0,
            "node_pending": 0,
            "node_processing": 0,
            "node_processed": 4,
            "node_errors": 0,
            "embedding_pending": 0,
            "embedding_processing": 0,
            "embedding_processed": 8,
            "embedding_errors": 0,
            "embedding_requeued": 0,
        }
        prewrite = {
            "ok": False,
            "attempted_count": 1,
            "results": [{
                "status": "failed",
                "failure_reason": "managed_state_not_active",
                "prewrite_blocker": True,
                "semantic_write_started": False,
            }],
        }
        allowed = MODULE.session_reconcile_gate(prewrite, snapshot, dict(snapshot), service_healthy=True)
        self.assertFalse(allowed["skip"])

        runtime_failure = {
            "ok": False,
            "attempted_count": 1,
            "results": [{
                "status": "failed",
                "failure_reason": "semantic_write_queue_drain_timeout",
                "prewrite_blocker": False,
                "semantic_write_started": True,
            }],
        }
        skipped = MODULE.session_reconcile_gate(runtime_failure, snapshot, dict(snapshot), service_healthy=True)
        self.assertTrue(skipped["skip"])
        self.assertEqual(skipped["reason"], "semantic_runtime_failure")

    def test_batch_stops_after_first_failure(self):
        asset = self.asset(text=self.high_value_text())
        MODULE.discover_assets = lambda: [asset]
        candidates = [
            {"candidate_id": "one", "uri": asset.uri, "canonical_path": asset.relative, "source_sha256": asset.sha256, "score": 9, "risk": "auto", "status": "pending", "policy_version": 1, "detected_at": "2026-08-30"},
            {"candidate_id": "two", "uri": asset.uri, "canonical_path": asset.relative, "source_sha256": asset.sha256, "score": 8, "risk": "auto", "status": "pending", "policy_version": 1, "detected_at": "2026-08-31"},
        ]
        ledger = {"schema_version": 1, "policy_version": 1, "candidates": candidates}
        MODULE.LEDGER_PATH.write_text(__import__("json").dumps(ledger), encoding="utf-8")
        state = self.state_for(asset)
        with mock.patch.dict(os.environ, {"DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH": "1", "DIGITAL_ME_OV_SEMANTIC_PHASE": "mvp"}), \
             mock.patch.object(MODULE, "verify_reindex_cli", return_value=(True, "ok")), \
             mock.patch.object(MODULE, "window_seconds", return_value=7200), \
             mock.patch.object(MODULE, "_refresh_one", side_effect=[{"status": "failed", "candidate_id": "one"}, {"status": "processed", "candidate_id": "two"}]) as refresh, \
             mock.patch.object(MODULE, "append_audit"):
            result = MODULE.execute_candidates({**self.policy, "phase": "mvp"}, state, ledger)
        self.assertFalse(result["ok"])
        self.assertTrue(result["stopped"])
        self.assertEqual(refresh.call_count, 1)

    def test_dry_run_does_not_call_openviking(self):
        asset = self.asset(text=self.high_value_text())
        MODULE.discover_assets = lambda: [asset]
        candidate = {"candidate_id": "one", "uri": asset.uri, "canonical_path": asset.relative, "source_sha256": asset.sha256, "score": 9, "risk": "auto", "status": "pending", "policy_version": 1, "detected_at": "2026-08-30"}
        ledger = {"schema_version": 1, "policy_version": 1, "candidates": [candidate]}
        MODULE.LEDGER_PATH.write_text(__import__("json").dumps(ledger), encoding="utf-8")
        with mock.patch.dict(os.environ, {"DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH": "1", "DIGITAL_ME_OV_SEMANTIC_PHASE": "mvp"}), \
             mock.patch.object(MODULE, "run_ov", side_effect=AssertionError("dry-run called OV")):
            result = MODULE.execute_candidates({**self.policy, "phase": "mvp"}, {"items": {}}, ledger, dry_run=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["planned_count"], 1)

    def test_wait_for_reindex_task_reads_completed_task(self):
        calls = []

        def fake_run_ov(args, timeout=60):
            calls.append((args, timeout))
            self.assertEqual(args, ["task", "status", "task-1", "-o", "json"])
            return SimpleNamespace(
                returncode=0,
                stdout='{"ok":true,"result":{"task_id":"task-1","status":"completed","result":{"mode":"semantic_and_vectors"}}}',
                stderr="",
            )

        original_run_ov = MODULE.run_ov
        try:
            MODULE.run_ov = fake_run_ov
            record = MODULE.wait_for_reindex_task("task-1", timeout=1, poll_seconds=0)
        finally:
            MODULE.run_ov = original_run_ov
        self.assertEqual(record["task_id"], "task-1")
        self.assertEqual(record["status"], "completed")
        self.assertEqual(len(calls), 1)

    def test_post_write_drain_waits_for_transient_queue_work(self):
        transient_queue = {"Embedding": {"pending": 1, "processing": 1, "processed": 4, "requeued": 0, "errors": 0}}
        drained_queue = {"Embedding": {"pending": 0, "processing": 0, "processed": 6, "requeued": 0, "errors": 0}}
        active_task_list = SimpleNamespace(
            returncode=0,
            stdout='{"ok":true,"result":{"tasks":[{"status":"running"}]}}',
            stderr="",
        )
        drained_task_list = SimpleNamespace(
            returncode=0,
            stdout='{"ok":true,"result":{"tasks":[]}}',
            stderr="",
        )
        with mock.patch.object(
            MODULE,
            "snapshot",
            side_effect=[
                ({"ok": True, "phase": "transient"}, transient_queue),
                ({"ok": True, "phase": "drained"}, drained_queue),
            ],
        ) as snapshot, mock.patch.object(
            MODULE, "run_ov", side_effect=[active_task_list, drained_task_list]
        ) as run_ov:
            payload, queue, tasks = MODULE.wait_for_post_write_drain(timeout=1, poll_seconds=0)
        self.assertEqual(payload["phase"], "drained")
        self.assertEqual(queue, drained_queue)
        self.assertEqual(tasks, {"ok": True, "result": {"tasks": []}})
        self.assertEqual(snapshot.call_count, 2)
        self.assertEqual(run_ov.call_count, 2)

    def test_post_write_drain_times_out_with_persistent_queue_work(self):
        persistent_queue = {"Embedding": {"pending": 1, "processing": 0, "processed": 4, "requeued": 0, "errors": 0}}
        task_list = SimpleNamespace(
            returncode=0,
            stdout='{"ok":true,"result":{"tasks":[]}}',
            stderr="",
        )
        with mock.patch.object(MODULE, "snapshot", return_value=({"ok": True}, persistent_queue)), \
             mock.patch.object(MODULE, "run_ov", return_value=task_list), \
             mock.patch.object(MODULE.time, "monotonic", side_effect=[100.0, 701.0]), \
             mock.patch.object(MODULE.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "semantic_write_queue_drain_timeout"):
                MODULE.wait_for_post_write_drain(
                    timeout=MODULE.POST_WRITE_DRAIN_TIMEOUT_SECONDS,
                    poll_seconds=MODULE.POST_WRITE_DRAIN_POLL_SECONDS,
                )
        sleep.assert_not_called()

    def test_post_write_drain_uses_ten_minute_bounded_timeout(self):
        self.assertEqual(MODULE.POST_WRITE_DRAIN_TIMEOUT_SECONDS, 600)
        self.assertEqual(MODULE.POST_WRITE_DRAIN_POLL_SECONDS, 2.0)

    def test_official_write_is_idempotent_for_same_canonical_content(self):
        asset = self.asset("resources/docs/openviking-local-runtime-sop.md", "# SOP\n\nStable runtime procedure.\n")
        candidate = {
            "candidate_id": "write-one",
            "uri": asset.uri,
            "canonical_path": asset.relative,
            "source_sha256": asset.sha256,
            "score": 7,
            "risk": "auto",
            "status": "pending",
            "policy_version": 1,
        }
        state = self.state_for(asset)
        queue = {
            "Embedding": {"pending": 0, "processing": 0, "processed": 4, "requeued": 0, "errors": 0},
            "Semantic": {"pending": 0, "processing": 0, "processed": 2, "requeued": 0, "errors": 0},
            "Semantic-Nodes": {"pending": 0, "processing": 0, "processed": 2, "requeued": 0, "errors": 0},
        }
        after_queue = {name: dict(values) for name, values in queue.items()}
        after_queue["Embedding"]["processed"] += 1
        old_artifact = MODULE.sha256_text("old semantic artifact")
        new_artifact = MODULE.sha256_text("new semantic artifact")
        find_calls = []

        def fake_find(query, uri, canonical_path):
            find_calls.append(query)
            artifact = old_artifact if len(find_calls) <= 3 else new_artifact
            return {
                "ok": True,
                "hit_count": 1,
                "target_hit": True,
                "semantic_artifact_sha256": artifact,
                "query_sha256": MODULE.sha256_text(query),
            }

        write_calls = []
        write_timeouts = []

        def fake_run_ov(args, timeout=60):
            if args[:2] == ["task", "list"]:
                return SimpleNamespace(returncode=0, stdout='{"ok":true,"result":{"tasks":[]}}', stderr="")
            if args and args[0] == "write":
                write_calls.append(args)
                write_timeouts.append(timeout)
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({
                        "ok": True,
                        "result": {
                            "uri": asset.uri,
                            "semantic_status": "complete",
                            "vector_status": "complete",
                            "queue_status": "drained",
                        },
                    }),
                    stderr="",
                )
            raise AssertionError(args)

        original = {
            "snapshot": MODULE.snapshot,
            "run_ov": MODULE.run_ov,
            "run_find": MODULE.run_find,
            "_stat_resource": MODULE._stat_resource,
            "wait_for_reindex_task": MODULE.wait_for_reindex_task,
        }
        try:
            MODULE.snapshot = mock.Mock(side_effect=[({}, queue), ({}, after_queue)])
            MODULE.run_ov = fake_run_ov
            MODULE.run_find = fake_find
            MODULE._stat_resource = lambda uri: {"ok": True, "content_sha256": MODULE.sha256_file(asset.source)}
            MODULE.wait_for_reindex_task = mock.Mock(side_effect=AssertionError("no task expected for --wait write"))
            result = MODULE._refresh_one(candidate, self.policy, state, {asset.relative: asset}, {asset.uri: [asset]})
        finally:
            for name, value in original.items():
                setattr(MODULE, name, value)
        self.assertEqual(result["status"], "processed")
        self.assertEqual(len(write_calls), 1)
        self.assertEqual(write_calls[0][:6], ["write", asset.uri, "--from-file", str(asset.source), "--processing-mode", "semantic_and_vectors"])
        self.assertIn("--wait", write_calls[0])
        cli_timeout = int(write_calls[0][write_calls[0].index("--timeout") + 1])
        self.assertEqual(cli_timeout, MODULE.OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS)
        self.assertEqual(write_timeouts, [MODULE.OFFICIAL_WRITE_SUBPROCESS_TIMEOUT_SECONDS])
        self.assertGreater(write_timeouts[0], cli_timeout)
        self.assertEqual(MODULE.sha256_file(asset.source), asset.sha256)
        self.assertTrue(candidate["acceptance"]["semantic_artifact_changed"])

    def test_official_write_uses_sixty_minute_bounded_wait(self):
        self.assertEqual(MODULE.OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS, 3600)
        self.assertEqual(MODULE.OFFICIAL_WRITE_SUBPROCESS_TIMEOUT_SECONDS, 3630)
        args = MODULE.semantic_write_args("viking://resource", "/tmp/canonical.md")
        self.assertEqual(args[args.index("--timeout") + 1], "3600")

    def test_empty_semantic_artifact_fails_and_hash_change_is_reported(self):
        with self.assertRaisesRegex(RuntimeError, "semantic_artifact_empty"):
            MODULE.validate_semantic_artifact_transition("before", None)
        self.assertTrue(MODULE.validate_semantic_artifact_transition("before", "after"))

    def test_non_empty_same_semantic_artifact_hash_is_idempotent(self):
        self.assertFalse(MODULE.validate_semantic_artifact_transition("same", "same"))

    def test_write_result_requires_semantic_vector_completion(self):
        MODULE.validate_write_result({"semantic_status": "complete", "vector_status": "complete", "queue_status": "drained"})
        with self.assertRaisesRegex(RuntimeError, "semantic_write_vector_status"):
            MODULE.validate_write_result({"semantic_status": "complete", "vector_status": "error"})

    def test_write_result_queue_status_uses_structured_error_counts(self):
        MODULE.validate_write_result({
            "semantic_status": "complete",
            "vector_status": "complete",
            "queue_status": {
                "Semantic": {"error_count": 0, "errors": 0},
                "Embedding": {"error_count": 0, "failed_count": 0},
                "message": "error_count=0",
            },
        })
        with self.assertRaisesRegex(RuntimeError, "semantic_write_queue_status"):
            MODULE.validate_write_result({
                "semantic_status": "complete",
                "vector_status": "complete",
                "queue_status": {"Semantic": {"error_count": 1}},
            })
        with self.assertRaisesRegex(RuntimeError, "semantic_write_queue_status"):
            MODULE.validate_write_result({
                "semantic_status": "complete",
                "vector_status": "complete",
                "queue_status": {"Embedding": {"failed_count": 2}},
            })

    def test_official_write_does_not_mutate_canonical_source(self):
        asset = self.asset("resources/docs/openviking-local-runtime-sop.md", "# SOP\n\nStable runtime procedure.\n")
        before = MODULE.sha256_file(asset.source)
        args = MODULE.semantic_write_args(asset.uri, asset.source)
        self.assertEqual(args[0], "write")
        self.assertEqual(args[2:6], ["--from-file", str(asset.source), "--processing-mode", "semantic_and_vectors"])
        self.assertEqual(MODULE.sha256_file(asset.source), before)

    def test_retry_failed_candidate_rekeys_changed_source(self):
        asset = self.asset("resources/docs/openviking-local-runtime-sop.md", self.high_value_text())
        old_hash = asset.sha256
        candidate = {
            "candidate_id": "old",
            "uri": asset.uri,
            "canonical_path": asset.relative,
            "source_sha256": old_hash,
            "trigger": "retrieval_gap",
            "score": 7,
            "score_breakdown": {
                "reuse_frequency": 1,
                "decision_impact": 2,
                "content_complexity": 2,
                "retrieval_gap": 2,
                "content_stability": 0,
            },
            "risk": "auto",
            "status": "failed",
            "policy_version": 1,
            "evidence": {"recent_recall_count": 2, "retrieval_gap_count": 1, "source_size": asset.size},
        }
        asset.source.write_text(asset.source.read_text(encoding="utf-8") + " repaired runtime\n", encoding="utf-8")
        asset.sha256 = MODULE.sha256_file(asset.source)
        asset.size = asset.source.stat().st_size
        state = self.state_for(asset)
        ledger = {"schema_version": 1, "policy_version": 1, "candidates": [candidate]}
        MODULE.LEDGER_PATH.write_text(json.dumps(ledger), encoding="utf-8")
        with mock.patch.object(MODULE, "load_policy", return_value=self.policy), \
             mock.patch.object(MODULE, "load_state", return_value=state), \
             mock.patch.object(MODULE, "discover_assets", return_value=[asset]):
            result = MODULE.mutate_candidate(
                "retry",
                type("Args", (), {
                    "candidate_id": "old",
                    "uri": None,
                    "canonical_path": None,
                    "reason": "runtime upgraded",
                })(),
            )
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["retry_of"], "old")
        self.assertEqual(result["source_sha256"], asset.sha256)
        saved = json.loads(MODULE.LEDGER_PATH.read_text(encoding="utf-8"))
        self.assertEqual(saved["candidates"][0]["status"], "failed")
        self.assertEqual(len(saved["candidates"]), 2)

    def test_resource_readback_includes_content_checksum(self):
        resource = self.root / "resource.md"
        resource.write_text("canonical content\n", encoding="utf-8")
        original_run_ov = MODULE.run_ov
        try:
            def fake_run_ov(args, timeout=60):
                if args[:2] == ["stat", "uri"]:
                    return SimpleNamespace(
                        returncode=0,
                        stdout='{"ok":true,"result":{"name":"resource.md","size":18,"modTime":"now","isDir":false}}',
                        stderr="",
                    )
                if args[:2] == ["get", "uri"]:
                    target = Path(args[2])
                    target.write_bytes(resource.read_bytes())
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                raise AssertionError(args)

            MODULE.run_ov = fake_run_ov
            stat = MODULE._stat_resource("uri")
        finally:
            MODULE.run_ov = original_run_ov
        self.assertEqual(stat["content_sha256"], MODULE.sha256_file(resource))

    def test_recall_audit_maps_unique_abstract_and_fact_reads_to_canonical(self):
        asset = self.asset(text=self.high_value_text())
        state = self.state_for(asset)
        state["items"][asset.relative].update({
            "content_uri": asset.uri,
            "abstract_uri": asset.uri,
            "l0_abstract_uri": asset.uri.rsplit("/", 1)[0] + "/.abstract.md",
        })
        with sqlite3.connect(MODULE.RECALL_DB) as connection:
            connection.executescript(
                """
                create table recalls (event_id text, created_at real, error text,
                    fallback integer, environment text);
                create table candidates (event_id text, uri text, score real,
                    tags text, selected integer);
                create table hydrations (l2_selected text, trigger_reasons text,
                    ambiguity integer, error text, created_at real, environment text);
                create table fact_reads (canonical_path text, local_sha256 text,
                    ov_sha256 text, fallback integer, created_at real,
                    environment text);
                """
            )
            now = datetime.now(timezone.utc).timestamp()
            l0_uri = state["items"][asset.relative]["l0_abstract_uri"]
            connection.execute("insert into recalls values (?,?,?,?,?)", ("event", now, None, 0, "production"))
            connection.execute("insert into candidates values (?,?,?,?,?)", ("event", l0_uri, 0.9, "{}", 1))
            connection.execute("insert into fact_reads values (?,?,?,?,?,?)", (asset.relative, asset.sha256, "", 1, now, "production"))
            connection.commit()
        usage, gaps = MODULE._audit_usage_and_gaps(self.policy, state)
        self.assertEqual(usage[asset.uri], 2)
        self.assertEqual(gaps[asset.uri]["count"], 1)


if __name__ == "__main__":
    unittest.main()
