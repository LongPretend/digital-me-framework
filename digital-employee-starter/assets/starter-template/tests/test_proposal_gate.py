#!/usr/bin/env python3
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


PACKAGE = Path(__file__).resolve().parents[1]


class ProposalGateTest(unittest.TestCase):
    def test_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = Path(temp) / "state"
            env = {**os.environ, "DIGITAL_ME_STATE_DIR": str(state)}
            command = [
                "python3",
                str(PACKAGE / "core/proposal-gate/proposal_gate.py"),
                "--root",
                str(root),
                "create",
                "--title",
                "Stable workflow",
                "--summary",
                "A reusable workflow.",
                "--dedup-key",
                "stable-workflow",
            ]
            first = subprocess.run(command, env=env, text=True, capture_output=True, check=False)
            second = subprocess.run(command, env=env, text=True, capture_output=True, check=False)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn('"duplicate": true', second.stdout)
            self.assertEqual(len(list((root / "proposals/candidates").glob("*.md"))), 1)


if __name__ == "__main__":
    unittest.main()
