#!/usr/bin/env python3
"""Discover, gate, and execute bounded OpenViking Semantic refresh candidates.

The canonical files and managed sync state remain the source of truth. This
module only writes local runtime-state ledger/audit files and derived OV
artifacts; it never edits a canonical source file.
"""

from __future__ import annotations

import argparse
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo


ROOT = Path(os.environ.get("DIGITAL_ME_ROOT", str(Path(__file__).resolve().parents[1])))
POLICY_PATH = Path(os.environ.get("DIGITAL_ME_OV_SEMANTIC_POLICY", str(ROOT / "examples/semantic-refresh-policy.example.json")))
SYNC_SCRIPT = ROOT / "scripts/sync-digital-me-openviking.py"
OV_BIN = Path(os.environ.get(
    "DIGITAL_ME_OV_BIN",
    str(Path.home() / ".local/share/digital-me/openviking/venv/bin/ov"),
))
# Keep the local subprocess guard just above the official CLI wait timeout so
# the coordinator can use its full bounded wait window without being killed by
# the Python wrapper first.
OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS = 3600
OFFICIAL_WRITE_SUBPROCESS_TIMEOUT_SECONDS = OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS + 30
# The official coordinator can return after enqueueing final vector work. Give
# that work a separately bounded ten-minute window to drain before readback.
POST_WRITE_DRAIN_TIMEOUT_SECONDS = 600
POST_WRITE_DRAIN_POLL_SECONDS = 2.0
STATE_DIR = Path(os.environ.get(
    "DIGITAL_ME_OV_STATE_DIR",
    str(Path.home() / ".local/state/digital-me/openviking-sync"),
))
STATE_PATH = Path(os.environ.get("DIGITAL_ME_OV_STATE_PATH", str(STATE_DIR / "state-v3.json")))
LEDGER_PATH = Path(os.environ.get(
    "DIGITAL_ME_OV_CANDIDATE_LEDGER",
    str(STATE_DIR / "semantic-refresh-candidates.json"),
))
AUDIT_PATH = Path(os.environ.get(
    "DIGITAL_ME_OV_CANDIDATE_AUDIT",
    str(STATE_DIR / "semantic-refresh-audit.jsonl"),
))
LOCK_PATH = Path(os.environ.get(
    "DIGITAL_ME_OV_CANDIDATE_LOCK",
    str(STATE_DIR / "semantic-refresh-candidates.lock"),
))
from digital_me_recall_audit import DB as RECALL_DB
V2_PREFIX = "viking://resources/digital-me/v2/"
ACTIVE_STATUSES = {"pending", "approved"}
TERMINAL_STATUSES = {"processed", "rejected", "expired", "failed"}
TASK_ACTIVE_STATUSES = {"pending", "queued", "running", "processing", "in_progress", "in-progress"}
TASK_TERMINAL_STATUSES = {"completed", "failed", "cancelled", "canceled"}
PREWRITE_BLOCKER_REASONS = {
    "asset_blocked",
    "managed_state_not_active",
    "policy_version_changed",
    "risk_classification_changed",
}
MANAGED_PREFLIGHT_TIMEOUT_SECONDS = 1800
_SYNC_MODULE: Any | None = None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def load_policy() -> dict[str, Any]:
    policy = load_json(POLICY_PATH, {})
    if policy.get("version") not in {1, 2}:
        raise ValueError(f"Unsupported semantic refresh policy version: {policy.get('version')}")
    return policy


def load_state(path: Path | None = None) -> dict[str, Any]:
    path = path or STATE_PATH
    value = load_json(path, {})
    return value if isinstance(value, dict) else {}


def default_ledger(policy: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "policy_version": int(policy["version"]),
        "generated_at": now_iso(),
        "candidates": [],
    }


