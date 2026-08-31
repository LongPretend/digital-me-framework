#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


PACKAGE = Path(__file__).resolve().parents[1]


class LocalIndexTest(unittest.TestCase):
    def test_fts_or_like_search_and_local_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "workspace"
            state = Path(temp) / "state"
            (root / "context/projects").mkdir(parents=True)
            (root / "skills/demo").mkdir(parents=True)
            (root / "config").mkdir()
            (root / "context/projects/demo.md").write_text("# Demo Project\n\nPrice Bidding workflow and owner review.\n")
            (root / "skills/demo/SKILL.md").write_text(
                "---\nname: demo\ndescription: Demo portable skill\n---\n# Demo\n"
            )
            (root / "config/runtime.json").write_text(
                json.dumps({"recall_backend": "local", "openviking": {"enabled": False}})
            )
            env = {**os.environ, "DIGITAL_ME_STATE_DIR": str(state)}
            index = subprocess.run(
                [
                    "python3",
                    str(PACKAGE / "core/local-index-builder.py"),
                    "--root",
                    str(root),
                    "index",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(index.returncode, 0, index.stderr)
            search = subprocess.run(
                [
                    "python3",
                    str(PACKAGE / "core/local-index-builder.py"),
                    "--root",
                    str(root),
                    "search",
                    "Price Bidding",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(search.returncode, 0, search.stderr)
            self.assertIn("demo.md", search.stdout)
            pack = subprocess.run(
                [
                    "python3",
                    str(PACKAGE / "core/context-pack-local.py"),
                    "--root",
                    str(root),
                    "--state-dir",
                    str(state),
                    "--hydrate",
                    "--task-key",
                    "test-local",
                    "Price Bidding workflow",
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(pack.returncode, 0, pack.stderr)
            self.assertIn("backend=local", pack.stdout)
            self.assertIn("Demo Project", pack.stdout)


if __name__ == "__main__":
    unittest.main()
