#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(os.environ.get("DIGITAL_ME_ROOT", str(Path(__file__).resolve().parents[1])))
POLICY_PATH = Path(os.environ.get("DIGITAL_ME_OV_SYNC_POLICY", str(ROOT / "examples/sync-policy.example.json")))
SEMANTIC_CANDIDATE_SCRIPT = ROOT / "scripts/openviking-semantic-candidates.py"
OV_BIN = Path(os.environ.get("DIGITAL_ME_OV_BIN", str(Path.home() / ".local/share/digital-me/openviking/venv/bin/ov")))
STATE_PATH = Path(os.environ.get(
    "DIGITAL_ME_OV_STATE_PATH",
    str(Path.home() / ".local/state/digital-me/openviking-sync/state-v3.json"),
))
MANIFEST_PATH = Path(os.environ.get(
    "DIGITAL_ME_OV_MANIFEST_PATH",
    str(Path.home() / ".local/state/digital-me/openviking-sync/manifest-v3.json"),
))
MANAGED_SYNC_ALERT_PATH = Path(os.environ.get("DIGITAL_ME_OV_ALERT_PATH", str(Path.home() / ".local/state/digital-me/openviking-sync/last-failure.alert")))
LOCAL_CONFIG = Path(
    os.environ.get(
        "OPENVIKING_LOCAL_CLI_CONFIG_FILE",
        str(Path.home() / ".openviking/ovcli.conf.local"),
    )
)
V2_BASE = os.environ.get("DIGITAL_ME_OV_TARGET_BASE", "viking://resources/digital-me/v2").rstrip("/")
V1_WORKSPACE_BASE = "viking://resources/digital-me/workspace/managed"
V1_PRIVATE_BASE = "viking://resources/digital-me/private/managed"
STATE_VERSION = 3
BATCH_SIZE = 25
QUEUE_WAIT_BUDGET_SECONDS = 600
PROCESSING_MODE = os.environ.get(
    "DIGITAL_ME_OV_SYNC_PROCESSING_MODE", "vectors_only"
).strip().lower()
if PROCESSING_MODE not in {"vectors_only", "semantic_and_vectors"}:
    raise ValueError(
        "DIGITAL_ME_OV_SYNC_PROCESSING_MODE must be vectors_only or semantic_and_vectors"
    )
HISTORICAL_QUEUE_ERROR_BASELINE = {
    "embedding_errors": 117,
    "semantic_errors": 0,
    "semantic_nodes_errors": 0,
}
MIGRATION_LOCK = Path(os.environ.get(
    "DIGITAL_ME_OV_MIGRATION_LOCK",
    str(Path.home() / ".local/state/digital-me/openviking-sync/migration.lock"),
))

SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9_]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"BEGIN\s+(?:RSA|OPENSSH|EC|DSA|PRIVATE)\s+PRIVATE KEY", re.I),
]


@dataclass(frozen=True)
class Asset:
    source: Path
    relative: str
    scope: str
    uri: str
    sha256: str
    size: int
    tags: dict[str, str]
    metadata_template_version: int
    blocked_reason: str | None = None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def clear_resolved_managed_sync_alert(
    *,
    command: str,
    scope: str,
    paths: list[str],
    errors: list[str],
    started_at_ns: int,
) -> bool:
    if command != "reconcile" or scope != "all" or paths or errors:
        return False
    alert_path = MANAGED_SYNC_ALERT_PATH
    if not alert_path.is_file():
        return False
    lock_path = alert_path.with_name(alert_path.name + ".lock")
    try:
        lock_path.mkdir()
    except OSError:
        return False
    try:
        text = alert_path.read_text(encoding="utf-8")
        fields = dict(
            line.split("=", 1)
            for line in text.splitlines()
            if "=" in line
        )
        if fields.get("scope") not in {"workspace", "private", "all"}:
            return False
        alert_time = datetime.fromisoformat(fields["time"].replace("Z", "+00:00"))
        if alert_time.tzinfo is None:
            return False
        if int(alert_time.timestamp()) > started_at_ns // 1_000_000_000:
            return False
        if alert_path.stat().st_mtime_ns >= started_at_ns:
            return False
        alert_path.unlink()
        return True
    except (OSError, KeyError, ValueError):
        return False
    finally:
        try:
            lock_path.rmdir()
        except OSError:
            pass


def load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def load_policy() -> dict[str, Any]:
    data = load_json(POLICY_PATH, {})
    if data.get("version") != 3:
        raise ValueError(f"Unsupported sync policy version: {data.get('version')}")
    return data


def load_state() -> dict[str, Any]:
    state = load_json(
        STATE_PATH,
        {
            "version": STATE_VERSION,
            "last_attempt": None,
            "last_success": None,
            "last_full_sync_success": None,
            "last_reconcile_success": None,
            "last_incremental_success": None,
            "index_version": None,
            "items": {},
            "orphaned_uris": [],
            "queue_error_baseline": dict(HISTORICAL_QUEUE_ERROR_BASELINE),
            "queue_counters_before": None,
            "queue_counters_after": None,
            "queue_error_delta": {},
            "queue_work_after": None,
            "queue_gate_work_after": None,
            "processing_mode": PROCESSING_MODE,
            "embedding_error_delta": 0,
            "embedding_recovery_proven": False,
            "semantic_status": "unknown",
            "semantic_pending": None,
            "semantic_checked_at": None,
            "semantic_wait_seconds": 0,
            "last_sync_changes": [],
        },
    )
    state.setdefault("version", STATE_VERSION)
    state.setdefault("queue_error_baseline", dict(HISTORICAL_QUEUE_ERROR_BASELINE))
    state.setdefault("queue_counters_before", None)
    state.setdefault("queue_counters_after", None)
    state.setdefault("queue_error_delta", {})
    state.setdefault("queue_work_after", None)
    state.setdefault("queue_gate_work_after", None)
    state.setdefault("processing_mode", PROCESSING_MODE)
    state.setdefault("embedding_error_delta", 0)
    state.setdefault("embedding_recovery_proven", False)
    state.setdefault("semantic_status", "unknown")
    state.setdefault("semantic_pending", None)
    state.setdefault("semantic_checked_at", None)
    state.setdefault("semantic_wait_seconds", 0)
    state.setdefault("last_sync_changes", [])
    return state


def save_state(state: dict[str, Any]) -> None:
    try:
        parent_created = not STATE_PATH.parent.exists()
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        if parent_created:
            os.chmod(STATE_PATH.parent, 0o700)
        elif (STATE_PATH.parent.stat().st_mode & 0o777) != 0o700:
            try:
                os.chmod(STATE_PATH.parent, 0o700)
            except OSError:
                if (STATE_PATH.parent.stat().st_mode & 0o777) != 0o700:
                    raise
    except OSError:
        raise RuntimeError(f"runtime state directory unavailable: {STATE_PATH.parent}")
    payload = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=STATE_PATH.parent, delete=False) as handle:
            handle.write(payload)
            temp_name = handle.name
        Path(temp_name).replace(STATE_PATH)
        try:
            os.chmod(STATE_PATH, 0o600)
        except OSError:
            if (STATE_PATH.stat().st_mode & 0o777) != 0o600:
                raise
    except OSError:
        raise RuntimeError(f"runtime state write failed: {STATE_PATH}")


