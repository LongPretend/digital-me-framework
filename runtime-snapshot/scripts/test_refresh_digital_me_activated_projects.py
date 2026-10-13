#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PATH = Path(__file__).with_name("refresh-digital-me-activated-projects.py")
SPEC = importlib.util.spec_from_file_location("refresh_projects", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(MODULE)


class RefreshActivatedProjectsTest(unittest.TestCase):
    def make_runtime_root(self, root: Path) -> None:
        required = (
            "AGENTS.md",
            "context/distilled/runtime-brief.md",
            "context/distilled/bootstrap-context.md",
            "context/distilled/communication-brief.md",
            "context/index.md",
            "skills/index.md",
            "private/persona/runtime-core.md",
            "scripts/digital-me-context-pack.sh",
            "scripts/digital-me-recall-hook.py",
            "scripts/digital-me-session-distill.py",
            "scripts/digital-me-session-memory.py",
            "scripts/configure-openviking-session-memory.py",
            "scripts/resolve-codex-luna-model.py",
        )
        for relative in required:
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if relative.startswith("scripts/"):
                shutil.copyfile(PATH.parent / Path(relative).name, destination)
            elif relative == "context/distilled/runtime-brief.md":
                destination.write_text("版本：v1.2\n", encoding="utf-8")
            else:
                destination.write_text("Synthetic runtime fixture.\n", encoding="utf-8")

    def test_allowlist_is_explicit_and_deduplicated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            (project / "AGENTS.md").write_text(
                f"{MODULE.BEGIN.decode()}\nmanaged\n{MODULE.END.decode()}\n",
                encoding="utf-8",
            )
            allowlist = root / "allowlist.json"
            allowlist.write_text(
                json.dumps({"projects": [str(project)]}), encoding="utf-8"
            )
            self.assertEqual(
                MODULE.discover_allowlist(allowlist),
                [project.resolve() / "AGENTS.md"],
            )

    def test_managed_block_change_preserves_unmanaged_digest(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "AGENTS.md"
            path.write_text(
                "user before\n"
                f"{MODULE.BEGIN.decode()}\nv10\n{MODULE.END.decode()}\n"
                "user after\n",
                encoding="utf-8",
            )
            before = MODULE.adapter_unmanaged_digest(path)
            path.write_text(
                "user before\n"
                f"{MODULE.BEGIN.decode()}\nv10.1\n{MODULE.END.decode()}\n"
                "user after\n",
                encoding="utf-8",
            )
            self.assertEqual(before, MODULE.adapter_unmanaged_digest(path))

    def test_managed_hooks_are_excluded_from_unmanaged_digest(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "hooks.json"
            path.write_text(
                json.dumps(
                    {
                        "hooks": {
                            "Stop": [
                                {
                                    "hooks": [
                                        {"type": "command", "command": "user-command"}
                                    ]
                                }
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            before = MODULE.hook_unmanaged_digest(path)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["hooks"]["Stop"].append(
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "python3 digital-me-session-memory.py hook",
                        }
                    ]
                }
            )
            payload["hooks"]["Stop"].append(
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "python3 digital-me-recall-hook.py stop",
                        }
                    ]
                }
            )
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(before, MODULE.hook_unmanaged_digest(path))

    def test_routing_check_requires_nonblocking_receipt_fallback(self):
        with tempfile.TemporaryDirectory(prefix="runtime-fixture-") as runtime_temporary, tempfile.TemporaryDirectory() as temporary:
            runtime_root = Path(runtime_temporary)
            self.make_runtime_root(runtime_root)
            project = Path(temporary) / "project"
            project.mkdir()
            def run_with_root(target: Path, flag: str) -> subprocess.CompletedProcess[str]:
                command = [sys.executable, str(MODULE.INSTALLER), str(target), "--root", str(runtime_root)]
                if flag:
                    command.append(flag)
                return subprocess.run(command, text=True, capture_output=True, check=False)

            with patch.object(MODULE, "run_installer", side_effect=run_with_root):
                installed = MODULE.run_installer(project, "")
            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            content = (project / "AGENTS.md").read_bytes()
            valid, reason = MODULE.routing_check(content)
            self.assertTrue(valid, reason)

            old_contract = content.replace(b"missed_distillation", b"missing_receipt")
            valid, reason = MODULE.routing_check(old_contract)
            self.assertFalse(valid)
            self.assertIn("routing_tokens_missing", reason)
            self.assertIn("missed_distillation", reason)

            unavailable_contract = content.replace(
                "不输出补录命令或伪造 receipt".encode("utf-8"),
                "审计故障旧提示".encode("utf-8"),
            )
            valid, reason = MODULE.routing_check(unavailable_contract)
            self.assertFalse(valid)
            self.assertIn("不输出补录命令或伪造 receipt", reason)


if __name__ == "__main__":
    unittest.main()
