#!/usr/bin/env python3
"""Agent-agnostic entrypoint for the V4 Digital Employee starter."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_ROOT = SKILL_ROOT / "assets" / "starter-template"
SUPPORTED_AGENTS = ("generic", "claude", "workbuddy", "codex")


def run(command: list[str]) -> int:
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(command, cwd=TEMPLATE_ROOT, env=environment, check=False).returncode


def agent_scope(agent: str) -> str:
    return "all" if agent == "generic" else agent


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)

    for mode in ("bootstrap", "openviking-check"):
        sub = subparsers.add_parser(mode)
        sub.add_argument("--target", type=Path, required=True)
        sub.add_argument("--agent", choices=SUPPORTED_AGENTS, default="generic")
        sub.add_argument("--check", action="store_true")
        sub.add_argument("--dry-run", action="store_true")

    activate = subparsers.add_parser("activate")
    activate.add_argument("--target", type=Path, required=True)
    activate.add_argument("--project", type=Path, required=True)
    activate.add_argument("--agent", choices=SUPPORTED_AGENTS, default="generic")
    activate.add_argument("--check", action="store_true")
    activate.add_argument("--dry-run", action="store_true")
    activate.add_argument("--session-memory", choices=("on", "off"))

    args = parser.parse_args()
    if args.check and args.dry_run:
        parser.error("--check and --dry-run are mutually exclusive")
    if not TEMPLATE_ROOT.is_dir():
        print(f"FAIL starter_template_missing path={TEMPLATE_ROOT}")
        return 1
    if sys.version_info < (3, 10):
        print("FAIL python_3_10_or_newer_required")
        return 1

    if args.mode == "bootstrap":
        command = [
            str(TEMPLATE_ROOT / "core/install-core.sh"),
            "--target",
            str(args.target.expanduser()),
        ]
        if args.dry_run:
            command.append("--dry-run")
        result = run(command)
        if result != 0 or args.dry_run:
            return result
        if args.check:
            return run(
                [
                    str(TEMPLATE_ROOT / "core/check-core.sh"),
                    "--target",
                    str(args.target.expanduser()),
                ]
            )
        return 0

    if args.mode == "openviking-check":
        return run(
            [
                str(TEMPLATE_ROOT / "optional/openviking/install-local-openviking.sh"),
                "--workspace",
                str(args.target.expanduser()),
                "--check-only",
            ]
        )

    command = [
        sys.executable,
        "-B",
        str(args.target.expanduser() / "scripts/activate-project.py"),
        str(args.project.expanduser()),
        "--root",
        str(args.target.expanduser()),
        "--agents",
        agent_scope(args.agent),
    ]
    activation_script = args.target.expanduser() / "scripts/activate-project.py"
    if not activation_script.is_file():
        print(
            f"FAIL core_workspace_not_bootstrapped activation_script_missing={activation_script}"
        )
        return 1
    if args.check:
        command.append("--check")
    if args.dry_run:
        command.append("--dry-run")
    if args.session_memory:
        command.extend(["--session-memory", args.session_memory])
    print(
        f"INFO agent={args.agent} mode=activate backend=local "
        "openviking=optional remote_write=disabled"
    )
    return run(command)


if __name__ == "__main__":
    raise SystemExit(main())