def save_manifest(policy: dict[str, Any], state: dict[str, Any], assets: list[Asset]) -> None:
    """Write the local-only manifest after a successful sync/reconcile.

    Planning and status are deliberately read-only; callers must invoke this
    function only after an actual write workflow. Existing secure permissions
    are accepted without chmod so read-only/sandboxed callers cannot fail just
    by inspecting the manifest.
    """
    try:
        parent_created = not MANIFEST_PATH.parent.exists()
        MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
        if parent_created:
            os.chmod(MANIFEST_PATH.parent, 0o700)
        elif (MANIFEST_PATH.parent.stat().st_mode & 0o777) != 0o700:
            try:
                os.chmod(MANIFEST_PATH.parent, 0o700)
            except OSError:
                if (MANIFEST_PATH.parent.stat().st_mode & 0o777) != 0o700:
                    raise
        state_items = state.get("items", {})
        rows = []
        for asset in assets:
            item = state_items.get(asset.relative, {})
            rows.append({
                "relative": asset.relative,
                "source_path": str(asset.source.resolve()),
                "scope": asset.scope,
                "target_uri": asset.uri,
                "sha256": asset.sha256,
                "size": asset.size,
                "status": item.get("status") or ("blocked" if asset.blocked_reason else "eligible"),
                "reason": item.get("reason") or asset.blocked_reason,
                "tags": asset.tags,
                "content_identity": f"{asset.relative}:{asset.sha256}",
            })
        eligible = {asset.relative for asset in assets}
        for relative, item in sorted(state_items.items()):
            if relative in eligible:
                continue
            rows.append({
                "relative": relative,
                "source_path": None,
                "scope": item.get("scope"),
                "target_uri": item.get("uri"),
                "sha256": item.get("sha256"),
                "size": item.get("size", 0),
                "status": item.get("status", "orphaned"),
                "reason": item.get("reason"),
                "tags": item.get("tags", {}),
                "content_identity": None,
            })
        payload = {
            "version": 3,
            "generated_at": now_iso(),
            "target_namespace": V2_BASE,
            "eligible": len(assets),
            "active": sum(row["status"] == "active" for row in rows),
            "blocked": sum(row["status"] == "blocked" for row in rows),
            "failed": sum(row["status"] == "failed" for row in rows),
            "orphaned": sum(row["status"] == "orphaned" for row in rows),
            "semantic_status": state.get("semantic_status", "unknown"),
            "semantic_pending": state.get("semantic_pending"),
            "semantic_checked_at": state.get("semantic_checked_at"),
            "queue_counters_before": state.get("queue_counters_before"),
            "queue_counters_after": state.get("queue_counters_after"),
            "queue_error_delta": state.get("queue_error_delta", {}),
            "queue_work_after": state.get("queue_work_after"),
            "queue_gate_work_after": state.get("queue_gate_work_after"),
            "processing_mode": state.get("processing_mode", PROCESSING_MODE),
            "embedding_error_delta": state.get("embedding_error_delta", 0),
            "embedding_recovery_proven": state.get("embedding_recovery_proven", False),
            "embedding_unrecovered": state.get("embedding_unrecovered", False),
            "items": rows,
        }
        tmp = MANIFEST_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(MANIFEST_PATH)
        if (MANIFEST_PATH.stat().st_mode & 0o777) != 0o600:
            try:
                os.chmod(MANIFEST_PATH, 0o600)
            except OSError:
                if (MANIFEST_PATH.stat().st_mode & 0o777) != 0o600:
                    raise
    except OSError as exc:
        raise RuntimeError(f"runtime manifest write failed: {MANIFEST_PATH}: {exc}") from exc


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_segment(value: str) -> str:
    original = unicodedata.normalize("NFC", value)
    value = original.replace("_", "-")
    value = re.sub(r"[^A-Za-z0-9.\-]+", "-", value).strip("-.").lower()
    if value:
        return value
    return "item-" + hashlib.sha256(original.encode("utf-8")).hexdigest()[:8]


def target_uri(relative: str, scope: str) -> str:
    path = Path(relative)
    if path.parts[:2] == ("private", "persona"):
        mapped = ("Persona",) + path.parts[2:]
    elif path.parts[:2] == ("private", "context"):
        mapped = ("Context", "runtime") + path.parts[3:]
    elif path.parts[:2] == ("context", "distilled"):
        mapped = ("Context", "runtime") + path.parts[2:]
    elif path.parts[:2] == ("context", "projects"):
        project_name = path.parts[-1][:-3] if path.parts[-1].endswith(".md") else path.parts[-1]
        mapped = ("Context", "projects", project_name, "context.md")
    elif path.parts == ("context", "index.md"):
        mapped = ("Context", "runtime", "index.md")
    elif path.parts and path.parts[0] == "resources":
        mapped = ("Context", "resources") + path.parts[1:]
    elif path.parts and path.parts[0] == "proposals":
        mapped = ("Context", "proposals") + path.parts[1:]
    elif path.parts and path.parts[0] == "runs":
        mapped = ("Context", "runs") + path.parts[1:]
    elif path.parts and path.parts[0] == "skills":
        if path.parts[:3] == ("skills", "registry", "managed") and len(path.parts) >= 5:
            mapped = ("Skills", path.parts[3]) + path.parts[4:-1] + (path.parts[-1],)
        else:
            mapped = ("Skills", "personal") + path.parts[1:-1] + (path.parts[-1],)
    else:
        mapped = ("Context", "runtime") + path.parts
    return V2_BASE + "/" + "/".join(safe_segment(part) for part in mapped)


def is_excluded(relative: str, policy: dict[str, Any]) -> bool:
    lowered = relative.lower()
    for marker in policy.get("excluded_path_parts", []):
        marker = marker.lower().strip("/")
        if marker in lowered.split("/") or lowered.startswith(marker + "/") or f"/{marker}/" in f"/{lowered}/":
            return True
    return False


def secret_reason(path: Path, max_bytes: int) -> str | None:
    if path.stat().st_size > max_bytes:
        return "file_too_large"
    text = path.read_text(encoding="utf-8", errors="replace")
    for index, pattern in enumerate(SECRET_PATTERNS, start=1):
        if pattern.search(text):
            return f"secret_pattern_{index}"
    return None


def add_candidate(
    candidates: dict[str, tuple[Path, str, dict[str, Any]]],
    path: Path,
    scope: str,
    rule: dict[str, Any],
    policy: dict[str, Any],
) -> None:
    if path.is_symlink() or not path.is_file():
        return
    suffix = path.suffix.lower()
    # JSON is accepted only through an exact policy path, never a broad glob.
    if suffix != ".md" and not (suffix == ".json" and "path" in rule):
        return
    resolved_root = ROOT.resolve()
    try:
        path.resolve().relative_to(resolved_root)
    except ValueError:
        return
    relative = path.relative_to(ROOT).as_posix()
    if is_excluded(relative, policy):
        return
    candidates[relative] = (path, scope, rule)


def discover_assets(policy: dict[str, Any]) -> list[Asset]:
    candidates: dict[str, tuple[Path, str, dict[str, Any]]] = {}
    for rule in policy.get("workspace_rules", []):
        if "path" in rule:
            add_candidate(candidates, ROOT / rule["path"], "workspace", rule, policy)
        else:
            for path in ROOT.glob(rule["glob"]):
                add_candidate(candidates, path, "workspace", rule, policy)

    run_names = set(policy.get("run_basenames", []))
    runs_root = ROOT / "runs"
    if runs_root.is_dir():
        run_rule = {
            "layer": "run",
            "confirmation": "historical",
            "default_recall": True,
        }
        for path in runs_root.rglob("*.md"):
            if path.name in run_names:
                add_candidate(candidates, path, "workspace", run_rule, policy)

    for rule in policy.get("private_rules", []):
        add_candidate(candidates, ROOT / rule["path"], "private", rule, policy)

    assets: list[Asset] = []
    seen_uris: dict[str, str] = {}
    max_bytes = int(policy.get("max_file_bytes", 1024 * 1024))
    metadata_template_version = int(policy.get("metadata_template_version", 1))
    for relative in sorted(candidates):
        path, scope, rule = candidates[relative]
        if relative == "context/projects/project-registry.md":
            rule = dict(rule, default_recall=False)
        elif relative.startswith("context/projects/"):
            text = path.read_text(encoding="utf-8", errors="replace")[:1200]
            status_match = re.search(r"^状态：([^；\n]+)", text, re.M)
            status = (status_match.group(1).strip().lower().split()[0] if status_match else "")
            if status in {"paused", "historical", "experimental", "unclassified"}:
                rule = dict(rule, default_recall=False)
        uri = target_uri(relative, scope)
        blocked = secret_reason(path, max_bytes)
        if uri in seen_uris and seen_uris[uri] != relative:
            blocked = f"uri_collision_with:{seen_uris[uri]}"
        seen_uris[uri] = relative
        tags = {
            "layer": str(rule["layer"]),
            "confirmation": str(rule["confirmation"]),
            "sensitivity": scope,
            "lifecycle": "active",
            "default_recall": "true" if rule.get("default_recall") else "false",
        }
        assets.append(
            Asset(
                source=path,
                relative=relative,
                scope=scope,
                uri=uri,
                sha256=file_hash(path),
                size=path.stat().st_size,
                tags=tags,
                metadata_template_version=metadata_template_version,
                blocked_reason=blocked,
            )
        )
    return assets


