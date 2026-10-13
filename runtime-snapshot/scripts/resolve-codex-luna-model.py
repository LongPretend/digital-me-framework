#!/usr/bin/env python3
"""Resolve Luna in the current session's native or qualified model namespace."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


TARGET_FAMILIES = ("gpt-6-luna", "gpt-5.6-luna")
SUPPORTED_MAIN_FAMILIES = frozenset(("gpt-5.6-sol", "gpt-6-sol", "gpt-6.1-sol", "gpt-6-astra"))
DIRECT_EXECUTION_PREFIX = "DIRECT_EXECUTION: "
REQUIRED_REASONING_EFFORT = "max"
FAMILY_PATTERN = re.compile(r"gpt-[A-Za-z0-9][A-Za-z0-9.-]*")


class ResolutionError(RuntimeError):
    """A fail-closed model resolution error."""


def current_session_id() -> str:
    session_id = os.environ.get("CODEX_SESSION_ID")
    thread_id = os.environ.get("CODEX_THREAD_ID")
    if session_id and thread_id and session_id != thread_id:
        raise ResolutionError("CODEX_SESSION_ID and CODEX_THREAD_ID disagree")
    if not session_id:
        raise ResolutionError("no active Codex session identity in CODEX_SESSION_ID")
    return session_id


def session_path(session_id: str) -> Path:
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
    sessions_root = codex_home / "sessions"
    if not sessions_root.is_dir():
        raise ResolutionError(f"Codex sessions directory is unavailable: {sessions_root}")
    candidates = sorted(sessions_root.rglob(f"*{session_id}*.jsonl"))
    matches = [path for path in candidates if session_record_id(path) == session_id]
    if matches:
        return max(matches, key=session_record_recency)
    legacy_matches = [
        path for path in candidates if path.stem.endswith(f"-{session_id}")
    ]
    if len(legacy_matches) != 1:
        raise ResolutionError(
            f"expected a resolvable session record for {session_id}, "
            f"found {len(legacy_matches)}"
        )
    return legacy_matches[0]


def session_record_id(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "session_meta":
                    continue
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    return None
                value = payload.get("id") or payload.get("session_id")
                return value if isinstance(value, str) and value else None
    except OSError:
        return None
    return None


def session_record_recency(path: Path) -> tuple[str, int]:
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "session_meta":
                    continue
                payload = event.get("payload")
                timestamp = payload.get("timestamp") if isinstance(payload, dict) else None
                return (timestamp if isinstance(timestamp, str) else "", path.stat().st_mtime_ns)
    except OSError:
        pass
    return ("", 0)


def active_model_from_session(path: Path) -> str:
    active_turn_model: str | None = None
    try:
        with path.open(encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ResolutionError(
                        f"cannot parse session record at line {line_number}: {path}"
                    ) from exc
                if event.get("type") == "turn_context":
                    payload = event.get("payload")
                    model = payload.get("model") if isinstance(payload, dict) else None
                    active_turn_model = model if isinstance(model, str) and model else None
    except (OSError, json.JSONDecodeError) as exc:
        raise ResolutionError(f"cannot read session metadata: {path}") from exc
    if active_turn_model:
        return active_turn_model
    raise ResolutionError("current main-agent model identity unavailable")


def model_profile(model_id: str) -> tuple[str | None, str]:
    if "--" not in model_id:
        if not FAMILY_PATTERN.fullmatch(model_id):
            raise ResolutionError(f"active model identity is not a supported full model ID: {model_id}")
        return None, model_id
    profile, family = model_id.rsplit("--", 1)
    if not profile or not FAMILY_PATTERN.fullmatch(family):
        raise ResolutionError(f"active model identity is not a supported full model ID: {model_id}")
    return profile, family


def live_registry() -> dict[str, dict[str, Any]]:
    codex = os.environ.get("CODEX_CLI_PATH") or shutil.which("codex")
    if not codex:
        raise ResolutionError("codex CLI is unavailable; cannot inspect the live model registry")
    try:
        result = subprocess.run(
            [codex, "debug", "models"],
            capture_output=True,
            check=False,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ResolutionError("codex debug models could not be executed") from exc
    if result.returncode != 0:
        raise ResolutionError("codex debug models returned a non-zero status")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ResolutionError("codex debug models did not return JSON") from exc
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise ResolutionError("codex model registry has no models list")
    registry: dict[str, dict[str, Any]] = {}
    for entry in models:
        if isinstance(entry, dict) and isinstance(entry.get("slug"), str):
            registry[entry["slug"]] = entry
    if not registry:
        raise ResolutionError("codex model registry is empty")
    return registry


def supports_required_reasoning(entry: dict[str, Any]) -> bool:
    levels = entry.get("supported_reasoning_levels")
    return isinstance(levels, list) and any(
        isinstance(level, dict) and level.get("effort") == REQUIRED_REASONING_EFFORT
        for level in levels
    )


def resolve_target(active_model: str, registry: dict[str, dict[str, Any]]) -> str:
    profile, source_family = model_profile(active_model)
    if active_model not in registry:
        raise ResolutionError("active model identity is not present in the live model registry")
    if source_family.endswith("-luna"):
        return f"{DIRECT_EXECUTION_PREFIX}{active_model}"
    if source_family not in SUPPORTED_MAIN_FAMILIES:
        raise ResolutionError(f"unsupported main-agent model family: {source_family}")
    # Native slugs are complete registry IDs. Never invent a profile or switch
    # namespaces when a matching Luna entry is unavailable.
    candidates = tuple(
        f"{profile}--{family}" if profile is not None else family
        for family in TARGET_FAMILIES
    )
    target = next((candidate for candidate in candidates if candidate in registry), None)
    if target is None:
        raise ResolutionError(
            f"{'same-profile' if profile is not None else 'native'} Luna targets "
            f"are absent from the live model registry: {', '.join(candidates)}"
        )
    entry = registry[target]
    if not supports_required_reasoning(entry):
        raise ResolutionError(
            "resolved Luna model does not support required reasoning effort: max"
        )
    return target


def main() -> int:
    argparse.ArgumentParser(
        description="Resolve the current Codex session to native or same-profile GPT-6 Luna, or GPT-5.6 Luna when absent."
    ).parse_args()
    try:
        active_model = active_model_from_session(session_path(current_session_id()))
        print(resolve_target(active_model, live_registry()))
    except ResolutionError as exc:
        print(f"BLOCKER: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
