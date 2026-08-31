#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


PACKAGE = Path(__file__).resolve().parents[1]


class CoreTest(unittest.TestCase):
    def test_install_and_check_without_openviking(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "Digital Employee"
            env = os.environ.copy()
            env["DIGITAL_ME_STATE_DIR"] = str(Path(temp) / "state-v4")
            install = subprocess.run(
                [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(install.returncode, 0, install.stderr)
            check = subprocess.run(
                [str(PACKAGE / "core/check-core.sh"), "--target", str(workspace)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            config = json.loads((workspace / "config/runtime.json").read_text())
            self.assertEqual(config["runtime_version"], "4.1.0")
            self.assertEqual(config["schema_version"], 2)
            self.assertEqual(config["recall_backend"], "local")
            self.assertFalse(config["openviking"]["enabled"])
            self.assertFalse(config["session_memory_default"])

    def test_activation_all_agents(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "Digital Employee"
            project = Path(temp) / "project"
            subprocess.run(
                [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
                env={**os.environ, "DIGITAL_ME_STATE_DIR": str(Path(temp) / "state-v4")},
                check=True,
            )
            project.mkdir()
            result = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/activate-project.py"),
                    str(project),
                    "--agents",
                    "all",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for relative in ("AGENTS.md", "CLAUDE.md", ".workbuddy/digital-me.md"):
                self.assertIn("DIGITAL ME V4 ACTIVATION", (project / relative).read_text())
            session = json.loads(
                (project / ".digital-me/session-memory.json").read_text(encoding="utf-8")
            )
            self.assertFalse(session["enabled"])
            worker = (project / ".codex/agents/execution-agent.toml").read_text(
                encoding="utf-8"
            )
            self.assertIn("OPTIONAL BOUNDED WORKER", worker)
            self.assertNotRegex(worker, r"(?m)^(model|model_reasoning_effort)\s*=")
            codex_hooks = json.loads(
                (project / ".codex/hooks.json").read_text(encoding="utf-8")
            )
            commands = [
                hook["command"]
                for entries in codex_hooks["hooks"].values()
                for entry in entries
                for hook in entry["hooks"]
            ]
            self.assertTrue(any("recall-hook.py" in command for command in commands))
            self.assertFalse(any("session-memory.py" in command for command in commands))
            check = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/activate-project.py"),
                    str(project),
                    "--agents",
                    "all",
                    "--check",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_activation_dry_run_preserves_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "Digital Employee"
            project = Path(temp) / "project"
            project.mkdir()
            (project / "AGENTS.md").write_text("# User rule\n", encoding="utf-8")
            env = {**os.environ, "DIGITAL_ME_STATE_DIR": str(Path(temp) / "state")}
            subprocess.run(
                [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            result = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/activate-project.py"),
                    str(project),
                    "--agents",
                    "all",
                    "--dry-run",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((project / "AGENTS.md").read_text(), "# User rule\n")
            self.assertFalse((project / ".digital-me").exists())

    def test_session_memory_requires_verified_openviking(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "Digital Employee"
            project = Path(temp) / "project"
            project.mkdir()
            env = {**os.environ, "DIGITAL_ME_STATE_DIR": str(Path(temp) / "state")}
            subprocess.run(
                [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            blocked = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/activate-project.py"),
                    str(project),
                    "--session-memory",
                    "on",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("requires_verified_openviking", blocked.stdout)
            config_path = workspace / "config/runtime.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["openviking"]["enabled"] = True
            config["openviking"]["verified_at"] = "2026-08-31T00:00:00+00:00"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            enabled = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/activate-project.py"),
                    str(project),
                    "--session-memory",
                    "on",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(enabled.returncode, 0, enabled.stdout + enabled.stderr)
            self.assertTrue(
                json.loads(
                    (project / ".digital-me/session-memory.json").read_text(
                        encoding="utf-8"
                    )
                )["enabled"]
            )

    def test_unmanaged_worker_conflict_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "Digital Employee"
            project = Path(temp) / "project"
            worker = project / ".codex/agents/execution-agent.toml"
            worker.parent.mkdir(parents=True)
            worker.write_text('name = "user-owned"\n', encoding="utf-8")
            env = {**os.environ, "DIGITAL_ME_STATE_DIR": str(Path(temp) / "state")}
            subprocess.run(
                [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            result = subprocess.run(
                [
                    "python3",
                    str(workspace / "scripts/activate-project.py"),
                    str(project),
                    "--agents",
                    "codex",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unmanaged_execution_agent_conflict", result.stdout)
            self.assertEqual(worker.read_text(), 'name = "user-owned"\n')

    def test_v4_0_upgrade_preserves_private_and_creates_backup(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "Digital Employee"
            (workspace / "context/distilled").mkdir(parents=True)
            (workspace / "config").mkdir()
            (workspace / "private/persona").mkdir(parents=True)
            (workspace / "context/distilled/runtime-brief.md").write_bytes(
                (PACKAGE / "tests/fixtures/v4.0-runtime-brief.md").read_bytes()
            )
            (workspace / "config/runtime.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "runtime_version": "4.0.0",
                        "recall_backend": "local",
                        "openviking": {"enabled": False},
                    }
                ),
                encoding="utf-8",
            )
            private = workspace / "private/persona/current.md"
            private.write_text("user private marker\n", encoding="utf-8")
            env = {**os.environ, "DIGITAL_ME_STATE_DIR": str(Path(temp) / "state")}
            result = subprocess.run(
                [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(private.read_text(), "user private marker\n")
            self.assertIn(
                "版本：v4.1",
                (workspace / "context/distilled/runtime-brief.md").read_text(),
            )
            backup = (
                workspace
                / ".digital-me/upgrade-backup/4.0.0-to-4.1.0/manifest.json"
            )
            self.assertTrue(backup.is_file())

    def test_unknown_package_owned_change_is_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "Digital Employee"
            (workspace / "context/distilled").mkdir(parents=True)
            (workspace / "config").mkdir()
            runtime = workspace / "context/distilled/runtime-brief.md"
            runtime.write_text("user customized runtime\n", encoding="utf-8")
            (workspace / "config/runtime.json").write_text(
                json.dumps({"runtime_version": "4.0.0"}), encoding="utf-8"
            )
            result = subprocess.run(
                [str(PACKAGE / "core/install-core.sh"), "--target", str(workspace)],
                env={**os.environ, "DIGITAL_ME_STATE_DIR": str(Path(temp) / "state")},
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("managed_file_conflict", result.stdout)
            self.assertEqual(runtime.read_text(), "user customized runtime\n")


if __name__ == "__main__":
    unittest.main()