def path_selected(relative: str, selected: list[str]) -> bool:
    if not selected:
        return True
    for raw in selected:
        candidate = Path(raw).as_posix().rstrip("/")
        if relative == candidate or relative.startswith(candidate + "/"):
            return True
    return False


def select_assets(assets: list[Asset], scope: str, paths: list[str]) -> list[Asset]:
    return [
        asset
        for asset in assets
        if (scope == "all" or asset.scope == scope) and path_selected(asset.relative, paths)
    ]


def plan_actions(
    assets: list[Asset], state: dict[str, Any], scope: str, paths: list[str], include_orphans: bool
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    selected_relatives = {asset.relative for asset in assets}
    items = state.get("items", {})
    for asset in assets:
        previous = items.get(asset.relative, {})
        if asset.blocked_reason:
            action = "blocked"
        elif (
            previous.get("status") == "active"
            and previous.get("sha256") == asset.sha256
            and previous.get("uri") == asset.uri
            and previous.get("tags") == asset.tags
            and previous.get("metadata_template_version") == asset.metadata_template_version
            and previous.get("abstract_sha256") == abstract_sha256(asset)
        ):
            action = "unchanged"
        elif previous.get("uri"):
            action = "update"
        else:
            action = "add"
        actions.append(
            {
                "action": action,
                "relative": asset.relative,
                "scope": asset.scope,
                "uri": asset.uri,
                "sha256": asset.sha256,
                "size": asset.size,
                "reason": asset.blocked_reason,
                "tags": asset.tags,
                "asset": asset,
            }
        )

    if include_orphans:
        for relative, previous in sorted(items.items()):
            if previous.get("status") not in {"active", "blocked", "failed"}:
                continue
            previous_scope = previous.get("scope")
            if scope != "all" and previous_scope != scope:
                continue
            if paths and not path_selected(relative, paths):
                continue
            if relative not in selected_relatives:
                actions.append(
                    {
                        "action": "orphan",
                        "relative": relative,
                        "scope": previous_scope,
                        "uri": previous.get("uri"),
                        "sha256": previous.get("sha256"),
                        "size": previous.get("size", 0),
                        "reason": "source_no_longer_eligible",
                        "tags": previous.get("tags", {}),
                        "asset": None,
                    }
                )
    return actions


def ov_env() -> dict[str, str]:
    env = os.environ.copy()
    env["OPENVIKING_CLI_CONFIG_FILE"] = str(LOCAL_CONFIG)
    return env


def run_ov(args: list[str], timeout: int = 60, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [str(OV_BIN), *args],
        cwd=ROOT,
        env=ov_env(),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else f"ov {' '.join(args)} failed")
    return result


def parse_ov_json(output: str) -> dict[str, Any]:
    start = output.find("{")
    if start < 0:
        raise RuntimeError("OpenViking returned no JSON payload")
    try:
        payload = json.loads(output[start:])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"OpenViking returned invalid JSON: {exc}") from exc
    if not payload.get("ok", False):
        raise RuntimeError(str(payload.get("error") or payload.get("message") or "OpenViking operation failed"))
    return payload


