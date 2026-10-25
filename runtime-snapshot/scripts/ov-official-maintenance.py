#!/usr/bin/env python3
"""Bounded, local OpenViking 0.5 maintenance with explicit recovery only."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator


ROOT = Path(os.environ.get("DIGITAL_ME_ROOT", str(Path(__file__).resolve().parents[1])))
RUNTIME_DIR = Path.home() / "Library/Application Support/Digital Me/openviking-v05"
DEFAULT_STATE_DIR = RUNTIME_DIR
LEGACY_POLICY = (
    Path.home()
    / "Library/Application Support/Digital Me/openviking-rollbacks/2026-10-10-before-v05"
    / "workspace-files/scripts/sync-digital-me-openviking.py"
)
PROTECTED_MARKER = os.environ.get("DIGITAL_ME_OV_PROTECTED_MARKER", "example-protected-marker")
MAX_ITEMS = 10
MAX_RECOVERY_MESSAGES = 8
TASK_PAGE_SIZE = 200
MAX_TASK_SCAN_PAGES = 1000
ACTIVE_TASK_STATUSES = {"accepted", "pending", "queued", "running", "processing", "cancelling"}
TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}
TASK_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def safe_reason(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and re.fullmatch(r"[A-Z_]{2,40}", code):
        return code.lower()
    if isinstance(exc, TimeoutError):
        return "timeout"
    return re.sub(r"[^a-zA-Z0-9]+", "_", type(exc).__name__).strip("_").lower()[:48] or "error"


def clamp_max_items(value: int) -> int:
    return max(1, min(MAX_ITEMS, int(value)))


def default_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "materials": {},
        "tasks": {},
        "task_sync": {"baseline_complete": False, "baseline_cursor": None},
        "recoveries": {},
    }


def load_state(state_dir: Path) -> dict[str, Any]:
    path = state_dir / "official-maintenance-state.json"
    if not path.exists():
        return default_state()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("state_file_unreadable") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise RuntimeError("state_schema_unsupported")
    for key, fallback in default_state().items():
        if key not in value:
            value[key] = fallback
    return value


def save_state(state_dir: Path, state: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass
    path = state_dir / "official-maintenance-state.json"
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def load_material_compat_state(state_dir: Path) -> dict[str, Any]:
    """Read the existing materials ledger used by the former writer/context readers."""
    path = state_dir / "materials-state.json"
    if not path.is_file():
        raise RuntimeError("materials_compat_state_missing")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("materials_compat_state_unreadable") from exc
    if not isinstance(value, dict) or not isinstance(value.get("items"), dict):
        raise RuntimeError("materials_compat_state_invalid")
    return value


def save_material_compat_state(state_dir: Path, state: dict[str, Any]) -> None:
    """Atomically update the compatibility ledger while preserving its schema/unknown fields."""
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state_dir / "materials-state.json"
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


@contextlib.contextmanager
def state_lock(state_dir: Path) -> Iterator[None]:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_dir / "official-maintenance.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("maintenance_busy") from exc
        yield
    finally:
        os.close(fd)


def write_failure_alert(state_dir: Path, task_id: str | None, reason: str) -> None:
    payload = {
        "status": "needs_review",
        "task_id": task_id if task_id and TASK_ID_RE.fullmatch(task_id) else None,
        "reason": reason if re.fullmatch(r"[a-z0-9_]{1,64}", reason or "") else "needs_review",
        "updated_at": now_iso(),
    }
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state_dir / "last-failure.alert"
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def emit(value: dict[str, Any]) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def load_legacy_policy_module() -> Any:
    if not LEGACY_POLICY.is_file():
        raise RuntimeError("legacy_material_policy_unavailable")
    spec = importlib.util.spec_from_file_location("ov_official_material_policy", LEGACY_POLICY)
    if spec is None or spec.loader is None:
        raise RuntimeError("legacy_material_policy_unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def discover_workspace_assets(policy_module: Any | None = None, *, scope: str = "all") -> list[Any]:
    module = policy_module or load_legacy_policy_module()
    assets = module.discover_assets(module.load_policy())
    # The approved scopes and URI mapping are owned by the legacy material policy.
    # The historic controller selected "all", including only its three
    # explicitly allowlisted private canonical files.
    return module.select_assets(assets, scope, [])


def asset_view(asset: Any) -> dict[str, Any]:
    return {
        "relative": str(asset.relative),
        "uri": str(asset.uri),
        "sha256": str(asset.sha256),
        "blocked_reason": bool(getattr(asset, "blocked_reason", None)),
    }


def _append_tags(asset: Any) -> list[str]:
    tags = getattr(asset, "tags", {}) or {}
    if not isinstance(tags, dict):
        raise ValueError("material_tags_invalid")
    return [f"{key}={value}" for key, value in tags.items()]


def _task_result(task: dict[str, Any]) -> dict[str, Any]:
    result = task.get("result")
    return result if isinstance(result, dict) else {}


def _apply_recovery_classifications(state: dict[str, Any]) -> None:
    tasks = state.get("tasks", {}) if isinstance(state.get("tasks"), dict) else {}
    recoveries = state.get("recoveries", {}) if isinstance(state.get("recoveries"), dict) else {}
    for task_id, recovery in recoveries.items():
        if not isinstance(task_id, str) or not isinstance(recovery, dict) or recovery.get("status") != "completed":
            continue
        task = tasks.get(task_id)
        if isinstance(task, dict):
            task["classification"] = "resolved_by_recovery"
            task["resolution_source"] = "local_recovery"
            task["resolved_at"] = recovery.get("updated_at") or task.get("resolved_at") or now_iso()


def normalize_task_status(task: dict[str, Any]) -> str:
    raw = task.get("status", task.get("state", "unknown"))
    return str(raw).strip().lower() if raw is not None else "unknown"


def task_classification(status: str, *, historical: bool = False) -> str:
    normalized = status.lower()
    if normalized == "completed":
        return "completed"
    if normalized in ACTIVE_TASK_STATUSES:
        return "active"
    if normalized in {"failed", "cancelled"}:
        return "historical_needs_review" if historical else "needs_review"
    return "needs_review"


def _parse_epoch(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        epoch = float(value)
        # Some APIs expose Unix milliseconds while others expose seconds.
        if epoch > 100_000_000_000:
            epoch /= 1000
        return epoch if epoch > 0 else None
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def summarize_task(task: dict[str, Any], previous: dict[str, Any] | None, *, historical: bool) -> dict[str, Any]:
    task_id = task.get("task_id") or task.get("id")
    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
        raise ValueError("task_id_invalid")
    status = normalize_task_status(task)
    first_seen = previous.get("first_seen_epoch") if previous else None
    if not isinstance(first_seen, (int, float)):
        first_seen = time.time()
    task_time = next(
        (_parse_epoch(task.get(key)) for key in ("started_at", "created_at", "submitted_at") if _parse_epoch(task.get(key)) is not None),
        None,
    )
    age_seconds = max(0, int(time.time() - (task_time if task_time is not None else first_seen)))
    classification = task_classification(status, historical=historical)
    if status in ACTIVE_TASK_STATUSES and age_seconds > 3600:
        classification = "stale_active_needs_review"
    resource_id = task.get("resource_id")
    return {
        "task_id": task_id,
        "task_type": str(task.get("task_type") or "unknown")[:48],
        "resource_id": str(resource_id)[:256] if isinstance(resource_id, str) else None,
        "status": status[:32],
        "classification": classification,
        "first_seen_epoch": first_seen,
        "last_seen_at": now_iso(),
        "age_seconds": age_seconds,
    }


class OfficialClient:
    """Thin adapter over the installed SyncHTTPClient; secrets remain in SDK memory."""

    def __init__(self) -> None:
        sdk_root = RUNTIME_DIR / "venv-0.5.1.1" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
        if sdk_root.is_dir() and str(sdk_root) not in sys.path:
            sys.path.insert(0, str(sdk_root))
        try:
            from openviking_sdk import SyncHTTPClient
            from openviking_sdk._utils import run_async
        except Exception as exc:
            raise RuntimeError("openviking_sdk_unavailable") from exc
        self.client = SyncHTTPClient()
        self._run_async = run_async
        cfg = self.client._async_client
        url = urllib.parse.urlsplit(str(getattr(cfg, "_url", "")))
        if (
            url.scheme != "http"
            or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in {"", "/"}
        ):
            raise RuntimeError("openviking_url_must_be_local")
        if getattr(cfg, "_account", None) != "default" or getattr(cfg, "_user_id", None) != "default":
            raise RuntimeError("openviking_identity_must_be_default")
        self.client.initialize()

    def close(self) -> None:
        self.client.close()

    def read_raw(self, uri: str) -> str:
        return self.client.read_raw(uri)

    def write(
        self,
        uri: str,
        content: str,
        *,
        mode: str,
        wait: bool,
        options: dict[str, Any],
    ) -> dict[str, Any]:
        return self.client.write(uri, content, mode=mode, wait=wait, options=options)

    def read_optional(self, uri: str) -> str | None:
        try:
            return self.read_raw(uri)
        except Exception as exc:
            if getattr(exc, "code", None) == "NOT_FOUND":
                return None
            raise

    def list_task_page(self, cursor: str | None, limit: int) -> dict[str, Any]:
        params: dict[str, Any] = {"pagination": "cursor", "limit": limit}
        if cursor:
            params["cursor"] = cursor
        response = self._run_async(
            self.client._async_client._request("GET", "/api/v1/tasks", params=params)
        )
        data = self.client._async_client._handle_response_data(response)
        result = data.get("result") if isinstance(data, dict) else None
        if isinstance(result, dict):
            return result
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return {"items": data["items"], "has_more": data.get("has_more"), "next_cursor": data.get("next_cursor")}
        raise RuntimeError("task_page_invalid")

    def list_resource_tasks_page(self, resource_id: str, cursor: str | None, limit: int) -> dict[str, Any]:
        params: dict[str, Any] = {
            "pagination": "cursor",
            "limit": limit,
            "task_type": "session_commit",
            "resource_id": resource_id,
        }
        if cursor:
            params["cursor"] = cursor
        response = self._run_async(
            self.client._async_client._request("GET", "/api/v1/tasks", params=params)
        )
        data = self.client._async_client._handle_response_data(response)
        result = data.get("result") if isinstance(data, dict) else None
        if isinstance(result, dict):
            return result
        raise RuntimeError("task_page_invalid")

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        value = self.client.get_task(task_id)
        return value if isinstance(value, dict) else None

    def list_directory_page(self, uri: str, offset: int, limit: int) -> dict[str, Any]:
        return self.client.ls_page(uri, limit=limit, offset=offset)

    def session_exists(self, session_id: str) -> bool:
        return bool(self.client.session_exists(session_id))

    def create_repair_session(self, session_id: str, memory_policy: dict[str, Any]) -> dict[str, Any]:
        return self.client.create_session(
            session_id,
            options={"memory_policy": memory_policy, "auto_commit_policy": None, "telemetry": False},
        )

    def get_session(self, session_id: str) -> dict[str, Any]:
        value = self.client.get_session(session_id)
        return value if isinstance(value, dict) else {}

    def read_session_messages(self, session_id: str) -> str:
        return self.read_raw(f"viking://user/default/sessions/{session_id}/messages.jsonl")

    def append_messages(self, session_id: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return self.client.batch_add_messages(session_id, messages, options={"telemetry": False})

    def commit_session(self, session_id: str) -> dict[str, Any]:
        return self.client.commit_session(
            session_id,
            keep_recent_count=0,
            options={"enable_working_memory": False, "telemetry": False},
        )


def _asset_source(asset: Any) -> Path:
    source = Path(asset.source)
    if not source.is_absolute():
        source = ROOT / source
    return source


def _read_source(asset: Any) -> tuple[str, str]:
    source = _asset_source(asset)
    data = source.read_bytes()
    content = data.decode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    if digest != str(asset.sha256):
        raise RuntimeError("material_source_changed")
    return content, digest


def _verify_material(remote: Any, uri: str, expected_sha256: str) -> bool:
    actual = remote.read_raw(uri)
    return isinstance(actual, str) and sha256_text(actual) == expected_sha256


def _complete_material(remote: Any, item: dict[str, Any], vector_status: Any) -> str:
    if vector_status != "complete":
        return "needs_review"
    try:
        return "active" if _verify_material(remote, item["uri"], item["sha256"]) else "needs_review"
    except Exception:
        return "needs_review"


def _compat_material_is_active(asset: Any, item: Any) -> bool:
    if not isinstance(item, dict) or item.get("status") != "active":
        return False
    if item.get("sha256") != str(asset.sha256):
        return False
    recorded_uri = item.get("uri") or item.get("content_uri")
    return recorded_uri == str(asset.uri)


def _merge_compat_active_item(asset: Any, previous: Any, policy_module: Any) -> dict[str, Any]:
    existing = dict(previous) if isinstance(previous, dict) else {}
    active_builder = getattr(policy_module, "active_item", None)
    if not callable(active_builder):
        raise RuntimeError("materials_active_item_builder_unavailable")
    active = active_builder(asset)
    if not isinstance(active, dict):
        raise RuntimeError("materials_active_item_invalid")
    existing.update(active)
    return existing


def poll_pending_materials(remote: Any, state: dict[str, Any], assets_by_relative: dict[str, Any]) -> dict[str, int]:
    counts = {"active": 0, "pending": 0, "needs_review": 0, "missing_source": 0}
    for relative, record in list(state.setdefault("materials", {}).items()):
        if record.get("status") != "pending":
            continue
        asset = assets_by_relative.get(relative)
        if asset is None:
            record["status"] = "needs_review"
            record["reason"] = "source_missing"
            counts["missing_source"] += 1
            continue
        try:
            _content, digest = _read_source(asset)
        except Exception:
            record["status"] = "needs_review"
            record["reason"] = "source_changed"
            counts["needs_review"] += 1
            continue
        if digest != record.get("sha256"):
            record["status"] = "needs_review"
            record["reason"] = "source_changed"
            counts["needs_review"] += 1
            continue
        task_id = record.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            record["status"] = "needs_review"
            record["reason"] = "pending_task_id_missing"
            counts["needs_review"] += 1
            continue
        try:
            task = remote.get_task(task_id)
        except Exception:
            counts["pending"] += 1
            continue
        if not task:
            record["status"] = "needs_review"
            record["reason"] = "task_not_found"
            counts["needs_review"] += 1
            continue
        status = normalize_task_status(task)
        record["task_status"] = status
        if status in ACTIVE_TASK_STATUSES:
            counts["pending"] += 1
            continue
        if status != "completed":
            record["status"] = "needs_review"
            record["reason"] = "material_task_not_completed"
            counts["needs_review"] += 1
            continue
        result = _task_result(task)
        record["status"] = _complete_material(remote, record, result.get("vector_status"))
        if record["status"] == "active":
            record.pop("reason", None)
            counts["active"] += 1
        else:
            record["reason"] = "material_readback_or_vector_incomplete"
            counts["needs_review"] += 1
    return counts


def sync_materials(
    remote: Any,
    state: dict[str, Any],
    *,
    max_items: int,
    policy_module: Any | None = None,
    state_dir: Path = DEFAULT_STATE_DIR,
    scope: str = "all",
) -> dict[str, Any]:
    module = policy_module
    try:
        module = module or load_legacy_policy_module()
        assets = discover_workspace_assets(module, scope=scope)
        compat_state = load_material_compat_state(state_dir)
    except Exception as exc:
        return {"status": "needs_review", "reason": safe_reason(exc), "updated": 0, "pending": 0}
    assets_by_relative = {str(asset.relative): asset for asset in assets}
    pending_counts = poll_pending_materials(remote, state, assets_by_relative)
    results: list[dict[str, Any]] = []
    attempted: set[str] = set()
    items = state.setdefault("materials", {})
    for asset in assets:
        relative = str(asset.relative)
        record = items.get(relative, {})
        if getattr(asset, "blocked_reason", None):
            continue
        if record.get("status") == "pending":
            continue
        compat_item = compat_state["items"].get(relative)
        if record.get("status") == "active" and record.get("sha256") == str(asset.sha256):
            if not _compat_material_is_active(asset, compat_item):
                compat_state["items"][relative] = _merge_compat_active_item(asset, compat_item, module)
                save_material_compat_state(state_dir, compat_state)
            continue
        if _compat_material_is_active(asset, compat_item):
            items[relative] = {
                "status": "active",
                "uri": str(asset.uri),
                "sha256": str(asset.sha256),
                "updated_at": (compat_item or {}).get("updated_at") or now_iso(),
            }
            continue
        if len(results) >= max_items:
            continue
        attempted.add(relative)
        try:
            content, digest = _read_source(asset)
            tags = _append_tags(asset)
        except Exception as exc:
            items[relative] = {
                "status": "needs_review",
                "uri": str(asset.uri),
                "sha256": str(asset.sha256),
                "reason": safe_reason(exc),
                "updated_at": now_iso(),
            }
            results.append({"relative": relative, "status": "needs_review", "reason": safe_reason(exc)})
            continue
        pending = {
            "status": "pending",
            "uri": str(asset.uri),
            "sha256": digest,
            "task_id": None,
            "task_status": "submitting",
            "updated_at": now_iso(),
        }
        items[relative] = pending
        # Durable pending state precedes the remote write so a restart can poll
        # the same task instead of submitting the source again.
        save_state(state_dir, state)
        try:
            response = remote.write(
                str(asset.uri),
                content,
                mode="replace",
                wait=True,
                options={"processing_mode": "vectors_only", "tags": tags, "tag_mode": "replace"},
            )
            response = response if isinstance(response, dict) else {}
            task_id = response.get("task_id")
            if isinstance(task_id, str):
                pending["task_id"] = task_id
            task_status = str(response.get("status") or "").lower()
            if task_status:
                pending["task_status"] = task_status
            vector_status = response.get("vector_status")
            if vector_status == "complete":
                pending["status"] = _complete_material(remote, pending, vector_status)
                if pending["status"] == "active":
                    try:
                        _current_content, current_digest = _read_source(asset)
                    except Exception as exc:
                        pending["status"] = "needs_review"
                        pending["reason"] = safe_reason(exc)
                    else:
                        if current_digest != digest:
                            pending["status"] = "needs_review"
                            pending["reason"] = "material_source_changed_after_write"
                        else:
                            pending.pop("reason", None)
                            compat_state["items"][relative] = _merge_compat_active_item(
                                asset, compat_state["items"].get(relative), module
                            )
                            save_material_compat_state(state_dir, compat_state)
                else:
                    pending["reason"] = "material_readback_mismatch"
            elif task_id and task_status in ACTIVE_TASK_STATUSES:
                pending["reason"] = "vector_processing_pending"
            else:
                pending["status"] = "needs_review"
                pending["reason"] = "vector_status_unverified"
            pending["updated_at"] = now_iso()
            save_state(state_dir, state)
            results.append({"relative": relative, "status": pending["status"], "reason": pending.get("reason")})
        except Exception as exc:
            pending["status"] = "needs_review"
            pending["reason"] = safe_reason(exc)
            pending["updated_at"] = now_iso()
            save_state(state_dir, state)
            results.append({"relative": relative, "status": "needs_review", "reason": pending["reason"]})
    final_items = [
        items.get(str(asset.relative), {}) for asset in assets
        if not getattr(asset, "blocked_reason", None)
    ]
    pending_total = sum(isinstance(item, dict) and item.get("status") == "pending" for item in final_items)
    review_total = sum(isinstance(item, dict) and item.get("status") == "needs_review" for item in final_items)
    remaining = sum(
        1 for asset in assets
        if not getattr(asset, "blocked_reason", None)
        and str(asset.relative) not in attempted
        and not _compat_material_is_active(asset, compat_state["items"].get(str(asset.relative)))
        and not (
            isinstance(items.get(str(asset.relative)), dict)
            and items[str(asset.relative)].get("status") == "active"
            and items[str(asset.relative)].get("sha256") == str(asset.sha256)
        )
        and not (
            isinstance(items.get(str(asset.relative)), dict)
            and items[str(asset.relative)].get("status") == "pending"
        )
    )
    complete = pending_total == 0 and review_total == 0 and remaining == 0
    compat_state["last_attempt"] = now_iso()
    if complete:
        compat_state["last_success"] = compat_state["last_attempt"]
        compat_state["last_success_epoch"] = time.time()
        compat_state["index_version"] = hashlib.sha256(
            json.dumps(
                {key: item.get("sha256") for key, item in compat_state["items"].items() if isinstance(item, dict)},
                sort_keys=True,
            ).encode()
        ).hexdigest()
    save_material_compat_state(state_dir, compat_state)
    return {
        "status": "ok" if complete else ("needs_review" if review_total else "pending"),
        "updated": sum(item["status"] == "active" for item in results),
        "pending": pending_total,
        "needs_review": review_total,
        "remaining": remaining,
        "prior_pending": pending_counts,
        "items": results,
    }


def sync_task_history(
    remote: Any,
    state: dict[str, Any],
    *,
    max_items: int,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Page through the task list to the previous checkpoint and poll known active tasks."""
    del max_items  # The official cursor API page size is fixed independently of CLI write bounds.
    task_sync = state.setdefault("task_sync", {"baseline_complete": False, "baseline_cursor": None})
    tasks = state.setdefault("tasks", {})
    if not isinstance(task_sync, dict) or not isinstance(tasks, dict):
        return {"status": "needs_review", "reason": "task_state_invalid", "processed": 0}

    baseline = not bool(task_sync.get("baseline_complete"))
    scan_mode = task_sync.get("scan_mode")
    if scan_mode not in {"baseline", "incremental"}:
        scan_mode = "baseline" if baseline else "incremental"
        task_sync["scan_mode"] = scan_mode
        task_sync["scan_cursor"] = (
            task_sync.get("baseline_cursor") if scan_mode == "baseline" else None
        )
        task_sync["scan_stop_task_id"] = (
            None if scan_mode == "baseline" else task_sync.get("checkpoint_task_id")
        )
        task_sync["scan_head_task_id"] = None
    baseline = scan_mode == "baseline"
    cursor = task_sync.get("scan_cursor")
    if cursor is not None and (not isinstance(cursor, str) or not cursor):
        return {"status": "needs_review", "reason": "task_cursor_invalid", "processed": 0}

    processed = 0
    pages = 0
    fresh_failures: list[str] = []
    scan_error: str | None = None
    scan_complete = False
    seen_cursors: set[str] = set()
    for _ in range(MAX_TASK_SCAN_PAGES):
        try:
            page = remote.list_task_page(cursor, TASK_PAGE_SIZE)
        except Exception as exc:
            scan_error = safe_reason(exc)
            break
        pages += 1
        raw_items = page.get("items") if isinstance(page, dict) else None
        if not isinstance(raw_items, list):
            scan_error = "task_page_invalid"
            break
        stop_id = task_sync.get("scan_stop_task_id") if not baseline else None
        stop_index: int | None = None
        for index, task in enumerate(raw_items):
            if not isinstance(task, dict):
                continue
            candidate_id = task.get("task_id") or task.get("id")
            if isinstance(candidate_id, str) and candidate_id and task_sync.get("scan_head_task_id") is None:
                task_sync["scan_head_task_id"] = candidate_id
            if isinstance(candidate_id, str) and stop_id and candidate_id == stop_id:
                stop_index = index
                break
        visible = raw_items if stop_index is None else raw_items[: stop_index + 1]
        for task in visible:
            if not isinstance(task, dict):
                continue
            try:
                task_id = str(task.get("task_id") or task.get("id") or "")
                previous = tasks.get(task_id)
                summary = summarize_task(task, previous, historical=baseline)
            except Exception:
                continue
            if not baseline and summary["status"] in {"failed", "cancelled"} and (
                previous is None or previous.get("classification") in {"active", "stale_active_needs_review"}
            ):
                fresh_failures.append(summary["task_id"])
            tasks[summary["task_id"]] = summary
            processed += 1

        has_more = bool(page.get("has_more"))
        next_cursor = page.get("next_cursor")
        if stop_index is not None or not has_more:
            scan_complete = True
            break
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor or next_cursor in seen_cursors:
            scan_error = "task_cursor_unverified"
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
        task_sync["scan_cursor"] = cursor
        if baseline:
            task_sync["baseline_cursor"] = cursor
        # Save each fully processed page so an interruption resumes at its cursor.
        if state_dir is not None:
            save_state(state_dir, state)
    else:
        scan_error = "task_scan_page_limit_exceeded"

    if scan_complete:
        head_id = task_sync.get("scan_head_task_id")
        if head_id:
            task_sync["checkpoint_task_id"] = head_id
        task_sync["scan_cursor"] = None
        task_sync.pop("scan_mode", None)
        task_sync.pop("scan_stop_task_id", None)
        task_sync.pop("scan_head_task_id", None)
        if baseline:
            task_sync["baseline_cursor"] = None
            task_sync["baseline_complete"] = True
            task_sync["baseline_completed_at"] = now_iso()

    active_poll_errors = 0
    for task_id, previous in list(tasks.items()):
        if not isinstance(previous, dict) or previous.get("classification") not in {
            "active", "stale_active_needs_review"
        }:
            continue
        try:
            current = remote.get_task(str(task_id))
        except Exception:
            active_poll_errors += 1
            continue
        if not isinstance(current, dict):
            previous["classification"] = "needs_review"
            previous["reason"] = "task_not_found"
            previous["last_polled_at"] = now_iso()
            continue
        try:
            summary = summarize_task(current, previous, historical=False)
        except Exception:
            active_poll_errors += 1
            continue
        summary["last_polled_at"] = now_iso()
        tasks[str(task_id)] = summary
        if summary["status"] in {"failed", "cancelled"}:
            fresh_failures.append(str(task_id))

    _apply_recovery_classifications(state)

    if state_dir is not None:
        save_state(state_dir, state)
        if fresh_failures:
            write_failure_alert(state_dir, fresh_failures[0], "task_failed_or_cancelled")
    result = {
        "status": "needs_review" if scan_error or active_poll_errors else "ok",
        "processed": processed,
        "pages": pages,
        "baseline": baseline,
        "baseline_complete": bool(task_sync.get("baseline_complete")),
        "has_more": not scan_complete,
        "active_poll_errors": active_poll_errors,
        "fresh_failures": sorted(set(fresh_failures)),
    }
    if scan_error:
        result["reason"] = scan_error
    return result