def load_ledger(policy: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    path = path or LEDGER_PATH
    ledger = load_json(path, default_ledger(policy))
    if not isinstance(ledger, dict):
        ledger = default_ledger(policy)
    ledger.setdefault("schema_version", 1)
    ledger.setdefault("policy_version", int(policy["version"]))
    ledger.setdefault("candidates", [])
    if not isinstance(ledger["candidates"], list):
        ledger["candidates"] = []
    return ledger


def ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(STATE_DIR, 0o700)
    except OSError:
        pass


def write_json_secure(path: Path, payload: dict[str, Any]) -> None:
    ensure_state_dir()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        temporary = Path(handle.name)
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    os.chmod(path, 0o600)


def append_audit(record: dict[str, Any], path: Path | None = None) -> None:
    path = path or AUDIT_PATH
    ensure_state_dir()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    os.chmod(path, 0o600)


@contextmanager
def ledger_lock():
    ensure_state_dir()
    with LOCK_PATH.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def sync_module() -> Any:
    global _SYNC_MODULE
    if _SYNC_MODULE is not None:
        return _SYNC_MODULE
    spec = importlib.util.spec_from_file_location("digital_me_sync_for_semantic_candidates", SYNC_SCRIPT)
    if not spec or not spec.loader:
        raise RuntimeError(f"Unable to load managed sync module: {SYNC_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _SYNC_MODULE = module
    return _SYNC_MODULE


def discover_assets() -> list[Any]:
    module = sync_module()
    return module.discover_assets(module.load_policy())


def _path_matches(relative: str, rule: dict[str, Any]) -> bool:
    if rule.get("path"):
        return relative == str(rule["path"])
    pattern = str(rule.get("glob") or "")
    return bool(pattern) and fnmatch.fnmatchcase(relative, pattern)


def _contains_path_part(relative: str, markers: Iterable[str]) -> bool:
    parts = {part.lower() for part in Path(relative).parts}
    return any(str(marker).strip("/").lower() in parts for marker in markers)


def _asset_text(asset: Any, max_chars: int = 24000) -> str:
    try:
        return asset.source.read_text(encoding="utf-8", errors="replace")[:max_chars]
    except (OSError, AttributeError):
        return ""


def classify_path(relative: str, policy: dict[str, Any], asset: Any | None = None) -> dict[str, Any]:
    """Return candidate eligibility and execution risk for one canonical path."""
    relative = Path(relative).as_posix().lstrip("/")
    if _contains_path_part(relative, policy.get("excluded_path_parts", [])):
        return {"eligible": False, "risk": "excluded", "reason": "excluded_path_part"}
    if relative.startswith("proposals/") and not relative.startswith("proposals/implemented/"):
        return {"eligible": False, "risk": "excluded", "reason": "unconfirmed_proposal"}

    for rule in policy.get("confirmation_required", []):
        if _path_matches(relative, rule):
            return {
                "eligible": True,
                "risk": "confirmation_required",
                "reason": str(rule.get("reason") or "confirmation_required"),
            }

    allowlist_rule = next(
        (rule for rule in policy.get("auto_allowlist", []) if _path_matches(relative, rule)),
        None,
    )
    if allowlist_rule and allowlist_rule.get("class") == "stable_sop":
        return {
            "eligible": True,
            "risk": "auto",
            "reason": str(allowlist_rule.get("class")),
        }

    text = (relative + "\n" + _asset_text(asset)).lower()
    impact_terms = [str(term).lower() for term in policy.get("high_impact_terms", [])]
    if any(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text) for term in impact_terms):
        return {
            "eligible": True,
            "risk": "confirmation_required",
            "reason": "high_impact_business_content",
        }

    if allowlist_rule:
        rule = allowlist_rule
        if rule.get("require_activated_project"):
            tags = getattr(asset, "tags", {}) or {}
            if tags.get("default_recall") != "true":
                return {
                    "eligible": True,
                    "risk": "confirmation_required",
                    "reason": "project_not_activated",
                }
        return {
            "eligible": True,
            "risk": "auto",
            "reason": str(rule.get("class") or "allowlisted"),
        }

    return {
        "eligible": True,
        "risk": "confirmation_required",
        "reason": "not_explicitly_allowlisted",
    }


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _score_bucket(value: int, thresholds: tuple[int, int]) -> int:
    if value >= thresholds[1]:
        return 2
    if value >= thresholds[0]:
        return 1
    return 0


def score_asset(
    asset: Any,
    *,
    trigger: str,
    usage_count: int = 0,
    gap_count: int = 0,
    previous: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Compute the five bounded 0-2 score dimensions without model calls."""
    policy = policy or load_policy()
    now = now or datetime.now(timezone.utc)
    relative = str(asset.relative).lower()
    text = (relative + "\n" + _asset_text(asset)).lower()
    reuse = _score_bucket(int(usage_count), (2, 5))

    impact_terms = [str(term).lower() for term in policy.get("high_impact_terms", [])]
    impact_hits = sum(
        bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text))
        for term in impact_terms
    )
    decision_impact = 2 if impact_hits >= 2 or relative.startswith("context/projects/") else 1 if impact_hits else 0

    source_size = int(getattr(asset, "size", 0) or 0)
    source_text = _asset_text(asset)
    headings = len(re.findall(r"^#{1,6}\s+", source_text, re.M))
    tables = len(re.findall(r"^\s*\|", source_text, re.M))
    lists = len(re.findall(r"^\s*[-*]\s+", source_text, re.M))
    complexity_units = int(source_size > 2000) + int(source_size > 8000) + int(headings >= 4) + int(tables >= 4) + int(lists >= 10)
    content_complexity = 2 if complexity_units >= 3 else 1 if complexity_units >= 1 else 0

    gap_signal = 2 if trigger == "retrieval_gap" and gap_count >= 1 else 1 if gap_count else 0

    mtime = None
    try:
        mtime = datetime.fromtimestamp(asset.source.stat().st_mtime, tz=timezone.utc)
    except OSError:
        pass
    age_days = (now - mtime).total_seconds() / 86400 if mtime else 0
    previous_time = _parse_time((previous or {}).get("updated_at"))
    if previous_time:
        age_days = max(age_days, (now - previous_time).total_seconds() / 86400)
    if trigger == "material_change" and age_days < 3:
        stability = 0
    elif age_days >= 14:
        stability = 2
    elif age_days >= 3:
        stability = 1
    else:
        stability = 0

    return {
        "reuse_frequency": reuse,
        "decision_impact": decision_impact,
        "content_complexity": content_complexity,
        "retrieval_gap": gap_signal,
        "content_stability": stability,
    }


def candidate_key(uri: str, source_sha256: str, policy_version: int) -> str:
    return f"{uri}|{source_sha256}|{policy_version}"


def _candidate_id(key: str) -> str:
    return sha256_text(key)[:20]


def _unique_asset_map(assets: list[Any]) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    by_relative = {str(asset.relative): asset for asset in assets}
    by_uri: dict[str, list[Any]] = {}
    for asset in assets:
        by_uri.setdefault(str(asset.uri), []).append(asset)
    return by_relative, by_uri


def _audit_uri_maps(state: dict[str, Any]) -> tuple[dict[str, str | None], dict[str, str]]:
    """Map audit-layer URIs back to unique managed canonical URIs.

    Recall usually selects a directory ``.abstract.md`` while the managed
    candidate targets a direct canonical Markdown resource. Shared directory
    abstracts are intentionally marked ambiguous and are not assigned to one
    child resource.
    """
    aliases: dict[str, str | None] = {}
    relatives: dict[str, str] = {}
    for relative, item in (state.get("items") or {}).items():
        if not isinstance(item, dict):
            continue
        canonical = str(item.get("uri") or item.get("content_uri") or "")
        if not canonical:
            continue
        relative_value = Path(str(relative)).as_posix()
        relatives[relative_value] = canonical
        for key in ("uri", "content_uri", "abstract_uri", "l0_abstract_uri", "overview_uri"):
            alias = str(item.get(key) or "")
            if not alias:
                continue
            if alias in aliases and aliases[alias] != canonical:
                aliases[alias] = None
            else:
                aliases[alias] = canonical
    return aliases, relatives


def _normalize_audit_uri(
    uri: str,
    aliases: dict[str, str | None],
    relatives: dict[str, str],
    canonical_path: str | None = None,
) -> str:
    mapped = aliases.get(uri, uri if uri.startswith(V2_PREFIX) else None)
    if mapped:
        return mapped
    if canonical_path:
        return relatives.get(Path(canonical_path).as_posix(), "")
    return ""


def _audit_usage_and_gaps(
    policy: dict[str, Any], state: dict[str, Any] | None = None
) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    usage: dict[str, int] = {}
    gaps: dict[str, dict[str, Any]] = {}
    aliases, relatives = _audit_uri_maps(state or {})
    if not RECALL_DB.is_file():
        return usage, gaps
    lookback = datetime.now(timezone.utc) - timedelta(days=int(policy.get("recall_gap", {}).get("lookback_days", 30)))
    cutoff = lookback.timestamp()
    try:
        uri = f"file:{RECALL_DB}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error):
        return usage, gaps
    try:
        rows = connection.execute(
            """
            select c.uri, c.score, c.tags, c.selected, r.created_at, r.error, r.fallback,
                   r.environment
            from candidates c join recalls r on r.event_id = c.event_id
            where r.created_at >= ? and coalesce(r.environment, 'production') = 'production'
            """,
            (cutoff,),
        ).fetchall()
        low_score = float(policy.get("recall_gap", {}).get("low_selected_score", 0.45))
        for row in rows:
            uri_value = _normalize_audit_uri(
                str(row["uri"] or ""), aliases, relatives
            )
            if not uri_value:
                continue
            usage[uri_value] = usage.get(uri_value, 0) + 1
            try:
                tags = json.loads(row["tags"] or "{}")
            except (TypeError, json.JSONDecodeError):
                tags = {}
            is_gap = bool(row["error"]) or (
                bool(row["selected"]) and row["score"] is not None and float(row["score"]) <= low_score
            )
            if is_gap:
                entry = gaps.setdefault(uri_value, {"count": 0, "canonical_path": None, "last_seen_at": None})
                entry["count"] += 1
                entry["canonical_path"] = entry["canonical_path"] or tags.get("canonical_path")
                entry["last_seen_at"] = max(str(entry["last_seen_at"] or ""), str(row["created_at"] or ""))

        hydration_rows = connection.execute(
            "select l2_selected, trigger_reasons, ambiguity, error, created_at, environment from hydrations where created_at >= ? and coalesce(environment, 'production') = 'production'",
            (cutoff,),
        ).fetchall()
        trigger_terms = [str(x).lower() for x in policy.get("recall_gap", {}).get("trigger_terms", [])]
        for row in hydration_rows:
            reasons = str(row["trigger_reasons"] or "").lower()
            if not (row["ambiguity"] or row["error"] or any(term in reasons for term in trigger_terms)):
                continue
            try:
                selected = json.loads(row["l2_selected"] or "[]")
            except (TypeError, json.JSONDecodeError):
                selected = []
            for item in selected if isinstance(selected, list) else []:
                if not isinstance(item, dict):
                    continue
                uri_value = _normalize_audit_uri(
                    str(item.get("uri") or item.get("target_uri") or ""),
                    aliases,
                    relatives,
                    str(item.get("canonical_path") or "") or None,
                )
                if not uri_value:
                    continue
                entry = gaps.setdefault(uri_value, {"count": 0, "canonical_path": None, "last_seen_at": None})
                entry["count"] += 1
                entry["canonical_path"] = entry["canonical_path"] or (item.get("tags") or {}).get("canonical_path")
                entry["last_seen_at"] = max(str(entry["last_seen_at"] or ""), str(row["created_at"] or ""))

        # Controlled L2 fact reads are also real reuse evidence. They carry a
        # canonical relative path, so they remain attributable even when the
        # preceding L0 result was a shared directory abstract.
        fact_rows = connection.execute(
            """
            select canonical_path, local_sha256, ov_sha256, fallback, created_at,
                   environment
            from fact_reads
            where created_at >= ? and coalesce(environment, 'production') = 'production'
            """,
            (cutoff,),
        ).fetchall()
        for row in fact_rows:
            uri_value = relatives.get(Path(str(row["canonical_path"] or "")).as_posix(), "")
            if not uri_value:
                continue
            usage[uri_value] = usage.get(uri_value, 0) + 1
            local_sha = str(row["local_sha256"] or "")
            ov_sha = str(row["ov_sha256"] or "")
            if row["fallback"] or (local_sha and ov_sha and local_sha != ov_sha):
                entry = gaps.setdefault(
                    uri_value,
                    {"count": 0, "canonical_path": None, "last_seen_at": None},
                )
                entry["count"] += 1
                entry["canonical_path"] = entry["canonical_path"] or str(row["canonical_path"] or "")
                entry["last_seen_at"] = max(
                    str(entry["last_seen_at"] or ""), str(row["created_at"] or "")
                )
    except sqlite3.Error:
        return usage, gaps
    finally:
        connection.close()
    return usage, gaps


def _change_events(state: dict[str, Any]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for change in state.get("last_sync_changes", []) or []:
        if not isinstance(change, dict):
            continue
        action = str(change.get("action") or "")
        if action not in {"add", "update"}:
            continue
        trigger = "new_high_value" if action == "add" and not change.get("previous_status") else "material_change"
        if action == "update" and change.get("previous_sha256") == change.get("sha256"):
            continue
        events.append({"relative": change.get("relative"), "trigger": trigger})
    return events


def _expire_stale(ledger: dict[str, Any], assets_by_relative: dict[str, Any], state: dict[str, Any], policy: dict[str, Any], now: str) -> int:
    changed = 0
    for candidate in ledger.get("candidates", []):
        if candidate.get("status") not in ACTIVE_STATUSES:
            continue
        if int(candidate.get("policy_version", -1)) != int(policy["version"]):
            candidate.update({"status": "expired", "expired_at": now, "expired_reason": "policy_version_changed"})
            changed += 1
            continue
        relative = str(candidate.get("canonical_path") or "")
        asset = assets_by_relative.get(relative)
        item = (state.get("items") or {}).get(relative) or {}
        reason = None
        if asset is None or not getattr(asset, "source", Path("" )).is_file():
            reason = "canonical_source_missing"
        elif getattr(asset, "blocked_reason", None):
            reason = "asset_blocked"
        elif item.get("status") != "active":
            reason = "managed_state_not_active"
        elif str(item.get("uri") or "") != str(candidate.get("uri") or ""):
            reason = "managed_uri_drift"
        elif sha256_file(asset.source) != str(candidate.get("source_sha256") or ""):
            reason = "source_checksum_drift"
        if reason:
            candidate.update({"status": "expired", "expired_at": now, "expired_reason": reason})
            changed += 1
    return changed


def detect_candidates(
    policy: dict[str, Any],
    state: dict[str, Any],
    ledger: dict[str, Any],
    *,
    paths: list[str] | None = None,
    manual_triggers: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    now_value = now.isoformat()
    assets = discover_assets()
    by_relative, by_uri = _unique_asset_map(assets)
    usage, gaps = _audit_usage_and_gaps(policy, state)
    stats = {
        "events": 0,
        "created": 0,
        "deduplicated": 0,
        "below_threshold": 0,
        "excluded": 0,
        "invalid": 0,
        "expired": _expire_stale(ledger, by_relative, state, policy, now_value),
    }
    selected_paths = {Path(item).as_posix().lstrip("/") for item in (paths or [])}
    events = _change_events(state)

    # Daily sync uses vectors_only to protect interactive daytime use. At
    # night, bring every current managed resource through OpenViking's own
    # semantic_and_vectors existing-resource write once per source checksum.
    # The existing classification still gates sensitive/high-impact assets on approval.
    if policy.get("nightly_official_reindex") and not selected_paths:
        for relative, item in (state.get("items") or {}).items():
            if isinstance(item, dict) and item.get("status") == "active":
                events.append({"relative": relative, "trigger": "managed_semantic_coverage"})

    for uri_value, gap in gaps.items():
        asset_candidates = by_uri.get(uri_value, [])
        if len(asset_candidates) == 1:
            events.append({
                "relative": asset_candidates[0].relative,
                "trigger": "retrieval_gap",
                "gap_count": int(gap.get("count", 0)),
            })
        elif gap.get("canonical_path"):
            events.append({"relative": gap["canonical_path"], "trigger": "retrieval_gap", "gap_count": int(gap.get("count", 0))})

    for relative in sorted(selected_paths):
        for trigger in manual_triggers or ["retrieval_gap"]:
            events.append({"relative": relative, "trigger": trigger, "gap_count": 1 if trigger == "retrieval_gap" else 0})

    dedup_events: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        relative = Path(str(event.get("relative") or "")).as_posix()
        trigger = str(event.get("trigger") or "")
        if relative and trigger:
            dedup_events[(relative, trigger)] = event
    stats["events"] = len(dedup_events)

    existing = {
        candidate_key(str(item.get("uri") or ""), str(item.get("source_sha256") or ""), int(item.get("policy_version", -1))): item
        for item in ledger.get("candidates", [])
        if isinstance(item, dict)
    }
    threshold = int(policy.get("candidate_threshold", 7))
    for event in dedup_events.values():
        relative = Path(str(event["relative"])).as_posix()
        if selected_paths and relative not in selected_paths:
            continue
        asset = by_relative.get(relative)
        if asset is None:
            stats["invalid"] += 1
            continue
        classification = classify_path(relative, policy, asset)
        if not classification["eligible"]:
            stats["excluded"] += 1
            continue
        uri_value = str(asset.uri)
        if len(by_uri.get(uri_value, [])) != 1:
            stats["invalid"] += 1
            continue
        item = (state.get("items") or {}).get(relative) or {}
        if item.get("status") != "active" or item.get("uri") != uri_value or item.get("sha256") != asset.sha256:
            stats["invalid"] += 1
            continue
        if getattr(asset, "blocked_reason", None):
            stats["invalid"] += 1
            continue
        if sha256_file(asset.source) != asset.sha256:
            stats["invalid"] += 1
            continue
        trigger = str(event["trigger"])
        breakdown = score_asset(
            asset,
            trigger=trigger,
            usage_count=usage.get(uri_value, 0),
            gap_count=int(event.get("gap_count", gaps.get(uri_value, {}).get("count", 0)) or 0),
            previous=item,
            policy=policy,
            now=now,
        )
        score = sum(breakdown.values())
        key = candidate_key(uri_value, asset.sha256, int(policy["version"]))
        existing_item = existing.get(key)
        if existing_item is not None:
            if existing_item.get("status") == "processed" and not (existing_item.get("acceptance") or {}).get("semantic_artifact_verified"):
                existing_item["legacy_acceptance"] = existing_item.get("acceptance")
                existing_item["status"] = "pending"
                existing_item["retry_reason"] = "prior_completion_missing_semantic_artifact_proof"
            existing_item["last_seen_at"] = now_value
            observations = existing_item.setdefault("trigger_observations", [])
            if trigger not in observations:
                observations.append(trigger)
            stats["deduplicated"] += 1
            continue
        if score < threshold:
            stats["below_threshold"] += 1
            continue
        candidate = {
            "candidate_id": _candidate_id(key),
            "uri": uri_value,
            "canonical_path": relative,
            "source_sha256": asset.sha256,
            "trigger": trigger,
            "score": score,
            "score_breakdown": breakdown,
            "risk": classification["risk"],
            "risk_reason": classification["reason"],
            "status": "pending",
            "policy_version": int(policy["version"]),
            "detected_at": now_value,
            "last_seen_at": now_value,
            "trigger_observations": [trigger],
            "evidence": {
                "recent_recall_count": int(usage.get(uri_value, 0)),
                "retrieval_gap_count": int(gaps.get(uri_value, {}).get("count", event.get("gap_count", 0)) or 0),
                "source_size": int(asset.size),
            },
        }
        ledger.setdefault("candidates", []).append(candidate)
        existing[key] = candidate
        stats["created"] += 1
    ledger["generated_at"] = now_value
    return stats


def _relative_path_selected(relative: str, paths: list[str]) -> bool:
    if not paths:
        return True
    normalized = Path(relative).as_posix()
    return any(normalized == Path(value).as_posix().rstrip("/") or normalized.startswith(Path(value).as_posix().rstrip("/") + "/") for value in paths)


def _validate_candidate(candidate: dict[str, Any], policy: dict[str, Any], state: dict[str, Any], assets: dict[str, Any], uri_map: dict[str, list[Any]]) -> tuple[bool, str, Any | None]:
    if int(candidate.get("policy_version", -1)) != int(policy["version"]):
        return False, "policy_version_changed", None
    relative = str(candidate.get("canonical_path") or "")
    asset = assets.get(relative)
    if asset is None:
        return False, "canonical_source_missing", None
    if len(uri_map.get(str(candidate.get("uri") or ""), [])) != 1:
        return False, "uri_not_unique", None
    item = (state.get("items") or {}).get(relative) or {}
    if item.get("status") != "active":
        return False, "managed_state_not_active", asset
    if item.get("uri") != candidate.get("uri"):
        return False, "managed_uri_drift", asset
    if item.get("sha256") != candidate.get("source_sha256"):
        return False, "managed_checksum_drift", asset
    if getattr(asset, "blocked_reason", None):
        return False, f"asset_blocked:{asset.blocked_reason}", asset
    current_hash = sha256_file(asset.source)
    if current_hash != candidate.get("source_sha256"):
        return False, "source_checksum_drift", asset
    classification = classify_path(relative, policy, asset)
    if not classification["eligible"]:
        return False, classification["reason"], asset
    if classification["risk"] != candidate.get("risk"):
        return False, "risk_classification_changed", asset
    return True, "ok", asset


def preflight_managed_state(
    *,
    state: dict[str, Any] | None = None,
    assets: list[Any] | None = None,
    dry_run: bool = False,
    runner: Any | None = None,
    state_reader: Any | None = None,
) -> dict[str, Any]:
    """Recover failed workspace-managed entries through the official sync path.

    Only exact already-managed workspace paths are passed to ``reconcile``.
    Private-scope failures are reported but never pulled into this preflight.
    The official sync CLI owns state writes, queue gates, remote checksum
    readback, and candidate detection; this helper never edits state-v3.json.
    """
    initial_state = state if state is not None else load_state()
    discovered = assets if assets is not None else discover_assets()
    by_relative = {str(asset.relative): asset for asset in discovered}
    failed = [
        (str(relative), item)
        for relative, item in sorted((initial_state.get("items") or {}).items())
        if isinstance(item, dict) and item.get("status") == "failed"
    ]
    targets: list[tuple[str, Any]] = []
    out_of_scope: list[str] = []
    unresolved: list[str] = []
    for relative, item in failed:
        asset = by_relative.get(relative)
        if item.get("scope") != "workspace":
            out_of_scope.append(relative)
            continue
        if asset is None or getattr(asset, "scope", None) != "workspace":
            unresolved.append(relative)
            continue
        targets.append((relative, asset))

    result: dict[str, Any] = {
        "ok": not unresolved,
        "status": "clean" if not targets and not unresolved else "ready",
        "failed_item_count": len(failed),
        "planned_paths": [relative for relative, _ in targets],
        "attempted_paths": [],
        "recovered_paths": [],
        "unresolved_paths": unresolved,
        "out_of_scope_paths": out_of_scope,
        "recovery_errors": [],
    }
    if unresolved:
        result["status"] = "blocked"
        return result
    if not targets:
        return result
    if dry_run:
        result["status"] = "dry_run"
        return result

    paths = [relative for relative, _ in targets]
    command = [
        sys.executable,
        str(SYNC_SCRIPT),
        "reconcile",
        "--scope",
        "workspace",
        "--paths",
        *paths,
        "--json",
    ]
    env = os.environ.copy()
    # This is managed-state repair only, never a Semantic regeneration.
    env["DIGITAL_ME_OV_SYNC_PROCESSING_MODE"] = "vectors_only"
    invoke = runner or subprocess.run
    result["attempted_paths"] = paths
    try:
        completed = invoke(
            command,
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=MANAGED_PREFLIGHT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        result.update({
            "ok": False,
            "status": "recovery_failed",
            "unresolved_paths": paths,
            "recovery_errors": [type(exc).__name__],
        })
        return result

    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError:
        payload = {}
    command_errors = payload.get("errors") if isinstance(payload, dict) else None
    if completed.returncode != 0 or command_errors:
        result.update({
            "ok": False,
            "status": "recovery_failed",
            "unresolved_paths": paths,
            "recovery_errors": ["managed_reconcile_failed"],
        })
        return result

    current_state = (state_reader or load_state)()
    for relative, asset in targets:
        item = (current_state.get("items") or {}).get(relative) or {}
        expected_status = "blocked" if getattr(asset, "blocked_reason", None) else "active"
        current_source_hash = ""
        try:
            current_source_hash = sha256_file(asset.source)
        except OSError:
            pass
        if (
            item.get("status") == expected_status
            and item.get("uri") == asset.uri
            and item.get("sha256") == asset.sha256
            and current_source_hash == asset.sha256
        ):
            result["recovered_paths"].append(relative)
        else:
            result["unresolved_paths"].append(relative)

    result["ok"] = not result["unresolved_paths"]
    result["status"] = "recovered" if result["ok"] else "recovery_failed"
    if not result["ok"]:
        result["recovery_errors"] = ["managed_state_readback_mismatch"]
    return result


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "0").strip().lower() in {"1", "true", "yes", "on"}


def execution_phase(policy: dict[str, Any]) -> str:
    return os.environ.get("DIGITAL_ME_OV_SEMANTIC_PHASE", str(policy.get("phase", "observe"))).strip().lower()


def execution_limit(policy: dict[str, Any], requested: int | None = None) -> int:
    phase = execution_phase(policy)
    configured = int(policy.get("limits", {}).get(phase, 0) or 0)
    if requested is not None:
        configured = min(configured, max(0, int(requested)))
    return max(0, configured)


def window_seconds(now: datetime | None = None) -> int:
    """Batch work is allowed only 23:00-08:00 Asia/Shanghai, including catch-up runs."""
    current = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Shanghai"))
    if 8 <= current.hour < 23:
        return 0
    end = current.replace(hour=8, minute=0, second=0, microsecond=0)
    if current.hour >= 23:
        end += timedelta(days=1)
    return max(0, int((end - current).total_seconds()))


def _ov_env() -> dict[str, str]:
    env = os.environ.copy()
    local_config = env.get("OPENVIKING_LOCAL_CLI_CONFIG_FILE", str(Path.home() / ".openviking/ovcli.conf.local"))
    env["OPENVIKING_CLI_CONFIG_FILE"] = local_config
    return env


def run_ov(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(OV_BIN), *args],
        cwd=ROOT,
        env=_ov_env(),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def verify_write_cli() -> tuple[bool, str]:
    """Verify the official existing-resource update surface.

    Semantic refresh must go through ``ov write --from-file`` so the
    canonical file remains the input and OpenViking owns the processing
    lifecycle.  Keep this check read-only; it is safe to run during a
    dry-run or while the maintenance caller is still deciding whether to
    execute a candidate.
    """
    result = run_ov(["write", "--help"], timeout=30)
    output = f"{result.stdout}\n{result.stderr}"
    required = ("--from-file", "--processing-mode", "semantic_and_vectors")
    if result.returncode != 0:
        return False, "write_help_failed"
    missing = [token for token in required if token not in output]
    if missing:
        return False, "write_help_missing:" + ",".join(missing)
    task_help = run_ov(["task", "status", "--help"], timeout=30)
    task_output = f"{task_help.stdout}\n{task_help.stderr}".lower()
    if task_help.returncode != 0 or "task status" not in task_output:
        return False, "task_status_help_failed"
    return True, "ok"


def verify_reindex_cli() -> tuple[bool, str]:
    """Backward-compatible name for callers written before the write path.

    The implementation intentionally verifies ``ov write`` only; no direct
    ``ov reindex`` invocation remains in this module.
    """
    return verify_write_cli()


def parse_json_output(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    text = (result.stdout or "")
    start = text.find("{")
    if start < 0:
        raise RuntimeError((result.stderr or text or "OpenViking returned no JSON")[-500:])
    payload = json.loads(text[start:])
    if not payload.get("ok", False):
        raise RuntimeError(str(payload.get("error") or payload.get("message") or "OpenViking operation failed"))
    return payload


def _walk(value: Any) -> Iterable[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield key, child
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def extract_task_ids(payload: dict[str, Any]) -> list[str]:
    result: list[str] = []
    for key, value in _walk(payload):
        if str(key).lower() not in {"task_id", "taskid", "task-id"}:
            continue
        if isinstance(value, (str, int)) and str(value) not in result:
            result.append(str(value))
    return result


def task_record(payload: dict[str, Any]) -> dict[str, Any]:
    result = payload.get("result")
    return result if isinstance(result, dict) else {}


def wait_for_task(
    task_id: str,
    *,
    timeout: int = OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS,
    poll_seconds: float = 5.0,
) -> dict[str, Any]:
    """Wait for an async official-write task and return its final record."""
    started = time.monotonic()
    deadline = started + timeout
    no_progress_deadline = started + min(OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS, timeout)
    last_signature: tuple[Any, ...] | None = None
    not_found_deadline = started + min(30, timeout)
    while True:
        result = run_ov(["task", "status", task_id, "-o", "json"], timeout=60)
        if result.returncode:
            detail = (result.stderr or result.stdout or "ov task status failed")[-500:]
            if "NOT_FOUND" in detail and time.monotonic() < not_found_deadline:
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
                continue
            raise RuntimeError(f"semantic_write_task_status_failed:{detail}")
        payload = parse_json_output(result)
        record = task_record(payload)
        status = str(record.get("status") or record.get("state") or "").lower()
        if status in TASK_TERMINAL_STATUSES:
            if status not in {"completed"}:
                detail = str(record.get("error") or record.get("result") or status)[-500:]
                raise RuntimeError(f"semantic_write_task_{status}:{detail}")
            return record
        if status not in TASK_ACTIVE_STATUSES:
            raise RuntimeError(f"semantic_write_task_unknown_status:{status or 'missing'}")

        signature = (status, record.get("stage"))
        if signature != last_signature:
            last_signature = signature
            no_progress_deadline = min(
                deadline,
                time.monotonic() + OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS,
            )
        now = time.monotonic()
        if now >= no_progress_deadline:
            raise RuntimeError("semantic_write_task_no_progress")
        if now >= deadline:
            raise RuntimeError("semantic_write_task_timeout")
        time.sleep(min(poll_seconds, max(0.0, deadline - now)))


def wait_for_reindex_task(
    task_id: str,
    *,
    timeout: int = OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS,
    poll_seconds: float = 5.0,
) -> dict[str, Any]:
    """Compatibility wrapper for the former task-wait helper."""
    return wait_for_task(task_id, timeout=timeout, poll_seconds=poll_seconds)


def task_entries(payload: dict[str, Any]) -> list[dict[str, Any]]:
    result = payload.get("result")
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    if isinstance(result, dict):
        for key in ("tasks", "items", "data"):
            if isinstance(result.get(key), list):
                return [item for item in result[key] if isinstance(item, dict)]
    return []


def active_task_entries(payload: dict[str, Any]) -> list[dict[str, Any]]:
    active: list[dict[str, Any]] = []
    for item in task_entries(payload):
        status = str(item.get("status") or item.get("state") or "").lower()
        if status in TASK_ACTIVE_STATUSES:
            active.append(item)
    return active


def queue_counters(payload: dict[str, Any]) -> dict[str, dict[str, int]]:
    result = payload.get("result") or {}
    components = result.get("components") or {}
    queue = components.get("queue") or result.get("queue") or {}
    text = str(queue.get("status") or "")
    pattern = re.compile(
        r"\|\s*(Embedding|Semantic|Semantic-Nodes|ExternalParse|AddResource|SessionCommit)\s*\|"
        r"\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|"
    )
    values: dict[str, dict[str, int]] = {}
    for match in pattern.finditer(text):
        values[match.group(1)] = {
            "pending": int(match.group(2)),
            "processing": int(match.group(3)),
            "processed": int(match.group(4)),
            "requeued": int(match.group(5)),
            "errors": int(match.group(6)),
            "total": int(match.group(7)),
        }
    return values


def snapshot() -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    result = run_ov(["status", "-o", "json"], timeout=60)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "ov status failed")[-500:])
    payload = parse_json_output(result)
    counters = queue_counters(payload)
    if not counters:
        raise RuntimeError("queue_status_not_found")
    return payload, counters


def _queue_delta(before: dict[str, dict[str, int]], after: dict[str, dict[str, int]], name: str, field: str) -> int:
    return int(after.get(name, {}).get(field, 0)) - int(before.get(name, {}).get(field, 0))


def queue_work(counters: dict[str, dict[str, int]]) -> int:
    """Return pending + processing work across every reported queue."""
    return sum(
        int(values.get("pending", 0) or 0) + int(values.get("processing", 0) or 0)
        for values in counters.values()
    )


def wait_for_post_write_drain(
    *,
    timeout: float = POST_WRITE_DRAIN_TIMEOUT_SECONDS,
    poll_seconds: float = POST_WRITE_DRAIN_POLL_SECONDS,
) -> tuple[dict[str, Any], dict[str, dict[str, int]], dict[str, Any]]:
    """Wait for authoritative queue and task state to become idle."""
    started = time.monotonic()
    deadline = started + max(0.0, float(timeout))
    while True:
        after_payload, after_queue = snapshot()
        after_tasks_result = run_ov(["task", "list", "-o", "json"], timeout=60)
        if after_tasks_result.returncode:
            raise RuntimeError(
                (after_tasks_result.stderr or after_tasks_result.stdout or "ov task list failed")[-500:]
            )
        after_tasks = parse_json_output(after_tasks_result)
        active_tasks = active_task_entries(after_tasks)
        if not active_tasks and queue_work(after_queue) == 0:
            return after_payload, after_queue, after_tasks

        now = time.monotonic()
        if now >= deadline:
            raise RuntimeError("semantic_write_queue_drain_timeout")
        time.sleep(min(max(0.0, poll_seconds), max(0.0, deadline - now)))


def queue_error_deltas(
    before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]
) -> dict[str, int]:
    """Capture per-run error increments instead of comparing a fixed history."""
    return {
        f"{name.lower().replace('-', '_')}_errors": max(
            0, _queue_delta(before, after, name, "errors")
        )
        for name in ("Embedding", "Semantic", "Semantic-Nodes")
    }


def _semantic_artifact_details(payload: dict[str, Any], uri: str) -> dict[str, Any]:
    """Extract a target's derived semantic artifact without storing its text."""
    result = payload.get("result") or {}
    resources = result.get("resources") if isinstance(result, dict) else None
    for hit in resources or []:
        if not isinstance(hit, dict) or str(hit.get("uri") or "") != uri:
            continue
        # OpenViking versions have used ``abstract`` and ``summary`` for the
        # derived L0/L1 text.  Keep the extraction deliberately narrow and
        # hash only the returned text.
        for key in ("abstract", "semantic_summary", "summary", "semantic_artifact"):
            if key not in hit:
                continue
            value = hit.get(key)
            if isinstance(value, dict):
                value = value.get("text") or value.get("content") or value.get("value")
            present = value is not None
            text = str(value or "").strip()
            if text:
                return {
                    "present": True,
                    "empty": False,
                    "sha256": sha256_text(text),
                }
            return {"present": present, "empty": True, "sha256": None}
    return {"present": False, "empty": True, "sha256": None}


def _first_semantic_artifact_hash(find_results: list[dict[str, Any]]) -> str | None:
    for item in find_results:
        value = item.get("semantic_artifact_sha256")
        if value:
            return str(value)
    return None


def _task_field(task: dict[str, Any], names: Iterable[str]) -> Any:
    wanted = {str(name).lower() for name in names}
    for key, value in _walk(task):
        if str(key).lower() in wanted:
            return value
    return None


def _task_targets_uri(task: dict[str, Any], uri: str) -> bool:
    if not task:
        return False
    return uri in json.dumps(task, ensure_ascii=False, sort_keys=True)


def _target_processing_evidence(
    task: dict[str, Any],
    task_ids: list[str],
    uri: str,
    before_queue: dict[str, dict[str, int]],
    after_queue: dict[str, dict[str, int]],
    *,
    final_target_verified: bool,
) -> dict[str, Any]:
    """Prove target-specific recovery for a per-run Embedding error.

    Queue counters are global, so a global processed/requeued increment alone
    cannot recover an error. The official write task is target-scoped; its
    tracked task plus a target readback and a processed/requeued increment are
    required before an error delta is considered recovered.
    """
    processed_delta = max(0, _queue_delta(before_queue, after_queue, "Embedding", "processed"))
    requeued_delta = max(0, _queue_delta(before_queue, after_queue, "Embedding", "requeued"))
    task_status = str(_task_field(task, ("status", "state")) or "").lower()
    target_task = bool(task_ids) or _task_targets_uri(task, uri)
    explicit_progress = any(
        int(_task_field(task, (name,)) or 0) > 0
        for name in ("processed", "processed_records", "embedding_processed", "requeued", "embedding_requeued", "retried", "retry_count")
        if str(_task_field(task, (name,)) or "").strip().lstrip("-").isdigit()
    )
    queue_progress = processed_delta > 0 or requeued_delta > 0
    task_completed = task_status in TASK_TERMINAL_STATUSES and task_status == "completed"
    return {
        "target_uri": uri,
        "task_ids": list(task_ids),
        "task_status": task_status,
        "target_task": target_task,
        "queue_processed_delta": processed_delta,
        "queue_requeued_delta": requeued_delta,
        "task_progress": explicit_progress,
        "queue_progress": queue_progress,
        "final_target_verified": bool(final_target_verified),
        "recovered": bool(
            target_task
            and task_completed
            and queue_progress
            and final_target_verified
            and (explicit_progress or bool(task_ids))
        ),
    }


def semantic_write_args(uri: str, canonical_path: str | Path) -> list[str]:
    """Build the official existing-resource update command."""
    return [
        "write",
        str(uri),
        "--from-file",
        str(canonical_path),
        "--processing-mode",
        "semantic_and_vectors",
        "--wait",
        "--timeout",
        str(OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS),
        "-o",
        "json",
    ]


def validate_semantic_artifact_transition(
    before_sha256: str | None, after_sha256: str | None
) -> bool:
    """Require a non-empty derived artifact and report whether its hash changed."""
    if not after_sha256:
        raise RuntimeError("semantic_artifact_empty")
    return before_sha256 != after_sha256


QUEUE_FAILURE_COUNT_KEYS = {
    "error_count",
    "failed_count",
    "failure_count",
    "failed_records",
    "errors",
}
QUEUE_FAILURE_STATUS_KEYS = {"status", "state"}
QUEUE_FAILURE_STATUSES = {"failed", "error", "cancelled", "canceled"}


def _positive_count(value: Any) -> bool:
    """Return whether a JSON count is numerically greater than zero."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, str):
        try:
            return float(value.strip()) > 0
        except ValueError:
            return False
    return False


def _queue_failure_details(value: Any, path: str = "queue_status") -> list[str]:
    """Find explicit queue failures without matching field names as text."""
    failures: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            key_lower = str(key).lower()
            if key_lower in QUEUE_FAILURE_COUNT_KEYS and _positive_count(child):
                failures.append(f"{child_path}={child}")
            elif key_lower in QUEUE_FAILURE_STATUS_KEYS:
                status = str(child or "").strip().lower()
                if status in QUEUE_FAILURE_STATUSES:
                    failures.append(f"{child_path}={child}")
            failures.extend(_queue_failure_details(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            failures.extend(_queue_failure_details(child, f"{path}[{index}]"))
    return failures


def validate_write_result(result: dict[str, Any]) -> None:
    """Accept the official coordinator result only after both artifacts finish."""
    semantic_status = str(result.get("semantic_status") or "").strip().lower()
    vector_status = str(result.get("vector_status") or "").strip().lower()
    if semantic_status not in {"complete", "completed", "success", "ready"}:
        raise RuntimeError(f"semantic_write_semantic_status:{semantic_status or 'missing'}")
    if vector_status not in {"complete", "completed", "success", "ready"}:
        raise RuntimeError(f"semantic_write_vector_status:{vector_status or 'missing'}")
    queue_status = result.get("queue_status")
    if queue_status is None:
        return
    failures = _queue_failure_details(queue_status)
    if isinstance(queue_status, str) and queue_status.strip().lower() in QUEUE_FAILURE_STATUSES:
        failures.append(f"queue_status={queue_status}")
    if failures:
        detail = "; ".join(failures)[-300:]
        raise RuntimeError(f"semantic_write_queue_status:{detail}")


def representative_queries(asset: Any) -> list[str]:
    text = _asset_text(asset, 40000)
    headings = [re.sub(r"^#{1,6}\s+", "", line).strip() for line in text.splitlines() if re.match(r"^#{1,6}\s+", line)]
    headings = [item for item in headings if item]
    stem = Path(str(asset.relative)).stem.replace("-", " ").replace("_", " ").strip()
    candidates = [
        headings[0] if headings else stem,
        " ".join(headings[:2]) if len(headings) >= 2 else f"{stem} overview",
        " ".join(headings[:3]) if len(headings) >= 3 else f"{stem} operating context",
    ]
    result: list[str] = []
    for value in candidates:
        value = re.sub(r"\s+", " ", value).strip()[:160]
        if value and value not in result:
            result.append(value)
    while len(result) < 3:
        result.append(f"{stem} query {len(result) + 1}")
    return result[:3]


def run_find(query: str, uri: str, canonical_path: str) -> dict[str, Any]:
    started = time.monotonic()
    result = run_ov(["find", query, "-u", uri, "-L", "0,1,2", "-n", "5", "-o", "json"], timeout=90)
    duration = round(time.monotonic() - started, 3)
    if result.returncode:
        return {
            "query_sha256": sha256_text(query),
            "duration_seconds": duration,
            "ok": False,
            "error": (result.stderr or result.stdout or "ov find failed")[-500:],
        }
    try:
        payload = parse_json_output(result)
    except (RuntimeError, json.JSONDecodeError) as exc:
        return {
            "query_sha256": sha256_text(query),
            "duration_seconds": duration,
            "ok": False,
            "error": str(exc)[-500:],
        }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    result_value = payload.get("result") or {}
    resources = result_value.get("resources") if isinstance(result_value, dict) else None
    memories = result_value.get("memories") if isinstance(result_value, dict) else None
    hits = len(resources or []) + len(memories or [])
    target_hit = uri in blob or canonical_path in blob
    artifact = _semantic_artifact_details(payload, uri)
    return {
        "query_sha256": sha256_text(query),
        "duration_seconds": duration,
        "ok": True,
        "hit_count": hits,
        "target_hit": target_hit,
        "result_sha256": sha256_text(blob),
        "semantic_artifact_present": bool(artifact["present"]),
        "semantic_artifact_sha256": artifact["sha256"],
    }


def _stat_resource(uri: str) -> dict[str, Any]:
    result = run_ov(["stat", uri, "-o", "json"], timeout=60)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "ov stat failed")[-500:])
    payload = parse_json_output(result)
    stat = payload.get("result") or {}
    if stat.get("isDir"):
        raise RuntimeError("managed_target_is_directory")
    # Download only to an ephemeral path so acceptance verifies the actual OV
    # resource bytes without persisting canonical content in runtime state.
    with tempfile.TemporaryDirectory(prefix="ov-semantic-resource-readback-") as tmp:
        target = Path(tmp) / "resource.md"
        content_result = run_ov(["get", uri, str(target)], timeout=60)
        if content_result.returncode:
            raise RuntimeError(
                (content_result.stderr or content_result.stdout or "ov get failed")[-500:]
            )
        if not target.is_file():
            raise RuntimeError("ov_get_readback_missing")
        content_sha256 = sha256_file(target)
    return {
        "ok": True,
        "name": stat.get("name"),
        "size": stat.get("size"),
        "mod_time": stat.get("modTime"),
        "content_sha256": content_sha256,
    }


def _refresh_one(candidate: dict[str, Any], policy: dict[str, Any], state: dict[str, Any], assets: dict[str, Any], uri_map: dict[str, list[Any]]) -> dict[str, Any]:
    started = time.monotonic()
    audit: dict[str, Any] = {
        "event": "semantic_refresh",
        "started_at": now_iso(),
        "candidate_id": candidate.get("candidate_id"),
        "uri": candidate.get("uri"),
        "canonical_path": candidate.get("canonical_path"),
        "source_sha256": candidate.get("source_sha256"),
        "policy_version": candidate.get("policy_version"),
        "risk": candidate.get("risk"),
        "status": "failed",
        "semantic_write_started": False,
        "prewrite_blocker": False,
    }
    before_queue: dict[str, dict[str, int]] = {}
    after_queue: dict[str, dict[str, int]] = {}
    before_tasks: dict[str, Any] = {}
    after_tasks: dict[str, Any] = {}
    task_ids: list[str] = []
    tracked_task: dict[str, Any] = {}
    valid, reason, asset = _validate_candidate(candidate, policy, state, assets, uri_map)
    if not valid or asset is None:
        if reason in {"source_checksum_drift", "managed_checksum_drift", "canonical_source_missing"}:
            candidate.update({"status": "expired", "expired_at": now_iso(), "expired_reason": reason})
        else:
            candidate.update({
                "status": "failed",
                "failed_at": now_iso(),
                "failure_reason": reason,
                "needs_retry": True,
                "retry_reason": reason,
            })
        blocker_key = str(reason).split(":", 1)[0]
        audit.update({
            "status": candidate.get("status"),
            "failure_reason": reason,
            "prewrite_blocker": blocker_key in PREWRITE_BLOCKER_REASONS,
            "duration_seconds": round(time.monotonic() - started, 3),
        })
        return audit

    try:
        canonical_before = sha256_file(asset.source)
        before_payload, before_queue = snapshot()
        before_tasks_result = run_ov(["task", "list", "-o", "json"], timeout=60)
        if before_tasks_result.returncode:
            raise RuntimeError((before_tasks_result.stderr or before_tasks_result.stdout or "ov task list failed")[-500:])
        before_tasks = parse_json_output(before_tasks_result)
        preexisting_work = sum(
            int(values.get("pending", 0)) + int(values.get("processing", 0))
            for values in before_queue.values()
        )
        if preexisting_work or active_task_entries(before_tasks):
            raise RuntimeError("preexisting_queue_work")

        queries = representative_queries(asset)
        before_find = [run_find(query, str(candidate["uri"]), str(candidate["canonical_path"])) for query in queries]
        if any(not item.get("ok") for item in before_find):
            raise RuntimeError("pre_refresh_recall_failed")
        before_semantic_sha256 = _first_semantic_artifact_hash(before_find)

        # The official existing-resource update path preserves the canonical
        # source while asking OpenViking to regenerate semantic and vector
        # artifacts.  Do not use the direct-file ``reindex`` command here.
        audit["semantic_write_started"] = True
        write_result = run_ov(
            semantic_write_args(str(candidate["uri"]), asset.source),
            timeout=OFFICIAL_WRITE_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if write_result.returncode:
            raise RuntimeError(
                (write_result.stderr or write_result.stdout or "ov write failed")[-500:]
            )
        write_payload = parse_json_output(write_result)
        task_ids = extract_task_ids(write_payload)
        write_record = task_record(write_payload)
        if task_ids:
            tracked_task = wait_for_reindex_task(
                task_ids[0], timeout=OFFICIAL_WRITE_CLI_TIMEOUT_SECONDS
            )
        else:
            # ``ov write --wait`` is normally completed by
            # ContentWriteCoordinator and returns semantic/vector/queue
            # status without a task id. A task id is optional evidence, not a
            # prerequisite for the official synchronous result.
            tracked_task = {"status": "completed", "result": write_record}
        task_result = tracked_task.get("result") or {}
        if not isinstance(task_result, dict):
            task_result = tracked_task
        # The write response carries coordinator status even when a task
        # record is also returned. Preserve both sources for validation.
        combined_write_result = dict(write_record)
        combined_write_result.update(task_result)
        validate_write_result(combined_write_result)
        task_status = str(tracked_task.get("status") or tracked_task.get("state") or "").lower()
        if task_status != "completed":
            raise RuntimeError(f"semantic_write_task_not_completed:{task_status or 'missing'}")
        semantic_generated = _task_field(task_result, ("semantic_generated",))
        if semantic_generated is not None and int(semantic_generated or 0) <= 0:
            raise RuntimeError("semantic_generation_not_proven")
        failed_records = _task_field(task_result, ("failed_records",))
        if failed_records is not None and int(failed_records or 0) > 0:
            raise RuntimeError("semantic_write_failed_records")
        task_semantic_sha256 = _task_field(
            task_result,
            ("semantic_sha256", "semantic_artifact_sha256", "file_semantic_summary_sha256"),
        )

        after_payload, after_queue, after_tasks = wait_for_post_write_drain()
        active_tasks = active_task_entries(after_tasks)
        queue_errors = queue_error_deltas(before_queue, after_queue)
        semantic_error_delta = queue_errors["semantic_errors"]
        node_error_delta = queue_errors["semantic_nodes_errors"]
        embedding_error_delta = queue_errors["embedding_errors"]
        all_queue_work = queue_work(after_queue)
        if active_tasks or all_queue_work:
            raise RuntimeError("task_or_queue_work_remaining")

        resource_stat = _stat_resource(str(candidate["uri"]))
        if resource_stat.get("content_sha256") != canonical_before:
            raise RuntimeError("resource_checksum_mismatch")
        after_find = [run_find(query, str(candidate["uri"]), str(candidate["canonical_path"])) for query in queries]
        if any(not item.get("ok") for item in after_find):
            raise RuntimeError("post_refresh_recall_failed")
        if any(int(item.get("hit_count", 0)) < 1 or not item.get("target_hit") for item in after_find):
            raise RuntimeError("post_refresh_recall_target_not_found")
        after_semantic_sha256 = _first_semantic_artifact_hash(after_find)
        semantic_artifact_changed = validate_semantic_artifact_transition(
            before_semantic_sha256, after_semantic_sha256
        )
        if task_semantic_sha256 and str(task_semantic_sha256) != str(after_semantic_sha256):
            raise RuntimeError("semantic_artifact_task_readback_mismatch")
        canonical_after = sha256_file(asset.source)
        if canonical_before != canonical_after:
            raise RuntimeError("canonical_checksum_changed")

        target_recovery = _target_processing_evidence(
            {**task_result, "status": task_status},
            task_ids,
            str(candidate["uri"]),
            before_queue,
            after_queue,
            final_target_verified=bool(
                resource_stat.get("content_sha256") == canonical_before
                and after_semantic_sha256
            ),
        )
        if semantic_error_delta or node_error_delta:
            raise RuntimeError(
                f"new_semantic_error:semantic={semantic_error_delta},nodes={node_error_delta}"
            )
        if embedding_error_delta and not target_recovery["recovered"]:
            raise RuntimeError(f"unrecoverable_embedding_error:{embedding_error_delta}")

        duration = round(time.monotonic() - started, 3)
        acceptance = {
            "operation": "official_existing_resource_write",
            "processing_mode": "semantic_and_vectors",
            "semantic_generated": 1,
            "semantic_sha256": after_semantic_sha256,
            "semantic_task_sha256": task_semantic_sha256,
            "semantic_artifact_changed": semantic_artifact_changed,
            "semantic_artifact_verified": True,
            "task_status": task_status,
            "semantic_error_delta": semantic_error_delta,
            "semantic_nodes_error_delta": node_error_delta,
            "embedding_error_delta": embedding_error_delta,
            "embedding_recovered": bool(embedding_error_delta == 0 or target_recovery["recovered"]),
            "embedding_recovery": target_recovery,
            "queue_error_delta": queue_errors,
            "canonical_checksum_before": canonical_before,
            "canonical_checksum_after": canonical_after,
            "canonical_unchanged": True,
            "task_list_active_after": len(active_tasks),
            "queue_work_after": all_queue_work,
            "resource_stat": resource_stat,
            "resource_checksum_matches_canonical": True,
            "representative_query_count": len(queries),
            "before_recall": before_find,
            "after_recall": after_find,
            "source_bounded": True,
        }
        candidate.update({
            "status": "processed",
            "processed_at": now_iso(),
            "task_id": task_ids[0] if task_ids else None,
            "task_ids": task_ids,
            "task_status": task_status,
            "duration_seconds": duration,
            "acceptance": acceptance,
            "last_error": None,
            "needs_retry": False,
        })
        audit.update({
            "status": "processed",
            "task_id": task_ids[0] if task_ids else None,
            "task_ids": task_ids,
            "task_status": task_status,
            "duration_seconds": duration,
            "acceptance": acceptance,
            "queue_before": before_queue,
            "queue_after": after_queue,
            "queue_error_delta": queue_errors,
            "task_count_before": len(task_entries(before_tasks)),
            "task_count_after": len(task_entries(after_tasks)),
        })
        return audit
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        reason = str(exc)[-800:]
        candidate.update({
            "status": "failed",
            "failed_at": now_iso(),
            "failure_reason": reason,
            "duration_seconds": round(time.monotonic() - started, 3),
            "needs_retry": True,
            "retry_reason": reason,
        })
        audit.update({
            "status": "failed",
            "failure_reason": reason,
            "duration_seconds": round(time.monotonic() - started, 3),
            "queue_before": before_queue,
            "queue_after": after_queue,
            "queue_error_delta": queue_error_deltas(before_queue, after_queue),
        })
        return audit


def _select_for_execution(ledger: dict[str, Any], policy: dict[str, Any], state: dict[str, Any], *, limit: int | None = None) -> tuple[list[dict[str, Any]], str]:
    enabled = os.environ.get("DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH")
    if not (policy.get("default_auto_enabled", False) if enabled is None else _env_truthy("DIGITAL_ME_OV_AUTO_SEMANTIC_REFRESH")):
        return [], "auto_disabled"
    phase = execution_phase(policy)
    if phase not in {"mvp", "stable"}:
        return [], f"phase_{phase}_observe_only"
    effective_limit = execution_limit(policy, limit)
    if effective_limit <= 0:
        return [], "limit_zero"
    candidates = [item for item in ledger.get("candidates", []) if isinstance(item, dict) and item.get("status") in ACTIVE_STATUSES]
    # Confirmation-required candidates only pass when explicitly approved.
    candidates = [
        item for item in candidates
        if item.get("risk") == "auto" and item.get("status") == "pending"
        or item.get("risk") == "auto" and item.get("status") == "approved"
        or item.get("risk") == "confirmation_required" and item.get("status") == "approved"
    ]
    candidates.sort(key=lambda item: (
        0 if item.get("status") == "pending" and item.get("retry_at") else 1,
        -int(item.get("score", 0)),
        str(item.get("detected_at") or ""),
        str(item.get("candidate_id") or ""),
    ))
    return candidates[:effective_limit], "ready"


def execute_candidates(policy: dict[str, Any], state: dict[str, Any], ledger: dict[str, Any], *, dry_run: bool = False, limit: int | None = None) -> dict[str, Any]:
    with ledger_lock():
        ledger = load_ledger(policy)
        state = load_state()
        assets = discover_assets()
        by_relative, by_uri = _unique_asset_map(assets)
        selected, reason = _select_for_execution(ledger, policy, state, limit=limit)
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "phase": execution_phase(policy),
                "reason": reason,
                "planned": [
                    {key: item.get(key) for key in ("candidate_id", "uri", "canonical_path", "score", "risk", "status", "policy_version")}
                    for item in selected
                ],
                "planned_count": len(selected),
            }
        if not selected:
            return {"ok": True, "dry_run": False, "phase": execution_phase(policy), "reason": reason, "processed_count": 0, "stopped": False}

        if window_seconds() < 1200:
            return {"ok": True, "reason": "outside_window_or_insufficient_time", "processed_count": 0, "stopped": False}

        cli_ok, cli_reason = verify_reindex_cli()
        if not cli_ok:
            return {
                "ok": False,
                "dry_run": False,
                "phase": execution_phase(policy),
                "reason": cli_reason,
                "processed_count": 0,
                "attempted_count": 0,
                "stopped": True,
            }

        results: list[dict[str, Any]] = []
        stopped = False
        for candidate in selected:
            if window_seconds() < 1200:
                break
            result = _refresh_one(candidate, policy, state, by_relative, by_uri)
            results.append(result)
            append_audit(result)
            ledger["generated_at"] = now_iso()
            write_json_secure(LEDGER_PATH, ledger)
            if result.get("status") != "processed":
                stopped = True
                break
        return {
            "ok": not stopped,
            "dry_run": False,
            "phase": execution_phase(policy),
            "reason": "candidate_batch_completed" if not stopped else "candidate_batch_failed",
            "processed_count": sum(item.get("status") == "processed" for item in results),
            "attempted_count": len(results),
            "prewrite_blocked": bool(results) and all(
                item.get("status") != "processed"
                and item.get("prewrite_blocker") is True
                and item.get("semantic_write_started") is False
                for item in results
            ),
            "runtime_failure": bool(results) and any(
                item.get("status") != "processed"
                and not (
                    item.get("prewrite_blocker") is True
                    and item.get("semantic_write_started") is False
                )
                for item in results
            ),
            "stopped": stopped,
            "results": results,
        }


def session_reconcile_gate(
    candidate_result: dict[str, Any],
    before_snapshot: dict[str, Any],
    after_snapshot: dict[str, Any],
    *,
    service_healthy: bool,
) -> dict[str, Any]:
    """Allow Session reconcile after a clean, write-free eligibility block only."""
    results = candidate_result.get("results")
    attempted = int(candidate_result.get("attempted_count", 0) or 0)
    prewrite_only = bool(
        isinstance(results, list)
        and attempted > 0
        and len(results) == attempted
        and all(
            isinstance(item, dict)
            and item.get("status") != "processed"
            and item.get("prewrite_blocker") is True
            and item.get("semantic_write_started") is False
            for item in results
        )
    )
    if not prewrite_only:
        return {"skip": True, "reason": "semantic_runtime_failure"}
    if not service_healthy or before_snapshot.get("ok") is not True or after_snapshot.get("ok") is not True:
        return {"skip": True, "reason": "openviking_unhealthy_after_prewrite_block"}

    queue_keys = (
        "queue_pending",
        "queue_processing",
        "queue_errors",
        "semantic_pending",
        "semantic_processing",
        "semantic_processed",
        "semantic_errors",
        "node_pending",
        "node_processing",
        "node_processed",
        "node_errors",
        "embedding_pending",
        "embedding_processing",
        "embedding_processed",
        "embedding_errors",
        "embedding_requeued",
    )
    if any(before_snapshot.get(key) != after_snapshot.get(key) for key in queue_keys):
        return {"skip": True, "reason": "queue_changed_after_prewrite_block"}
    error_keys = ("queue_errors", "semantic_errors", "node_errors", "embedding_errors")
    if any(
        int(after_snapshot.get(key, 0) or 0) > int(before_snapshot.get(key, 0) or 0)
        for key in error_keys
    ):
        return {"skip": True, "reason": "new_queue_errors_after_prewrite_block"}
    return {"skip": False, "reason": "prewrite_blocker_only_queue_unchanged"}


def _find_candidate(ledger: dict[str, Any], candidate_id: str | None, uri: str | None, canonical_path: str | None) -> dict[str, Any] | None:
    matches = []
    for item in ledger.get("candidates", []):
        if candidate_id and item.get("candidate_id") == candidate_id:
            return item
        if uri and item.get("uri") == uri:
            matches.append(item)
        if canonical_path and item.get("canonical_path") == Path(canonical_path).as_posix():
            matches.append(item)
    if not matches:
        return None
    matches.sort(key=lambda item: str(item.get("detected_at") or ""), reverse=True)
    return matches[0]


def retry_failed_candidate(
    candidate: dict[str, Any],
    policy: dict[str, Any],
    ledger: dict[str, Any],
    state: dict[str, Any],
    assets: dict[str, Any],
    uri_map: dict[str, list[Any]],
    reason: str | None,
) -> dict[str, Any]:
    """Requeue one failed candidate after an explicit runtime repair.

    A changed source gets a new deduplication key and retains the failed
    record as history. An unchanged source reuses its existing record, so a
    retry never creates a duplicate ``URI + checksum + policy`` entry.
    """
    if candidate.get("status") != "failed":
        raise ValueError("candidate_retry_requires_failed_status")
    relative = str(candidate.get("canonical_path") or "")
    asset = assets.get(relative)
    if asset is None or not asset.source.is_file():
        raise ValueError("candidate_retry_source_missing")
    current_hash = sha256_file(asset.source)
    current_key = candidate_key(str(candidate.get("uri") or ""), current_hash, int(policy["version"]))
    existing = next(
        (
            item
            for item in ledger.get("candidates", [])
            if isinstance(item, dict)
            and candidate_key(
                str(item.get("uri") or ""),
                str(item.get("source_sha256") or ""),
                int(item.get("policy_version", -1)),
            )
            == current_key
        ),
        None,
    )
    if existing is not None and existing is not candidate:
        raise ValueError("candidate_retry_key_already_exists")

    if current_hash == str(candidate.get("source_sha256") or ""):
        if (
            int(candidate.get("policy_version", -1)) != int(policy["version"])
            or str(asset.uri) != str(candidate.get("uri") or "")
        ):
            raise ValueError("candidate_retry_identity_changed")
        valid, validation_reason, _ = _validate_candidate(
            candidate,
            policy,
            state,
            assets,
            uri_map,
        )
        if not valid:
            raise ValueError(f"candidate_retry_not_valid:{validation_reason}")
        old_failure = candidate.get("failure_reason")
        candidate.update({
            "status": "approved" if candidate.get("approved_at") else "pending",
            "retry_at": now_iso(),
            "retry_reason": reason or "explicit_runtime_repair",
            "last_error": old_failure,
        })
        candidate.pop("failure_reason", None)
        write_json_secure(LEDGER_PATH, ledger)
        return candidate

    item = (state.get("items") or {}).get(relative) or {}
    evidence = candidate.get("evidence") if isinstance(candidate.get("evidence"), dict) else {}
    breakdown = score_asset(
        asset,
        trigger=str(candidate.get("trigger") or "retrieval_gap"),
        usage_count=int(evidence.get("recent_recall_count", 0) or 0),
        gap_count=int(evidence.get("retrieval_gap_count", 0) or 0),
        previous=item,
        policy=policy,
    )
    score = sum(breakdown.values())
    if score < int(policy.get("candidate_threshold", 7)):
        raise ValueError(f"candidate_retry_below_threshold:{score}")

    retry = dict(candidate)
    retry.update({
        "candidate_id": _candidate_id(current_key),
        "source_sha256": current_hash,
        "score": score,
        "score_breakdown": breakdown,
        "status": "pending",
        "detected_at": now_iso(),
        "last_seen_at": now_iso(),
        "retry_of": candidate.get("candidate_id"),
        "retry_at": now_iso(),
        "retry_reason": reason or "explicit_runtime_repair",
        "evidence": {
            **evidence,
            "source_size": int(asset.size),
        },
    })
    valid, validation_reason, _ = _validate_candidate(
        retry,
        policy,
        state,
        assets,
        uri_map,
    )
    if not valid:
        raise ValueError(f"candidate_retry_not_valid:{validation_reason}")
    ledger.setdefault("candidates", []).append(retry)
    write_json_secure(LEDGER_PATH, ledger)
    return retry


def retry_managed_state_failed_candidates(
    policy: dict[str, Any],
    ledger: dict[str, Any],
    state: dict[str, Any],
    assets: dict[str, Any],
    uri_map: dict[str, list[Any]],
    *,
    preflight_ok: bool,
) -> dict[str, Any]:
    """Retry only unchanged candidates whose sole recorded failure was managed state."""
    result: dict[str, Any] = {"requeued_candidate_ids": [], "skipped": []}
    if not preflight_ok:
        result["status"] = "skipped_preflight_failed"
        return result
    for candidate in ledger.get("candidates", []):
        if not isinstance(candidate, dict):
            continue
        if (
            candidate.get("status") != "failed"
            or candidate.get("failure_reason") != "managed_state_has_failed_items"
        ):
            continue
        relative = str(candidate.get("canonical_path") or "")
        asset = assets.get(relative)
        if (
            asset is None
            or int(candidate.get("policy_version", -1)) != int(policy["version"])
            or str(asset.uri) != str(candidate.get("uri") or "")
        ):
            result["skipped"].append({
                "candidate_id": candidate.get("candidate_id"),
                "canonical_path": relative,
                "reason": "candidate_identity_changed",
            })
            continue
        try:
            current_hash = sha256_file(asset.source)
        except OSError:
            current_hash = ""
        if current_hash != str(candidate.get("source_sha256") or ""):
            result["skipped"].append({
                "candidate_id": candidate.get("candidate_id"),
                "canonical_path": relative,
                "reason": "source_checksum_changed",
            })
            continue
        try:
            retried = retry_failed_candidate(
                candidate,
                policy,
                ledger,
                state,
                assets,
                uri_map,
                "managed_state_preflight_recovered",
            )
        except (OSError, ValueError) as exc:
            result["skipped"].append({
                "candidate_id": candidate.get("candidate_id"),
                "canonical_path": relative,
                "reason": str(exc),
            })
            continue
        result["requeued_candidate_ids"].append(str(retried.get("candidate_id") or ""))
    result["status"] = "requeued" if result["requeued_candidate_ids"] else "no_eligible_candidates"
    return result


def mutate_candidate(command: str, args: argparse.Namespace) -> dict[str, Any]:
    policy = load_policy()
    with ledger_lock():
        ledger = load_ledger(policy)
        candidate = _find_candidate(ledger, args.candidate_id, args.uri, args.canonical_path)
        if candidate is None:
            raise ValueError("candidate_not_found")
        if command == "retry":
            state = load_state()
            assets = discover_assets()
            by_relative, by_uri = _unique_asset_map(assets)
            return retry_failed_candidate(
                candidate,
                policy,
                ledger,
                state,
                by_relative,
                by_uri,
                args.reason,
            )
        if command == "approve":
            state = load_state()
            assets = discover_assets()
            by_relative, by_uri = _unique_asset_map(assets)
            valid, reason, _ = _validate_candidate(candidate, policy, state, by_relative, by_uri)
            if not valid:
                raise ValueError(f"candidate_not_approvable:{reason}")
            candidate.update({"status": "approved", "approved_at": now_iso(), "approval_note": args.reason or "manual_confirmation"})
        else:
            candidate.update({"status": "rejected", "rejected_at": now_iso(), "rejection_reason": args.reason or "manual_rejection"})
        write_json_secure(LEDGER_PATH, ledger)
        return candidate


def command_detect(args: argparse.Namespace) -> dict[str, Any]:
    policy = load_policy()
    with ledger_lock():
        state = load_state()
        ledger = load_ledger(policy)
        stats = detect_candidates(
            policy,
            state,
            ledger,
            paths=args.paths,
            manual_triggers=args.trigger,
        )
        if not args.dry_run:
            write_json_secure(LEDGER_PATH, ledger)
        return {
            "ok": True,
            "dry_run": bool(args.dry_run),
            "policy_version": policy["version"],
            "ledger_path": str(LEDGER_PATH),
            "stats": stats,
            "candidates": ledger.get("candidates", []),
        }


def command_list(args: argparse.Namespace) -> dict[str, Any]:
    policy = load_policy()
    ledger = load_ledger(policy)
    candidates = ledger.get("candidates", [])
    if not args.all:
        candidates = [item for item in candidates if item.get("status") in ACTIVE_STATUSES]
    return {"ok": True, "ledger_path": str(LEDGER_PATH), "candidates": candidates, "count": len(candidates)}


def command_request(args: argparse.Namespace) -> dict[str, Any]:
    """Explicit operator request: bypass scoring only, never source/risk/window gates."""
    policy = load_policy()
    with ledger_lock():
        state = load_state()
        ledger = load_ledger(policy)
        assets, uris = _unique_asset_map(discover_assets())
        relative = Path(args.canonical_path).as_posix() if args.canonical_path else ""
        if args.uri:
            matches = uris.get(args.uri, [])
            if len(matches) != 1:
                raise ValueError("uri_not_unique")
            relative = str(matches[0].relative)
        asset = assets.get(relative)
        if asset is None:
            raise ValueError("canonical_source_missing")
        classification = classify_path(relative, policy, asset)
        if not classification["eligible"] or classification["risk"] != "auto":
            raise ValueError("request_requires_auto_allowlisted_asset")
        key = candidate_key(asset.uri, asset.sha256, policy["version"])
        candidate = next((x for x in ledger["candidates"] if x.get("candidate_id") == _candidate_id(key)), None)
        if candidate and candidate.get("status") in {"pending", "approved", "processed"}:
            return {"ok": True, "candidate": candidate, "deduplicated": True}
        candidate = {"candidate_id": _candidate_id(key), "canonical_path": relative,
                     "uri": asset.uri, "source_sha256": asset.sha256, "policy_version": policy["version"],
                     "risk": "auto", "score": 0, "status": "pending", "detected_at": now_iso(),
                     "trigger": "explicit_request", "request_reason": args.reason}
        valid, reason, _ = _validate_candidate(candidate, policy, state, assets, uris)
        if not valid:
            raise ValueError(reason)
        ledger["candidates"] = [x for x in ledger["candidates"] if x.get("candidate_id") != candidate["candidate_id"]] + [candidate]
        write_json_secure(LEDGER_PATH, ledger)
        append_audit({"event": "explicit_request", **candidate})
        return {"ok": True, "candidate": candidate}


def command_preflight(args: argparse.Namespace) -> dict[str, Any]:
    policy = load_policy()
    result = preflight_managed_state(dry_run=bool(args.dry_run))
    result["automatic_retry"] = {"status": "not_run", "requeued_candidate_ids": [], "skipped": []}
    if not result.get("ok") or args.dry_run:
        return result
    # Do not hold the candidate-ledger lock while the official managed sync
    # runs: that sync invokes candidate detection as its final step.
    with ledger_lock():
        state = load_state()
        ledger = load_ledger(policy)
        by_relative, by_uri = _unique_asset_map(discover_assets())
        result["automatic_retry"] = retry_managed_state_failed_candidates(
            policy,
            ledger,
            state,
            by_relative,
            by_uri,
            preflight_ok=True,
        )
    return result


def command_session_gate(args: argparse.Namespace) -> dict[str, Any]:
    candidate_result = json.loads(args.result_json)
    before_snapshot = json.loads(args.before_json)
    after_snapshot = json.loads(args.after_json)
    return session_reconcile_gate(
        candidate_result,
        before_snapshot,
        after_snapshot,
        service_healthy=bool(args.service_healthy),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bounded OpenViking Semantic refresh candidate manager")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("window")
    request = sub.add_parser("request")
    target = request.add_mutually_exclusive_group(required=True)
    target.add_argument("--canonical-path")
    target.add_argument("--uri")
    request.add_argument("--reason", required=True)

    detect = sub.add_parser("detect")
    detect.add_argument("--dry-run", action="store_true")
    detect.add_argument("--paths", nargs="*", default=[])
    detect.add_argument("--trigger", action="append", choices=("new_high_value", "material_change", "retrieval_gap"), default=[])

    listing = sub.add_parser("list")
    listing.add_argument("--all", action="store_true")
    listing.add_argument("--json", action="store_true")

    for name in ("approve", "reject", "retry"):
        mutate = sub.add_parser(name)
        mutate.add_argument("--candidate-id")
        mutate.add_argument("--uri")
        mutate.add_argument("--canonical-path")
        mutate.add_argument("--reason")
        mutate.add_argument("--json", action="store_true")

    run = sub.add_parser("run")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--max-items", type=int, default=None)
    run.add_argument("--json", action="store_true")

    preflight = sub.add_parser("preflight")
    preflight.add_argument("--dry-run", action="store_true")
    preflight.add_argument("--json", action="store_true")

    session_gate = sub.add_parser("session-gate")
    session_gate.add_argument("--result-json", required=True)
    session_gate.add_argument("--before-json", required=True)
    session_gate.add_argument("--after-json", required=True)
    session_gate.add_argument("--service-healthy", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "window":
        print(window_seconds())
        return 0
    try:
        if args.command == "detect":
            payload = command_detect(args)
        elif args.command == "request":
            payload = command_request(args)
        elif args.command == "list":
            payload = command_list(args)
        elif args.command in {"approve", "reject"}:
            if not (args.candidate_id or args.uri or args.canonical_path):
                raise ValueError("one_of_candidate_id_uri_canonical_path_required")
            payload = {"ok": True, "candidate": mutate_candidate(args.command, args)}
        elif args.command == "retry":
            if not (args.candidate_id or args.uri or args.canonical_path):
                raise ValueError("one_of_candidate_id_uri_canonical_path_required")
            payload = {"ok": True, "candidate": mutate_candidate(args.command, args)}
        elif args.command == "run":
            policy = load_policy()
            payload = execute_candidates(policy, load_state(), load_ledger(policy), dry_run=args.dry_run, limit=args.max_items)
        elif args.command == "preflight":
            payload = command_preflight(args)
        elif args.command == "session-gate":
            payload = command_session_gate(args)
        else:
            raise ValueError(f"unsupported_command:{args.command}")
    except (OSError, RuntimeError, ValueError, sqlite3.Error, json.JSONDecodeError) as exc:
        payload = {"ok": False, "error": str(exc)}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if payload.get("ok", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