def business_errors(value: Any, path: str = "result") -> list[str]:
    errors: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if key in {"error_count", "failed_count"}:
                try:
                    if int(child or 0) > 0:
                        errors.append(f"{child_path}={child}")
                except (TypeError, ValueError):
                    errors.append(f"{child_path}=invalid")
            elif key == "errors" and child:
                errors.append(f"{child_path}={child}")
            elif key == "status" and str(child).lower() in {"failed", "error", "cancelled"}:
                errors.append(f"{child_path}={child}")
            errors.extend(business_errors(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            errors.extend(business_errors(child, f"{path}[{index}]"))
    return errors


def run_ov_json(args: list[str], timeout: int = 60, validate_business: bool = True) -> dict[str, Any]:
    payload = parse_ov_json(run_ov(["-o", "json", *args], timeout=timeout).stdout)
    if validate_business:
        errors = business_errors(payload.get("result"))
        if errors:
            raise RuntimeError("; ".join(errors[:5]))
    return payload


def ensure_directory(uri: str, cache: set[str]) -> None:
    if uri in cache:
        return
    if run_ov(["stat", uri], timeout=8, check=False).returncode != 0:
        result = run_ov(["mkdir", uri], check=False)
        if result.returncode and run_ov(["stat", uri], timeout=8, check=False).returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()
            raise RuntimeError(detail[-1] if detail else f"Cannot create {uri}")
    cache.add(uri)


def ensure_parent(uri: str, cache: set[str]) -> None:
    prefix, remainder = uri.split("://", 1)
    parts = remainder.split("/")[:-1]
    current = f"{prefix}://{parts[0]}"
    cache.add(current)
    for part in parts[1:]:
        current += "/" + part
        ensure_directory(current, cache)


def tags_arg(tags: dict[str, str]) -> str:
    return ",".join(f"{key}={value}" for key, value in sorted(tags.items()))


def content_uri(asset_or_uri: Asset | str) -> str:
    uri = asset_or_uri.uri if isinstance(asset_or_uri, Asset) else asset_or_uri
    return uri


def abstract_uri(asset_or_uri: Asset | str) -> str:
    return content_uri(asset_or_uri)


def l0_abstract_uri(asset_or_uri: Asset | str) -> str:
    """Return the parent directory's derived L0 resource."""
    uri = asset_or_uri.uri if isinstance(asset_or_uri, Asset) else asset_or_uri
    return uri.rsplit("/", 1)[0] + "/.abstract.md"


def overview_uri(asset_or_uri: Asset | str) -> str:
    uri = asset_or_uri.uri if isinstance(asset_or_uri, Asset) else asset_or_uri
    return uri.rsplit("/", 1)[0] + "/.overview.md"


def abstract_text(asset: Asset) -> str:
    text = asset.source.read_text(encoding="utf-8", errors="replace")
    lines = [line.strip() for line in text.splitlines()]
    headings = [re.sub(r"^#+\s*", "", line) for line in lines if re.match(r"^#{1,4}\s+", line)][:8]
    paragraphs = [
        line
        for line in lines
        if line
        and not line.startswith("#")
        and not line.startswith("```")
        and not line.startswith("|")
        and not re.match(r"^[-*]\s*$", line)
    ]
    parts = [
        f"Digital Me 纳管的 {asset.tags['layer']} 来源：{asset.relative}。",
        f"确认状态：{asset.tags['confirmation']}；敏感性：{asset.scope}。",
    ]
    if headings:
        parts.append("主题：" + "；".join(headings))
    if paragraphs:
        parts.append("摘要：" + " ".join(paragraphs[:3]))
    compact = re.sub(r"\s+", " ", " ".join(parts)).strip()
    # Keep source excerpts from reintroducing the legacy English metadata
    # prefixes after the managed template has switched to Chinese-first.
    for legacy, chinese in (
        ("Digital Me managed", "Digital Me 纳管的"),
        ("Status:", "状态："),
        ("Topics:", "主题："),
        ("Summary:", "摘要："),
    ):
        compact = compact.replace(legacy, chinese)
    return compact if len(compact) <= 600 else compact[:597].rstrip() + "..."


def abstract_sha256(asset: Asset) -> str:
    return hashlib.sha256(abstract_text(asset).encode("utf-8")).hexdigest()


def overview_text(asset: Asset) -> str:
    return (
        f"# {asset.relative}\n\n"
        f"- 来源：`{asset.relative}`\n"
        f"- SHA-256：`{asset.sha256}`\n"
        f"- 更新时间：`{now_iso()}`\n"
        f"- 层级：`{asset.tags['layer']}`；确认状态：`{asset.tags['confirmation']}`；敏感性：`{asset.scope}`\n"
        f"- Metadata 模板版本：`{asset.metadata_template_version}`\n"
        "- 正式事实源：本地 canonical 文件；OpenViking 仅作参考记忆。\n"
    )


def ensure_asset_container(asset: Asset, cache: set[str]) -> None:
    # The asset itself is a direct Markdown L2 file. Only its parents are
    # directories; this prevents the old <name>/canonical.md wrapper shape.
    ensure_parent(asset.uri, cache)


def write_metadata(asset: Asset) -> None:
    # L0/L1 are OpenViking-managed derived metadata. Do not create explicit
    # abstract.md/overview.md wrappers; the canonical Markdown file is the
    # only user-visible L2 resource.
    return None


def recover_metadata(asset: Asset) -> None:
    write_metadata(asset)


def failed_item(asset: Asset, reason: str) -> dict[str, Any]:
    return {
        "scope": asset.scope,
        "uri": asset.uri,
        "content_uri": content_uri(asset),
        "sha256": asset.sha256,
        "size": asset.size,
        "status": "failed",
        "reason": reason,
        "needs_retry": True,
        "retry_reason": reason,
        "tags": asset.tags,
        "metadata_template_version": asset.metadata_template_version,
        "abstract_sha256": abstract_sha256(asset),
        "updated_at": now_iso(),
    }


def active_item(asset: Asset) -> dict[str, Any]:
    return {
        "scope": asset.scope,
        "uri": asset.uri,
        "content_uri": content_uri(asset),
        "abstract_uri": abstract_uri(asset),
        "l0_abstract_uri": l0_abstract_uri(asset),
        "overview_uri": overview_uri(asset),
        "sha256": asset.sha256,
        "size": asset.size,
        "status": "active",
        "reason": None,
        "needs_retry": False,
        "tags": asset.tags,
        "metadata_template_version": asset.metadata_template_version,
        "abstract_sha256": abstract_sha256(asset),
        "updated_at": now_iso(),
    }


def is_project_uri_rename(prior_uri: str, target: str) -> bool:
    parent = V2_BASE + "/context/projects/"
    if not prior_uri.startswith(parent) or not target.startswith(parent):
        return False
    old_name = prior_uri[len(parent) :]
    new_name = target[len(parent) :]
    return "/" not in old_name and "/" not in new_name and old_name.endswith(".md") and old_name[:-3] == new_name


def migrate_project_uri(asset: Asset, previous: dict[str, Any]) -> bool:
    prior_uri = str(previous.get("uri") or "")
    if not is_project_uri_rename(prior_uri, asset.uri):
        return False
    old_exists = run_ov(["stat", prior_uri], timeout=8, check=False).returncode == 0
    new_exists = run_ov(["stat", asset.uri], timeout=8, check=False).returncode == 0
    if old_exists and new_exists:
        raise RuntimeError(f"project URI rename destination already exists: {asset.uri}")
    if old_exists:
        run_ov_json(["mv", prior_uri, asset.uri], validate_business=False)
    elif not new_exists:
        raise RuntimeError(f"project URI rename source and destination missing: {prior_uri} -> {asset.uri}")
    previous["uri"] = asset.uri
    previous["content_uri"] = content_uri(asset)
    previous["abstract_uri"] = abstract_uri(asset)
    previous["overview_uri"] = overview_uri(asset)
    return True


def remote_matches(asset: Asset) -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="ov-readback-") as tmp:
            target = Path(tmp) / "content.md"
            run_ov(["get", content_uri(asset), str(target)], timeout=20)
            return file_hash(target) == asset.sha256
    except Exception:  # noqa: BLE001 - a missing/unreadable resource must be repaired
        return False


def metadata_ready(asset: Asset) -> bool:
    return remote_matches(asset)


def l0_ready(asset: Asset) -> bool:
    return metadata_ready(asset)


QUEUE_NAMES = ("Embedding", "Semantic", "Semantic-Nodes", "ExternalParse", "AddResource", "SessionCommit")
SEMANTIC_QUEUE_NAMES = frozenset(("Semantic", "Semantic-Nodes"))
_QUEUE_DIAGNOSTIC: dict[str, Any] = {}
_QUEUE_WAIT_BUDGET_REMAINING = float(QUEUE_WAIT_BUDGET_SECONDS)


def parse_queue_status(payload: dict[str, Any]) -> dict[str, Any]:
    """Extract deterministic queue counters from ``ov status -o json``."""
    result = payload.get("result") or {}
    components = result.get("components") or {}
    queue = components.get("queue") or result.get("queue") or {}
    text = str(queue.get("status") or "")
    counters: dict[str, dict[str, int]] = {}
    row_pattern = re.compile(
        r"\|\s*(Embedding|Semantic|Semantic-Nodes|ExternalParse|AddResource|SessionCommit)\s*\|"
        r"\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|"
    )
    for match in row_pattern.finditer(text):
        counters[match.group(1)] = {
            "pending": int(match.group(2)), "in_progress": int(match.group(3)),
            "processed": int(match.group(4)), "requeued": int(match.group(5)),
            "errors": int(match.group(6)), "total": int(match.group(7)),
        }
    return counters


def queue_snapshot() -> dict[str, Any]:
    try:
        payload = run_ov_json(["status"], timeout=30, validate_business=False)
        return {"ok": True, "counters": parse_queue_status(payload), "captured_at": now_iso()}
    except Exception as exc:  # noqa: BLE001 - diagnostics must not hide L2 success
        return {"ok": False, "counters": {}, "error": str(exc), "captured_at": now_iso()}


def queue_work(counters: dict[str, dict[str, int]]) -> int:
    """Return pending + in-progress work across all queue components."""
    return sum(
        int(values.get("pending", 0) or 0) + int(values.get("in_progress", 0) or 0)
        for values in counters.values()
    )


def queue_gate_work(counters: dict[str, dict[str, int]], processing_mode: str | None = None) -> int:
    """Return outstanding work that blocks a managed sync in this mode."""
    mode = processing_mode or PROCESSING_MODE
    if mode == "vectors_only":
        counters = {
            name: values
            for name, values in counters.items()
            if name not in SEMANTIC_QUEUE_NAMES
        }
    return queue_work(counters)


def queue_delta(
    before: dict[str, dict[str, int]], after: dict[str, dict[str, int]], name: str, field: str
) -> int:
    return int(after.get(name, {}).get(field, 0) or 0) - int(before.get(name, {}).get(field, 0) or 0)


def queue_error_deltas(
    before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]
) -> dict[str, int]:
    """Compare the current run with its own baseline.

    A missing baseline means the component was not observed, so it is not
    treated as a new error. The historical baseline remains a display-only
    compatibility field and is never used to decide whether this run failed.
    """
    result: dict[str, int] = {}
    for name in QUEUE_NAMES:
        key = f"{name.lower().replace('-', '_')}_errors"
        result[key] = max(0, queue_delta(before, after, name, "errors")) if name in before else 0
    return result


def target_recovery_summary(target_results: Iterable[dict[str, Any]] | None) -> dict[str, Any]:
    targets = [item for item in (target_results or []) if isinstance(item, dict)]
    recovered = bool(targets) and all(bool(item.get("recovered")) for item in targets)
    return {
        "target_count": len(targets),
        "recovered_target_count": sum(bool(item.get("recovered")) for item in targets),
        "proven": recovered,
        "targets": targets,
    }