def _read_json(raw: str | None) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _empty_evidence(value: Any) -> bool:
    return isinstance(value, (dict, list)) and not value


def _empty_completion_field(value: dict[str, Any], key: str) -> bool:
    return key in value and isinstance(value[key], (dict, list)) and _empty_evidence(value[key])


def _failure_kind(task: dict[str, Any]) -> str | None:
    result = _task_result(task)
    for item in (task, result, task.get("error")):
        if isinstance(item, dict) and isinstance(item.get("failure_kind"), str):
            return item["failure_kind"]
        if isinstance(item, str):
            match = re.search(r"\(failure_kind=([a-z0-9_]{2,40})\)\s*$", item)
            if match:
                return match.group(1)
    return None


def _peer_enabled(policy: dict[str, Any]) -> bool:
    peer = policy.get("peer")
    if isinstance(peer, dict):
        return peer.get("enabled") is True
    return peer is True


def _entry_uri(entry: Any, parent: str) -> str | None:
    if isinstance(entry, str):
        value = entry
    elif isinstance(entry, dict):
        value = entry.get("uri") or entry.get("name")
    else:
        return None
    if not isinstance(value, str):
        return None
    if value.startswith("viking://"):
        return value.rstrip("/")
    if re.fullmatch(r"archive_[0-9]+", value):
        return f"{parent.rstrip('/')}/{value}"
    return None


