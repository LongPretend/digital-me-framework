#!/usr/bin/env python3
"""Bounded local OpenViking 0.5 session capture and power-aware commits.

The controller intentionally uses explicit HTTP URLs. It never shells out to
the unqualified ``ov`` CLI, and it verifies the target server reports 0.5.0
before any mutation.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable


ROOT = Path(os.environ.get("DIGITAL_ME_ROOT", str(Path(__file__).resolve().parents[1]))).resolve()
SESSION_MEMORY_PATH = Path(os.environ.get("DIGITAL_ME_SESSION_MEMORY_SOURCE", str(ROOT / "scripts/digital-me-session-memory.py")))
MAX_MESSAGES_PER_BATCH = 20
MAX_PENDING_PER_SESSION = 20
MAX_NEW_SESSION_MESSAGES = 8
MAX_AUTOMATIC_ATTEMPTS = 2
RETRY_BACKOFF_SECONDS = 60 * 60
# Upstream OV treats failed archives as terminal; a session stuck in a
# non-progressing state this long is retained like an exhausted batch.
STUCK_RELEASE_SECONDS = 24 * 60 * 60
STUCK_STATES = ("unresolved", "retry_preparing")
# V10.8 phase 2: remote (gateway) VLM. Quota/rate errors defer without burning
# an attempt; DE commits are capped per day so business agents keep the quota.
DAILY_COMMIT_LIMIT = 40
QUOTA_BACKOFF_SECONDS = 60 * 60
QUOTA_ERROR_RE = re.compile(
    r"\b(402|429)\b|quota|insufficient[_ ]balance|rate[_ ]?limit|too many requests|budget|credit",
    re.IGNORECASE,
)
MIN_COMMIT_INTERVAL_SECONDS = 60
MIN_IDLE_SECONDS = 300
MIN_BATTERY_PERCENT = 85
JOB_DEADLINE_SECONDS = 600
JOB_POLL_SECONDS = 5
LOOP_INTERVAL_SECONDS = 60
CONTINUOUS_BUDGET_SECONDS = 15 * 60
ACTIVE_TASK_STATUSES = {"accepted", "queued", "pending", "running", "processing", "cancelling"}
TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}
SAFE_MEMORY_TYPES = ["profile", "preferences", "entities", "events"]
AUTO_COMMIT_POLICY = None
MEMORY_POLICY = {
    "self": {"enabled": True},
    "peer": {"enabled": False},
    "working_memory": {"enabled": False},
    "memory_types": SAFE_MEMORY_TYPES,
}


def _load_session_memory_module() -> Any:
    spec = importlib.util.spec_from_file_location("digital_me_session_memory", SESSION_MEMORY_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("session_memory_parser_unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = ROOT
    return module


SESSION_MEMORY = _load_session_memory_module()
BASE_PARSERS = dict(SESSION_MEMORY.PARSERS)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(value: str, size: int = 20) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:size]


def _safe_error(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"http_{exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return "url_error"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", type(exc).__name__).lower()[:48]


def _normalize_url(value: Any) -> str:
    url = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("openviking_url_must_be_local_http")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("openviking_url_invalid")
    if parsed.path not in {"", "/"}:
        raise ValueError("openviking_url_path_not_supported")
    return url


def load_config(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("config_schema_version_unsupported")
    value["openviking_url"] = _normalize_url(value.get("openviking_url"))
    if not value.get("state_dir"):
        raise ValueError("state_dir_required")
    value["state_dir"] = str(Path(str(value["state_dir"])).expanduser().resolve())
    if value.get("active_marker"):
        value["active_marker"] = str(Path(str(value["active_marker"])).expanduser())
    return value


@contextlib.contextmanager
def protected_umask() -> Iterable[None]:
    prior = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(prior)


class StateDB:
    def __init__(self, state_dir: Path, readonly: bool = False):
        self.state_dir = Path(state_dir).expanduser()
        if readonly:
            self.path=self.state_dir/'controller.sqlite3'
            self.conn=sqlite3.connect('file:'+str(self.path)+'?mode=ro',uri=True,timeout=10)
            self.conn.row_factory=sqlite3.Row
            return
        with protected_umask():
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.state_dir, 0o700)
            self.path = self.state_dir / "controller.sqlite3"
            self.conn = sqlite3.connect(str(self.path, ), timeout=10)
        os.chmod(self.path, 0o600)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS controller_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS source_sessions (
                session_key TEXT PRIMARY KEY,
                agent TEXT NOT NULL,
                native_hash TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                project_hash TEXT NOT NULL,
                cwd_hash TEXT NOT NULL,
                cursor INTEGER NOT NULL DEFAULT 0,
                cursor_prefix_hash TEXT,
                cursor_fingerprints TEXT NOT NULL DEFAULT '[]',
                ov_session_id TEXT NOT NULL,
                uncommitted_count INTEGER NOT NULL DEFAULT 0,
                append_pending TEXT,
                append_retry_after REAL,
                task_id TEXT,
                task_status TEXT,
                task_started_epoch REAL,
                task_deadline_epoch REAL,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                archive_uri TEXT,
                commit_state TEXT NOT NULL DEFAULT 'idle',
                commit_attempts INTEGER NOT NULL DEFAULT 0,
                retry_after REAL,
                last_capture_at TEXT,
                last_commit_at TEXT,
                last_extract_at TEXT,
                last_extract_count INTEGER,
                last_error_code TEXT,
                updated_epoch REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sanitized_spool (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                source_key TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT,
                created_at TEXT,
                fingerprint TEXT NOT NULL,
                delivery_state TEXT NOT NULL,
                archive_uri TEXT,
                created_epoch REAL NOT NULL,
                UNIQUE(session_key, source_key),
                FOREIGN KEY(session_key) REFERENCES source_sessions(session_key)
            );
            CREATE INDEX IF NOT EXISTS spool_state_idx
                ON sanitized_spool(session_key, delivery_state, id);
            CREATE TABLE IF NOT EXISTS replay_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                ov_session_id TEXT NOT NULL,
                spool_ids TEXT NOT NULL,
                task_id TEXT,
                status TEXT NOT NULL,
                error TEXT,
                created_epoch REAL NOT NULL,
                updated_epoch REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS task_outcomes (
                task_id TEXT PRIMARY KEY,
                session_key TEXT NOT NULL,
                status TEXT NOT NULL,
                archive_uri TEXT,
                error TEXT,
                recorded_epoch REAL NOT NULL
            );
            """
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO task_outcomes SELECT task_id,session_key,task_status,archive_uri,last_error_code,updated_epoch "
            "FROM source_sessions WHERE task_id IS NOT NULL AND task_status IN ('completed','failed','cancelled')"
        )
        self.conn.commit()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists():
                try:
                    os.chmod(candidate, 0o600)
                except OSError:
                    pass

    def close(self) -> None:
        self.conn.close()

    def transaction(self) -> sqlite3.Connection:
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM controller_meta WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO controller_meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    def get_session(self, session_key: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM source_sessions WHERE session_key=?", (session_key,)
        ).fetchone()

    def session_rows(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM source_sessions ORDER BY updated_epoch, session_key"
        ).fetchall()

    def spool_rows(self, session_key: str, state: str | None = None) -> list[sqlite3.Row]:
        if state:
            return self.conn.execute(
                "SELECT * FROM sanitized_spool WHERE session_key=? AND delivery_state=? ORDER BY id",
                (session_key, state),
            ).fetchall()
        return self.conn.execute(
            "SELECT * FROM sanitized_spool WHERE session_key=? ORDER BY id", (session_key,)
        ).fetchall()

    def lock(self) -> "ControllerLock":
        return ControllerLock(self.state_dir / "controller.lock")


class ControllerLock:
    def __init__(self, path: Path):
        self.path = path
        self.handle: Any = None

    def __enter__(self) -> "ControllerLock":
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with protected_umask():
            self.handle = self.path.open("a+", encoding="utf-8")
        os.chmod(self.path, 0o600)
        try:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError("controller_already_running") from exc
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(str(os.getpid()))
        self.handle.flush()
        return self

    def __exit__(self, *_: Any) -> None:
        if self.handle is not None:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()
            self.handle = None


