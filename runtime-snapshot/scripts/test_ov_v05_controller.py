#!/usr/bin/env python3
"""Focused unit tests for the bounded OV0.5 controller."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ov_v05_controller", ROOT / "scripts/ov-v05-controller.py")
assert SPEC and SPEC.loader
controller = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = controller
SPEC.loader.exec_module(controller)

TEST_ROOT = Path("/private/tmp/ov05-controller-tests")


class FakeOV:
    def __init__(self):
        self.version = "0.5.0"
        self.sessions = {}
        self.append_calls = 0
        self.append_mode = "normal"
        self.task_status = "running"
        self.cancel_calls = 0
        self.commit_calls = 0
        self.archive_messages = []
        self.events = []

    def verify_health(self):
        self.events.append("health")
        return {"version": "0.5.0", "healthy": True}

    def get_session(self, session_id):
        return dict(self.sessions[session_id]) if session_id in self.sessions else None

    def create_session(self, session_id):
        self.events.append(("create", session_id))
        self.sessions[session_id] = {
            "session_id": session_id,
            "auto_commit_policy": None,
            "memory_policy": controller.MEMORY_POLICY,
            "message_count": 0,
            "messages": [],
        }
        return dict(self.sessions[session_id])

    def ensure_session(self, session_id):
        if session_id not in self.sessions:
            self.create_session(session_id)
        current = self.get_session(session_id)
        if current["auto_commit_policy"] is not None:
            raise RuntimeError("session_auto_commit_not_disabled")
        controller.OVHTTP._verify_memory_policy(current["memory_policy"])
        return current

    @staticmethod
    def active_message_count(session):
        return int(session["message_count"])

    def append_batch(self, session_id, messages):
        self.events.append(("append", session_id, len(messages)))
        self.append_calls += 1
        if self.append_mode == "before_write_error":
            self.append_mode = "normal"
            raise TimeoutError("uncertain")
        self.sessions[session_id]["messages"].extend(messages)
        self.sessions[session_id]["message_count"] += len(messages)
        if self.append_mode == "after_write_error":
            self.append_mode = "normal"
            raise TimeoutError("uncertain")
        return {"added": len(messages), "message_count": self.sessions[session_id]["message_count"]}

    def submit_commit(self, session_id):
        self.events.append(("commit", session_id))
        self.commit_calls += 1
        session = self.sessions[session_id]
        archived = list(session["messages"])
        session["messages"] = []
        session["message_count"] = 0
        self.archive_messages = [
            {"role": item["role"], "content": item["content"], "created_at": item.get("created_at")}
            for item in archived
        ]
        return {"status": "accepted", "task_id": f"task-{self.commit_calls}", "archive_uri": f"viking://user/default/sessions/{session_id}/history/archive_001"}

    def get_task(self, task_id):
        return {"task_id": task_id, "task_type": "session_commit", "status": self.task_status, "error": getattr(self, "task_error", None), "result": {"archive_uri": "viking://user/default/sessions/dm05/history/archive_001"}}

    def list_session_tasks(self, session_id):
        return []

    def cancel_task(self, task_id):
        self.cancel_calls += 1
        self.task_status = "cancelled"

    def read_archive_messages(self, _archive_uri):
        return list(self.archive_messages)


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="case-", dir=TEST_ROOT)
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        (self.project / ".digital-me").mkdir(parents=True)
        self.config_file = self.project / ".digital-me/session-memory.json"
        self.write_project_config()
        self.transcript = self.root / "rollout-native-01.jsonl"
        self.write_codex_log(
            [self.codex_message("user", "Prior conversation before controller initialization.")]
        )
        self.config = {
            "schema_version": 1,
            "openviking_url": "http://127.0.0.1:1943",
            "state_dir": str(self.root / "state"),
            "active_marker": str(self.root / "mode.json"),
            "source_roots": {"codex": [], "claude": [], "workbuddy": []},
            "test_mode": True,
            "allow_synthetic_sources": True,
            "synthetic_sources": [
                {"agent": "codex", "path": str(self.transcript), "session_id": "native-01", "cwd": str(self.project)}
            ],
        }
        (self.root / "mode.json").write_text(json.dumps({"mode": "v05"}), encoding="utf-8")
        self.fake = FakeOV()
        self.power = controller.PowerStatus(True, True, 100, True, 600, True, ())
        self.instance = controller.Controller(self.config, ov=self.fake, power_reader=lambda: self.power)

    def tearDown(self):
        self.instance.close()
        self.temp.cleanup()

    def test_unchanged_sources_are_filtered_before_reading_identity(self):
        cutoff = self.transcript.stat().st_mtime + 1
        with patch.object(controller, "resolve_source", side_effect=AssertionError("old source opened")):
            self.assertEqual(controller.discover_sources(self.config, modified_after=cutoff), [])
        self.assertEqual(len(controller.discover_sources(self.config)), 1)

    def write_project_config(self, *, enabled=True, codex_capture=True):
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(
            json.dumps(
                {
                    "enabled": enabled,
                    "agents": {
                        "codex": {"capture": codex_capture},
                        "claude": {"capture": True},
                        "workbuddy": {"capture": True},
                    },
                    "bypass_patterns": [],
                }
            ),
            encoding="utf-8",
        )

    def codex_message(self, role, text, timestamp="2026-10-10T00:00:00Z"):
        return {
            "type": "response_item",
            "timestamp": timestamp,
            "payload": {
                "type": "message",
                "role": role,
                "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
            },
        }

    def write_codex_log(self, records):
        meta = {
            "type": "session_meta",
            "payload": {
                "id": "native-01",
                "cwd": str(self.project),
                "timestamp": "2026-10-10T00:00:00Z",
                "source": {"user": {}},
            },
        }
        with self.transcript.open("w", encoding="utf-8") as handle:
            for item in [meta, *records]:
                handle.write(json.dumps(item) + "\n")

    def append_codex(self, *records):
        with self.transcript.open("a", encoding="utf-8") as handle:
            for item in records:
                handle.write(json.dumps(item) + "\n")

    def source(self):
        return controller.discover_sources(self.config)[0]

    def session_row(self):
        source = self.source()
        key = controller._source_session_key(source.agent, source.native_id)[0]
        return self.instance.db.get_session(key)


class CaptureTests(Fixture):
    def test_smaller_new_batches_keep_all_source_messages_for_later_cycles(self):
        self.instance.initialize()
        self.append_codex(*[self.codex_message('user',f'Confirmed work preference number {i}.') for i in range(20)])
        self.fake.task_status='completed'
        for _ in range(3):
            self.instance.db.set_meta('last_commit_submitted_epoch','0')
            self.instance.once()
        appended=[event[2] for event in self.fake.events if isinstance(event,tuple) and event[0]=='append']
        self.assertEqual(appended,[8,8,4])
        self.assertEqual(sum(appended),20)
        self.assertEqual(self.session_row()['cursor'],self.transcript.stat().st_size)
    def test_init_seeds_old_log_at_eof_and_captures_only_new_messages(self):
        self.instance.initialize()
        row = self.session_row()
        self.assertEqual(row["cursor"], self.transcript.stat().st_size)
        self.append_codex(self.codex_message("assistant", "A new bounded message after init.", "2026-10-10T01:00:00Z"))
        result = self.instance.capture()
        self.assertEqual(result["captured"], 1)
        created = [event for event in self.fake.events if isinstance(event, tuple) and event[0] == "create"]
        self.assertEqual(len(created), 1)
        sid = created[0][1]
        self.assertEqual([item["content"] for item in self.fake.sessions[sid]["messages"]], ["A new bounded message after init."])
        self.assertIsNone(self.fake.sessions[sid]["auto_commit_policy"])
        append_index = next(i for i, event in enumerate(self.fake.events) if isinstance(event, tuple) and event[0] == "append")
        create_index = next(i for i, event in enumerate(self.fake.events) if isinstance(event, tuple) and event[0] == "create")
        self.assertLess(create_index, append_index)

    def test_sensitive_content_is_dropped_and_cursor_can_advance_without_session(self):
        self.instance.initialize()
        self.append_codex(self.codex_message("user", "Please use api_key=abcdef1234567890 in this example.", "2026-10-10T01:01:00Z"))
        result = self.instance.capture()
        self.assertEqual(result["captured"], 0)
        self.assertEqual(self.fake.sessions, {})
        self.assertGreater(self.session_row()["cursor"], 0)

    def test_inactive_project_is_not_ingested(self):
        self.write_project_config(enabled=False)
        self.instance.initialize()
        self.append_codex(self.codex_message("assistant", "This project has capture disabled.", "2026-10-10T01:02:00Z"))
        self.assertEqual(controller.discover_sources(self.config), [])
        self.assertEqual(self.instance.capture()["captured"], 0)
        self.assertEqual(self.fake.sessions, {})

    def test_uncertain_append_after_remote_write_reconciles_without_duplicate(self):
        self.instance.initialize()
        self.append_codex(self.codex_message("user", "One message must land exactly once.", "2026-10-10T01:03:00Z"))
        self.fake.append_mode = "after_write_error"
        first = self.instance.capture()
        self.assertEqual(first["pending"], 1)
        self.assertEqual(self.fake.append_calls, 1)
        second = self.instance.capture()
        self.assertEqual(second["captured"], 1)
        self.assertEqual(self.fake.append_calls, 1)
        row = self.session_row()
        self.assertEqual(row["uncommitted_count"], 1)
        self.assertIsNone(row["append_pending"])
        sid = row["ov_session_id"]
        self.assertEqual(self.fake.sessions[sid]["message_count"], 1)

    def test_uncertain_append_before_remote_write_retries_from_durable_spool(self):
        self.instance.initialize()
        self.append_codex(self.codex_message("user", "Retry the stored safe message once.", "2026-10-10T01:04:00Z"))
        self.fake.append_mode = "before_write_error"
        self.assertEqual(self.instance.capture()["pending"], 1)
        row = self.session_row()
        self.instance.db.conn.execute("UPDATE source_sessions SET append_retry_after=0 WHERE session_key=?", (row["session_key"],))
        self.instance.db.conn.commit()
        self.assertEqual(self.instance.capture()["captured"], 1)
        self.assertEqual(self.fake.append_calls, 2)
        sid = self.session_row()["ov_session_id"]
        self.assertEqual(self.fake.sessions[sid]["message_count"], 1)

    def test_create_readback_checks_auto_commit_disabled_before_append(self):
        self.instance.initialize()
        self.append_codex(self.codex_message("assistant", "Policy must be checked before writing.", "2026-10-10T01:05:00Z"))
        self.instance.capture()
        events = self.fake.events
        create = next(i for i, event in enumerate(events) if isinstance(event, tuple) and event[0] == "create")
        append = next(i for i, event in enumerate(events) if isinstance(event, tuple) and event[0] == "append")
        self.assertLess(create, append)
        self.assertTrue(all(event[0] != "commit" for event in events if isinstance(event, tuple)))


class PowerTests(unittest.TestCase):
    def test_real_macos_split_thermal_notice_is_normal(self):
        thermal='Note: No thermal warning level has been recorded\nNote: No performance warning level has been recorded\nNote: No CPU power status has been recorded'
        self.assertTrue(self.run_status("Now drawing from 'AC Power'\n100%; charged;",thermal=thermal).eligible)
    def run_status(self, batt, idle_ns="600000000000", thermal="No thermal/performance warning level has been recorded"):
        def runner(command, _timeout):
            if command[:2] == ["pmset", "-g"] and command[-1] == "batt":
                return batt
            if command[:2] == ["ioreg", "-c"]:
                return f"HIDIdleTime = {idle_ns}"
            if command[:3] == ["pmset", "-g", "therm"]:
                return thermal
            raise RuntimeError("unknown")
        return controller.read_power_status(runner)

    def test_power_eligibility_requires_ac_high_battery_and_normal_thermal(self):
        healthy = self.run_status("Now drawing from 'AC Power'\n-InternalBattery-0 100%; charged;")
        self.assertTrue(healthy.eligible)
        self.assertFalse(self.run_status("Now drawing from 'AC Power'\n-InternalBattery-0 75%; charging;").eligible)
        self.assertFalse(self.run_status("Now drawing from 'Battery Power'\n-InternalBattery-0 100%; discharging;").eligible)
        self.assertTrue(self.run_status("Now drawing from 'AC Power'\n-InternalBattery-0 100%; charged;", idle_ns="0").eligible)
        self.assertFalse(self.run_status("Now drawing from 'AC Power'\n-InternalBattery-0 100%; charged;", thermal="Thermal pressure: serious").eligible)

    def test_charging_on_ac_is_allowed_during_user_activity(self):
        charging=self.run_status("Now drawing from 'AC Power'\n-InternalBattery-0 90%; charging;")
        self.assertTrue(charging.eligible)
        self.assertFalse(charging.charged)
        self.assertNotIn('charging_not_complete',charging.reasons)
        self.assertTrue(self.run_status("Now drawing from 'AC Power'\n-InternalBattery-0 90%; charging;",idle_ns="1000000000").eligible)

    def test_missing_idle_signal_does_not_block_background_processing(self):
        self.assertTrue(self.run_status("Now drawing from 'AC Power'\n90%; charging;",idle_ns="unknown").eligible)

    def test_unknown_power_signal_fails_closed(self):
        def runner(_command, _timeout):
            raise RuntimeError("unavailable")
        self.assertFalse(controller.read_power_status(runner).eligible)

    def test_nested_native_api_error_is_not_a_success(self):
        with self.assertRaises(KeyError):
            controller.OVHTTP._unwrap({'status':'error','error':{'code':'NOT_FOUND','message':'file not found'}})
        with self.assertRaises(RuntimeError):
            controller.OVHTTP._unwrap({'status':'error','error':{'code':'PERMISSION_DENIED','message':'denied'}})

    def test_snapshot_message_is_not_user_memory(self):
        message={'type':'response_item','payload':{'type':'message','role':'user','content':[{'type':'input_text','text':'<external_codex_apps_open_page>{"page_id":null}</external_codex_apps_open_page>'}]}}
        self.assertEqual(controller.parse_safe_event('codex',message)[0]['dropped'],'environment_snapshot')


class CommitTests(Fixture):
    def stage_one_message(self):
        self.instance.initialize()
        self.append_codex(self.codex_message("user", "This message is safe to extract after commit.", "2026-10-10T02:00:00Z"))

    def test_cycle_tail_does_not_start_and_cancel_a_new_job(self):
        self.stage_one_message()
        result=self.instance.once(deadline=time.monotonic()+100)
        self.assertEqual(result['commit']['reason'],'insufficient_task_budget')
        self.assertEqual(self.fake.commit_calls,0)
        self.assertEqual(self.session_row()['commit_attempts'],0)

    def test_poll_window_expiry_does_not_cancel_valid_native_budget(self):
        self.stage_one_message()
        with patch.object(controller,'_poll_task',return_value={'status':'running'}):self.instance.once()
        with patch.object(controller,'JOB_POLL_SECONDS',0.001):
            result=controller._poll_task(self.instance.db,self.session_row(),self.fake,self.config,self.instance.power_reader,wait_seconds=0.01)
        self.assertEqual(result['status'],'running')
        self.assertEqual(self.fake.cancel_calls,0)

    def test_exhausted_failure_is_retained_and_new_turn_can_complete(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.instance.once()
        row = self.session_row()
        self.instance.db.conn.execute("UPDATE source_sessions SET commit_attempts=? WHERE session_key=?",
                                      (controller.MAX_AUTOMATIC_ATTEMPTS, row["session_key"]))
        self.instance.db.conn.commit()
        controller._release_terminal_batches(self.instance.db)
        self.assertEqual(self.session_row()["commit_state"], "idle")
        retained = self.instance.db.spool_rows(row["session_key"], "retained_failed")
        self.assertEqual(len(retained), 1)
        self.assertIsNotNone(retained[0]["content"])
        self.append_codex(self.codex_message("user", "A new safe preference after the failed batch."))
        self.fake.task_status = "completed"
        self.instance.db.set_meta("last_commit_submitted_epoch", "0")
        result = self.instance.once()
        self.assertEqual(result["commit"]["task"]["status"], "completed")
        self.assertEqual(controller._summarize_status(self.instance.db)["retained_task_failures"][0]["status"], "failed")
        self.assertIsNotNone(self.instance.db.spool_rows(row["session_key"], "retained_failed")[0]["content"])

    def test_stuck_unresolved_session_is_retained_after_release_window(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.instance.once()
        row = self.session_row()
        old = time.time() - controller.STUCK_RELEASE_SECONDS - 10
        self.instance.db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code='retry_spool_size_ambiguous',updated_epoch=? WHERE session_key=?",
            (old, row["session_key"]))
        self.instance.db.conn.commit()
        self.assertEqual(controller._release_stuck_sessions(self.instance.db), 1)
        released = self.session_row()
        self.assertEqual(released["commit_state"], "idle")
        self.assertEqual(released["last_error_code"], "stuck_released:retry_spool_size_ambiguous")
        retained = self.instance.db.spool_rows(row["session_key"], "retained_failed")
        self.assertEqual(len(retained), 1)
        self.assertIsNotNone(retained[0]["content"])
        self.assertEqual(self.instance.db.spool_rows(row["session_key"], "archive_pending"), [])

    def test_recent_stuck_session_is_left_for_reconciliation(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.instance.once()
        row = self.session_row()
        self.instance.db.conn.execute(
            "UPDATE source_sessions SET commit_state='retry_preparing',updated_epoch=? WHERE session_key=?",
            (time.time() - 60, row["session_key"]))
        self.instance.db.conn.commit()
        self.assertEqual(controller._release_stuck_sessions(self.instance.db), 0)
        self.assertEqual(self.session_row()["commit_state"], "retry_preparing")

    def test_remote_vlm_gate_ignores_battery_but_not_thermal(self):
        config = {**self.config, "vlm_remote": True}
        on_battery = controller.PowerStatus(True, False, 40, False, 0, True, ("not_ac",))
        self.assertEqual(controller.commit_gate(config, on_battery), (True, []))
        hot = controller.PowerStatus(True, True, 100, True, 0, False, ())
        self.assertEqual(controller.commit_gate(config, hot)[0], False)
        self.assertFalse(controller.commit_gate(self.config, on_battery)[0])

    def test_quota_gate_daily_limit_and_probe_backoff(self):
        config = {**self.config, "vlm_remote": True, "daily_commit_limit": 2}
        db = self.instance.db
        self.assertIsNone(controller.quota_gate(db, config, probe=lambda c: None))
        controller.count_commit(db); controller.count_commit(db)
        self.assertEqual(controller.quota_gate(db, config, probe=lambda c: None), "daily_commit_limit")
        db.set_meta("commit_day", "2000-01-01")
        self.assertEqual(controller.quota_gate(db, config, probe=lambda c: "http_429:quota"), "vlm_quota_probe_failed")
        self.assertEqual(controller.quota_gate(db, config, probe=lambda c: None), "vlm_quota_backoff")
        self.assertIsNone(controller.quota_gate(db, self.config, probe=lambda c: "http_429"))

    def test_quota_failure_refunds_attempt_and_pauses_remote_commits(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.fake.task_error = "litellm.RateLimitError: 429 monthly quota exceeded"
        self.instance.once()
        row = self.session_row()
        self.assertEqual(row["commit_state"], "failed")
        self.assertEqual(int(row["commit_attempts"]), 0)
        self.assertGreater(float(self.instance.db.meta("vlm_blocked_until")), time.time())
        controller._release_terminal_batches(self.instance.db)
        self.assertEqual(len(self.instance.db.spool_rows(row["session_key"], "archive_pending")), 1)

    def test_non_quota_failure_still_counts_attempt(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.fake.task_error = "Final response could not be parsed (failure_kind=parse_error)"
        self.instance.once()
        self.assertEqual(int(self.session_row()["commit_attempts"]), 1)
        self.assertIsNone(self.instance.db.meta("vlm_blocked_until"))

    def _retain_one_failed_batch(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.instance.once()
        row = self.session_row()
        self.instance.db.conn.execute("UPDATE source_sessions SET commit_attempts=? WHERE session_key=?",
                                      (controller.MAX_AUTOMATIC_ATTEMPTS, row["session_key"]))
        self.instance.db.conn.commit()
        controller._release_terminal_batches(self.instance.db)
        self.assertEqual(len(self.instance.db.spool_rows(row["session_key"], "retained_failed")), 1)
        self.instance.config.update(vlm_remote=True, replay_retained=True)
        self.instance.db.set_meta("last_commit_submitted_epoch", "0")
        return row

    def test_replay_completes_retained_batch_in_new_session(self):
        row = self._retain_one_failed_batch()
        self.fake.task_status = "completed"
        result = self.instance.once()
        self.assertEqual(result["commit"]["status"], "completed")
        self.assertEqual(self.instance.db.spool_rows(row["session_key"], "retained_failed"), [])
        done = self.instance.db.spool_rows(row["session_key"], "completed")
        self.assertTrue(done and done[-1]["content"] is None)
        batch = self.instance.db.conn.execute("SELECT * FROM replay_batches").fetchone()
        self.assertEqual(batch["status"], "completed")
        self.assertTrue(batch["ov_session_id"].endswith(f"-replay{batch['id']}"))
        self.assertEqual(self.session_row()["ov_session_id"], row["ov_session_id"])

    def test_replay_non_quota_failure_is_terminal(self):
        row = self._retain_one_failed_batch()
        self.fake.task_status = "failed"
        self.fake.task_error = "parse_error"
        self.instance.once()
        self.assertEqual(len(self.instance.db.spool_rows(row["session_key"], "replay_failed")), 1)
        self.instance.db.set_meta("last_commit_submitted_epoch", "0")
        self.assertEqual(self.instance.once()["commit"]["status"], "idle")

    def test_replay_quota_failure_requeues_and_pauses(self):
        row = self._retain_one_failed_batch()
        self.fake.task_status = "failed"
        self.fake.task_error = "429 quota exceeded"
        self.instance.once()
        self.assertEqual(len(self.instance.db.spool_rows(row["session_key"], "retained_failed")), 1)
        self.assertGreater(float(self.instance.db.meta("vlm_blocked_until")), time.time())

    def test_new_messages_take_priority_over_replay(self):
        row = self._retain_one_failed_batch()
        self.append_codex(self.codex_message("user", "A fresh preference that should be committed first."))
        self.fake.task_status = "completed"
        self.instance.once()
        self.assertIsNone(self.instance.db.conn.execute("SELECT * FROM replay_batches").fetchone())
        self.assertEqual(len(self.instance.db.spool_rows(row["session_key"], "retained_failed")), 1)

    def test_assistant_only_backlog_is_skipped_not_replayed(self):
        row = self._retain_one_failed_batch()
        self.instance.db.conn.execute("UPDATE sanitized_spool SET role='assistant' WHERE delivery_state='retained_failed'")
        self.instance.db.conn.commit()
        self.assertEqual(self.instance.once()["commit"]["status"], "idle")
        self.assertEqual(len(self.instance.db.spool_rows(row["session_key"], "replay_skipped")), 1)

    def test_retryable_user_failure_remains_available_for_retry(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.instance.once()
        controller._release_terminal_batches(self.instance.db)
        self.assertEqual(self.session_row()["commit_state"], "failed")
        self.assertEqual(len(self.instance.db.spool_rows(self.session_row()["session_key"], "archive_pending")), 1)

    def test_assistant_only_failure_releases_live_session_without_retry(self):
        self.stage_one_message()
        self.fake.task_status = "failed"
        self.instance.once()
        row = self.session_row()
        self.instance.db.conn.execute("UPDATE sanitized_spool SET role='assistant' WHERE session_key=?", (row["session_key"],))
        self.instance.db.conn.commit()
        controller._release_terminal_batches(self.instance.db)
        self.assertEqual(self.session_row()["commit_state"], "idle")
        self.assertEqual(len(self.instance.db.spool_rows(row["session_key"], "retained_failed")), 1)

    def test_progress_updates_are_dropped_but_final_response_is_captured(self):
        message = self.codex_message("assistant", "A stable final response with a useful conclusion.")
        message["payload"]["channel"] = "commentary"
        self.assertEqual(controller.parse_safe_event("codex", message), [{"dropped": "transient_progress"}])
        message["payload"]["channel"] = "final"
        self.assertEqual(controller.parse_safe_event("codex", message)[0]["role"], "assistant")

    def test_accepted_task_is_not_reported_completed_until_terminal_readback(self):
        self.stage_one_message()
        self.fake.task_status = "running"
        with patch.object(controller, "JOB_DEADLINE_SECONDS", 1), patch.object(controller, "JOB_POLL_SECONDS", 0.01):
            result = self.instance.once()
        self.assertEqual(result["commit"]["task"]["status"], "running")
        row = self.session_row()
        self.assertEqual(row["task_status"], "running")
        self.assertIsNone(row["last_extract_at"])
        self.fake.task_status = "completed"
        with patch.object(controller, "JOB_DEADLINE_SECONDS", 1), patch.object(controller, "JOB_POLL_SECONDS", 0.01):
            result2 = self.instance.once()
        self.assertEqual(result2["commit"]["status"], "completed")
        self.assertIsNotNone(self.session_row()["last_extract_at"])

    def test_power_loss_requests_cancel_and_keeps_archive_spool(self):
        self.stage_one_message()
        self.fake.task_status = "running"
        powers = iter([
            controller.PowerStatus(True, True, 100, True, 600, True, ()),
            controller.PowerStatus(True, False, 100, True, 10, True, ("not_ac",)),
        ])
        self.instance.power_reader = lambda: next(powers)
        result = self.instance.once()
        self.assertEqual(self.fake.cancel_calls, 1)
        self.assertEqual(result["commit"]["task"]["status"], "cancelled")
        row = self.session_row()
        self.assertEqual(row["task_status"], "cancelled")
        self.assertTrue(row["archive_uri"])
        archived = self.instance.db.spool_rows(row["session_key"], "archive_pending")
        self.assertEqual(len(archived), 1)
        self.assertIsNotNone(archived[0]["content"])

    def test_cancelled_archive_retry_forks_dm05_session_and_never_recommits_empty_live_session(self):
        self.stage_one_message()
        self.fake.task_status = "cancelled"
        self.instance.power_reader = lambda: controller.PowerStatus(True, False, 100, True, 10, True, ("not_ac",))
        # First gate is also closed, so set eligible only for the initial commit,
        # then disconnected for its in-flight cancellation check.
        powers = iter([
            controller.PowerStatus(True, True, 100, True, 600, True, ()),
            controller.PowerStatus(True, False, 100, True, 10, True, ("not_ac",)),
        ])
        self.instance.power_reader = lambda: next(powers)
        result = self.instance.once()
        self.assertEqual(result["commit"]["task"]["status"], "cancelled")
        row = self.session_row()
        self.assertEqual(self.fake.sessions[row["ov_session_id"]]["message_count"], 0)
        self.instance.db.conn.execute(
            "UPDATE source_sessions SET retry_after=0 WHERE session_key=?", (row["session_key"],)
        )
        self.instance.db.conn.commit()
        result = controller._prepare_retry(self.instance.db, self.session_row(), self.fake)
        self.assertEqual(result["status"], "retry_prepared")
        retry_row = self.session_row()
        self.assertTrue(retry_row["ov_session_id"].startswith("dm05-codex-"))
        self.assertIn("-r1", retry_row["ov_session_id"])
        self.assertEqual(self.fake.sessions[row["ov_session_id"]]["message_count"], 0)
        self.assertEqual(self.fake.sessions[retry_row["ov_session_id"]]["message_count"], 1)
        self.assertEqual(self.fake.commit_calls, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
