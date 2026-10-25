#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path


PATH = Path(__file__).with_name("refresh-digital-me-activated-projects.py")
SPEC = importlib.util.spec_from_file_location("refresh_projects", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(MODULE)


class RefreshActivatedProjectsTest(unittest.TestCase):
    @staticmethod
    def make_runtime_root(root):
        spec = importlib.util.spec_from_file_location("activation_fixture", PATH.with_name("activate-digital-me-project.py"))
        activation = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(activation)
        for missing in activation.validate_runtime_root(root):
            missing.parent.mkdir(parents=True, exist_ok=True)
            if missing.parent.name == "scripts":
                missing.write_bytes((PATH.parent / missing.name).read_bytes())
            else:
                missing.write_text("Synthetic runtime fixture.\n")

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
        with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="de-") as rt, tempfile.TemporaryDirectory() as temporary:
            runtime_root = Path(rt)
            self.make_runtime_root(runtime_root)
            project = Path(temporary) / "project"
            project.mkdir()
            def run_with_root(target, flag):
                command = [sys.executable, str(MODULE.INSTALLER), str(target), "--root", str(runtime_root)]
                if flag:
                    command.append(flag)
                return subprocess.run(command, text=True, capture_output=True, check=False)
            with patch.object(MODULE, "run_installer", side_effect=run_with_root):
                installed = MODULE.run_installer(project, "")
            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            content = (project / "AGENTS.md").read_bytes()
            manifest = (project / ".digital-me/runtime-manifest.md").read_bytes()
            valid, reason = MODULE.routing_check(content, manifest)
            self.assertTrue(valid, reason)

            missing_manifest = MODULE.routing_check(content)
            self.assertFalse(missing_manifest[0])
            self.assertEqual(missing_manifest[1], "runtime_manifest_missing")

            old_contract = manifest.replace(b"missed_distillation", b"missing_receipt")
            valid, reason = MODULE.routing_check(content, old_contract)
            self.assertFalse(valid)
            self.assertIn("routing_tokens_missing", reason)
            self.assertIn("missed_distillation", reason)

            unavailable_contract = manifest.replace(
                "不阻塞任务".encode("utf-8"),
                "审计故障旧提示".encode("utf-8"),
            )
            valid, reason = MODULE.routing_check(content, unavailable_contract)
            self.assertFalse(valid)
            self.assertIn("不阻塞任务", reason)


if __name__ == "__main__":
    unittest.main()
