#!/usr/bin/env python3
from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class AdapterTest(unittest.TestCase):
    def test_three_adapters_are_thin(self) -> None:
        for agent in ("codex", "claude", "workbuddy"):
            text = (ROOT / "adapters" / agent / "README.md").read_text(encoding="utf-8")
            self.assertIn("thin", text.lower())
            self.assertNotIn("private context 原文", text)
            self.assertNotIn("api_key" + "=", text.lower())


if __name__ == "__main__":
    unittest.main()