def semantic_diagnostic(
    before: dict[str, Any],
    after: dict[str, Any],
    wait_seconds: int = 0,
    *,
    target_results: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    before_counters, after_counters = before.get("counters", {}), after.get("counters", {})
    semantic = after_counters.get("Semantic", {})
    nodes = after_counters.get("Semantic-Nodes", {})
    semantic_pending = sum(
        int(after_counters.get(name, {}).get("pending", 0) or 0)
        + int(after_counters.get(name, {}).get("in_progress", 0) or 0)
        for name in ("Semantic", "Semantic-Nodes")
    )
    work_after = queue_work(after_counters)
    gate_work_after = queue_gate_work(after_counters)
    new_errors = queue_error_deltas(before_counters, after_counters)
    recovery = target_recovery_summary(target_results)
    embedding_error_delta = new_errors["embedding_errors"]
    embedding_recovered = embedding_error_delta == 0 or recovery["proven"]
    other_queue_error_delta = sum(
        delta for key, delta in new_errors.items() if key != "embedding_errors"
    )
    if not after.get("ok"):
        status = "unavailable"
    elif other_queue_error_delta:
        status = "failed"
    elif embedding_error_delta and not embedding_recovered:
        status = "failed"
    elif work_after:
        status = "processing"
    else:
        status = "ready"
    return {
        "queue_counters_before": before_counters,
        "queue_counters_after": after_counters,
        "queue_error_delta": new_errors,
        "queue_work_before": queue_work(before_counters),
        "queue_work_after": work_after,
        "queue_gate_work_after": gate_work_after,
        "processing_mode": PROCESSING_MODE,
        "semantic_status": status,
        "semantic_pending": semantic_pending,
        "semantic_new_errors": new_errors,
        "embedding_error_delta": embedding_error_delta,
        "embedding_recovery": recovery,
        "embedding_recovery_proven": embedding_recovered,
        "embedding_unrecovered": bool(embedding_error_delta and not embedding_recovered),
        "semantic_checked_at": after.get("captured_at") or now_iso(),
        "semantic_wait_seconds": wait_seconds,
        "queue_snapshot_error": after.get("error"),
    }


def update_queue_diagnostic(state: dict[str, Any], diagnostic: dict[str, Any]) -> None:
    state.update(diagnostic)


def wait_assets_processed(
    submitted: list[dict[str, Any]], total_timeout: int = 600
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    # Wait once for each submitted batch, while sharing a bounded wait budget
    # across the whole sync run. A successful write acknowledgement is not
    # delivery proof: all queues required by the configured processing mode
    # must drain before targets go active.
    global _QUEUE_WAIT_BUDGET_REMAINING, _QUEUE_DIAGNOSTIC
    remaining_seconds = max(
        0.0,
        min(float(total_timeout), float(_QUEUE_WAIT_BUDGET_REMAINING)),
    )
    if remaining_seconds <= 0:
        _QUEUE_DIAGNOSTIC["wait_result"] = {
            "returncode": None,
            "reason": "total_sync_wait_budget_exhausted",
            "stderr": "",
            "stdout": "",
        }
        return [], list(submitted)

    if PROCESSING_MODE == "vectors_only":
        started = time.monotonic()
        after: dict[str, Any] = {"ok": False, "counters": {}}
        reason: str | None = None
        while True:
            after = queue_snapshot()
            _QUEUE_DIAGNOSTIC["queue_after_wait"] = after
            if not after.get("ok"):
                reason = "queue_status_unavailable"
                break
            if queue_gate_work(after.get("counters", {})) == 0:
                break
            elapsed = max(0.0, time.monotonic() - started)
            wait_remaining = max(0.0, remaining_seconds - elapsed)
            if wait_remaining <= 0:
                reason = "queue_wait_budget_exhausted"
                break
            time.sleep(min(1.0, wait_remaining))

        elapsed = max(0.0, time.monotonic() - started)
        _QUEUE_WAIT_BUDGET_REMAINING = max(0.0, remaining_seconds - elapsed)
        elapsed_total = float(_QUEUE_DIAGNOSTIC.get("_semantic_wait_elapsed_seconds", 0.0)) + elapsed
        _QUEUE_DIAGNOSTIC["_semantic_wait_elapsed_seconds"] = elapsed_total
        _QUEUE_DIAGNOSTIC["semantic_wait_seconds"] = int(round(elapsed_total))
        _QUEUE_DIAGNOSTIC["wait_result"] = {
            "method": "queue_status_poll",
            "returncode": 0 if not reason else None,
            "reason": reason,
            "stderr": "",
            "stdout": "",
        }
        if reason is not None or queue_gate_work(after.get("counters", {})):
            return [], list(submitted)
        return list(submitted), []

    timeout_seconds = max(1, int(remaining_seconds))
    started = time.monotonic()
    wait_error: Exception | None = None
    result: subprocess.CompletedProcess[str] | None = None
    try:
        result = run_ov(
            ["wait", "--timeout", str(timeout_seconds)],
            timeout=remaining_seconds,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 - an unavailable wait must fail closed
        wait_error = exc
    finally:
        elapsed = max(0.0, time.monotonic() - started)
        _QUEUE_WAIT_BUDGET_REMAINING = max(0.0, remaining_seconds - elapsed)
        elapsed_total = float(_QUEUE_DIAGNOSTIC.get("_semantic_wait_elapsed_seconds", 0.0)) + elapsed
        _QUEUE_DIAGNOSTIC["_semantic_wait_elapsed_seconds"] = elapsed_total
        _QUEUE_DIAGNOSTIC["semantic_wait_seconds"] = int(round(elapsed_total))

    _QUEUE_DIAGNOSTIC["wait_result"] = {
        "returncode": result.returncode if result is not None else None,
        "reason": str(wait_error) if wait_error is not None else None,
        "stderr": (result.stderr or "").strip()[-500:] if result is not None else "",
        "stdout": (result.stdout or "").strip()[-500:] if result is not None else "",
    }
    after = queue_snapshot()
    _QUEUE_DIAGNOSTIC["queue_after_wait"] = after
    if wait_error is not None or result is None or result.returncode != 0 or not after.get("ok"):
        return [], list(submitted)
    if queue_gate_work(after.get("counters", {})):
        return [], list(submitted)
    return list(submitted), []


def run_semantic_candidate_detection() -> dict[str, Any]:
    """Refresh the local candidate ledger after a successful managed sync.

    Candidate detection is deliberately a separate local process. It never
    changes the sync processing mode and never submits an OpenViking task.
    """
    if not SEMANTIC_CANDIDATE_SCRIPT.is_file():
        return {"ok": False, "error": f"candidate_detector_missing:{SEMANTIC_CANDIDATE_SCRIPT}"}
    env = os.environ.copy()
    env.update({
        "DIGITAL_ME_OV_STATE_DIR": str(STATE_PATH.parent),
        "DIGITAL_ME_OV_STATE_PATH": str(STATE_PATH),
        "DIGITAL_ME_OV_CANDIDATE_LEDGER": str(STATE_PATH.parent / "semantic-refresh-candidates.json"),
        "DIGITAL_ME_OV_CANDIDATE_AUDIT": str(STATE_PATH.parent / "semantic-refresh-audit.jsonl"),
    })
    result = subprocess.run(
        [sys.executable, str(SEMANTIC_CANDIDATE_SCRIPT), "detect"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    output = (result.stdout or "").strip()
    start = output.find("{")
    if result.returncode or start < 0:
        detail = (result.stderr or output or "candidate detection failed").strip().splitlines()
        return {"ok": False, "error": detail[-1] if detail else "candidate_detection_failed"}
    try:
        payload = json.loads(output[start:])
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"candidate_detection_invalid_json:{exc}"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "candidate_detection_invalid_payload"}


def target_processing_evidence(
    action: dict[str, Any],
    before: dict[str, dict[str, int]],
    after: dict[str, dict[str, int]],
    *,
    final_target_verified: bool,
) -> dict[str, Any]:
    """Bind request-scoped processing evidence and readback to one target.

    Global queue counters are retained as supporting run diagnostics only; a
    processed/requeued delta without task/request-scoped evidence cannot
    recover an Embedding error for this target.
    """
    payload = action.get("_write_payload") if isinstance(action, dict) else None
    payload = payload if isinstance(payload, dict) else {}
    result = payload.get("result") if isinstance(payload.get("result"), dict) else payload
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    uri = str(action.get("uri") or "")
    task_ids: list[str] = []
    request_ids: list[str] = []
    target_progress_fields = {
        "processed",
        "processed_records",
        "embedding_processed",
        "requeued",
        "embedding_requeued",
        "retried",
        "retry_count",
    }
    target_progress: dict[str, Any] = {}

    def walk(value: Any) -> Iterable[tuple[str, Any]]:
        if isinstance(value, dict):
            for key, child in value.items():
                yield key, child
                yield from walk(child)
        elif isinstance(value, list):
            for child in value:
                yield from walk(child)

    for key, value in walk(payload):
        key_lower = str(key).lower()
        if key_lower in {"task_id", "taskid", "task-id"} and isinstance(value, (str, int)):
            if str(value) not in task_ids:
                task_ids.append(str(value))
        elif key_lower in {"request_id", "requestid", "request-id", "operation_id", "operationid", "operation-id", "job_id", "jobid", "job-id"} and isinstance(value, (str, int)):
            if str(value) not in request_ids:
                request_ids.append(str(value))
        elif key_lower in target_progress_fields:
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                numeric = 0
            if not isinstance(value, bool) and numeric > 0:
                target_progress[key_lower] = value
    status = ""
    for key, value in walk(result):
        if str(key).lower() in {"status", "state"}:
            status = str(value or "").lower()
            if status:
                break
    processed_delta = max(0, queue_delta(before, after, "Embedding", "processed"))
    requeued_delta = max(0, queue_delta(before, after, "Embedding", "requeued"))
    queue_progress = processed_delta > 0 or requeued_delta > 0
    # A URI echo only identifies the target; it does not prove that the
    # target's Embedding work was processed. Global queue counters can move
    # because of another target, so recovery requires task/request-scoped
    # evidence (or target-scoped progress) in the write response.
    target_request_evidence = bool(
        task_ids
        or request_ids
        or (bool(uri) and uri in blob and bool(target_progress))
    )
    target_task = bool(payload) and target_request_evidence
    completed = not status or status == "completed"
    evidence = {
        "target_uri": uri,
        "task_ids": task_ids,
        "request_ids": request_ids,
        "task_status": status,
        "target_task": target_task,
        "target_request_evidence": target_request_evidence,
        "target_progress": target_progress,
        "queue_processed_delta": processed_delta,
        "queue_requeued_delta": requeued_delta,
        "queue_progress": queue_progress,
        "final_target_verified": bool(final_target_verified),
    }
    evidence["recovered"] = bool(
        target_task and completed and queue_progress and final_target_verified
    )
    return evidence


def apply_actions(
    actions: list[dict[str, Any]],
    state: dict[str, Any],
    *,
    retag_unchanged: bool = False,
    success_kind: str | None = None,
) -> tuple[dict[str, int], list[str]]:
    global _QUEUE_DIAGNOSTIC, _QUEUE_WAIT_BUDGET_REMAINING
    _QUEUE_DIAGNOSTIC = {"queue_before": queue_snapshot()}
    _QUEUE_DIAGNOSTIC["submitted_actions"] = []
    _QUEUE_WAIT_BUDGET_REMAINING = float(QUEUE_WAIT_BUDGET_SECONDS)
    counts = {name: 0 for name in ("add", "update", "unchanged", "blocked", "orphan", "failed")}
    errors: list[str] = []
    items = state.setdefault("items", {})
    previous_items = {relative: dict(item) for relative, item in items.items() if isinstance(item, dict)}
    state["last_attempt"] = now_iso()
    directory_cache: set[str] = {"viking://resources"}

    # A prior sync can have marked an item active before explicit metadata was
    # present. Reclassify those items before building the executable batch.
    for action in actions:
        if action["action"] == "unchanged" and action.get("asset") is not None:
            if not metadata_ready(action["asset"]):
                action["action"] = "update"

    for action in actions:
        if action["action"] == "unchanged":
            asset: Asset = action["asset"]
            if retag_unchanged:
                try:
                    run_ov_json(
                        ["set-tags", asset.uri, "--tags", tags_arg(asset.tags), "--mode", "replace"]
                    )
                except Exception as exc:  # noqa: BLE001
                    reason = f"tag reconcile failed: {exc}"
                    items[asset.relative] = failed_item(asset, reason)
                    counts["failed"] += 1
                    errors.append(f"{asset.relative}: {reason}")
                    continue
            counts["unchanged"] += 1
        elif action["action"] == "blocked":
            asset: Asset = action["asset"]
            previous = items.get(asset.relative, {})
            prior_uri = previous.get("uri") or asset.uri
            blocked_tags = dict(asset.tags)
            blocked_tags.update({"lifecycle": "blocked", "default_recall": "false"})
            try:
                if run_ov(["stat", prior_uri], timeout=8, check=False).returncode == 0:
                    run_ov_json(
                        ["set-tags", prior_uri, "--tags", tags_arg(blocked_tags), "--mode", "replace"]
                    )
                items[asset.relative] = {
                    "scope": asset.scope,
                    "uri": prior_uri,
                    "sha256": asset.sha256,
                    "size": asset.size,
                    "status": "blocked",
                    "reason": asset.blocked_reason,
                    "tags": blocked_tags,
                    "updated_at": now_iso(),
                }
                counts["blocked"] += 1
            except Exception as exc:  # noqa: BLE001
                reason = f"blocked recall-disable failed: {exc}"
                items[asset.relative] = failed_item(asset, reason)
                counts["failed"] += 1
                errors.append(f"{asset.relative}: {reason}")

    executable = [action for action in actions if action["action"] in {"add", "update", "orphan"}]
    for offset in range(0, len(executable), BATCH_SIZE):
        batch = executable[offset : offset + BATCH_SIZE]
        submitted: list[dict[str, Any]] = []
        for action in batch:
            try:
                if action["action"] == "orphan":
                    tags = dict(action.get("tags") or {})
                    tags.update({"lifecycle": "orphaned", "default_recall": "false"})
                    if action.get("uri") and run_ov(["stat", action["uri"]], timeout=8, check=False).returncode == 0:
                        run_ov_json(
                            ["set-tags", action["uri"], "--tags", tags_arg(tags), "--mode", "replace"]
                        )
                    previous = items[action["relative"]]
                    previous.update({"status": "orphaned", "reason": action["reason"], "tags": tags, "updated_at": now_iso()})
                    counts["orphan"] += 1
                    continue

                asset: Asset = action["asset"]
                previous = items.get(asset.relative, {})
                prior_uri = previous.get("uri")
                if prior_uri and prior_uri != asset.uri and migrate_project_uri(asset, previous):
                    prior_uri = asset.uri
                if prior_uri and prior_uri != asset.uri and run_ov(["stat", prior_uri], timeout=8, check=False).returncode == 0:
                    old_tags = dict(previous.get("tags") or {})
                    old_tags.update({"lifecycle": "orphaned", "default_recall": "false"})
                    run_ov_json(
                        ["set-tags", prior_uri, "--tags", tags_arg(old_tags), "--mode", "replace"]
                    )
                    state.setdefault("orphaned_uris", []).append(
                        {"uri": prior_uri, "relative": asset.relative, "orphaned_at": now_iso()}
                    )
                exact_uri = content_uri(asset)
                ensure_asset_container(asset, directory_cache)
                exists = run_ov(["stat", exact_uri], timeout=8, check=False).returncode == 0
                if exists:
                    stat_payload = run_ov_json(["stat", exact_uri], validate_business=False)
                    if bool((stat_payload.get("result") or {}).get("isDir")):
                        raise RuntimeError(f"managed target is a directory: {exact_uri}")
                    if remote_matches(asset):
                        if metadata_ready(asset):
                            write_metadata(asset)
                            run_ov_json(
                                ["set-tags", asset.uri, "--tags", tags_arg(asset.tags), "--mode", "replace"]
                            )
                            items[asset.relative] = active_item(asset)
                            counts["update"] += 1
                        else:
                            write_metadata(asset)
                            action["action"] = "update"
                            submitted.append(action)
                        continue
                    action["_write_payload"] = run_ov_json(
                        [
                            "write",
                            exact_uri,
                            "--from-file",
                            str(asset.source),
                            "--processing-mode",
                            PROCESSING_MODE,
                        ]
                    )
                    action["action"] = "update"
                else:
                    args = [
                        "write",
                        exact_uri,
                        "--from-file",
                        str(asset.source),
                        "--mode",
                        "create",
                        "--processing-mode",
                        PROCESSING_MODE,
                    ]
                    action["_write_payload"] = run_ov_json(args)
                    action["action"] = "add"
                recover_metadata(asset)
                submitted.append(action)
                _QUEUE_DIAGNOSTIC.setdefault("submitted_actions", []).append(action)
            except Exception as exc:  # noqa: BLE001 - report per-asset and continue
                if action.get("asset") is not None:
                    asset = action["asset"]
                    items[asset.relative] = failed_item(asset, str(exc))
                elif action["action"] == "orphan" and action["relative"] in items:
                    items[action["relative"]].update(
                        {"status": "failed", "reason": f"orphan marking failed: {exc}", "updated_at": now_iso()}
                    )
                counts["failed"] += 1
                errors.append(f"{action['relative']}: {exc}")

        if submitted:
            try:
                ready, pending = wait_assets_processed(submitted)
            except Exception as exc:  # noqa: BLE001
                for action in submitted:
                    asset = action["asset"]
                    items[asset.relative] = failed_item(asset, f"batch wait failed: {exc}")
                    counts["failed"] += 1
                    errors.append(f"{action['relative']}: batch wait failed: {exc}")
                save_state(state)
                continue

            for action in pending:
                asset = action["asset"]
                reason = "queue_not_drained_needs_retry"
                items[asset.relative] = failed_item(asset, reason)
                counts["failed"] += 1
                errors.append(f"{action['relative']}: {reason}")

            for action in ready:
                asset = action["asset"]
                try:
                    final_target_verified = remote_matches(asset)
                    action["_final_target_verified"] = final_target_verified
                    if not final_target_verified:
                        reason = "target_readback_checksum_mismatch_needs_retry"
                        items[asset.relative] = failed_item(asset, reason)
                        counts["failed"] += 1
                        errors.append(f"{action['relative']}: {reason}")
                        continue
                    run_ov_json(
                        ["set-tags", asset.uri, "--tags", tags_arg(asset.tags), "--mode", "replace"]
                    )
                    items[asset.relative] = active_item(asset)
                    action["_target_recovery"] = target_processing_evidence(
                        action,
                        _QUEUE_DIAGNOSTIC.get("queue_before", {}).get("counters", {}),
                        _QUEUE_DIAGNOSTIC.get("queue_after_wait", {}).get("counters", {}),
                        final_target_verified=final_target_verified,
                    )
                    success_bucket = action["action"]
                    counts[success_bucket] += 1
                    action["_counted_success_bucket"] = success_bucket
                except Exception as exc:  # noqa: BLE001
                    items[asset.relative] = failed_item(asset, f"tag finalization failed: {exc}")
                    counts["failed"] += 1
                    errors.append(f"{action['relative']}: tag finalization failed: {exc}")
        save_state(state)

    index_entries = [
        f"{relative}:{item.get('status')}:{item.get('uri')}:{item.get('sha256')}:"
        + json.dumps(item.get("tags", {}), sort_keys=True, ensure_ascii=False)
        for relative, item in sorted(items.items())
        if item.get("status") in {"active", "blocked"}
    ]
    sync_changes: list[dict[str, Any]] = []
    for action in actions:
        if action.get("action") not in {"add", "update"}:
            continue
        relative = str(action.get("relative") or "")
        asset = action.get("asset")
        current = items.get(relative) or {}
        if asset is None or current.get("status") != "active":
            continue
        previous = previous_items.get(relative) or {}
        sync_changes.append({
            "action": action["action"],
            "relative": relative,
            "uri": current.get("uri") or asset.uri,
            "sha256": current.get("sha256") or asset.sha256,
            "previous_status": previous.get("status"),
            "previous_sha256": previous.get("sha256"),
            "changed_at": now_iso(),
        })
    state["last_sync_changes"] = sync_changes
    queue_after = queue_snapshot()
    target_results: list[dict[str, Any]] = []
    for action in _QUEUE_DIAGNOSTIC.get("submitted_actions", []):
        evidence = action.get("_target_recovery")
        if isinstance(evidence, dict):
            target_results.append(evidence)
        else:
            target_results.append({
                "target_uri": action.get("uri"),
                "recovered": False,
                "final_target_verified": bool(action.get("_final_target_verified")),
            })
    diagnostic = semantic_diagnostic(
        _QUEUE_DIAGNOSTIC.get("queue_before", {"ok": False, "counters": {}}),
        queue_after,
        int(_QUEUE_DIAGNOSTIC.get("semantic_wait_seconds", 0) or 0),
        target_results=target_results,
    )
    diagnostic["queue_wait_result"] = _QUEUE_DIAGNOSTIC.get("wait_result")
    diagnostic["target_results"] = target_results

    failed_relatives = {
        relative
        for relative, item in items.items()
        if isinstance(item, dict) and item.get("status") == "failed"
    }

    def mark_target_failed(action: dict[str, Any], reason: str) -> None:
        asset = action.get("asset")
        relative = str(action.get("relative") or "")
        if asset is None or not relative or relative in failed_relatives:
            return
        success_bucket = action.pop("_counted_success_bucket", None)
        if success_bucket in {"add", "update"}:
            counts[success_bucket] = max(0, counts[success_bucket] - 1)
        items[relative] = failed_item(asset, reason)
        failed_relatives.add(relative)
        counts["failed"] += 1
        errors.append(f"{relative}: {reason}")

    if not queue_after.get("ok"):
        if target_results:
            for action in _QUEUE_DIAGNOSTIC.get("submitted_actions", []):
                mark_target_failed(action, "queue_status_unavailable_needs_retry")
        else:
            errors.append(f"queue status unavailable: {queue_after.get('error', 'unknown error')}")
    elif diagnostic.get("queue_gate_work_after", 0):
        if target_results:
            for action in _QUEUE_DIAGNOSTIC.get("submitted_actions", []):
                mark_target_failed(action, "queue_not_drained_needs_retry")
        else:
            errors.append("queue_not_drained_needs_retry")

    semantic_errors = diagnostic.get("semantic_new_errors", {})
    if semantic_errors.get("semantic_errors") or semantic_errors.get("semantic_nodes_errors"):
        for action in _QUEUE_DIAGNOSTIC.get("submitted_actions", []):
            mark_target_failed(action, "semantic_queue_error_needs_retry")
    other_queue_errors = {
        key: value
        for key, value in semantic_errors.items()
        if key not in {"embedding_errors", "semantic_errors", "semantic_nodes_errors"} and value
    }
    if other_queue_errors:
        for action in _QUEUE_DIAGNOSTIC.get("submitted_actions", []):
            mark_target_failed(action, "queue_error_delta_needs_retry")
    if diagnostic.get("embedding_unrecovered"):
        if target_results:
            for action, evidence in zip(_QUEUE_DIAGNOSTIC.get("submitted_actions", []), target_results):
                if not evidence.get("recovered"):
                    mark_target_failed(action, "embedding_error_unrecovered_needs_retry")
        else:
            errors.append("embedding_error_unrecovered_needs_retry")

    update_queue_diagnostic(state, diagnostic)
    state["last_sync_changes"] = [
        entry for entry in sync_changes
        if (items.get(str(entry.get("relative") or "")) or {}).get("status") == "active"
    ]
    index_entries = [
        f"{relative}:{item.get('status')}:{item.get('uri')}:{item.get('sha256')}:"
        + json.dumps(item.get("tags", {}), sort_keys=True, ensure_ascii=False)
        for relative, item in sorted(items.items())
        if item.get("status") in {"active", "blocked"}
    ]
    state["index_version"] = hashlib.sha256("\n".join(index_entries).encode()).hexdigest() if index_entries else None
    if not errors:
        completed_at = now_iso()
        state["last_incremental_success"] = completed_at
        if success_kind in {"full_sync", "reconcile"}:
            state["last_success"] = completed_at
            state["last_full_sync_success"] = completed_at
            if success_kind == "reconcile":
                state["last_reconcile_success"] = completed_at
    save_state(state)
    return counts, errors


def summarize(actions: list[dict[str, Any]]) -> dict[str, int]:
    result: dict[str, int] = {}
    for action in actions:
        result[action["action"]] = result.get(action["action"], 0) + 1
    result["eligible"] = len(actions) - result.get("orphan", 0)
    return result


def output_plan(actions: list[dict[str, Any]], as_json: bool) -> None:
    summary = summarize(actions)
    if as_json:
        payload = {
            "summary": summary,
            "actions": [{key: value for key, value in action.items() if key != "asset"} for action in actions],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print("Digital Me OpenViking sync plan")
    print(" ".join(f"{key}={summary[key]}" for key in sorted(summary)))
    for action in actions:
        if action["action"] != "unchanged":
            suffix = f" reason={action['reason']}" if action.get("reason") else ""
            print(f"{action['action'].upper():9} {action['relative']}{suffix}")


def status_payload(policy: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    assets = discover_assets(policy)
    eligible = len(assets)
    blocked_now = sum(1 for asset in assets if asset.blocked_reason)
    items = state.get("items", {})
    counts: dict[str, int] = {}
    for item in items.values():
        status = item.get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1
    active = counts.get("active", 0)
    blocked = counts.get("blocked", 0)
    failed = counts.get("failed", 0)
    last_success = state.get("last_success")
    freshness_hours = None
    if last_success:
        timestamp = datetime.fromisoformat(last_success.replace("Z", "+00:00"))
        freshness_hours = round((datetime.now(timezone.utc) - timestamp).total_seconds() / 3600, 2)
    queue_gate_work_after = state.get("queue_gate_work_after")
    if queue_gate_work_after is None:
        queue_gate_work_after = queue_gate_work(
            state.get("queue_counters_after") or {},
            state.get("processing_mode", PROCESSING_MODE),
        )
    return {
        "eligible": eligible,
        "blocked_now": blocked_now,
        "state_counts": counts,
        "active": active,
        "blocked": blocked,
        "failed": failed,
        "missing": max(0, eligible - active - blocked - failed),
        "coverage_ok": active + blocked == eligible and failed == 0,
        "last_attempt": state.get("last_attempt"),
        "last_success": last_success,
        "last_full_sync_success": state.get("last_full_sync_success"),
        "last_reconcile_success": state.get("last_reconcile_success"),
        "last_incremental_success": state.get("last_incremental_success"),
        "freshness_hours": freshness_hours,
        "index_version": state.get("index_version"),
        "semantic_status": state.get("semantic_status", "unknown"),
        "semantic_pending": state.get("semantic_pending"),
        "semantic_new_errors": state.get("semantic_new_errors", {}),
        "queue_error_delta": state.get("queue_error_delta", {}),
        "queue_work_after": state.get("queue_work_after"),
        "queue_gate_work_after": queue_gate_work_after,
        "processing_mode": state.get("processing_mode", PROCESSING_MODE),
        "embedding_error_delta": state.get("embedding_error_delta", 0),
        "embedding_recovery_proven": state.get("embedding_recovery_proven", False),
        "embedding_unrecovered": state.get("embedding_unrecovered", False),
        "embedding_recovery": state.get("embedding_recovery", {}),
        "semantic_checked_at": state.get("semantic_checked_at"),
        "queue_counters_before": state.get("queue_counters_before"),
        "queue_counters_after": state.get("queue_counters_after"),
        "queue_error_baseline": state.get("queue_error_baseline", HISTORICAL_QUEUE_ERROR_BASELINE),
        "state_path": str(STATE_PATH),
        "manifest_path": str(MANIFEST_PATH),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage curated Digital Me knowledge in local OpenViking")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "sync", "reconcile"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--scope", choices=("workspace", "private", "all"), default="all")
        sub.add_argument("--paths", nargs="*", default=[])
        sub.add_argument("--json", action="store_true")
        if name == "reconcile":
            sub.add_argument("--if-stale-hours", type=float, default=None)
            sub.add_argument("--quiet-success", action="store_true")
    status = subparsers.add_parser("status")
    status.add_argument("--json", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    started_at_ns = time.time_ns()
    if MIGRATION_LOCK.exists() and os.environ.get("DIGITAL_ME_OV_IGNORE_MIGRATION_LOCK") != "1":
        if args.command == "reconcile" and args.quiet_success:
            return 0
        print("managed sync skipped: migration lock active", file=sys.stderr)
        return 0 if args.command == "plan" else 2
    policy = load_policy()
    state = load_state()
    if args.command == "status":
        payload = status_payload(policy, state)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("Digital Me OpenViking managed sync status")
            for key, value in payload.items():
                print(f"{key}={value}")
        return 0

    if args.command == "reconcile" and args.if_stale_hours is not None:
        last_success = state.get("last_success")
        if last_success:
            timestamp = datetime.fromisoformat(last_success.replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - timestamp).total_seconds() / 3600
            if age < args.if_stale_hours:
                if not args.quiet_success:
                    print(f"managed reconcile skipped: fresh < {args.if_stale_hours:g}h")
                return 0
    assets = select_assets(discover_assets(policy), args.scope, args.paths)
    include_orphans = True
    actions = plan_actions(assets, state, args.scope, args.paths, include_orphans)
    if args.command == "plan":
        output_plan(actions, args.json)
        return 0

    if not OV_BIN.is_file() or not LOCAL_CONFIG.is_file():
        print("FAIL local_openviking_runtime_unavailable", file=sys.stderr)
        return 1
    if run_ov(["health"], check=False).returncode != 0:
        print("FAIL local_openviking_unhealthy", file=sys.stderr)
        return 1
    if args.command == "reconcile":
        for action in actions:
            if action["action"] == "unchanged" and not remote_matches(action["asset"]):
                action["action"] = "update"
                action["reason"] = "remote_missing_or_checksum_mismatch"
    full_scope = args.scope == "all" and not args.paths
    success_kind = None
    if full_scope:
        success_kind = "reconcile" if args.command == "reconcile" else "full_sync"
    counts, errors = apply_actions(
        actions,
        state,
        retag_unchanged=args.command == "reconcile",
        success_kind=success_kind,
    )
    save_manifest(policy, state, discover_assets(policy))
    candidate_detection: dict[str, Any] | None = None
    if not errors:
        candidate_detection = run_semantic_candidate_detection()
        if not candidate_detection.get("ok"):
            errors.append(f"semantic candidate detection failed: {candidate_detection.get('error', 'unknown error')}")
    clear_resolved_managed_sync_alert(
        command=args.command,
        scope=args.scope,
        paths=args.paths,
        errors=errors,
        started_at_ns=started_at_ns,
    )
    payload = {
        "counts": counts,
        "errors": errors,
        "state": str(STATE_PATH),
        "semantic_candidates": candidate_detection,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("Digital Me OpenViking sync result")
        print(" ".join(f"{key}={counts[key]}" for key in sorted(counts)))
        for error in errors:
            print(f"ERROR {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ov_v05_router import dispatch as _ov05_dispatch
    _ov05_code = _ov05_dispatch('materials', sys.argv[1:])
    if _ov05_code is not None:
        raise SystemExit(_ov05_code)

    sys.exit(main())