def list_archive_uris(remote: Any, session_id: str) -> list[str]:
    parent = f"viking://user/default/sessions/{session_id}/history/"
    matches: list[str] = []
    offset = 0
    for _page_number in range(100):
        page = remote.list_directory_page(parent, offset, 200)
        entries = page.get("result") if isinstance(page, dict) else None
        if not isinstance(entries, list):
            raise RuntimeError("archive_history_invalid")
        for entry in entries:
            uri = _entry_uri(entry, parent)
            if uri and re.search(r"/archive_[0-9]+$", uri):
                matches.append(uri)
        if not page.get("has_more"):
            return matches
        if not entries:
            raise RuntimeError("archive_history_cursor_invalid")
        offset += len(entries)
    raise RuntimeError("archive_history_too_large")


def _message_from_archive_row(
    row: dict[str, Any], *, source_prefix: str | None = None
) -> tuple[dict[str, Any], str] | None:
    message = row.get("message") if isinstance(row.get("message"), dict) else row
    message_id = message.get("id") or row.get("message_id") or row.get("id") or message.get("message_id")
    if not isinstance(message_id, str) or not message_id:
        return None
    role = message.get("role")
    created_at = message.get("created_at")
    if not isinstance(role, str) or not role or not isinstance(created_at, str) or not created_at:
        return None
    payload: dict[str, Any] = {"role": role, "created_at": created_at}
    if "parts" in message:
        if not isinstance(message["parts"], list) or not message["parts"]:
            return None
        payload["parts"] = message["parts"]
    elif isinstance(message.get("content"), str):
        payload["content"] = message["content"]
    else:
        return None
    for key in ("peer_id", "turn_id", "message_kind"):
        if key in message:
            payload[key] = message[key]
    prior_ids = message.get("source_message_ids")
    source_ids = [item for item in prior_ids if isinstance(item, str) and item] if isinstance(prior_ids, list) else []
    source_id = f"{source_prefix}:{message_id}" if source_prefix else message_id
    if source_id not in source_ids:
        source_ids.append(source_id)
    payload["source_message_ids"] = source_ids
    return payload, message_id


