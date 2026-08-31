#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path


PACKAGE = Path(__file__).resolve().parents[1]


class RuntimeV41Test(unittest.TestCase):
    def install(self, base: Path) -> tuple[Path, dict[str, str]]:
        workspace = base / "workspace"
        env = {**os.environ, "DIGITAL_ME_STATE_DIR": str(base / "state")}
        subprocess.run(
            [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        return workspace, env

    def test_recall_hydration_and_exact_turn_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            workspace, env = self.install(base)
            project_context = workspace / "context/projects/demo.md"
            project_context.write_text(
                "# Demo\n\nWorkflow owner and acceptance criteria.\n", encoding="utf-8"
            )
            prompt = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/recall-hook.py"),
                    "--root",
                    str(workspace),
                    "prompt",
                ],
                input=json.dumps({"thread_id": "thread-a", "prompt": "workflow owner"}),
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(prompt.returncode, 0, prompt.stderr)
            turn_id = json.loads(prompt.stdout)["turn_id"]
            pack = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/context-pack-local.py"),
                    "--root",
                    str(workspace),
                    "--state-dir",
                    str(base / "state"),
                    "--thread-id",
                    "thread-a",
                    "--turn-id",
                    turn_id,
                    "--hydrate",
                    "workflow owner",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(pack.returncode, 0, pack.stderr)
            self.assertIn("L2 hydration", pack.stdout)
            distill = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/session-distill.py"),
                    "--root",
                    str(workspace),
                    "record",
                    "--thread-id",
                    "thread-a",
                    "--turn-id",
                    turn_id,
                    "--outcome",
                    "no_change",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(distill.returncode, 0, distill.stderr)
            self.assertEqual(json.loads(distill.stdout)["display"], "Digital Me 更新建议：无新增")
            database = base / "state/digital-me.sqlite3"
            with sqlite3.connect(database) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM recalls").fetchone()[0], 1)
                self.assertGreater(
                    connection.execute("SELECT COUNT(*) FROM recall_candidates").fetchone()[0],
                    0,
                )
                self.assertGreater(
                    connection.execute("SELECT COUNT(*) FROM hydrations").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM distillations").fetchone()[0],
                    1,
                )

    def test_receipt_hook_blocks_once_then_defers(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            workspace, env = self.install(base)
            subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/recall-hook.py"),
                    "--root",
                    str(workspace),
                    "prompt",
                ],
                input=json.dumps({"thread_id": "thread-b", "prompt": "substantive task"}),
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            command = [
                "python3",
                str(workspace / "scripts/recall-hook.py"),
                "--root",
                str(workspace),
                "stop",
            ]
            first = subprocess.run(
                command,
                input=json.dumps({"thread_id": "thread-b"}),
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            second = subprocess.run(
                command,
                input=json.dumps({"thread_id": "thread-b"}),
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(first.returncode, 2)
            self.assertEqual(second.returncode, 0)
            with sqlite3.connect(base / "state/digital-me.sqlite3") as connection:
                outcome = connection.execute(
                    "SELECT outcome FROM distillations ORDER BY created_at DESC LIMIT 1"
                ).fetchone()[0]
            self.assertEqual(outcome, "deferred")

    def test_pending_proposal_never_downgrades(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            workspace, env = self.install(base)
            command = [
                "python3",
                str(workspace / "scripts/session-distill.py"),
                "--root",
                str(workspace),
                "record",
                "--project",
                "Demo",
                "--topic",
                "Stable workflow",
                "--target",
                "context/demo.md",
                "--dedup-key",
                "stable-workflow",
                "--evidence",
                "source",
            ]
            subprocess.run(
                [*command, "--thread-id", "one", "--outcome", "pending_created"],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            updated = subprocess.run(
                [*command, "--thread-id", "two", "--outcome", "candidate_updated"],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(updated.returncode, 0, updated.stderr)
            self.assertEqual(json.loads(updated.stdout)["outcome"], "pending_updated")


if __name__ == "__main__":
    unittest.main()
