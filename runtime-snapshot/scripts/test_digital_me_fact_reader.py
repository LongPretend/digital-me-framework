#!/usr/bin/env python3
import contextlib
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("digital-me-fact-reader.py")


class FactReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "workspace"
        (self.root / "context").mkdir(parents=True)
        self.fact = self.root / "context" / "runtime.md"
        self.fact.write_text("# Runtime\n\n中文事实内容。\n", encoding="utf-8")
        spec = importlib.util.spec_from_file_location("fact_reader_under_test", SCRIPT)
        self.mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        sys.modules[spec.name] = self.mod
        spec.loader.exec_module(self.mod)
        self.mod.ROOT = self.root
        self.mod.STATE_DIR = Path(self.tmp.name) / "state"
        self.mod.STATE_PATH = self.mod.STATE_DIR / "state-v3.json"
        self.mod.READ_CACHE = self.mod.STATE_DIR / "fact-read-cache.json"
        self.mod.audit.ROOT = Path(self.tmp.name) / "audit"
        self.mod.audit.DB = self.mod.audit.ROOT / "recall-audit.sqlite3"
        rel = "context/runtime.md"
        digest = self.mod.sha(self.fact)
        self.uri = "viking://resources/digital-me/v2/context/runtime/runtime.md"
        self.mod.STATE_DIR.mkdir()
        self.mod.STATE_PATH.write_text(json.dumps({"items": {rel: {"status": "active", "scope": "workspace", "uri": self.uri, "sha256": digest}}}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, *args):
        output = io.StringIO()
        with patch.object(sys, "argv", [str(SCRIPT), *args]), contextlib.redirect_stdout(output):
            self.assertEqual(self.mod.main(), 0)
        lines = output.getvalue().splitlines()
        return json.loads(lines[0]), "\n".join(lines[1:])

    def test_first_read_uses_matching_ov_l2(self):
        digest = self.mod.sha(self.fact)
        with patch.object(self.mod, "ov_get", return_value=(self.fact.read_text(encoding="utf-8"), digest)):
            receipt, body = self.invoke("context/runtime.md", "--task-key", "runtime", "--thread-id", "thread-a", "--turn-id", "turn-a")
        self.assertEqual(receipt["source"], "openviking-l2")
        self.assertFalse(receipt["duplicate_suppressed"])
        self.assertIn("中文事实内容", body)

    def test_duplicate_is_scoped_to_thread_task_and_identity(self):
        digest = self.mod.sha(self.fact)
        with patch.object(self.mod, "ov_get", return_value=(self.fact.read_text(encoding="utf-8"), digest)):
            first, _ = self.invoke("context/runtime.md", "--task-key", "runtime", "--thread-id", "thread-a")
            second, body = self.invoke("context/runtime.md", "--task-key", "runtime", "--thread-id", "thread-a")
            third, body_other = self.invoke("context/runtime.md", "--task-key", "runtime", "--thread-id", "thread-b")
        self.assertFalse(first["duplicate_suppressed"])
        self.assertTrue(second["duplicate_suppressed"])
        self.assertEqual(body, "")
        self.assertFalse(third["duplicate_suppressed"])
        self.assertIn("中文事实内容", body_other)

    def test_force_local_and_verify_have_distinct_contracts(self):
        digest = self.mod.sha(self.fact)
        with patch.object(self.mod, "ov_get", return_value=("remote", digest)) as get:
            forced, forced_body = self.invoke("context/runtime.md", "--task-key", "force", "--thread-id", "t-force", "--force-local")
            verified, verified_body = self.invoke("context/runtime.md", "--task-key", "verify", "--thread-id", "t-verify", "--force-local", "--verify")
        self.assertEqual(get.call_count, 1)
        self.assertEqual(forced["source"], "local-canonical")
        self.assertIsNone(forced["ov_sha256"])
        self.assertIn("中文事实内容", forced_body)
        self.assertEqual(verified["source"], "local-canonical")
        self.assertEqual(verified["ov_sha256"], digest)
        self.assertIn("中文事实内容", verified_body)

    def test_mismatch_falls_back_and_old_cache_is_pruned(self):
        self.mod.READ_CACHE.parent.mkdir(parents=True, exist_ok=True)
        self.mod.READ_CACHE.write_text(json.dumps({"old": {"updated_at": time.time() - 15 * 86400}}), encoding="utf-8")
        with patch.object(self.mod, "ov_get", return_value=("stale", "0" * 64)):
            receipt, _ = self.invoke("context/runtime.md", "--task-key", "fallback", "--thread-id", "thread-f")
        self.assertTrue(receipt["fallback"])
        self.assertEqual(receipt["source"], "local-canonical")
        cache = json.loads(self.mod.READ_CACHE.read_text(encoding="utf-8"))
        self.assertNotIn("old", cache)


if __name__ == "__main__":
    unittest.main()