def parse_archive_messages(
    raw: str, *, source_prefix: str | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    messages: list[dict[str, Any]] = []
    ids: list[str] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return [], []
        if not isinstance(row, dict):
            return [], []
        parsed = _message_from_archive_row(row, source_prefix=source_prefix)
        if parsed is None:
            return [], []
        payload, message_id = parsed
        messages.append(payload)
        ids.append(f"{source_prefix}:{message_id}" if source_prefix else message_id)
    if not messages or len(ids) != len(set(ids)):
        return [], []
    return messages, ids


def canonical_messages_hash(messages: list[dict[str, Any]]) -> str:
    canonical = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_text(canonical)


def parse_session_messages(raw: str) -> list[dict[str, Any]] | None:
    messages: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(row, dict):
            return None
        message = row.get("message") if isinstance(row.get("message"), dict) else row
        projected = {key: message[key] for key in ("role", "created_at", "parts", "content", "peer_id", "turn_id", "message_kind", "source_message_ids") if key in message}
        messages.append(projected)
    return messages


def preflight_recovery(remote: Any, task_id: str, *, max_items: int = MAX_ITEMS) -> dict[str, Any]:
    if not TASK_ID_RE.fullmatch(task_id):
        return {"status": "needs_review", "reason": "task_id_invalid", "task_id": task_id}
    try:
        task = remote.get_task(task_id)
        if not isinstance(task, dict):
            return {"status": "needs_review", "reason": "source_task_not_found", "task_id": task_id}
        if normalize_task_status(task) != "failed" or str(task.get("task_type") or "") != "session_commit":
            return {"status": "needs_review", "reason": "source_task_not_eligible", "task_id": task_id}
        if _failure_kind(task) != "parse_error":
            return {"status": "needs_review", "reason": "failure_kind_unverified", "task_id": task_id}
        session_id = task.get("resource_id") or _task_result(task).get("session_id")
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            return {"status": "needs_review", "reason": "source_session_unverified", "task_id": task_id}
        if PROTECTED_MARKER in session_id or PROTECTED_MARKER in task_id:
            return {"status": "needs_review", "reason": "protected_session", "task_id": task_id}
        session_uri = f"viking://user/default/sessions/{session_id}/"
        archives = list_archive_uris(remote, session_id)
        matches: list[tuple[str, dict[str, Any]]] = []
        for archive_uri in archives:
            raw_meta = remote.read_optional(f"{archive_uri}/.meta.json")
            meta = _read_json(raw_meta)
            if meta is None:
                return {"status": "needs_review", "reason": "archive_metadata_unverified", "task_id": task_id}
            phase1 = meta.get("phase1")
            queue_message = phase1.get("queue_message") if isinstance(phase1, dict) else None
            if isinstance(queue_message, dict) and queue_message.get("task_id") == task_id:
                matches.append((archive_uri, meta))
        if len(matches) != 1:
            return {"status": "needs_review", "reason": "archive_task_match_not_unique", "task_id": task_id}
        archive_uri, meta = matches[0]
        task_archive = _task_result(task).get("archive_uri") or task.get("archive_uri")
        if task_archive is not None and task_archive != archive_uri:
            return {"status": "needs_review", "reason": "task_archive_mismatch", "task_id": task_id}
        failed = _read_json(remote.read_optional(f"{archive_uri}/.failed.json"))
        if failed is None or failed.get("stage") != "memory_extraction":
            return {"status": "needs_review", "reason": "failure_marker_unverified", "task_id": task_id}
        if not _empty_completion_field(failed, "completed_memory_steps"):
            return {"status": "needs_review", "reason": "failure_completion_evidence_present_or_missing", "task_id": task_id}
        if "completed_memory_steps" in meta and not _empty_completion_field(meta, "completed_memory_steps"):
            return {"status": "needs_review", "reason": "archive_completion_evidence_present_or_missing", "task_id": task_id}
        if remote.read_optional(f"{archive_uri}/.done") is not None:
            return {"status": "needs_review", "reason": "archive_already_completed", "task_id": task_id}
        raw_diff = remote.read_optional(f"{archive_uri}/memory_diff.json")
        if raw_diff is not None:
            diff = _read_json(raw_diff)
            operations = diff.get("operations") if isinstance(diff, dict) else None
            if not isinstance(operations, dict) or any(
                not isinstance(operations.get(key), list) or operations.get(key)
                for key in ("adds", "updates", "deletes")
            ):
                return {"status": "needs_review", "reason": "memory_diff_not_empty_or_unverified", "task_id": task_id}
        phase1 = meta.get("phase1")
        queue_message = phase1.get("queue_message") if isinstance(phase1, dict) else None
        memory_policy = queue_message.get("memory_policy") if isinstance(queue_message, dict) else None
        if not isinstance(memory_policy, dict):
            return {"status": "needs_review", "reason": "memory_policy_unverified", "task_id": task_id}
        raw_messages = remote.read_optional(f"{archive_uri}/messages.jsonl")
        if not isinstance(raw_messages, str):
            return {"status": "needs_review", "reason": "archive_messages_missing", "task_id": task_id}
        if PROTECTED_MARKER in raw_messages or PROTECTED_MARKER in archive_uri:
            return {"status": "needs_review", "reason": "protected_session", "task_id": task_id}
        archive_name = archive_uri.rsplit("/", 1)[-1]
        messages, source_ids = parse_archive_messages(
            raw_messages, source_prefix=f"{session_id}:{archive_name}"
        )
        if not messages:
            return {"status": "needs_review", "reason": "archive_messages_unverified", "task_id": task_id}
        if len(messages) > MAX_RECOVERY_MESSAGES:
            return {"status": "needs_review", "reason": "recovery_batch_limit_exceeded", "task_id": task_id}
        if _peer_enabled(memory_policy) and any(not isinstance(message.get("peer_id"), str) or not message.get("peer_id") for message in messages):
            return {"status": "needs_review", "reason": "peer_actor_attribution_unverified", "task_id": task_id}
        return {
            "status": "ready",
            "task_id": task_id,
            "session_id": session_id,
            "session_uri": session_uri,
            "archive_uri": archive_uri,
            "archive_sha256": sha256_text(raw_messages),
            "source_message_ids": source_ids,
            "messages": messages,
            "messages_sha256": canonical_messages_hash(messages),
            "memory_policy": memory_policy,
            "repair_session_id": f"official-repair-{hashlib.sha256(task_id.encode()).hexdigest()[:12]}-0",
        }
    except Exception as exc:
        return {"status": "needs_review", "reason": safe_reason(exc), "task_id": task_id}


def _review_recovery(state_dir: Path, state: dict[str, Any], task_id: str, reason: str) -> dict[str, Any]:
    entry = state.setdefault("recoveries", {}).setdefault(task_id, {"task_id": task_id, "attempt_count": 0})
    entry.update({"status": "needs_review", "reason": reason, "updated_at": now_iso()})
    save_state(state_dir, state)
    write_failure_alert(state_dir, task_id, reason)
    return {"status": "needs_review", "reason": reason, "task_id": task_id}


def _recovery_task_for_session(remote: Any, session_id: str) -> dict[str, Any] | None:
    cursor: str | None = None
    tasks: list[dict[str, Any]] = []
    for _ in range(10):
        page = remote.list_resource_tasks_page(session_id, cursor, 10)
        items = page.get("items") if isinstance(page, dict) else None
        if not isinstance(items, list):
            raise RuntimeError("repair_task_history_invalid")
        tasks.extend(item for item in items if isinstance(item, dict))
        if not page.get("has_more"):
            break
        cursor = page.get("next_cursor")
        if not isinstance(cursor, str) or not cursor:
            raise RuntimeError("repair_task_cursor_invalid")
    matches = [item for item in tasks if str(item.get("task_type") or "") == "session_commit"]
    if len(matches) != 1:
        return None
    return matches[0]


def _repair_existing_messages(remote: Any, plan: dict[str, Any], entry: dict[str, Any]) -> str:
    repair_id = plan["repair_session_id"]
    if not remote.session_exists(repair_id):
        if entry.get("stage") not in {"prepared", "creating_session"}:
            return "needs_review"
        entry["stage"] = "creating_session"
        entry["updated_at"] = now_iso()
        return "absent"
    raw = remote.read_session_messages(repair_id)
    current = parse_session_messages(raw)
    if current is None:
        return "needs_review"
    if not current:
        if entry.get("stage") in {"prepared", "creating_session"}:
            return "empty"
        if entry.get("stage") == "append_started":
            return "needs_review"
        return "needs_review"
    expected = plan["messages"]
    if len(current) != len(expected):
        return "needs_review"
    return "matches" if canonical_messages_hash(current) == plan["messages_sha256"] else "needs_review"


def _zero_memory_diff(value: dict[str, Any]) -> bool:
    operations = value.get("operations")
    if not isinstance(operations, dict):
        return False
    if not operations:
        return True
    allowed = {"adds", "updates", "deletes"}
    return set(operations).issubset(allowed) and all(
        isinstance(operations.get(key), list) and not operations.get(key)
        for key in operations
    )


def _valid_repair_memory_diff(value: dict[str, Any]) -> bool:
    operations = value.get("operations")
    required = {"adds", "updates", "deletes"}
    return isinstance(operations, dict) and set(operations) == required and all(
        isinstance(operations.get(key), list) for key in required
    )


def _poll_repair_task(remote: Any, state_dir: Path, state: dict[str, Any], task_id: str) -> dict[str, Any]:
    entry = state["recoveries"][task_id]
    repair_task_id = entry.get("repair_task_id")
    if not repair_task_id:
        try:
            task = _recovery_task_for_session(remote, str(entry.get("repair_session_id") or ""))
        except Exception as exc:
            return _review_recovery(state_dir, state, task_id, safe_reason(exc))
        if not task:
            return _review_recovery(state_dir, state, task_id, "repair_task_unverified")
        repair_task_id = task.get("task_id") or task.get("id")
        if not isinstance(repair_task_id, str) or not TASK_ID_RE.fullmatch(repair_task_id):
            return _review_recovery(state_dir, state, task_id, "repair_task_id_unverified")
        entry["repair_task_id"] = repair_task_id
        save_state(state_dir, state)
    try:
        task = remote.get_task(repair_task_id)
    except Exception as exc:
        return _review_recovery(state_dir, state, task_id, safe_reason(exc))
    if not isinstance(task, dict):
        return _review_recovery(state_dir, state, task_id, "repair_task_not_found")
    status = normalize_task_status(task)
    entry["repair_task_status"] = status
    entry["updated_at"] = now_iso()
    if status == "completed":
        result = _task_result(task)
        diff_uri = result.get("memory_diff_uri")
        repair_session_id = entry.get("repair_session_id")
        expected_prefix = (
            f"viking://user/default/sessions/{repair_session_id}/history/"
            if isinstance(repair_session_id, str) and SESSION_ID_RE.fullmatch(repair_session_id)
            else None
        )
        if (
            not isinstance(diff_uri, str)
            or not expected_prefix
            or not diff_uri.startswith(expected_prefix)
            or "/../" in diff_uri
        ):
            return _review_recovery(state_dir, state, task_id, "repair_memory_diff_uri_unverified")
        try:
            diff = _read_json(remote.read_optional(diff_uri))
        except Exception as exc:
            return _review_recovery(state_dir, state, task_id, safe_reason(exc))
        if diff is None or not _valid_repair_memory_diff(diff):
            return _review_recovery(state_dir, state, task_id, "repair_memory_diff_unverified")
        entry["status"] = "completed"
        entry["memory_diff_uri"] = diff_uri
        entry.pop("reason", None)
        entry["updated_at"] = now_iso()
        _apply_recovery_classifications(state)
        save_state(state_dir, state)
        return {"status": "completed", "task_id": task_id, "repair_task_id": repair_task_id}
    if status in ACTIVE_TASK_STATUSES:
        entry["status"] = "pending"
        save_state(state_dir, state)
        return {"status": "pending", "task_id": task_id, "repair_task_id": repair_task_id, "repair_task_status": status}
    return _review_recovery(state_dir, state, task_id, "repair_task_failed_or_cancelled")


def recover_task(remote: Any, state_dir: Path, state: dict[str, Any], task_id: str, *, dry_run: bool = False) -> dict[str, Any]:
    existing = state.setdefault("recoveries", {}).get(task_id)
    if existing and existing.get("status") in {"completed", "needs_review"}:
        return {"status": existing["status"], "task_id": task_id, "reason": existing.get("reason")}
    plan = preflight_recovery(remote, task_id)
    if plan.get("status") != "ready":
        if dry_run:
            return {"status": "needs_review", "task_id": task_id, "reason": plan.get("reason")}
        return _review_recovery(state_dir, state, task_id, str(plan.get("reason") or "recovery_preflight_failed"))
    if dry_run:
        return {
            "status": "ready",
            "task_id": task_id,
            "archive_uri": plan["archive_uri"],
            "repair_session_id": plan["repair_session_id"],
            "message_count": len(plan["messages"]),
            "messages_sha256": plan["messages_sha256"],
        }
    entry = existing
    if entry is None:
        entry = {
            "task_id": task_id,
            "status": "pending",
            "stage": "prepared",
            "attempt_count": 1,
            "source_session_id": plan["session_id"],
            "archive_uri": plan["archive_uri"],
            "archive_sha256": plan["archive_sha256"],
            "repair_session_id": plan["repair_session_id"],
            "message_count": len(plan["messages"]),
            "messages_sha256": plan["messages_sha256"],
            "updated_at": now_iso(),
        }
        state["recoveries"][task_id] = entry
        # Durable idempotency ledger precedes all remote writes.
        save_state(state_dir, state)
    elif (
        entry.get("archive_uri") != plan["archive_uri"]
        or entry.get("archive_sha256") != plan["archive_sha256"]
        or entry.get("messages_sha256") != plan["messages_sha256"]
        or entry.get("repair_session_id") != plan["repair_session_id"]
        or entry.get("attempt_count") != 1
    ):
        return _review_recovery(state_dir, state, task_id, "recovery_ledger_mismatch")
    if entry.get("stage") in {"commit_started", "task_pending"} or entry.get("repair_task_id"):
        return _poll_repair_task(remote, state_dir, state, task_id)
    try:
        existing_state = _repair_existing_messages(remote, plan, entry)
        if existing_state == "needs_review":
            return _review_recovery(state_dir, state, task_id, "repair_session_readback_mismatch")
        if existing_state == "absent":
            save_state(state_dir, state)
            remote.create_repair_session(plan["repair_session_id"], plan["memory_policy"])
            entry["stage"] = "creating_session"
            entry["updated_at"] = now_iso()
            save_state(state_dir, state)
            existing_state = "empty"
        if existing_state == "empty":
            entry["stage"] = "append_started"
            entry["updated_at"] = now_iso()
            save_state(state_dir, state)
            remote.append_messages(plan["repair_session_id"], plan["messages"])
            readback = parse_session_messages(remote.read_session_messages(plan["repair_session_id"]))
            if readback is None or canonical_messages_hash(readback) != plan["messages_sha256"]:
                return _review_recovery(state_dir, state, task_id, "repair_message_readback_mismatch")
            entry["stage"] = "messages_verified"
            entry["updated_at"] = now_iso()
            save_state(state_dir, state)
        elif existing_state == "matches":
            entry["stage"] = "messages_verified"
            save_state(state_dir, state)
        entry["stage"] = "commit_started"
        entry["updated_at"] = now_iso()
        save_state(state_dir, state)
        response = remote.commit_session(plan["repair_session_id"])
        if not isinstance(response, dict):
            return _review_recovery(state_dir, state, task_id, "repair_commit_unverified")
        repair_task_id = response.get("task_id")
        if not isinstance(repair_task_id, str) or not TASK_ID_RE.fullmatch(repair_task_id):
            return _review_recovery(state_dir, state, task_id, "repair_commit_task_id_missing")
        entry["repair_task_id"] = repair_task_id
        entry["repair_task_status"] = str(response.get("status") or "accepted").lower()[:32]
        entry["stage"] = "task_pending"
        entry["updated_at"] = now_iso()
        save_state(state_dir, state)
    except Exception as exc:
        return _review_recovery(state_dir, state, task_id, safe_reason(exc))
    return _poll_repair_task(remote, state_dir, state, task_id)


def status_report(state: dict[str, Any], state_dir: Path) -> dict[str, Any]:
    materials = state.get("materials", {}) if isinstance(state.get("materials"), dict) else {}
    tasks = state.get("tasks", {}) if isinstance(state.get("tasks"), dict) else {}
    recoveries = state.get("recoveries", {}) if isinstance(state.get("recoveries"), dict) else {}
    resolved_task_ids = {
        task_id for task_id, item in recoveries.items()
        if isinstance(task_id, str) and isinstance(item, dict) and item.get("status") == "completed"
    }
    return {
        "runtime": "openviking-v0.5",
        "state_dir": str(state_dir),
        "materials": {
            status: sum(1 for item in materials.values() if isinstance(item, dict) and item.get("status") == status)
            for status in ("active", "pending", "needs_review")
        },
        "tasks": {
            "tracked": len(tasks),
            "needs_review": sum(
                1 for task_id, item in tasks.items()
                if task_id not in resolved_task_ids and isinstance(item, dict)
                and item.get("classification") in {"needs_review", "historical_needs_review", "stale_active_needs_review"}
            ),
            "active": sum(1 for item in tasks.values() if isinstance(item, dict) and item.get("classification") == "active"),
            "resolved_by_recovery": sum(1 for task_id in resolved_task_ids if task_id in tasks),
        },
        "recoveries": {
            status: sum(1 for item in recoveries.values() if isinstance(item, dict) and item.get("status") == status)
            for status in ("pending", "completed", "needs_review")
        },
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    parser.add_argument("--max-items", type=int, default=MAX_ITEMS)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--scope", choices=("all", "workspace", "private"), default="all")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("plan", "materials", "tasks", "cycle", "status"):
        child = subparsers.add_parser(command)
        child.add_argument("--state-dir", type=Path, default=argparse.SUPPRESS)
        child.add_argument("--max-items", type=int, default=argparse.SUPPRESS)
        child.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
        child.add_argument("--scope", choices=("all", "workspace", "private"), default=argparse.SUPPRESS)
    recover_parser = subparsers.add_parser("recover")
    recover_parser.add_argument("--task-id", required=True)
    recover_parser.add_argument("--state-dir", type=Path, default=argparse.SUPPRESS)
    recover_parser.add_argument("--max-items", type=int, default=argparse.SUPPRESS)
    recover_parser.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    recover_parser.add_argument("--scope", choices=("all", "workspace", "private"), default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    args.max_items = clamp_max_items(args.max_items)
    args.state_dir = args.state_dir.expanduser()
    return args


def _plan_output(
    state: dict[str, Any],
    max_items: int,
    *,
    state_dir: Path = DEFAULT_STATE_DIR,
    scope: str = "all",
    policy_module: Any | None = None,
) -> dict[str, Any]:
    try:
        assets = discover_workspace_assets(policy_module, scope=scope)
        compat_state = load_material_compat_state(state_dir)
    except Exception as exc:
        return {"status": "needs_review", "reason": safe_reason(exc), "planned": []}
    eligible = [asset for asset in assets if not getattr(asset, "blocked_reason", None)]
    planned = [asset for asset in eligible if not _compat_material_is_active(asset, compat_state["items"].get(str(asset.relative)))]
    return {
        "status": "planned",
        "scope": scope,
        "planned": [asset_view(asset) for asset in planned[:max_items]],
        "planned_count": len(planned),
        "unchanged_count": len(eligible) - len(planned),
        "eligible_count": len(eligible),
        "blocked_count": sum(bool(getattr(asset, "blocked_reason", None)) for asset in assets),
        "processing_mode": "vectors_only",
        "state_counts": status_report(state, state_dir)["materials"],
    }


def run_command(args: argparse.Namespace, remote: Any | None = None, *, policy_module: Any | None = None) -> tuple[int, dict[str, Any]]:
    state = load_state(args.state_dir)
    if args.command == "status":
        return 0, status_report(state, args.state_dir)
    if args.command == "plan":
        result = _plan_output(state, args.max_items, state_dir=args.state_dir, scope=args.scope, policy_module=policy_module)
        return (0 if result["status"] == "planned" else 1), result
    if args.dry_run and args.command in {"materials", "cycle"}:
        result = _plan_output(state, args.max_items, state_dir=args.state_dir, scope=args.scope, policy_module=policy_module)
        return (0 if result["status"] == "planned" else 1), result
    if args.dry_run and args.command == "tasks":
        return 0, {"status": "dry_run", "tracked_tasks": len(state.get("tasks", {}))}
    if args.dry_run and args.command == "recover":
        owns_remote = remote is None
        if remote is None:
            remote = OfficialClient()
        try:
            result = recover_task(remote, args.state_dir, state, args.task_id, dry_run=True)
        finally:
            close = getattr(remote, "close", None) if owns_remote else None
            if callable(close):
                close()
        return (0 if result.get("status") == "ready" else 1), result
    owns_remote = remote is None
    if owns_remote:
        remote = OfficialClient()
    try:
        with state_lock(args.state_dir):
            state = load_state(args.state_dir)
            if args.command == "materials":
                result = sync_materials(
                    remote, state, max_items=args.max_items, policy_module=policy_module,
                    state_dir=args.state_dir, scope=args.scope,
                )
                save_state(args.state_dir, state)
                return (0 if result.get("needs_review", 0) == 0 and result.get("status") == "ok" else 1), result
            if args.command == "tasks":
                result = sync_task_history(remote, state, max_items=args.max_items, state_dir=args.state_dir)
                save_state(args.state_dir, state)
                return (0 if result.get("status") == "ok" else 1), result
            if args.command == "cycle":
                task_result = sync_task_history(remote, state, max_items=args.max_items, state_dir=args.state_dir)
                material_result = sync_materials(
                    remote, state, max_items=args.max_items, policy_module=policy_module,
                    state_dir=args.state_dir, scope=args.scope,
                )
                save_state(args.state_dir, state)
                result = {"status": "ok" if task_result.get("status") == "ok" and material_result.get("status") == "ok" else "needs_review", "tasks": task_result, "materials": material_result}
                return (0 if result["status"] == "ok" else 1), result
            if args.command == "recover":
                result = recover_task(remote, args.state_dir, state, args.task_id)
                return (0 if result.get("status") in {"pending", "completed"} else 1), result
    finally:
        close = getattr(remote, "close", None) if owns_remote else None
        if callable(close):
            close()
    return 2, {"status": "needs_review", "reason": "command_unhandled"}


def main(argv: list[str] | None = None, *, remote: Any | None = None) -> int:
    args = parse_args(argv)
    try:
        code, result = run_command(args, remote)
    except Exception as exc:
        result = {"status": "needs_review", "reason": safe_reason(exc)}
        if not args.dry_run and args.command not in {"status", "plan"}:
            write_failure_alert(args.state_dir, getattr(args, "task_id", None), result["reason"])
        code = 1
    emit(result)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
