#!/usr/bin/env python3
"""Configure and verify the local OpenViking long-term memory extractor."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path


RUNTIME = Path(os.environ.get("DIGITAL_ME_OV_RUNTIME_DIR", str(Path.home() / ".local/share/digital-me/openviking")))
CONFIG = RUNTIME / "config/ov.conf"
COMPRESSOR_CANDIDATES = (
    RUNTIME / "venv/lib/python3.12/site-packages/openviking/session/compressor_v3.py",
    RUNTIME / "venv/lib/python3.12/site-packages/openviking/session/compressor_v2.py",
)
OLLAMA_BIN = os.environ.get("DIGITAL_ME_OLLAMA_BIN") or shutil.which("ollama") or "ollama"
MODEL = "ollama/qwen3.5:4b"
QUERY_PLANNER = os.environ.get("DIGITAL_ME_OV_QUERY_PLANNER", "ollama/example-intent-model")
OLD_BLOCK = """        return ExtractLoop(
            vlm=vlm,
            viking_fs=viking_fs,
            ctx=ctx,
            context_provider=context_provider,
            isolation_handler=isolation_handler,
        )"""
NEW_BLOCK = """        return ExtractLoop(
            vlm=vlm,
            viking_fs=viking_fs,
            ctx=ctx,
            context_provider=context_provider,
            isolation_handler=isolation_handler,
            thinking=True,
        )"""


def compressor_path() -> Path:
    for candidate in COMPRESSOR_CANDIDATES:
        if candidate.is_file():
            return candidate
    return COMPRESSOR_CANDIDATES[0]


def atomic_write(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def model_installed() -> bool:
    if not Path(OLLAMA_BIN).is_file():
        return False
    result = subprocess.run(
        [OLLAMA_BIN, "list"], text=True, capture_output=True, check=False
    )
    return result.returncode == 0 and "qwen3.5:4b" in result.stdout


def check() -> tuple[bool, list[str]]:
    failures = []
    if not CONFIG.is_file():
        failures.append(f"missing_config:{CONFIG}")
    else:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        if data.get("vlm", {}).get("model") != MODEL:
            failures.append("vlm_model_drift")
        if data.get("vlm", {}).get("extra_request_body", {}).get("think") is not True:
            failures.append("vlm_thinking_disabled")
        if data.get("query_planner", {}).get("model") != QUERY_PLANNER:
            failures.append("query_planner_drift")
        if data.get("log", {}).get("level") != "WARNING":
            failures.append("log_level_not_warning")
    compressor = compressor_path()
    if not compressor.is_file():
        failures.append("compressor_module_missing")
    elif NEW_BLOCK not in compressor.read_text(encoding="utf-8"):
        failures.append("compressor_thinking_patch_missing")
    if not model_installed():
        failures.append("qwen3.5_4b_missing")
    try:
        with urllib.request.urlopen("http://127.0.0.1:1933/health", timeout=3) as response:
            health = json.load(response)
        if not health.get("healthy"):
            failures.append("openviking_unhealthy")
    except Exception:
        failures.append("openviking_unreachable")
    return not failures, failures


def apply() -> None:
    if not model_installed():
        raise RuntimeError("qwen3.5:4b is not installed; run: ollama pull qwen3.5:4b")
    compressor = compressor_path()
    if not compressor.is_file():
        raise RuntimeError(f"OpenViking compressor module not found: {compressor}")
    config_backup = CONFIG.with_name("ov.conf.pre-v101-memory-20260817")
    compressor_backup = compressor.with_name(
        f"{compressor.name}.pre-v101-memory-20260817"
    )
    if not config_backup.exists():
        shutil.copy2(CONFIG, config_backup)
    if not compressor_backup.exists():
        shutil.copy2(compressor, compressor_backup)

    data = json.loads(CONFIG.read_text(encoding="utf-8"))
    data.setdefault("vlm", {})["model"] = MODEL
    data["vlm"].setdefault("extra_request_body", {})["think"] = True
    data.setdefault("query_planner", {})["model"] = QUERY_PLANNER
    data["log"] = {
        "level": "WARNING",
        "output": "stdout",
        "format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    }
    atomic_write(CONFIG, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    source = compressor.read_text(encoding="utf-8")
    if NEW_BLOCK not in source:
        if OLD_BLOCK not in source:
            raise RuntimeError("OpenViking compressor patch target drifted")
        atomic_write(compressor, source.replace(OLD_BLOCK, NEW_BLOCK, 1))

    subprocess.run(
        [
            "launchctl",
            "kickstart",
            "-k",
            f"gui/{os.getuid()}/org.digitalme.openviking",
        ],
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not args.check:
        apply()
    ok, failures = check()
    if ok:
        print("PASS openviking_session_memory_runtime")
        return 0
    for failure in failures:
        print(f"FAIL {failure}")
    return 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ov_v05_router import dispatch as _ov05_dispatch
    _ov05_code = _ov05_dispatch('check', sys.argv[1:])
    if _ov05_code is not None:
        raise SystemExit(_ov05_code)

    raise SystemExit(main())
