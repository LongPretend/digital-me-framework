#!/usr/bin/env python3
"""Run isolated bootstrap and activation smoke checks."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install.py"


def execute(arguments: list[str]) -> None:
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [sys.executable, "-B", str(INSTALLER), *arguments],
        cwd=ROOT,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"command_failed={arguments}\nstdout={completed.stdout}\nstderr={completed.stderr}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="digital-employee-team-skill-") as temporary:
        base = Path(temporary)
        workspace = base / "workspace"
        project = base / "project"
        project.mkdir()
        os.environ["DIGITAL_ME_STATE_DIR"] = str(base / "state-v4")
        (project / "AGENTS.md").write_text("# Existing project rule\n", encoding="utf-8")

        execute(["bootstrap", "--target", str(workspace), "--agent", "generic", "--dry-run"])
        execute(["bootstrap", "--target", str(workspace), "--agent", "generic"])
        execute(["bootstrap", "--target", str(workspace), "--agent", "generic", "--check"])
        execute(["activate", "--target", str(workspace), "--project", str(project), "--agent", "generic"])
        execute(["activate", "--target", str(workspace), "--project", str(project), "--agent", "generic", "--check"])

        agents_text = (project / "AGENTS.md").read_text(encoding="utf-8")
        if "# Existing project rule" not in agents_text:
            raise RuntimeError("unmanaged_project_content_not_preserved")
        if not (workspace / "private/persona/runtime-core.md").is_file():
            raise RuntimeError("runtime_core_not_initialized")
        session = (project / ".digital-me/session-memory.json").read_text(encoding="utf-8")
        if '"enabled": false' not in session:
            raise RuntimeError("session_memory_default_not_off")
        worker = (project / ".codex/agents/execution-agent.toml").read_text(encoding="utf-8")
        if "\nmodel =" in worker or "model_reasoning_effort" in worker:
            raise RuntimeError("optional_worker_model_pinned")
        hooks = (project / ".codex/hooks.json").read_text(encoding="utf-8")
        if "recall-hook.py" not in hooks:
            raise RuntimeError("receipt_hook_missing")
    print("PASS team_package_smoke")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
