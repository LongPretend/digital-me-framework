#!/usr/bin/env python3

import hashlib
import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("audit-codex-session-catalog.py")
SPEC = importlib.util.spec_from_file_location("catalog_audit", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules["catalog_audit"] = MODULE
SPEC.loader.exec_module(MODULE)


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CatalogAuditTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state_db = self.root / "state.sqlite"
        self.catalog_db = self.root / "catalog.db"
        self.global_state = self.root / "global.json"
        self._create_state()
        self._create_catalog()
        self.global_state.write_text(
            json.dumps(
                {
                    "electron-persisted-atom-state": {
                        "thread-project-assignments": {
                            "native": {"projectId": "project-a"}
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def _create_state(self):
        connection = sqlite3.connect(self.state_db)
        connection.execute(
            """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                rollout_path TEXT,
                created_at INTEGER,
                updated_at INTEGER,
                created_at_ms INTEGER,
                updated_at_ms INTEGER,
                cwd TEXT,
                title TEXT,
                name TEXT,
                preview TEXT,
                archived INTEGER,
                history_mode TEXT,
                thread_source TEXT,
                project_id TEXT
            )
            """
        )
        rows = [
            (
                "native",
                "/x/rollout-2026-08-01T10-00-00-019f02e0-9725-7452-832c-c11063ad34d4.jsonl",
                100,
                200,
                100000,
                200000,
                "/workspace",
                "Original",
                None,
                "same first user message",
                0,
                "legacy",
                "user",
                None,
            ),
            (
                "mirror",
                "/x/rollout-2026-08-01T10-00-00-8ac5ffb2-8917-541c-995a-43b524d3a81d.jsonl",
                100,
                190,
                100000,
                190000,
                "/workspace",
                "Friendly",
                None,
                "same first user message",
                0,
                "legacy",
                "user",
                None,
            ),
            (
                "different-a",
                "/x/rollout-a.jsonl",
                100,
                100,
                100000,
                100000,
                "/other",
                "A",
                None,
                "first unique message",
                0,
                "legacy",
                "user",
                None,
            ),
            (
                "different-b",
                "/x/rollout-b.jsonl",
                100,
                100,
                100000,
                100000,
                "/other",
                "B",
                None,
                "second unrelated message",
                0,
                "legacy",
                "user",
                None,
            ),
            (
                "archived",
                "/x/rollout-2026-08-01T10-00-00-archived.jsonl",
                100,
                100,
                100000,
                100000,
                "/workspace",
                "Archived",
                None,
                "same first user message",
                1,
                "legacy",
                "user",
                None,
            ),
        ]
        connection.executemany(
            "INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows
        )
        connection.commit()
        connection.close()

    def _create_catalog(self):
        connection = sqlite3.connect(self.catalog_db)
        connection.execute(
            """
            CREATE TABLE local_thread_catalog (
                host_id TEXT,
                thread_id TEXT,
                display_title TEXT,
                cwd TEXT,
                source_kind TEXT,
                source_detail TEXT,
                thread_source TEXT,
                project_id TEXT,
                conversation_origin TEXT,
                source_created_at REAL,
                source_updated_at REAL,
                source_recency_at REAL,
                missing_candidate INTEGER
            )
            """
        )
        rows = [
            ("local", "native", "Shared", "/workspace", "vscode", None, None, None, None, 100, 200, 200, 0),
            ("local", "mirror", "Shared", "/workspace", "vscode", None, None, None, None, 100, 190, 190, 0),
            ("local", "archived", "Shared", "/workspace", "vscode", None, None, None, None, 100, 100, 100, 0),
            ("local", "different-a", "Same title", "/other", "vscode", None, None, None, None, 100, 100, 100, 0),
            ("local", "different-b", "Same title", "/other", "vscode", None, None, None, None, 100, 100, 100, 0),
        ]
        connection.executemany(
            "INSERT INTO local_thread_catalog VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        connection.commit()
        connection.close()

    def test_strong_evidence_only_and_current_thread_wins(self):
        before_state = file_hash(self.state_db)
        before_catalog = file_hash(self.catalog_db)
        result = MODULE.audit(
            self.state_db, self.catalog_db, self.global_state, "mirror"
        )
        self.assertEqual(result["candidate_count"], 1)
        candidate = result["candidates"][0]
        self.assertEqual(candidate["display_title"], "Shared")
        self.assertEqual(candidate["recommended_keep"], "mirror")
        self.assertEqual(candidate["recommended_archive"], ["native"])
        self.assertTrue(candidate["evidence"]["same_preview"])
        self.assertTrue(candidate["evidence"]["same_rollout_origin"])
        self.assertEqual(before_state, file_hash(self.state_db))
        self.assertEqual(before_catalog, file_hash(self.catalog_db))

    def test_title_only_match_is_not_candidate(self):
        result = MODULE.audit(
            self.state_db, self.catalog_db, self.global_state, ""
        )
        titles = {item["display_title"] for item in result["candidates"]}
        self.assertNotIn("Same title", titles)


if __name__ == "__main__":
    unittest.main()