class OVHTTP:
    def __init__(self, base_url: str, timeout: float = 20.0, user: str = "default"):
        self.base_url = _normalize_url(base_url)
        self.timeout = timeout
        self.version: str | None = None
        self.auth_mode: str | None = None
        self.user=user

    @staticmethod
    def _unwrap(data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if data.get("status") == "error":
            nested = data.get("error") if isinstance(data.get("error"), dict) else {}
            code = str(nested.get("code") or data.get("error_code") or data.get("code") or "error").lower()
            message = str(nested.get("message") or data.get("message") or "").lower()
            if "not_found" in code or "not found" in message:
                raise KeyError("not_found")
            raise RuntimeError("openviking_api_error")
        return data.get("result", data)

    def request(self, method: str, path: str, payload: Any = None) -> Any:
        body = None
        headers = {"Content-Type": "application/json", "X-OpenViking-Account": "default", "X-OpenViking-User": self.user}
        # Official OV >=0.5.1 requires a key even for localhost trusted mode.
        # This client is retained for scoped material operations, not capture.
        if self.base_url.rstrip('/') == 'http://127.0.0.1:1933':
            config_path = Path.home() / 'Library/Application Support/Digital Me/openviking-v05/config/ov.conf'
            key = json.loads(config_path.read_text()).get('server', {}).get('root_api_key')
            if key:
                headers['Authorization'] = 'Bearer ' + key
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path, data=body, headers=headers, method=method.upper()
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                decoded = json.loads(exc.read().decode("utf-8"))
                if isinstance(decoded, dict):
                    nested = decoded.get("error") if isinstance(decoded.get("error"), dict) else {}
                    code = str(nested.get("code") or decoded.get("error_code") or decoded.get("code") or "").lower()
                    message = str(nested.get("message") or decoded.get("message") or "").lower()
                    if "not_found" in code or "not found" in message:
                        raise KeyError("not_found")
            except json.JSONDecodeError:
                pass
            raise RuntimeError(f"openviking_http_{exc.code}") from exc
        try:
            return self._unwrap(json.loads(raw.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("openviking_invalid_json") from exc

    def verify_health(self) -> dict[str, Any]:
        value = self.request("GET", "/health")
        if not isinstance(value, dict):
            raise RuntimeError("openviking_health_invalid")
        version = str(value.get("version") or "")
        healthy = value.get("healthy", value.get("status") == "ok")
        if version not in {"0.5.0", "0.5.1.1"} or not healthy:
            raise RuntimeError("openviking_0_5_health_required")
        self.version = version
        self.auth_mode = str(value.get("auth_mode") or "")
        return value

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        encoded = urllib.parse.quote(session_id, safe="")
        try:
            value = self.request("GET", f"/api/v1/sessions/{encoded}")
        except KeyError as exc:
            if str(exc) == "'not_found'":
                return None
            raise
        return value if isinstance(value, dict) else None

    def create_session(self, session_id: str) -> dict[str, Any]:
        value = self.request(
            "POST",
            "/api/v1/sessions",
            {
                "session_id": session_id,
                "memory_policy": MEMORY_POLICY,
                "auto_commit_policy": AUTO_COMMIT_POLICY,
                "telemetry": False,
            },
        )
        return value if isinstance(value, dict) else {}

    def ensure_session(self, session_id: str) -> dict[str, Any]:
        current = self.get_session(session_id)
        if current is None:
            try:
                self.create_session(session_id)
            except Exception:
                # A create timeout may have succeeded. Read back once; never
                # blindly issue a second create mutation.
                current = self.get_session(session_id)
                if current is None:
                    raise
            current = self.get_session(session_id)
        if current is None:
            raise RuntimeError("session_create_readback_missing")
        if current.get("auto_commit_policy", "missing") is not None:
            raise RuntimeError("session_auto_commit_not_disabled")
        policy = current.get("memory_policy")
        if isinstance(policy, dict):
            self._verify_memory_policy(policy)
        return current

    @staticmethod
    def _verify_memory_policy(value: dict[str, Any]) -> None:
        self_policy = value.get("self") or {}
        peer_policy = value.get("peer") or {}
        wm_policy = value.get("working_memory") or {}
        if self_policy.get("enabled") is not True:
            raise RuntimeError("session_self_memory_policy_mismatch")
        if peer_policy.get("enabled") is not False:
            raise RuntimeError("session_peer_memory_policy_mismatch")
        if wm_policy.get("enabled") is not False:
            raise RuntimeError("session_working_memory_policy_mismatch")
        types = value.get("memory_types")
        if types is not None and set(types) != set(SAFE_MEMORY_TYPES):
            raise RuntimeError("session_memory_types_mismatch")

    @staticmethod
    def active_message_count(session: dict[str, Any]) -> int:
        for key in ("message_count", "active_message_count"):
            value = session.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        raise RuntimeError("session_message_count_unavailable")

    def append_batch(self, session_id: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        if not messages or len(messages) > MAX_MESSAGES_PER_BATCH:
            raise ValueError("append_batch_size_invalid")
        encoded = urllib.parse.quote(session_id, safe="")
        value = self.request(
            "POST",
            f"/api/v1/sessions/{encoded}/messages/batch",
            {"messages": messages, "telemetry": False},
        )
        return value if isinstance(value, dict) else {}

    def submit_commit(self, session_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(session_id, safe="")
        value = self.request(
            "POST",
            f"/api/v1/sessions/{encoded}/commit",
            {"keep_recent_count": 0, "enable_working_memory": False, "telemetry": False},
        )
        return value if isinstance(value, dict) else {}

    def get_task(self, task_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(task_id, safe="")
        value = self.request("GET", f"/api/v1/tasks/{encoded}")
        return value if isinstance(value, dict) else {}

    def list_session_tasks(self, session_id: str) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {"task_type": "session_commit", "resource_id": session_id, "limit": 200}
        )
        value = self.request("GET", f"/api/v1/tasks?{query}")
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict) and isinstance(value.get("items"), list):
            return [item for item in value["items"] if isinstance(item, dict)]
        return []

    def cancel_task(self, task_id: str) -> None:
        encoded = urllib.parse.quote(task_id, safe="")
        self.request("POST", f"/api/v1/tasks/{encoded}/cancel", {})

    def verify_completed_commit(self, task: dict[str, Any], row: Any) -> None:
        result=task.get("result") if isinstance(task.get("result"),dict) else {}
        archive=str(result.get("archive_uri") or row["archive_uri"] or "")
        if not archive.startswith('viking://user/'+self.user+'/sessions/dm05'):
            raise RuntimeError('completed_archive_scope_mismatch')
        diff_uri=str(result.get('memory_diff_uri') or archive+'/memory_diff.json')
        value=self.request('GET','/api/v1/content/read?'+urllib.parse.urlencode({'uri':diff_uri,'raw':'true'}))
        if isinstance(value,str):value=json.loads(value)
        if not isinstance(value,dict) or not isinstance(value.get('operations'),dict):
            raise RuntimeError('memory_diff_readback_missing')
        if value.get('archive_uri')!=archive:raise RuntimeError('memory_diff_archive_mismatch')

    def read_archive_messages(self, archive_uri: str) -> list[dict[str, Any]]:
        uri = archive_uri.rstrip("/") + "/messages.jsonl"
        query = urllib.parse.urlencode({"uri": uri, "raw": "true"})
        value = self.request("GET", f"/api/v1/content/read?{query}")
        if isinstance(value, dict):
            body = value.get("content")
        else:
            body = value
        if not isinstance(body, str):
            raise RuntimeError("archive_read_content_missing")
        messages: list[dict[str, Any]] = []
        for line in body.splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError("archive_messages_invalid") from exc
            message = item.get("message") if isinstance(item, dict) and isinstance(item.get("message"), dict) else item
            if not isinstance(message, dict):
                raise RuntimeError("archive_message_invalid")
            role = message.get("role")
            content = message.get("content")
            if content is None:
                content = message.get("parts")
            if isinstance(content, list):
                content = SESSION_MEMORY._text_blocks(content, {"text", "input_text", "output_text"})
            sanitized, _reason = SESSION_MEMORY.sanitize_text(str(content or ""))
            if role not in {"user", "assistant"} or not sanitized:
                raise RuntimeError("archive_message_not_safe")
            messages.append(
                {
                    "role": role,
                    "content": sanitized,
                    "created_at": message.get("created_at"),
                }
            )
        if not messages:
            raise RuntimeError("archive_empty")
        return messages


@dataclass(frozen=True)
class PowerStatus:
    known: bool
    ac: bool = False
    percent: int | None = None
    charged: bool = False
    idle_seconds: int | None = None
    thermal_normal: bool = False
    reasons: tuple[str, ...] = ()

    @property
    def eligible(self) -> bool:
        return (
            self.known
            and self.ac
            and self.percent is not None
            and self.percent >= MIN_BATTERY_PERCENT
            and self.thermal_normal
        )


def _run_readonly(command: list[str], timeout: float = 5.0) -> str:
    result = subprocess.run(command, text=True, capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError("power_signal_unavailable")
    return result.stdout


def read_power_status(
    runner: Callable[[list[str], float], str] | None = None,
) -> PowerStatus:
    run = runner or _run_readonly
    reasons: list[str] = []
    try:
        batt = run(["pmset", "-g", "batt"], 5.0)
        ac = "ac power" in batt.lower()
        match = re.search(r"(\d{1,3})%", batt)
        percent = int(match.group(1)) if match else None
        charged = bool(re.search(r"\bcharged\b", batt, re.I)) and not bool(
            re.search(r"\bcharging\b", batt, re.I)
        )
        if not ac:
            reasons.append("not_ac")
        if percent is None:
            reasons.append("battery_percent_unknown")
        elif percent < MIN_BATTERY_PERCENT:
            reasons.append("battery_below_85")
    except Exception:
        ac, percent, charged = False, None, False
        reasons.append("power_unknown")
    try:
        idle_text = run(["ioreg", "-c", "IOHIDSystem"], 5.0)
        idle_match = re.search(r"HIDIdleTime\"?\s*=\s*(\d+)", idle_text)
        idle_seconds = int(int(idle_match.group(1)) / 1_000_000_000) if idle_match else None
    except Exception:
        idle_seconds = None
    try:
        thermal = run(["pmset", "-g", "therm"], 5.0).lower()
        no_warning_recorded = (
            "no thermal/performance warning level has been recorded" in thermal
            or ("no thermal warning level has been recorded" in thermal and "no performance warning level has been recorded" in thermal)
        )
        thermal_normal = (
            no_warning_recorded
            or "thermal pressure: nominal" in thermal
            or bool(re.search(r"cpu_speed_limit\s*=\s*100", thermal))
        ) and not any(word in thermal for word in ("serious", "critical", "heavy")) and (
            no_warning_recorded or "warning" not in thermal
        )
        if not thermal_normal:
            reasons.append("thermal_unknown_or_elevated")
    except Exception:
        thermal_normal = False
        reasons.append("thermal_unknown")
    known = "power_unknown" not in reasons and not (
        "thermal_unknown" in reasons
    )
    return PowerStatus(
        known=known,
        ac=ac,
        percent=percent,
        charged=charged,
        idle_seconds=idle_seconds,
        thermal_normal=thermal_normal,
        reasons=tuple(reasons),
    )


def marker_mode(config: dict[str, Any]) -> str | None:
    marker = config.get("active_marker")
    if not marker:
        return None
    try:
        value = json.loads(Path(str(marker)).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    return str(value.get("mode") or "") or None


def _uat_allow_mode(config: dict[str, Any], allow_commit: bool) -> bool:
    if not allow_commit:
        return False
    parsed = urllib.parse.urlsplit(config["openviking_url"])
    return parsed.hostname in {"127.0.0.1", "localhost", "::1"} and parsed.port not in {None, 1933}


def commit_gate(config: dict[str, Any], power: PowerStatus, allow_commit: bool = False) -> tuple[bool, list[str]]:
    if config.get("vlm_remote"):
        # Heavy inference runs remotely; only an abnormal thermal state blocks.
        reasons = [] if power.thermal_normal else ["thermal_not_normal"]
        if marker_mode(config) != "v05" and not _uat_allow_mode(config, allow_commit):
            reasons.append("active_mode_not_v05")
        return not reasons, reasons
    reasons: list[str] = list(power.reasons)
    if marker_mode(config) != "v05" and not _uat_allow_mode(config, allow_commit):
        reasons.append("active_mode_not_v05")
    if not power.eligible and not reasons:
        reasons.append("power_gate_closed")
    return power.eligible and (marker_mode(config) == "v05" or _uat_allow_mode(config, allow_commit)), reasons


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def quota_gate(db: "StateDB", config: dict[str, Any], probe: Callable[[dict[str, Any]], str | None] | None = None) -> str | None:
    """Return a defer reason when the remote VLM budget or quota forbids a commit."""
    if not config.get("vlm_remote"):
        return None
    if float(db.meta("vlm_blocked_until") or 0) > time.time():
        return "vlm_quota_backoff"
    limit = int(config.get("daily_commit_limit") or DAILY_COMMIT_LIMIT)
    if db.meta("commit_day") == _today() and int(db.meta("commit_day_count") or 0) >= limit:
        return "daily_commit_limit"
    error = (probe or probe_remote_vlm)(config)
    if error:
        db.set_meta("vlm_blocked_until", str(time.time() + QUOTA_BACKOFF_SECONDS))
        db.set_meta("vlm_last_quota_error", error[:200])
        return "vlm_quota_probe_failed"
    return None


def count_commit(db: "StateDB") -> None:
    day = _today()
    count = int(db.meta("commit_day_count") or 0) if db.meta("commit_day") == day else 0
    db.set_meta("commit_day", day)
    db.set_meta("commit_day_count", str(count + 1))


def probe_remote_vlm(config: dict[str, Any]) -> str | None:
    """Tiny chat call; return an error string only for quota/rate or transport failures."""
    probe = config.get("vlm_probe") or {}
    if not probe.get("url") or not probe.get("model"):
        return None
    body = {"model": probe["model"], "messages": [{"role": "user", "content": "ok"}], "max_tokens": 1}
    body.update(probe.get("extra_body") or {})
    request = urllib.request.Request(
        probe["url"], data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read()
        return None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        text = f"http_{exc.code}:{detail}"
        return text if exc.code in (402, 429) or QUOTA_ERROR_RE.search(detail) else None
    except (urllib.error.URLError, OSError) as exc:
        return f"vlm_unreachable:{type(exc).__name__}"


def default_source_roots(config: dict[str, Any]) -> dict[str, list[Path]]:
    configured = config.get("source_roots")
    if isinstance(configured, dict):
        return {
            agent: [Path(str(p)).expanduser() for p in configured.get(agent, []) if str(p).strip()]
            for agent in ("codex", "claude", "workbuddy", "opencode")
        }
    home = Path.home()
    return {
        "codex": [home / ".codex/sessions", home / ".codex/archived_sessions"],
        "claude": [home / ".claude/projects"],
        "workbuddy": [],
        "opencode": [],
    }


def iter_source_files(config: dict[str, Any]) -> Iterable[tuple[str, Path, bool]]:
    roots = default_source_roots(config)
    for agent, agent_roots in roots.items():
        pattern = "rollout-*.jsonl" if agent == "codex" else "*.jsonl"
        for root in agent_roots:
            if not root.is_dir():
                continue
            for path in root.rglob(pattern):
                if not path.is_file() or any(
                    part in {".git", "node_modules", "scratch", "throwaway"}
                    for part in path.parts
                ):
                    continue
                if not config.get("test_mode") and SESSION_MEMORY.SCRATCH_RE.search(str(path)):
                    continue
                yield agent, path, False
    synthetic = config.get("synthetic_sources")
    if synthetic:
        if not config.get("allow_synthetic_sources"):
            raise ValueError("synthetic_sources_require_explicit_allow")
        if not config.get("test_mode"):
            raise ValueError("synthetic_sources_are_test_only")
        for entry in synthetic:
            if not isinstance(entry, dict):
                continue
            agent = str(entry.get("agent") or "")
            path = Path(str(entry.get("path") or ""))
            if agent in SESSION_MEMORY.PARSERS and path.is_file():
                yield agent, path, True


def _workbuddy_identity(path: Path) -> tuple[str, str, str, datetime | None]:
    session_id = ""
    cwd = ""
    started = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in range(200):
                line = handle.readline()
                if not line:
                    break
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                if not cwd:
                    cwd = str(item.get("cwd") or "")
                session_id = str(item.get("session_id") or item.get("conversation_id") or session_id)
                started = started or SESSION_MEMORY.parse_timestamp(item.get("timestamp"))
                if cwd and session_id:
                    return session_id, cwd, "user", started
    except OSError:
        pass
    return session_id or path.stem, cwd, "legacy-or-null", started


def source_identity(agent: str, path: Path) -> tuple[str, str, str, datetime | None]:
    if agent in {"codex", "claude"}:
        return SESSION_MEMORY.history_identity(agent, path)
    if agent in {"workbuddy", "opencode"}:
        return _workbuddy_identity(path)
    return "", "", "unknown", None


@dataclass
class Source:
    agent: str
    path: Path
    native_id: str
    cwd: str
    source_class: str
    started_at: datetime | None
    project: Path
    synthetic: bool = False


def resolve_source(config: dict[str, Any], agent: str, path: Path, synthetic: bool = False) -> Source | None:
    try:
        native_id, cwd, source_class, started_at = source_identity(agent, path)
        if not native_id or not cwd:
            return None
        cwd_path = Path(cwd).expanduser().resolve()
        if not cwd_path.is_dir():
            return None
        project = SESSION_MEMORY.find_project(cwd_path)
        if project is None:
            return None
        project = project.resolve()
        if cwd_path != project and project not in cwd_path.parents:
            return None
        if agent == "codex" and source_class in {"subagent", "automation"}:
            return None
        project_config = SESSION_MEMORY.load_config(project)
        bypass = SESSION_MEMORY.bypass_reason(project_config, agent, cwd, native_id)
        if bypass:
            if not (
                synthetic
                and config.get("test_mode")
                and config.get("allow_synthetic_sources")
                and bypass == "scratch_or_throwaway"
            ):
                return None
        agent_cfg = (project_config.get("agents") or {}).get(agent)
        if not project_config.get("enabled", True) or not isinstance(agent_cfg, dict) or not agent_cfg.get("capture"):
            return None
        # The source cwd itself is the ownership proof; project aliases or
        # path guesses are deliberately not accepted.
        return Source(agent, path, native_id, str(cwd_path), source_class, started_at, project, synthetic)
    except (OSError, RuntimeError, ValueError):
        return None


def discover_sources(config: dict[str, Any], *, modified_after: float = 0) -> list[Source]:
    by_session: dict[tuple[str, str], Source] = {}
    for agent, path, synthetic in iter_source_files(config):
        try:
            if modified_after and path.stat().st_mtime < modified_after:
                continue
        except OSError:
            continue
        source = resolve_source(config, agent, path, synthetic)
        if source is None:
            continue
        key = (agent, source.native_id)
        prior = by_session.get(key)
        if prior is None:
            by_session[key] = source
            continue
        try:
            prior_identity = (prior.path.stat().st_mtime, prior.path.stat().st_size)
            this_identity = (path.stat().st_mtime, path.stat().st_size)
        except OSError:
            continue
        if this_identity > prior_identity:
            by_session[key] = source
    return sorted(by_session.values(), key=lambda item: (item.agent, item.native_id))


def _source_session_key(agent: str, native_id: str) -> tuple[str, str, str]:
    native_hash = _hash(native_id)
    session_key = f"{agent}:{native_hash}"
    ov_session_id = f"dm05-{agent}-{native_hash}"
    return session_key, native_hash, ov_session_id


def _initial_cursor(path: Path, agent: str) -> tuple[int, str | None, list[str]]:
    size = path.stat().st_size
    fingerprints: list[str] = []
    parser = lambda obj: parse_safe_event(agent, obj)
    # Keep only sanitized hashes in durable cursor state. No transcript text is
    # copied into SQLite during EOF seeding.
    try:
        with path.open("rb") as handle:
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break
                try:
                    obj = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(obj, dict):
                    for message in parser(obj):
                        if message.get("dropped"):
                            continue
                        fingerprints.append(SESSION_MEMORY._message_fingerprint(message))
    except OSError:
        return 0, None, []
    return size, SESSION_MEMORY._cursor_prefix_hash(path, size), fingerprints[-SESSION_MEMORY.CURSOR_FINGERPRINT_WINDOW:]


def initialize_state(db: StateDB, config: dict[str, Any], sources: list[Source] | None = None) -> dict[str, Any]:
    initialized_at = float(db.meta("initialized_at") or 0)
    first_init = initialized_at <= 0
    if first_init:
        initialized_at = time.time()
        db.set_meta("initialized_at", str(initialized_at))
    sources = discover_sources(config) if sources is None else sources
    seeded = 0
    for source in sources:
        session_key, native_hash, ov_session_id = _source_session_key(source.agent, source.native_id)
        if db.get_session(session_key):
            continue
        try:
            cursor, prefix_hash, fingerprints = _initial_cursor(source.path, source.agent)
        except OSError:
            continue
        started_epoch = source.started_at.timestamp() if source.started_at else 0
        # A new file's mtime is not proof of a new session: older logs can be
        # copied or touched later. Start from byte zero only when source
        # metadata proves the session began after controller initialization.
        should_seed_eof = first_init or started_epoch <= 0 or started_epoch < initialized_at
        if not should_seed_eof:
            cursor, prefix_hash, fingerprints = 0, SESSION_MEMORY._cursor_prefix_hash(source.path, 0), []
        db.conn.execute(
            """INSERT OR IGNORE INTO source_sessions
               (session_key,agent,native_hash,source_hash,project_hash,cwd_hash,cursor,
                cursor_prefix_hash,cursor_fingerprints,ov_session_id,updated_epoch)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                session_key,
                source.agent,
                native_hash,
                _hash(str(source.path)),
                _hash(str(source.project)),
                _hash(source.cwd),
                cursor,
                prefix_hash,
                json.dumps(fingerprints),
                ov_session_id,
                time.time(),
            ),
        )
        db.conn.commit()
        seeded += 1
    return {"initialized": True, "seeded_sources": seeded, "first_init": first_init}


def _message_fingerprint(message: dict[str, Any], include_timestamp: bool = True) -> str:
    return SESSION_MEMORY._message_fingerprint(message, include_timestamp=include_timestamp)


def parse_safe_event(agent: str, obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Reuse the canonical sanitizer while dropping mixed attachment/tool turns."""
    if agent == "codex":
        payload = obj.get("payload") or {}
        if obj.get("type") != "response_item" or payload.get("type") != "message":
            return []
        role = payload.get("role")
        if role == "assistant" and payload.get("channel") == "commentary":
            return [{"dropped": "transient_progress"}]
        content = payload.get("content")
        allowed = {"input_text"} if role == "user" else {"output_text"}
    elif agent in {"claude", "claude_code"}:
        if obj.get("type") not in {"user", "assistant"} or obj.get("isSidechain") or obj.get("isMeta"):
            return []
        message = obj.get("message") or {}
        role = message.get("role")
        content = message.get("content")
        allowed = {"text"}
    elif agent == "workbuddy":
        if obj.get("type") != "message":
            return []
        role = obj.get("role")
        content = obj.get("content")
        allowed = {"input_text"} if role == "user" else {"output_text"}
    elif agent == "opencode":
        if obj.get("type") != "message":
            return []
        role = obj.get("role")
        content = obj.get("text")
        allowed = set()
    else:
        return []
    if role not in {"user", "assistant"}:
        return []
    text_for_markers=json.dumps(content,ensure_ascii=False)
    if '<external_codex_apps_open_page>' in text_for_markers:
        return [{"dropped":"environment_snapshot"}]
    if isinstance(content, list) and any(
        not isinstance(block, dict) or block.get("type") not in allowed for block in content
    ):
        return [{"dropped": "attachment_or_nontext"}]
    return BASE_PARSERS[agent](obj)


@contextlib.contextmanager
def safe_parser_for(agent: str) -> Iterable[None]:
    """Temporarily route cursor recovery through the guarded canonical parser."""
    original = SESSION_MEMORY.PARSERS[agent]
    SESSION_MEMORY.PARSERS[agent] = lambda obj: parse_safe_event(agent, obj)
    try:
        yield
    finally:
        SESSION_MEMORY.PARSERS[agent] = original


def _read_incremental_chunk(*args: Any, agent: str, **kwargs: Any) -> Any:
    with safe_parser_for(agent):
        return SESSION_MEMORY.read_incremental_chunk(*args, **kwargs)


def _safe_message_payload(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    payloads = []
    for row in rows:
        if row["content"] is None:
            raise RuntimeError("sanitized_spool_content_unavailable")
        payloads.append(
            {
                "role": row["role"],
                "content": row["content"],
                "created_at": row["created_at"],
                "source_message_ids": [str(row["fingerprint"])],
            }
        )
    return payloads


def _session_message_rows(db: StateDB, session_key: str, states: tuple[str, ...]) -> list[sqlite3.Row]:
    marks = ",".join("?" for _ in states)
    return db.conn.execute(
        f"SELECT * FROM sanitized_spool WHERE session_key=? AND delivery_state IN ({marks}) ORDER BY id",
        (session_key, *states),
    ).fetchall()


def _confirm_append(db: StateDB, session_key: str, pending: dict[str, Any]) -> None:
    conn = db.transaction()
    conn.execute(
        "UPDATE sanitized_spool SET delivery_state='appended' WHERE session_key=? AND source_key IN (SELECT value FROM json_each(?))",
        (session_key, json.dumps(pending.get("source_keys") or [])),
    )
    conn.execute(
        """UPDATE source_sessions SET cursor=?,cursor_prefix_hash=?,cursor_fingerprints=?,
           uncommitted_count=uncommitted_count+?,append_pending=NULL,append_retry_after=NULL,
           last_capture_at=?,last_error_code=NULL,updated_epoch=? WHERE session_key=?""",
        (
            int(pending["cursor_after"]),
            pending.get("prefix_hash_after"),
            json.dumps(pending.get("fingerprints_after") or []),
            int(pending["expected"]),
            now_iso(),
            time.time(),
            session_key,
        ),
    )
    conn.commit()


def _store_source_messages(
    db: StateDB,
    row: sqlite3.Row,
    source: Source,
    ov: OVHTTP,
    *,
    max_messages: int = MAX_MESSAGES_PER_BATCH,
) -> dict[str, Any]:
    pending_raw = row["append_pending"]
    if pending_raw:
        pending = json.loads(str(pending_raw))
        if pending.get("kind") == "retry":
            return _reconcile_retry_append(db, row, pending, ov)
        return _reconcile_source_append(db, row, source, pending, ov)
    try:
        messages, cursor_after, drops, available = _read_incremental_chunk(
            source.path,
            source.agent,
            int(row["cursor"]),
            max_messages=max_messages,
            cursor_fingerprints=json.loads(row["cursor_fingerprints"] or "[]"),
            cursor_prefix_hash=row["cursor_prefix_hash"],
            agent=source.agent,
        )
    except RuntimeError as exc:
        code = str(exc).split(":", 1)[0]
        db.conn.execute(
            "UPDATE source_sessions SET last_error_code=?,updated_epoch=? WHERE session_key=?",
            (code[:80], time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": code, "accepted": 0}
    if not messages:
        fp_out: list[str] = []
        # Re-read with the same parser to obtain the updated accepted-message
        # fingerprint tail. Dropped-only lines can advance the durable cursor.
        try:
            _read_incremental_chunk(
                source.path,
                source.agent,
                int(row["cursor"]),
                max_messages=0,
                cursor_fingerprints=json.loads(row["cursor_fingerprints"] or "[]"),
                cursor_prefix_hash=row["cursor_prefix_hash"],
                fingerprints_out=fp_out,
                agent=source.agent,
            )
        except RuntimeError:
            fp_out = json.loads(row["cursor_fingerprints"] or "[]")
        if cursor_after != int(row["cursor"]):
            db.conn.execute(
                "UPDATE source_sessions SET cursor=?,cursor_prefix_hash=?,cursor_fingerprints=?,updated_epoch=? WHERE session_key=?",
                (
                    cursor_after,
                    SESSION_MEMORY._cursor_prefix_hash(source.path, cursor_after),
                    json.dumps(fp_out),
                    time.time(),
                    row["session_key"],
                ),
            )
            db.conn.commit()
        return {"status": "scanned", "accepted": 0, "available": available, "dropped": drops}
    messages = messages[:max_messages]
    # Leave oversized tails at the source cursor for later batches rather than
    # overfill the local model's context with twenty long paragraphs at once.
    bounded=[];chars=0
    for message in messages:
        length=len(str(message.get("content") or ""))
        if bounded and chars+length>6000:break
        bounded.append(message);chars+=length
    messages=bounded
    fp_out: list[str] = []
    # This second local read is deterministic and obtains just the cursors' hash tail.
    try:
        _msgs, cursor_after, _drops, _available = _read_incremental_chunk(
            source.path,
            source.agent,
            int(row["cursor"]),
            max_messages=len(messages),
            cursor_fingerprints=json.loads(row["cursor_fingerprints"] or "[]"),
            cursor_prefix_hash=row["cursor_prefix_hash"],
            fingerprints_out=fp_out,
            agent=source.agent,
        )
    except RuntimeError as exc:
        return {"status": "unresolved", "reason": str(exc).split(":", 1)[0], "accepted": 0}
    prefix_hash_after = SESSION_MEMORY._cursor_prefix_hash(source.path, cursor_after)
    batch_id = _hash(
        f"{row['session_key']}:{row['cursor']}:{cursor_after}:" + ":".join(_message_fingerprint(m) for m in messages)
    )
    source_keys = [f"{batch_id}:{index}" for index in range(len(messages))]
    conn = db.transaction()
    for index, message in enumerate(messages):
        sanitized, reason = SESSION_MEMORY.sanitize_text(str(message.get("content") or ""))
        if message.get("role") not in {"user", "assistant"} or not sanitized:
            conn.rollback()
            return {"status": "unresolved", "reason": f"sanitize_{reason}", "accepted": 0}
        fingerprint = _message_fingerprint(
            {"role": message["role"], "content": sanitized, "created_at": message.get("created_at")}
        )
        conn.execute(
            """INSERT OR IGNORE INTO sanitized_spool
               (session_key,source_key,role,content,created_at,fingerprint,delivery_state,created_epoch)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                row["session_key"],
                source_keys[index],
                message["role"],
                sanitized,
                message.get("created_at"),
                fingerprint,
                "append_pending",
                time.time(),
            ),
        )
    pending = {
        "kind": "source",
        "batch_id": batch_id,
        "source_keys": source_keys,
        "baseline": int(row["uncommitted_count"]),
        "expected": len(messages),
        "cursor_after": cursor_after,
        "prefix_hash_after": prefix_hash_after,
        "fingerprints_after": fp_out,
        "retry_after": 0,
    }
    conn.execute(
        "UPDATE source_sessions SET append_pending=?,append_retry_after=?,updated_epoch=? WHERE session_key=?",
        (json.dumps(pending), 0, time.time(), row["session_key"]),
    )
    conn.commit()
    return _reconcile_source_append(db, db.get_session(str(row["session_key"])), source, pending, ov)


def _reconcile_source_append(
    db: StateDB, row: sqlite3.Row, source: Source | None, pending: dict[str, Any], ov: OVHTTP
) -> dict[str, Any]:
    session_id = str(row["ov_session_id"])
    try:
        ov.ensure_session(session_id)
        current = ov.get_session(session_id)
        if current is None:
            raise RuntimeError("session_readback_missing")
        count = ov.active_message_count(current)
    except Exception as exc:
        db.conn.execute(
            "UPDATE source_sessions SET last_error_code=?,append_retry_after=?,updated_epoch=? WHERE session_key=?",
            (_safe_error(exc), time.time() + MIN_COMMIT_INTERVAL_SECONDS, time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "deferred", "reason": _safe_error(exc), "accepted": 0}
    baseline = int(pending["baseline"])
    expected = int(pending["expected"])
    if count == baseline + expected:
        _confirm_append(db, str(row["session_key"]), pending)
        return {"status": "captured", "accepted": expected, "reconciled": True}
    if count != baseline:
        db.conn.execute(
            "UPDATE source_sessions SET last_error_code='append_count_mismatch',updated_epoch=? WHERE session_key=?",
            (time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": "append_count_mismatch", "accepted": 0}
    retry_after = float(row["append_retry_after"] or pending.get("retry_after") or 0)
    if retry_after > time.time():
        return {"status": "pending", "reason": "append_backoff", "accepted": 0}
    spool = _session_message_rows(db, str(row["session_key"]), ("append_pending",))
    source_keys = set(str(item) for item in pending.get("source_keys") or [])
    spool = [entry for entry in spool if str(entry["source_key"]) in source_keys]
    if len(spool) != expected:
        return {"status": "unresolved", "reason": "spool_batch_mismatch", "accepted": 0}
    try:
        ov.append_batch(session_id, _safe_message_payload(spool))
        readback = ov.get_session(session_id)
        if readback is None or ov.active_message_count(readback) != baseline + expected:
            raise RuntimeError("append_readback_count_mismatch")
        _confirm_append(db, str(row["session_key"]), pending)
        return {"status": "captured", "accepted": expected, "reconciled": False}
    except Exception as exc:
        # POST is never retried in this call. Exact count readback on the next
        # pass decides landed versus safe-to-retry.
        db.conn.execute(
            "UPDATE source_sessions SET last_error_code=?,append_retry_after=?,updated_epoch=? WHERE session_key=?",
            (_safe_error(exc), time.time() + MIN_COMMIT_INTERVAL_SECONDS, time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "pending", "reason": _safe_error(exc), "accepted": 0}


def _reconcile_retry_append(
    db: StateDB, row: sqlite3.Row, pending: dict[str, Any], ov: OVHTTP
) -> dict[str, Any]:
    target_session_id = str(pending["target_session_id"])
    try:
        ov.ensure_session(target_session_id)
        current = ov.get_session(target_session_id)
        if current is None:
            raise RuntimeError("retry_session_readback_missing")
        count = ov.active_message_count(current)
    except Exception as exc:
        return {"status": "pending", "reason": _safe_error(exc), "accepted": 0}
    baseline = int(pending["baseline"])
    expected = int(pending["expected"])
    if count == baseline + expected:
        _confirm_retry_append(db, str(row["session_key"]), pending)
        return {"status": "retry_prepared", "accepted": expected, "reconciled": True}
    if count != baseline:
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code='retry_append_count_mismatch',updated_epoch=? WHERE session_key=?",
            (time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": "retry_append_count_mismatch", "accepted": 0}
    spool = _session_message_rows(db, str(row["session_key"]), ("retry_pending",))
    source_keys = set(str(item) for item in pending.get("source_keys") or [])
    spool = [entry for entry in spool if str(entry["source_key"]) in source_keys]
    if len(spool) != expected:
        return {"status": "unresolved", "reason": "retry_spool_mismatch", "accepted": 0}
    try:
        ov.append_batch(target_session_id, _safe_message_payload(spool))
        readback = ov.get_session(target_session_id)
        if readback is None or ov.active_message_count(readback) != baseline + expected:
            raise RuntimeError("retry_append_readback_mismatch")
        _confirm_retry_append(db, str(row["session_key"]), pending)
        return {"status": "retry_prepared", "accepted": expected, "reconciled": False}
    except Exception as exc:
        db.conn.execute(
            "UPDATE source_sessions SET last_error_code=?,append_retry_after=?,updated_epoch=? WHERE session_key=?",
            (_safe_error(exc), time.time() + MIN_COMMIT_INTERVAL_SECONDS, time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "pending", "reason": _safe_error(exc), "accepted": 0}


def _confirm_retry_append(db: StateDB, session_key: str, pending: dict[str, Any]) -> None:
    conn = db.transaction()
    conn.execute(
        "UPDATE sanitized_spool SET delivery_state='appended',archive_uri=NULL WHERE session_key=? AND source_key IN (SELECT value FROM json_each(?))",
        (session_key, json.dumps(pending.get("source_keys") or [])),
    )
    conn.execute(
        """UPDATE source_sessions SET ov_session_id=?,uncommitted_count=?,append_pending=NULL,
           append_retry_after=NULL,commit_state='idle',task_id=NULL,task_status=NULL,
           cancel_requested=0,last_error_code=NULL,updated_epoch=? WHERE session_key=?""",
        (
            pending["target_session_id"],
            int(pending["expected"]),
            time.time(),
            session_key,
        ),
    )
    conn.commit()


def _release_terminal_batches(db: StateDB) -> None:
    for row in db.session_rows():
        if row["commit_state"] not in {"failed", "cancelled"}:
            continue
        user_count = db.conn.execute(
            "SELECT COUNT(*) FROM sanitized_spool WHERE session_key=? AND role='user' AND delivery_state='archive_pending' AND archive_uri=?",
            (row["session_key"], row["archive_uri"]),
        ).fetchone()[0]
        if user_count and int(row["commit_attempts"] or 0) < MAX_AUTOMATIC_ATTEMPTS:
            continue
        # Keep the failed batch independently; its state must not block new turns.
        if row["task_id"]:
            db.conn.execute("INSERT OR IGNORE INTO task_outcomes VALUES(?,?,?,?,?,?)",
                            (row["task_id"],row["session_key"],row["task_status"],row["archive_uri"],row["last_error_code"],time.time()))
        db.conn.execute(
            "UPDATE sanitized_spool SET delivery_state='retained_failed' WHERE session_key=? AND delivery_state='archive_pending' AND archive_uri=?",
            (row["session_key"],row["archive_uri"]),
        )
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='idle',task_id=NULL,task_status=NULL,archive_uri=NULL,"
            "retry_after=NULL,commit_attempts=0,cancel_requested=0 WHERE session_key=?",
            (row["session_key"],),
        )
        db.conn.commit()


REPLAY_ACTIVE = ("submitted",)


def _active_replay(db: StateDB) -> sqlite3.Row | None:
    return db.conn.execute(
        "SELECT * FROM replay_batches WHERE status IN ('submitted') ORDER BY id LIMIT 1"
    ).fetchone()


def _finish_replay(db: StateDB, batch: sqlite3.Row, task: dict[str, Any]) -> dict[str, Any]:
    status = str(task.get("status") or "")
    ids = json.loads(batch["spool_ids"])
    marks = ",".join("?" * len(ids))
    error = str(task.get("error") or "")
    if status == "completed":
        result = task.get("result") if isinstance(task.get("result"), dict) else {}
        db.conn.execute(
            f"UPDATE sanitized_spool SET delivery_state='completed',content=NULL,archive_uri=? WHERE id IN ({marks})",
            (result.get("archive_uri"), *ids),
        )
        outcome = "completed"
    elif status == "failed" and QUOTA_ERROR_RE.search(error):
        # Not the batch's fault: return rows to the backlog and pause remote commits.
        db.conn.execute(f"UPDATE sanitized_spool SET delivery_state='retained_failed' WHERE id IN ({marks})", ids)
        db.set_meta("vlm_blocked_until", str(time.time() + QUOTA_BACKOFF_SECONDS))
        db.set_meta("vlm_last_quota_error", error[:200])
        outcome = "requeued_quota"
    else:
        # Upstream treats failed archives as terminal; keep content, do not retry again.
        db.conn.execute(f"UPDATE sanitized_spool SET delivery_state='replay_failed' WHERE id IN ({marks})", ids)
        outcome = f"replay_{status or 'unknown'}"
    db.conn.execute(
        "UPDATE replay_batches SET status=?,error=?,updated_epoch=? WHERE id=?",
        (outcome, error[:200] or None, time.time(), batch["id"]),
    )
    if batch["task_id"]:
        db.conn.execute("INSERT OR IGNORE INTO task_outcomes VALUES(?,?,?,?,?,?)",
                        (batch["task_id"], batch["session_key"], outcome, None, error[:200] or None, time.time()))
    db.conn.commit()
    return {"status": outcome, "replay_batch": batch["id"], "task_id": batch["task_id"]}


def _poll_replay(db: StateDB, batch: sqlite3.Row, ov: "OVHTTP", deadline: float) -> dict[str, Any]:
    while True:
        task = ov.get_task(str(batch["task_id"]))
        if task.get("status") in TERMINAL_TASK_STATUSES:
            return _finish_replay(db, batch, task)
        if time.monotonic() + JOB_POLL_SECONDS >= deadline:
            return {"status": "running", "replay_batch": batch["id"], "task_id": batch["task_id"]}
        time.sleep(JOB_POLL_SECONDS)


def _next_replay_rows(db: StateDB) -> list[sqlite3.Row]:
    """Oldest retained batch-sized chunk from one session that contains a user message."""
    while True:
        first = db.conn.execute(
            "SELECT session_key FROM sanitized_spool WHERE delivery_state='retained_failed' AND content IS NOT NULL ORDER BY id LIMIT 1"
        ).fetchone()
        if first is None:
            return []
        rows = db.conn.execute(
            "SELECT * FROM sanitized_spool WHERE session_key=? AND delivery_state='retained_failed' AND content IS NOT NULL ORDER BY id LIMIT ?",
            (first["session_key"], MAX_NEW_SESSION_MESSAGES),
        ).fetchall()
        if any(row["role"] == "user" for row in rows):
            return rows
        # Assistant-only chunks carry no user facts to extract; park them.
        db.conn.execute(
            f"UPDATE sanitized_spool SET delivery_state='replay_skipped' WHERE id IN ({','.join('?' * len(rows))})",
            [row["id"] for row in rows],
        )
        db.conn.commit()


def _submit_replay(db: StateDB, ov: "OVHTTP", deadline: float) -> dict[str, Any]:
    rows = _next_replay_rows(db)
    if not rows:
        return {"status": "idle"}
    session = db.get_session(str(rows[0]["session_key"]))
    ids = [row["id"] for row in rows]
    now = time.time()
    cursor = db.conn.execute(
        "INSERT INTO replay_batches(session_key,ov_session_id,spool_ids,status,created_epoch,updated_epoch) VALUES(?,?,?,?,?,?)",
        (rows[0]["session_key"], "", json.dumps(ids), "preparing", now, now),
    )
    batch_id = cursor.lastrowid
    sid = f"{session['ov_session_id'] if session else 'dm05-replay'}-replay{batch_id}"
    db.conn.execute("UPDATE replay_batches SET ov_session_id=? WHERE id=?", (sid, batch_id))
    db.conn.execute(f"UPDATE sanitized_spool SET delivery_state='replay_pending' WHERE id IN ({','.join('?' * len(ids))})", ids)
    db.conn.commit()
    try:
        ov.ensure_session(sid)
        ov.append_batch(sid, _safe_message_payload(rows))
        count = ov.active_message_count(ov.ensure_session(sid))
        if count != len(rows):
            raise RuntimeError("replay_append_count_mismatch")
        response = ov.submit_commit(sid)
        task_id = str(response.get("task_id") or "")
        if not task_id:
            raise RuntimeError("replay_task_id_missing")
    except Exception as exc:
        db.conn.execute(f"UPDATE sanitized_spool SET delivery_state='retained_failed' WHERE id IN ({','.join('?' * len(ids))})", ids)
        db.conn.execute("UPDATE replay_batches SET status='prepare_failed',error=?,updated_epoch=? WHERE id=?",
                        (_safe_error(exc), time.time(), batch_id))
        db.conn.commit()
        return {"status": "deferred", "reason": "replay_prepare_failed", "error": _safe_error(exc)}
    db.conn.execute("UPDATE replay_batches SET status='submitted',task_id=?,updated_epoch=? WHERE id=?",
                    (task_id, time.time(), batch_id))
    db.conn.commit()
    db.set_meta("last_commit_submitted_epoch", str(time.time()))
    count_commit(db)
    batch = db.conn.execute("SELECT * FROM replay_batches WHERE id=?", (batch_id,)).fetchone()
    return _poll_replay(db, batch, ov, min(deadline, time.monotonic() + JOB_DEADLINE_SECONDS))


def _release_stuck_sessions(db: StateDB, now: float | None = None) -> int:
    """Retain batches of sessions stuck in STUCK_STATES past STUCK_RELEASE_SECONDS."""
    now = time.time() if now is None else now
    released = 0
    for row in db.session_rows():
        if row["commit_state"] not in STUCK_STATES:
            continue
        if now - float(row["updated_epoch"] or now) < STUCK_RELEASE_SECONDS:
            continue
        if row["task_id"]:
            db.conn.execute("INSERT OR IGNORE INTO task_outcomes VALUES(?,?,?,?,?,?)",
                            (row["task_id"], row["session_key"], row["task_status"] or row["commit_state"],
                             row["archive_uri"], row["last_error_code"], now))
        db.conn.execute(
            "UPDATE sanitized_spool SET delivery_state='retained_failed' WHERE session_key=? "
            "AND delivery_state IN ('archive_pending','retry_pending','append_pending')",
            (row["session_key"],),
        )
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='idle',task_id=NULL,task_status=NULL,archive_uri=NULL,"
            "append_pending=NULL,append_retry_after=NULL,retry_after=NULL,commit_attempts=0,cancel_requested=0,"
            "last_error_code=?,updated_epoch=? WHERE session_key=?",
            (f"stuck_released:{row['last_error_code'] or row['commit_state']}", now, row["session_key"]),
        )
        db.conn.commit()
        released += 1
    return released


def _source_chunks(db: StateDB, config: dict[str, Any], ov: OVHTTP, deadline: float) -> dict[str, Any]:
    counts = {"captured": 0, "pending": 0, "unresolved": 0, "skipped": 0}
    _release_terminal_batches(db)
    _release_stuck_sessions(db)
    sources = discover_sources(config, modified_after=float(db.meta("initialized_at") or 0))
    initialize_state(db, config, sources)
    for source in sources:
        if time.monotonic() >= deadline:
            break
        session_key, _native_hash, _sid = _source_session_key(source.agent, source.native_id)
        row = db.get_session(session_key)
        if row is None:
            counts["skipped"] += 1
            continue
        pending_count = int(row["uncommitted_count"])
        if row["task_status"] in ACTIVE_TASK_STATUSES:
            counts["skipped"] += 1
            continue
        if row["commit_state"] in {"failed", "cancelled"}:
            counts["skipped"] += 1
            continue
        room = MAX_NEW_SESSION_MESSAGES - pending_count
        if room <= 0:
            counts["pending"] += 1
            continue
        result = _store_source_messages(db, row, source, ov, max_messages=min(room, MAX_MESSAGES_PER_BATCH))
        if result["status"] == "captured":
            counts["captured"] += int(result.get("accepted") or 0)
        elif result["status"] in {"pending", "deferred"}:
            counts["pending"] += 1
        elif result["status"] == "unresolved":
            counts["unresolved"] += 1
        else:
            counts["skipped"] += 1
    return counts


def _read_task_created_at(task: dict[str, Any]) -> float:
    value = task.get("created_at")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _reconcile_commit_submission(db: StateDB, row: sqlite3.Row, ov: OVHTTP) -> dict[str, Any]:
    state = str(row["commit_state"])
    if state != "submit_pending":
        return {"status": state}
    try:
        tasks = ov.list_session_tasks(str(row["ov_session_id"]))
    except Exception as exc:
        return {"status": "pending", "reason": _safe_error(exc)}
    started = float(row["task_started_epoch"] or 0)
    matches = [
        task
        for task in tasks
        if task.get("task_type") == "session_commit"
        and _read_task_created_at(task) >= max(0, started - 5)
    ]
    if len(matches) == 1 and matches[0].get("task_id"):
        task = matches[0]
        db.conn.execute(
            "UPDATE source_sessions SET task_id=?,task_status=?,commit_state='running',updated_epoch=? WHERE session_key=?",
            (str(task["task_id"]), str(task.get("status") or "pending"), time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "running", "task_id": str(task["task_id"]), "reconciled": True}
    if len(matches) > 1:
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code='commit_task_ambiguous',updated_epoch=? WHERE session_key=?",
            (time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": "commit_task_ambiguous"}
    try:
        current = ov.get_session(str(row["ov_session_id"]))
        current_count = ov.active_message_count(current or {})
    except Exception:
        current_count = -1
    if current_count == int(row["uncommitted_count"]):
        return {"status": "not_submitted", "safe_to_submit": True}
    db.conn.execute(
        "UPDATE source_sessions SET commit_state='unresolved',last_error_code='commit_submission_ambiguous',updated_epoch=? WHERE session_key=?",
        (time.time(), row["session_key"]),
    )
    db.conn.commit()
    return {"status": "unresolved", "reason": "commit_submission_ambiguous"}


def _complete_task(db: StateDB, row: sqlite3.Row, task: dict[str, Any], status: str) -> None:
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    db.conn.execute("INSERT OR IGNORE INTO task_outcomes VALUES(?,?,?,?,?,?)",
                    (row["task_id"],row["session_key"],status,result.get("archive_uri") or row["archive_uri"],None if status=='completed' else 'commit_'+status,time.time()))
    db.conn.commit()
    if status == "completed":
        extracted = result.get("memories_extracted") or result.get("memory_count") or 0
        extract_count = sum(int(x) for x in extracted.values()) if isinstance(extracted,dict) else int(extracted)
        archive_uri = str(result.get("archive_uri") or row["archive_uri"] or "")
        conn = db.transaction()
        conn.execute(
            "UPDATE sanitized_spool SET delivery_state='completed',content=NULL,archive_uri=? WHERE session_key=? AND delivery_state='archive_pending'",
            (archive_uri or None, row["session_key"]),
        )
        conn.execute(
            """UPDATE source_sessions SET task_status='completed',commit_state='completed',
               last_extract_at=?,last_extract_count=?,last_error_code=NULL,retry_after=NULL,
               commit_attempts=0,cancel_requested=0,updated_epoch=? WHERE session_key=?""",
            (
                now_iso(),
                extract_count,
                time.time(),
                row["session_key"],
            ),
        )
        conn.commit()
        generation=db.state_dir.parent/'recall-generation.json'
        temporary=generation.with_suffix('.tmp')
        temporary.write_text(json.dumps({'updated_at':now_iso(),'task_id':task.get('task_id')}))
        temporary.chmod(0o600);temporary.replace(generation)
    else:
        archive_uri = str(result.get("archive_uri") or row["archive_uri"] or "")
        attempts = int(row["commit_attempts"] or 0)
        if status == "failed" and QUOTA_ERROR_RE.search(str(task.get("error") or "")):
            # Quota/rate failures are not the batch's fault: refund the attempt
            # and pause all remote commits until the backoff expires.
            attempts = max(0, attempts - 1)
            db.conn.execute("UPDATE source_sessions SET commit_attempts=? WHERE session_key=?", (attempts, row["session_key"]))
            db.set_meta("vlm_blocked_until", str(time.time() + QUOTA_BACKOFF_SECONDS))
            db.set_meta("vlm_last_quota_error", str(task.get("error"))[:200])
        conn = db.transaction()
        conn.execute(
            "UPDATE sanitized_spool SET delivery_state='archive_pending',archive_uri=? WHERE session_key=? AND delivery_state IN ('appended','archive_pending')",
            (archive_uri or None, row["session_key"]),
        )
        conn.execute(
            """UPDATE source_sessions SET task_status=?,commit_state=?,archive_uri=?,retry_after=?,
               last_error_code=?,cancel_requested=0,updated_epoch=? WHERE session_key=?""",
            (
                status,
                status,
                archive_uri or row["archive_uri"],
                time.time() + RETRY_BACKOFF_SECONDS if attempts < MAX_AUTOMATIC_ATTEMPTS else None,
                f"commit_{status}",
                time.time(),
                row["session_key"],
            ),
        )
        conn.commit()


def _poll_task(
    db: StateDB,
    row: sqlite3.Row,
    ov: OVHTTP,
    config: dict[str, Any],
    power_reader: Callable[[], PowerStatus],
    *,
    wait_seconds: int = JOB_DEADLINE_SECONDS,
    allow_commit: bool = False,
) -> dict[str, Any]:
    task_id = str(row["task_id"] or "")
    if not task_id:
        return {"status": "unresolved", "reason": "task_id_missing"}
    # Observation windows may end before the native job's own deadline.
    # Ending a poll window must not cancel a still-budgeted native job.
    deadline = time.monotonic() + max(0.01, wait_seconds)
    task_deadline_epoch = float(row["task_deadline_epoch"] or (time.time() + JOB_DEADLINE_SECONDS))
    cancel_requested = bool(row["cancel_requested"])
    while True:
        try:
            task = ov.get_task(task_id)
        except Exception as exc:
            db.conn.execute(
                "UPDATE source_sessions SET last_error_code=?,updated_epoch=? WHERE session_key=?",
                (_safe_error(exc), time.time(), row["session_key"]),
            )
            db.conn.commit()
            return {"status": "running", "task_id": task_id, "reason": _safe_error(exc)}
        status = str(task.get("status") or task.get("state") or "").lower()
        if status in TERMINAL_TASK_STATUSES:
            if status=='completed' and hasattr(ov,'verify_completed_commit'):
                try:ov.verify_completed_commit(task,row)
                except Exception as exc:
                    db.conn.execute("UPDATE source_sessions SET commit_state='unresolved',last_error_code=?,updated_epoch=? WHERE session_key=?",(_safe_error(exc),time.time(),row['session_key']))
                    db.conn.commit()
                    return {'status':'unresolved','task_id':task_id,'reason':'completion_readback_failed'}
            _complete_task(db, row, task, status)
            return {"status": status, "task_id": task_id}
        if status not in ACTIVE_TASK_STATUSES:
            db.conn.execute(
                "UPDATE source_sessions SET task_status='unknown',commit_state='unresolved',last_error_code='task_status_unknown',updated_epoch=? WHERE session_key=?",
                (time.time(), row["session_key"]),
            )
            db.conn.commit()
            return {"status": "unresolved", "task_id": task_id, "reason": "task_status_unknown"}
        power = power_reader()
        eligible, _reasons = commit_gate(config, power, allow_commit)
        timed_out = time.time() >= task_deadline_epoch
        if (not eligible or timed_out) and not cancel_requested:
            try:
                ov.cancel_task(task_id)
            except Exception as exc:
                db.conn.execute(
                    "UPDATE source_sessions SET last_error_code=?,cancel_requested=1,task_status=?,updated_epoch=? WHERE session_key=?",
                    (_safe_error(exc), status, time.time(), row["session_key"]),
                )
            else:
                db.conn.execute(
                    "UPDATE source_sessions SET cancel_requested=1,task_status='cancelling',updated_epoch=? WHERE session_key=?",
                    (time.time(), row["session_key"]),
                )
            db.conn.commit()
            cancel_requested = True
        db.conn.execute(
            "UPDATE source_sessions SET task_status=?,updated_epoch=? WHERE session_key=?",
            (status, time.time(), row["session_key"]),
        )
        db.conn.commit()
        if time.monotonic() >= deadline:
            return {"status": "running", "task_id": task_id, "deadline": True}
        time.sleep(min(JOB_POLL_SECONDS, max(0.0, deadline - time.monotonic())))


def _submit_one_commit(
    db: StateDB,
    ov: OVHTTP,
    config: dict[str, Any],
    power_reader: Callable[[], PowerStatus],
    allow_commit: bool,
    deadline: float,
) -> dict[str, Any]:
    if native_semantic_busy(config):
        return {"status":"deferred","reason":"native_material_task_in_flight"}
    # A dev-mode request is ROOT and cannot cancel tasks in stock OV0.5.
    # Production uses loopback trusted USER identity, never this unsafe path.
    if getattr(ov, "auth_mode", None) == "dev":
        return {"status":"deferred","reason":"dev_identity_cannot_cancel_tasks"}
    # Never launch another task while a prior accepted/running task is unresolved.
    replay = _active_replay(db)
    if replay is not None:
        return _poll_replay(db, replay, ov, deadline)
    remaining_poll = max(1, min(JOB_DEADLINE_SECONDS, int(max(0.0, deadline - time.monotonic()))))
    for row in db.session_rows():
        if row["commit_state"] == "submit_pending":
            reconciled = _reconcile_commit_submission(db, row, ov)
            if reconciled.get("status") == "running":
                active_row = db.get_session(str(row["session_key"]))
                return _poll_task(
                    db, active_row, ov, config, power_reader,
                    wait_seconds=remaining_poll, allow_commit=allow_commit,
                )
            if reconciled.get("status") == "unresolved":
                return reconciled
        if row["task_status"] in ACTIVE_TASK_STATUSES or row["commit_state"] == "running":
            return _poll_task(
                db, row, ov, config, power_reader,
                wait_seconds=remaining_poll, allow_commit=allow_commit,
            )
    if time.monotonic() >= deadline:
        return {"status": "deferred", "reason": "continuous_budget_exhausted"}
    if deadline-time.monotonic() < JOB_DEADLINE_SECONDS+30:
        return {"status":"deferred","reason":"insufficient_task_budget"}
    power = power_reader()
    eligible, reasons = commit_gate(config, power, allow_commit)
    if not eligible:
        return {"status": "deferred", "reason": "power_or_mode_gate", "gate_reasons": reasons}
    last_commit = float(db.meta("last_commit_submitted_epoch") or 0)
    if time.time() - last_commit < MIN_COMMIT_INTERVAL_SECONDS:
        return {"status": "deferred", "reason": "minimum_commit_interval"}
    quota = quota_gate(db, config)
    if quota:
        return {"status": "deferred", "reason": quota}
    candidates = [
        row
        for row in db.session_rows()
        if int(row["uncommitted_count"] or 0) > 0
        and int(row["uncommitted_count"] or 0) <= MAX_PENDING_PER_SESSION
        and row["commit_state"] in {"idle", "completed"}
        and not row["append_pending"]
        and db.conn.execute("SELECT COUNT(*) FROM sanitized_spool WHERE session_key=? AND role='user' AND delivery_state='appended'",(row['session_key'],)).fetchone()[0]>0
    ]
    retry_candidates = [
        row
        for row in db.session_rows()
        if row["commit_state"] in {"failed", "cancelled"}
        and row["archive_uri"]
        and int(row["commit_attempts"] or 0) < MAX_AUTOMATIC_ATTEMPTS
        and float(row["retry_after"] or 0) <= time.time()
        and db.conn.execute("SELECT COUNT(*) FROM sanitized_spool WHERE session_key=? AND role='user' AND delivery_state='archive_pending'",(row['session_key'],)).fetchone()[0]>0
    ]
    if retry_candidates:
        retried = _prepare_retry(db, retry_candidates[0], ov)
        if retried.get("status") != "retry_prepared":
            return retried
        candidates = [db.get_session(str(retry_candidates[0]["session_key"]))]
    if not candidates:
        # New conversations always go first; replay the retained backlog only when idle.
        if config.get("vlm_remote") and config.get("replay_retained"):
            return _submit_replay(db, ov, deadline)
        return {"status": "idle"}
    row = candidates[0]
    try:
        current = ov.ensure_session(str(row["ov_session_id"]))
        count = ov.active_message_count(current)
    except Exception as exc:
        db.conn.execute(
            "UPDATE source_sessions SET last_error_code=?,updated_epoch=? WHERE session_key=?",
            (_safe_error(exc), time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "deferred", "reason": _safe_error(exc)}
    if count != int(row["uncommitted_count"]):
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code='precommit_count_mismatch',updated_epoch=? WHERE session_key=?",
            (time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": "precommit_count_mismatch"}
    spool = _session_message_rows(db, str(row["session_key"]), ("appended",))
    if len(spool) != count or count <= 0 or count > MAX_PENDING_PER_SESSION:
        return {"status": "unresolved", "reason": "precommit_spool_mismatch"}
    commit_fingerprints = [str(item["fingerprint"]) for item in spool]
    task_started = time.time()
    conn = db.transaction()
    conn.execute(
        "UPDATE source_sessions SET commit_state='submit_pending',task_status='submitting',task_id=NULL,task_started_epoch=?,task_deadline_epoch=?,archive_uri=NULL,commit_attempts=commit_attempts+1,updated_epoch=? WHERE session_key=?",
        (task_started, task_started + JOB_DEADLINE_SECONDS, time.time(), row["session_key"]),
    )
    conn.commit()
    db.set_meta("last_commit_submitted_epoch", str(task_started))
    count_commit(db)
    try:
        response = ov.submit_commit(str(row["ov_session_id"]))
    except Exception as exc:
        # Do not retry a mutating POST here. Reconcile by task id/resource and
        # session count on a later loop.
        db.conn.execute(
            "UPDATE source_sessions SET last_error_code=?,commit_state='submit_pending',updated_epoch=? WHERE session_key=?",
            (_safe_error(exc), time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "submit_pending", "reason": _safe_error(exc)}
    status = str(response.get("status") or "").lower()
    task_id = str(response.get("task_id") or "")
    archive_uri = str(response.get("archive_uri") or "")
    if status != "accepted" or not task_id or not archive_uri:
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code='commit_not_accepted',updated_epoch=? WHERE session_key=?",
            (time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": "commit_not_accepted"}
    try:
        readback = ov.get_session(str(row["ov_session_id"]))
        if readback is None or ov.active_message_count(readback) != 0:
            raise RuntimeError("commit_phase1_readback_mismatch")
    except Exception as exc:
        # The task is already accepted. Preserve task identity and archive ref;
        # poll it instead of risking a second commit.
        db.conn.execute(
            "UPDATE source_sessions SET task_id=?,task_status='accepted',archive_uri=?,commit_state='running',uncommitted_count=0,last_error_code=?,updated_epoch=? WHERE session_key=?",
            (task_id, archive_uri, _safe_error(exc), time.time(), row["session_key"]),
        )
    else:
        db.conn.execute(
            "UPDATE source_sessions SET task_id=?,task_status='accepted',archive_uri=?,commit_state='running',uncommitted_count=0,last_commit_at=?,last_error_code=NULL,updated_epoch=? WHERE session_key=?",
            (task_id, archive_uri, now_iso(), time.time(), row["session_key"]),
        )
    db.conn.execute(
        "UPDATE sanitized_spool SET delivery_state='archive_pending',archive_uri=? WHERE session_key=? AND fingerprint IN (SELECT value FROM json_each(?)) AND delivery_state='appended'",
        (archive_uri, row["session_key"], json.dumps(commit_fingerprints)),
    )
    db.conn.commit()
    active_row = db.get_session(str(row["session_key"]))
    polled = _poll_task(
        db,
        active_row,
        ov,
        config,
        power_reader,
        wait_seconds=max(1, min(JOB_DEADLINE_SECONDS, int(deadline - time.monotonic()))),
        allow_commit=allow_commit,
    )
    return {"status": "submitted", "task_id": task_id, "archive_uri": archive_uri, "task": polled}


def _prepare_retry(db: StateDB, row: sqlite3.Row, ov: OVHTTP) -> dict[str, Any]:
    if int(row["commit_attempts"] or 0) >= MAX_AUTOMATIC_ATTEMPTS:
        return {"status": "unresolved", "reason": "automatic_attempt_limit"}
    archive_uri = str(row["archive_uri"] or "")
    if not archive_uri:
        return {"status": "unresolved", "reason": "retry_archive_missing"}
    spool = _session_message_rows(db, str(row["session_key"]), ("archive_pending",))
    if not spool or len(spool) > MAX_PENDING_PER_SESSION:
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code='retry_spool_size_ambiguous',updated_epoch=? WHERE session_key=?",
            (time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": "retry_spool_size_ambiguous"}
    try:
        archive_messages = ov.read_archive_messages(archive_uri)
    except Exception as exc:
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code=?,updated_epoch=? WHERE session_key=?",
            (_safe_error(exc), time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": _safe_error(exc)}
    archive_fingerprints = [
        _message_fingerprint(item, include_timestamp=False) for item in archive_messages
    ]
    spool_fingerprints = [
        _message_fingerprint(
            {"role": item["role"], "content": item["content"] or ""},
            include_timestamp=False,
        )
        for item in spool
    ]
    if archive_fingerprints != spool_fingerprints:
        db.conn.execute(
            "UPDATE source_sessions SET commit_state='unresolved',last_error_code='retry_archive_mismatch',updated_epoch=? WHERE session_key=?",
            (time.time(), row["session_key"]),
        )
        db.conn.commit()
        return {"status": "unresolved", "reason": "retry_archive_mismatch"}
    attempt = int(row["commit_attempts"] or 0)
    target_session_id = f"{row['ov_session_id']}-r{attempt}"
    session_key = str(row["session_key"])
    source_keys: list[str] = []
    conn = db.transaction()
    for index, message in enumerate(archive_messages):
        source_key = f"retry{attempt}:{archive_uri.rsplit('/', 1)[-1]}:{index}"
        source_keys.append(source_key)
        fingerprint = _message_fingerprint(
            {"role": message["role"], "content": message["content"], "created_at": message.get("created_at")}
        )
        conn.execute(
            """INSERT OR IGNORE INTO sanitized_spool
               (session_key,source_key,role,content,created_at,fingerprint,delivery_state,archive_uri,created_epoch)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                session_key,
                source_key,
                message["role"],
                message["content"],
                message.get("created_at"),
                fingerprint,
                "retry_pending",
                archive_uri,
                time.time(),
            ),
        )
    pending = {
        "kind": "retry",
        "target_session_id": target_session_id,
        "baseline": 0,
        "expected": len(archive_messages),
        "source_keys": source_keys,
    }
    conn.execute(
        "UPDATE source_sessions SET append_pending=?,append_retry_after=0,commit_state='retry_preparing',updated_epoch=? WHERE session_key=?",
        (json.dumps(pending), time.time(), session_key),
    )
    conn.commit()
    # _reconcile_retry_append creates and policy-checks the distinct dm05 retry
    # session before the bounded <=100-message write.
    result = _reconcile_retry_append(db, db.get_session(session_key), pending, ov)
    return result


def native_semantic_busy(config: dict[str, Any]) -> bool:
    path=Path(config["state_dir"]).parent/'materials-semantic-state.json'
    if not path.exists():return False
    try:
        state=json.loads(path.read_text())
        return any(item.get('status') in {'submit_pending','accepted','pending','running','cancelling'} for item in state.get('items',{}).values())
    except (OSError,json.JSONDecodeError):
        return True


def _summarize_status(db: StateDB) -> dict[str, Any]:
    messages = db.conn.execute(
        "SELECT delivery_state,COUNT(*) AS n FROM sanitized_spool GROUP BY delivery_state"
    ).fetchall()
    message_counts = {str(row["delivery_state"]): int(row["n"]) for row in messages}
    has_history = db.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_outcomes'").fetchone()
    history = [dict(row) for row in db.conn.execute("SELECT task_id,status,archive_uri,error FROM task_outcomes WHERE status IN ('failed','cancelled') ORDER BY recorded_epoch DESC LIMIT 20")] if has_history else []
    sessions = db.session_rows()
    running = sum(1 for row in sessions if row["task_status"] in ACTIVE_TASK_STATUSES or row["commit_state"] in {"running", "submit_pending"})
    failed = sum(1 for row in sessions if row["task_status"] == "failed" or row["commit_state"] == "unresolved")
    cancelled = sum(1 for row in sessions if row["task_status"] == "cancelled")
    completed = sum(1 for row in sessions if row["commit_state"] == "completed")
    latest = max((str(row["last_extract_at"]) for row in sessions if row["last_extract_at"]), default=None)
    freshness_seconds = None
    if latest:
        try:
            freshness_seconds = max(0, int(time.time() - datetime.fromisoformat(latest).timestamp()))
        except ValueError:
            freshness_seconds = None
    pending = sum(
        1 for row in sessions if int(row["uncommitted_count"] or 0) > 0 or row["append_pending"] or row["commit_state"] in {"failed", "cancelled"}
    )
    return {
        "captured": int(message_counts.get("appended", 0) + message_counts.get("archive_pending", 0) + message_counts.get("completed", 0) + message_counts.get("retained_failed",0)),
        "pending": pending,
        "running": running,
        "completed": completed,
        "failed": failed,
        "retained_task_failures": history,
        "cancelled": cancelled,
        "last_extract_at": latest,
        "last_extract_freshness_seconds": freshness_seconds,
        "messages_by_state": message_counts,
        "sessions": len(sessions),
        "unresolved": [
            {
                "agent": row["agent"],
                "session_hash": row["native_hash"],
                "state": row["commit_state"],
                "task_status": row["task_status"],
                "archive_uri": row["archive_uri"],
                "error": row["last_error_code"],
            }
            for row in sessions
            if row["commit_state"] == "unresolved" or row["task_status"] in {"failed", "cancelled"}
        ],
    }


class Controller:
    def __init__(
        self,
        config: dict[str, Any],
        *,
        ov: OVHTTP | None = None,
        power_reader: Callable[[], PowerStatus] = read_power_status,
        readonly: bool = False,
    ):
        self.config = config
        self.db = StateDB(Path(config["state_dir"]), readonly=readonly)
        self.ov = ov or OVHTTP(config["openviking_url"], user=str(config.get('openviking_user','default')))
        self.power_reader = power_reader

    def close(self) -> None:
        self.db.close()

    def initialize(self) -> dict[str, Any]:
        return initialize_state(self.db, self.config)

    def capture(self, *, duration: float = CONTINUOUS_BUDGET_SECONDS) -> dict[str, Any]:
        self.ov.verify_health()
        deadline = time.monotonic() + max(1.0, duration)
        result = _source_chunks(self.db, self.config, self.ov, deadline)
        result["health_version"] = self.ov.version
        return result

    def once(self, *, allow_commit: bool = False, deadline: float | None = None) -> dict[str, Any]:
        deadline = deadline or (time.monotonic() + CONTINUOUS_BUDGET_SECONDS)
        active_task = next(
            (
                row
                for row in self.db.session_rows()
                if row["task_status"] in ACTIVE_TASK_STATUSES or row["commit_state"] in {"running", "submit_pending"}
            ),
            None,
        )
        if active_task is not None:
            try:
                self.ov.verify_health()
                commit = _submit_one_commit(
                    self.db,
                    self.ov,
                    self.config,
                    self.power_reader,
                    allow_commit,
                    deadline,
                )
            except Exception as exc:
                commit = {"status": "deferred", "reason": _safe_error(exc)}
            return {
                "capture": {"status": "deferred", "reason": "commit_task_in_flight"},
                "commit": commit,
                "status": _summarize_status(self.db),
            }
        if float(self.db.meta("cooldown_until") or 0) > time.time():
            captured = self.capture(duration=min(30, max(1, deadline-time.monotonic())))
            return {"capture":captured,"commit":{"status":"deferred","reason":"duty_cycle_cooldown"},"status":_summarize_status(self.db)}
        captured = self.capture(duration=min(30.0,max(1.0, deadline - time.monotonic())))
        try:
            self.ov.verify_health()
            commit = _submit_one_commit(
                self.db,
                self.ov,
                self.config,
                self.power_reader,
                allow_commit,
                deadline,
            )
        except Exception as exc:
            commit = {"status": "deferred", "reason": _safe_error(exc)}
        return {"capture": captured, "commit": commit, "status": _summarize_status(self.db)}

    def hook(self, agent: str, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        # Lifecycle hooks are thin signals. Bound health and append requests so
        # a local server stall cannot hold a hook for the normal request timeout.
        self.ov.timeout = min(float(getattr(self.ov, "timeout", 20.0)), 3.0)
        self.ov.verify_health()
        transcript_value = payload.get("transcript_path")
        if transcript_value:
            source = resolve_source(self.config, agent, Path(str(transcript_value)), synthetic=False)
            if source is None:
                return {"status": "bypassed", "reason": "ownership_or_activation_unproven", "event": event}
            self._ensure_source_row(source)
            dbrow = self.db.get_session(_source_session_key(agent, source.native_id)[0])
            if dbrow is None:
                return {"status": "bypassed", "reason": "source_not_initialized", "event": event}
            result = _store_source_messages(self.db, dbrow, source, self.ov)
            return {**result, "event": event, "agent": agent}
        if agent == "workbuddy" and payload.get("type") == "message":
            return self._capture_hook_message(agent, event, payload)
        return {"status": "bypassed", "reason": "transcript_unavailable", "event": event}

    def _ensure_source_row(self, source: Source) -> None:
        session_key, native_hash, ov_session_id = _source_session_key(source.agent, source.native_id)
        if self.db.get_session(session_key):
            return
        try:
            cursor, prefix_hash, fingerprints = _initial_cursor(source.path, source.agent)
        except OSError:
            return
        initialized_value = self.db.meta("initialized_at")
        initialized_at = float(initialized_value or time.time())
        source_started = source.started_at.timestamp() if source.started_at else 0
        is_new = bool(initialized_value) and source_started > 0 and source_started >= initialized_at
        if is_new:
            cursor = 0
            prefix_hash = SESSION_MEMORY._cursor_prefix_hash(source.path, 0)
            fingerprints = []
        self.db.conn.execute(
            """INSERT OR IGNORE INTO source_sessions
               (session_key,agent,native_hash,source_hash,project_hash,cwd_hash,cursor,cursor_prefix_hash,
                cursor_fingerprints,ov_session_id,updated_epoch)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                session_key, source.agent, native_hash, _hash(str(source.path)), _hash(str(source.project)),
                _hash(source.cwd), cursor, prefix_hash, json.dumps(fingerprints), ov_session_id, time.time()
            ),
        )
        self.db.conn.commit()

    def _capture_hook_message(self, agent: str, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        cwd = str(payload.get("cwd") or "")
        native_id = str(payload.get("session_id") or payload.get("conversation_id") or "")
        if not cwd or not native_id:
            return {"status": "bypassed", "reason": "ownership_or_session_missing", "event": event}
        cwd_path = Path(cwd).expanduser().resolve()
        project = SESSION_MEMORY.find_project(cwd_path)
        if project is None or (cwd_path != project and project not in cwd_path.parents):
            return {"status": "bypassed", "reason": "ownership_unproven", "event": event}
        project_config = SESSION_MEMORY.load_config(project)
        if SESSION_MEMORY.bypass_reason(project_config, agent, cwd, native_id):
            return {"status": "bypassed", "reason": "project_policy", "event": event}
        agent_cfg = (project_config.get("agents") or {}).get(agent)
        if not project_config.get("enabled", True) or not isinstance(agent_cfg, dict) or not agent_cfg.get("capture"):
            return {"status": "bypassed", "reason": "capture_disabled", "event": event}
        parsed = parse_safe_event(agent, payload)
        accepted = [item for item in parsed if not item.get("dropped")]
        if not accepted:
            return {"status": "dropped", "reason": "message_not_safe", "event": event}
        session_key, native_hash, ov_session_id = _source_session_key(agent, native_id)
        if self.db.get_session(session_key) is None:
            self.db.conn.execute(
                """INSERT INTO source_sessions
                   (session_key,agent,native_hash,source_hash,project_hash,cwd_hash,cursor,ov_session_id,updated_epoch)
                   VALUES(?,?,?,?,?, ?,0,?,?)""",
                (session_key, agent, native_hash, _hash("hook"), _hash(str(project)), _hash(cwd), ov_session_id, time.time()),
            )
            self.db.conn.commit()
        row = self.db.get_session(session_key)
        pending_raw = row["append_pending"]
        if pending_raw:
            return {"status": "pending", "reason": "prior_append_unresolved", "event": event}
        room = MAX_NEW_SESSION_MESSAGES - int(row["uncommitted_count"] or 0)
        accepted = accepted[:max(0, min(1, room))]
        if not accepted:
            return {"status": "pending", "reason": "session_chunk_full", "event": event}
        unique_event = str(payload.get("message_id") or payload.get("event_id") or _hash(json.dumps(payload, sort_keys=True, default=str)))
        source_key = f"hook:{_hash(unique_event)}"
        prior = self.db.conn.execute(
            "SELECT delivery_state FROM sanitized_spool WHERE session_key=? AND source_key=?",
            (session_key, source_key),
        ).fetchone()
        if prior:
            return {"status": "duplicate", "reason": "event_already_captured", "event": event}
        message = accepted[0]
        fingerprint = _message_fingerprint(message)
        conn = self.db.transaction()
        conn.execute(
            """INSERT OR IGNORE INTO sanitized_spool
               (session_key,source_key,role,content,created_at,fingerprint,delivery_state,created_epoch)
               VALUES(?,?,?,?,?,?,?,?)""",
            (session_key, source_key, message["role"], message["content"], message.get("created_at"), fingerprint, "append_pending", time.time()),
        )
        pending = {"kind":"source", "source_keys":[source_key], "baseline":int(row["uncommitted_count"]), "expected":1,
                   "cursor_after":int(row["cursor"]), "prefix_hash_after":row["cursor_prefix_hash"], "fingerprints_after":json.loads(row["cursor_fingerprints"] or "[]")}
        conn.execute("UPDATE source_sessions SET append_pending=?,append_retry_after=0,updated_epoch=? WHERE session_key=?", (json.dumps(pending), time.time(), session_key))
        conn.commit()
        result = _reconcile_source_append(self.db, self.db.get_session(session_key), None, pending, self.ov)  # type: ignore[arg-type]
        return {**result, "event": event, "agent": agent}


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _load_hook_payload() -> dict[str, Any]:
    try:
        value = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="single controller JSON config")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="initialize state and seed existing source files at EOF")
    sub.add_parser("status", help="show local capture/commit status")
    for name in ("once", "daemon"):
        cmd = sub.add_parser(name, help="capture; once may submit at most one power-gated commit")
        cmd.add_argument("--allow-commit", action="store_true", help="isolated loopback UAT only; power/version gate remains")
    for name in ("hook", "sync"):
        cmd = sub.add_parser(name, help="bounded capture only; never submit heavy commit")
        cmd.add_argument("--agent", choices=("codex", "claude", "workbuddy"))
        cmd.add_argument("--event", default="sync")
    return parser


def run_cli(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    controller = Controller(config, readonly=args.command=='status')
    try:
        if args.command == "status":
            _print_json(_summarize_status(controller.db))
            return 0
        with controller.db.lock():
            if args.command == "init":
                _print_json(controller.initialize())
                return 0
            if args.command == "hook":
                if not args.agent:
                    raise ValueError("hook_requires_agent")
                result = controller.hook(args.agent, args.event, _load_hook_payload())
                _print_json(result)
                return 0
            if args.command == "sync":
                if args.agent:
                    payload = _load_hook_payload()
                    result = controller.hook(args.agent, args.event, payload)
                else:
                    result = controller.capture()
                _print_json({"status": "capture_only", "result": result})
                return 0
            if args.command == "once":
                result = controller.once(allow_commit=args.allow_commit)
                _print_json(result)
                return 0
            if args.command == "daemon":
                # Cooling time is outside the fresh active-cycle budget.
                # Capture stays available throughout the cooldown.
                while float(controller.db.meta('cooldown_until') or 0)>time.time():
                    if native_semantic_busy(config) and config.get('materials_command'):
                        subprocess.run([*config['materials_command'],'--max-seconds','30'],env=os.environ.copy(),capture_output=True,text=True,timeout=70,check=False)
                    controller.once(deadline=time.monotonic()+30)
                    controller.db.set_meta('last_loop_completed',str(time.time()))
                    remaining_cooldown=float(controller.db.meta('cooldown_until') or 0)-time.time()
                    if remaining_cooldown>0:time.sleep(min(60,remaining_cooldown))
                started = time.monotonic()
                deadline = started + CONTINUOUS_BUDGET_SECONDS
                reports = []
                while time.monotonic() < deadline:
                    controller.db.set_meta("last_loop_started", str(time.time()))
                    remaining = deadline - time.monotonic()
                    material_command=config.get('materials_command')
                    last_material=float(controller.db.meta('last_material_attempt') or 0)
                    material_busy=native_semantic_busy(config)
                    material_due=material_busy or (time.time()>=float(controller.db.meta('cooldown_until') or 0) and time.time()-last_material>=900 and controller.power_reader().eligible)
                    minimum_material_budget=765 if config.get('native_semantic_enabled') else 165
                    if material_command and (remaining>=minimum_material_budget or (material_busy and remaining>=45)) and material_due and not any(r['task_status'] in ACTIVE_TASK_STATUSES or r['commit_state']=='submit_pending' for r in controller.db.session_rows()):
                        controller.db.set_meta('last_material_attempt',str(time.time()))
                        try:
                            budget=min(720,max(1,int(remaining)-45))
                            material = subprocess.run([*material_command,'--max-seconds',str(budget)],env=os.environ.copy(),text=True,capture_output=True,timeout=budget+40,check=False)
                            try:
                                payload = json.loads(material.stdout)
                            except (json.JSONDecodeError, TypeError):
                                payload = {}
                            material_status = {
                                "exit_code": material.returncode,
                                "counts": payload.get("counts", {}),
                                "pending_updates": payload.get("pending_updates"),
                                "reason": payload.get("reason"),
                                "failed": bool(material.returncode or payload.get("errors")),
                                "native_semantic":payload.get("native_semantic"),
                            }
                        except (subprocess.TimeoutExpired,OSError) as exc:
                            material_status = {"failed": True, "reason": _safe_error(exc)}
                        controller.db.set_meta("last_material_result", json.dumps(material_status))
                    report = controller.once(allow_commit=args.allow_commit, deadline=deadline)
                    reports.append(report)
                    controller.db.set_meta("last_loop_completed", str(time.time()))
                    _print_json({"status": "loop_complete", "result": report})
                    sys.stdout.flush()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(LOOP_INTERVAL_SECONDS, remaining))
                controller.db.set_meta("cooldown_until", str(time.time()+300))
                _print_json({"status": "budget_complete", "iterations": len(reports), "last": reports[-1] if reports else None})
                return 0
    finally:
        controller.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run_cli(args)
    except Exception as exc:
        _print_json({"status": "error", "error": _safe_error(exc), "reason": str(exc) if isinstance(exc, ValueError) else None})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
