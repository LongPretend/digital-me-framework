#!/usr/bin/env python3
"""Bounded OpenViking session capture for Digital Me V10.2."""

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
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
CONFIG_RELATIVE = Path(".digital-me/session-memory.json")
DEFAULT_STATE_ROOT = (
    Path.home() / "Library/Application Support/Digital Me/session-memory"
)
DEFAULT_URL = "http://127.0.0.1:1933"
STATE_SCHEMA = 2
MAX_CAPTURE_CHARS = 6000
MAX_BATCH = 100
DEFAULT_RECONCILE_CHUNK = 100
DEFAULT_RECONCILE_CHUNKS = 25
DEFAULT_RECONCILE_MESSAGES = 2500
DEFAULT_RECONCILE_RUNTIME = 2 * 60 * 60
DEFAULT_IDLE_SECONDS = 30 * 60
RECONCILE_MIN_REMAINING_SECONDS = 30 * 60
MANUAL_UAT_MAX_RUNTIME_SECONDS = 60 * 60
ACTIVE_WINDOW_SECONDS = 120
ORPHAN_TTL_SECONDS = 30 * 60
# Local memory extraction can legitimately take four ~90 second model
# attempts before it archives the Session. Reconcile owns a two-hour window,
# so wait long enough for that bounded server workflow; lifecycle hooks keep
# their separate 15-second budget below.
COMMIT_WAIT_SECONDS = 10 * 60
REINDEX_WAIT_SECONDS = 15 * 60
HOOK_COMMIT_WAIT_SECONDS = 15
HOOK_OBSERVED_FRESHNESS_SECONDS = 24 * 60 * 60
OBSERVED_CODEX_EVENTS = {"stop", "pre-compact", "session-end"}
CURSOR_FINGERPRINT_WINDOW = 32
CURSOR_PREFIX_BYTES = 4096
CURSOR_RECOVERY_MIN_MATCH = 3
STALE_TASK_SECONDS = 5 * 60
RECOVERY_RECHECK_SECONDS = 1
# Read-only OpenViking calls can safely be retried.  Keep the retry budget
# deliberately small so a nightly reconcile cannot spend its whole window on
# one unhealthy endpoint.  Mutating POST calls always use one attempt.
OV_READ_RETRY_ATTEMPTS = 3
OV_READ_RETRY_BACKOFF_SECONDS = 0.15
OV_READ_ATTEMPT_TIMEOUT_SECONDS = 8.0
OV_READ_RETRY_TOTAL_SECONDS = 25.0
OV_READ_ONLY_ENDPOINTS = (
    "/health",
    "/api/v1/sessions/",
    "/api/v1/tasks/",
    "/api/v1/content/read",
    "/api/v1/fs/ls",
)

SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9_]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|"
    r"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----|"
    r"(?i:\b(?:api[_ -]?key|access[_ -]?token|client[_ -]?secret|password)\b"
    r"\s*[:=]\s*[^\s]{8,}))"
)
INJECTED_BLOCK_RE = re.compile(
    r"<(?:openviking-context|relevant-memories|user_info|identity_context|"
    r"product_identity|tone_and_style|additional_data|connector-status|memory_and_skills_reminder|"
    r"project_context|manually_attached_skills)\b[^>]*>"
    r"[\s\S]*?</(?:openviking-context|relevant-memories|user_info|identity_context|"
    r"product_identity|tone_and_style|additional_data|connector-status|memory_and_skills_reminder|"
    r"project_context|manually_attached_skills)>",
    re.I,
)
SYSTEM_REMINDER_BLOCK_RE = re.compile(
    r"<system-reminder\b[^>]*>[\s\S]*?</system-reminder>",
    re.I,
)
USER_QUERY_BLOCK_RE = re.compile(
    r"<user_query\b[^>]*>([\s\S]*?)</user_query>",
    re.I,
)
FORBIDDEN_MARKER_RE = re.compile(
    r"(?:<environment_context>|<permissions instructions>|<skills_instructions>|"
    r"<recommended_plugins>|# AGENTS\.md instructions|"
    r"\b(?:system|developer) message\b|"
    r"/\.codex/attachments/|/attachments/|"
    r"\[(?:file )?attachment\]|\"attachments?\"\s*:|"
    r"<(?:image|audio|video|file)\b)",
    re.I,
)
RAW_SOURCE_RE = re.compile(
    r"(?i:\b(?:raw chat|chat export|email thread|full email|verbatim email|"
    r"raw transcript|meeting transcript|conversation transcript)\b)"
)
EMAIL_HEADER_RE = re.compile(r"(?im)^(?:from|to|cc|bcc|subject|date):\s+.+$")
SPEAKER_LINE_RE = re.compile(r"(?m)^(?:\[[0-9: -]+\]\s*)?[A-Za-z\u4e00-\u9fff][^:\n]{0,30}:\s+.+$")
SCRATCH_RE = re.compile(r"(?i)(?:^|[/_.-])(?:scratch|throwaway|tmp|temp|test-session)(?:$|[/_.-])")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def state_root() -> Path:
    return Path(os.environ.get("DIGITAL_ME_SESSION_MEMORY_STATE_DIR", DEFAULT_STATE_ROOT))


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        temporary = Path(handle.name)
    temporary.replace(path)


def find_project(start: Path) -> Path | None:
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / CONFIG_RELATIVE).is_file():
            return candidate
    return None


def load_config(project: Path) -> dict[str, Any]:
    path = project / CONFIG_RELATIVE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.@-]+", "-", value.strip())
    return re.sub(r"-{2,}", "-", cleaned).strip("-.") or "unknown"


def state_path(agent: str, native_session_id: str) -> Path:
    digest = hashlib.sha256(native_session_id.encode("utf-8")).hexdigest()[:16]
    return state_root() / "sessions" / agent / f"{safe_id(native_session_id)[:48]}-{digest}.json"


def load_state(agent: str, native_session_id: str) -> dict[str, Any]:
    path = state_path(agent, native_session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    return {
        "schema_version": STATE_SCHEMA,
        "agent": agent,
        "native_session_id": native_session_id,
        "ov_session_id": f"dm-{safe_id(agent)}-{safe_id(native_session_id)}",
        "cursor": 0,
        "cursor_fingerprints": data.get("cursor_fingerprints") if isinstance(data.get("cursor_fingerprints"), list) else [],
        "cursor_prefix_hash": data.get("cursor_prefix_hash"),
        "created_at": data.get("created_at") or now_iso(),
        "last_updated_epoch": float(data.get("last_updated_epoch") or 0),
        "needs_commit": bool(data.get("needs_commit", False)),
        "last_commit": data.get("last_commit"),
        "in_flight_task_id": data.get("in_flight_task_id"),
        "in_flight_archive_uri": data.get("in_flight_archive_uri"),
        "in_flight_started_at_epoch": float(data.get("in_flight_started_at_epoch") or 0),
        "pending_message_fingerprints": data.get("pending_message_fingerprints") if isinstance(data.get("pending_message_fingerprints"), list) else [],
        "last_archive_uri": data.get("last_archive_uri"),
        "last_success_at": data.get("last_success_at"),
        "last_error": data.get("last_error"),
        "retry_count": int(data.get("retry_count") or 0),
        "last_hook_event": data.get("last_hook_event"),
        "last_hook_event_at": data.get("last_hook_event_at"),
        **data,
    }


def save_state(data: dict[str, Any]) -> None:
    data["schema_version"] = STATE_SCHEMA
    data["last_updated_epoch"] = time.time()
    atomic_json(state_path(str(data["agent"]), str(data["native_session_id"])), data)


def append_hook_audit(
    agent: str,
    event: str,
    native_session_id: str,
    result: dict[str, Any],
    *,
    project_activated: bool = False,
    entered_session_memory: bool = False,
    source_class: str | None = None,
) -> None:
    path = state_root() / "hook-audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "observed_at": now_iso(),
        "agent": agent,
        "event": event,
        "session_hash": hashlib.sha256(native_session_id.encode()).hexdigest()[:16],
        "status": result.get("status"),
        "reason": result.get("reason"),
        "project_activated": project_activated,
        "entered_session_memory": entered_session_memory,
        "source_class": source_class,
        "accepted": result.get("accepted"),
        "added": result.get("added"),
        "committed": result.get("committed"),
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def bypass_reason(
    config: dict[str, Any], agent: str, cwd: str, native_session_id: str
) -> str | None:
    env = os.environ.get("DIGITAL_ME_SESSION_MEMORY", "").strip().lower()
    if env in {"0", "false", "no", "off"}:
        return "environment_off"
    if not config.get("enabled", True):
        return "project_off"
    agents = config.get("agents") or {}
    agent_cfg = agents.get(agent) if isinstance(agents, dict) else None
    if not isinstance(agent_cfg, dict) or not agent_cfg.get("capture", False):
        return "agent_capture_disabled"
    if SCRATCH_RE.search(cwd) or SCRATCH_RE.search(native_session_id):
        return "scratch_or_throwaway"
    for pattern in config.get("bypass_patterns") or []:
        try:
            if re.search(str(pattern), cwd) or re.search(str(pattern), native_session_id):
                return "configured_bypass"
        except re.error:
            return "invalid_bypass_pattern"
    return None


def sanitize_text(text: str) -> tuple[str | None, str]:
    value = INJECTED_BLOCK_RE.sub("", str(text or "")).replace("\x00", "").strip()
    value = SYSTEM_REMINDER_BLOCK_RE.sub("", value).strip()
    # Prefer the explicit <user_query> payload when present (WorkBuddy).
    query_match = USER_QUERY_BLOCK_RE.search(value)
    if query_match:
        value = query_match.group(1).strip()
    if not value:
        return None, "empty"
    if len(value) > MAX_CAPTURE_CHARS:
        return None, "too_long"
    if SECRET_RE.search(value):
        return None, "secret"
    if FORBIDDEN_MARKER_RE.search(value):
        return None, "system_developer_attachment_or_environment"
    if RAW_SOURCE_RE.search(value):
        return None, "raw_source_marker"
    if len(EMAIL_HEADER_RE.findall(value)) >= 2:
        return None, "raw_email"
    if len(SPEAKER_LINE_RE.findall(value)) >= 4:
        return None, "raw_chat_or_transcript"
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) < 4:
        return None, "too_short"
    return value, "accepted"


def _text_blocks(content: Any, allowed_types: set[str]) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    chunks = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") not in allowed_types:
            continue
        text = block.get("text")
        if isinstance(text, str) and text.strip():
            chunks.append(text.strip())
    return "\n".join(chunks)


def parse_codex(obj: dict[str, Any]) -> list[dict[str, Any]]:
    if obj.get("type") != "response_item":
        return []
    payload = obj.get("payload") or {}
    if payload.get("type") != "message" or payload.get("role") not in {"user", "assistant"}:
        return []
    role = payload["role"]
    raw = _text_blocks(
        payload.get("content"),
        {"input_text"} if role == "user" else {"output_text"},
    )
    text, reason = sanitize_text(raw)
    if not text:
        return [{"dropped": reason}]
    return [{"role": role, "content": text, "created_at": obj.get("timestamp")}]


def parse_claude(obj: dict[str, Any]) -> list[dict[str, Any]]:
    if obj.get("type") not in {"user", "assistant"}:
        return []
    if obj.get("isSidechain") or obj.get("isMeta"):
        return []
    message = obj.get("message") or {}
    role = message.get("role")
    if role not in {"user", "assistant"}:
        return []
    raw = _text_blocks(message.get("content"), {"text"})
    text, reason = sanitize_text(raw)
    if not text:
        return [{"dropped": reason}]
    return [{"role": role, "content": text, "created_at": obj.get("timestamp")}]


def parse_workbuddy(obj: dict[str, Any]) -> list[dict[str, Any]]:
    if obj.get("type") != "message":
        return []
    role = obj.get("role")
    if role not in {"user", "assistant"}:
        return []
    raw = _text_blocks(
        obj.get("content"),
        {"input_text"} if role == "user" else {"output_text"},
    )
    text, reason = sanitize_text(raw)
    if not text:
        return [{"dropped": reason}]
    created_at = obj.get("timestamp")
    if isinstance(created_at, (int, float)):
        created_at = datetime.fromtimestamp(
            created_at / 1000, tz=timezone.utc
        ).isoformat()
    return [{"role": role, "content": text, "created_at": created_at}]


def parse_opencode(obj: dict[str, Any]) -> list[dict[str, Any]]:
    # OpenCode 没有 JSONL transcript，由 opencode adapter plugin 把 session context
    # 归一化成 {"type","role","text","timestamp"} 逐行追加，这里只做同样的清洗。
    if obj.get("type") != "message":
        return []
    role = obj.get("role")
    if role not in {"user", "assistant"}:
        return []
    raw = obj.get("text")
    if not isinstance(raw, str):
        return []
    text, reason = sanitize_text(raw)
    if not text:
        return [{"dropped": reason}]
    created_at = obj.get("timestamp")
    if isinstance(created_at, (int, float)):
        created_at = datetime.fromtimestamp(
            created_at / 1000, tz=timezone.utc
        ).isoformat()
    return [{"role": role, "content": text, "created_at": created_at}]


PARSERS = {
    "codex": parse_codex,
    "claude": parse_claude,
    "claude_code": parse_claude,
    "workbuddy": parse_workbuddy,
    "opencode": parse_opencode,
}


def read_incremental(
    transcript: Path,
    agent: str,
    cursor: int,
    *,
    cursor_fingerprints: list[str] | None = None,
    cursor_prefix_hash: str | None = None,
    fingerprints_out: list[str] | None = None,
) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
    messages, new_cursor, drops, _available = read_incremental_chunk(
        transcript,
        agent,
        cursor,
        max_messages=0,
        cursor_fingerprints=cursor_fingerprints,
        cursor_prefix_hash=cursor_prefix_hash,
        fingerprints_out=fingerprints_out,
    )
    return messages, new_cursor, drops


def _message_fingerprint(message: dict[str, Any], *, include_timestamp: bool = True) -> str:
    identity = {
        "role": str(message.get("role") or ""),
        "content": str(message.get("content") or ""),
    }
    if include_timestamp:
        identity["created_at"] = message.get("created_at")
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _cursor_prefix_hash(transcript: Path, cursor: int) -> str | None:
    if cursor < 0:
        return None
    try:
        size = transcript.stat().st_size
        if cursor > size:
            return None
        start = max(0, cursor - CURSOR_PREFIX_BYTES)
        with transcript.open("rb") as handle:
            handle.seek(start)
            prefix = handle.read(cursor - start)
    except OSError:
        return None
    return hashlib.sha256(prefix).hexdigest()


def _recover_cursor_from_fingerprints(
    transcript: Path, parser: Callable[[dict[str, Any]], list[dict[str, Any]]], fingerprints: list[str]
) -> int:
    history = [str(item) for item in fingerprints if item][-CURSOR_FINGERPRINT_WINDOW:]
    if not history:
        raise RuntimeError("cursor_identity_unproven")
    entries: list[tuple[str, int]] = []
    try:
        with transcript.open("rb") as handle:
            while True:
                raw = handle.readline()
                if not raw or not raw.endswith(b"\n"):
                    break
                end_offset = handle.tell()
                try:
                    obj = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(obj, dict):
                    continue
                for item in parser(obj):
                    if item.get("dropped"):
                        continue
                    entries.append((_message_fingerprint(item), end_offset))
    except OSError as exc:
        raise RuntimeError("cursor_identity_unproven") from exc

    observed = [fingerprint for fingerprint, _end in entries]
    minimum = min(CURSOR_RECOVERY_MIN_MATCH, len(history))
    for match_size in range(len(history), minimum - 1, -1):
        suffix = history[-match_size:]
        matches = [
            index
            for index in range(match_size - 1, len(observed))
            if observed[index - match_size + 1 : index + 1] == suffix
        ]
        if len(matches) > 1:
            raise RuntimeError("cursor_identity_ambiguous")
        if len(matches) == 1:
            return entries[matches[0]][1]
    raise RuntimeError("cursor_identity_unproven")


def read_incremental_chunk(
    transcript: Path,
    agent: str,
    cursor: int,
    *,
    max_messages: int,
    cursor_fingerprints: list[str] | None = None,
    cursor_prefix_hash: str | None = None,
    fingerprints_out: list[str] | None = None,
) -> tuple[list[dict[str, Any]], int, dict[str, int], int]:
    """Read one bounded message chunk while still counting the full backlog."""
    parser = PARSERS[agent]
    accepted: list[dict[str, Any]] = []
    available = 0
    drops: dict[str, int] = {}
    try:
        size = transcript.stat().st_size
    except OSError:
        return [], cursor, {"missing_transcript": 1}, 0
    prior_fingerprints = [
        str(item) for item in (cursor_fingerprints or []) if item
    ][-CURSOR_FINGERPRINT_WINDOW:]
    prefix_hash = _cursor_prefix_hash(transcript, cursor) if cursor <= size else None
    identity_changed = cursor > size or (
        cursor > 0
        and cursor_prefix_hash is not None
        and prefix_hash != cursor_prefix_hash
    )
    if identity_changed:
        cursor = _recover_cursor_from_fingerprints(
            transcript, parser, prior_fingerprints
        )
        prefix_hash = _cursor_prefix_hash(transcript, cursor)
    if cursor > size:
        raise RuntimeError("cursor_identity_unproven")
    consumed_fingerprints: list[str] = []
    final_cursor = cursor
    chunk_cursor = cursor
    chunk_full = False
    try:
        with transcript.open("rb") as handle:
            handle.seek(cursor)
            while True:
                line_start = handle.tell()
                raw = handle.readline()
                if not raw:
                    break
                if not raw.endswith(b"\n"):
                    break
                final_cursor = handle.tell()
                try:
                    obj = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    drops["invalid_json"] = drops.get("invalid_json", 0) + 1
                    continue
                for item in parser(obj):
                    reason = item.pop("dropped", None)
                    if reason:
                        drops[reason] = drops.get(reason, 0) + 1
                    else:
                        available += 1
                        if max_messages <= 0 or len(accepted) < max_messages:
                            accepted.append(item)
                            chunk_cursor = final_cursor
                            consumed_fingerprints.append(_message_fingerprint(item))
                        elif not chunk_full:
                            chunk_cursor = line_start
                            chunk_full = True
    except OSError as exc:
        raise RuntimeError("cursor_identity_unproven") from exc
    new_cursor = final_cursor if max_messages <= 0 or available <= max_messages else chunk_cursor
    if fingerprints_out is not None:
        fingerprints_out[:] = (
            prior_fingerprints + consumed_fingerprints
        )[-CURSOR_FINGERPRINT_WINDOW:]
    return accepted, new_cursor, drops, available


class OVClient:
    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        timeout: float = 20,
        memory_types: list[str] | None = None,
        *,
        read_retry_attempts: int = OV_READ_RETRY_ATTEMPTS,
        read_retry_backoff_seconds: float = OV_READ_RETRY_BACKOFF_SECONDS,
        read_retry_attempt_timeout_seconds: float = OV_READ_ATTEMPT_TIMEOUT_SECONDS,
        read_retry_total_seconds: float = OV_READ_RETRY_TOTAL_SECONDS,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.memory_types = memory_types
        self.read_retry_attempts = max(1, int(read_retry_attempts))
        self.read_retry_backoff_seconds = max(0.0, float(read_retry_backoff_seconds))
        self.read_retry_attempt_timeout_seconds = max(
            0.001, float(read_retry_attempt_timeout_seconds)
        )
        self.read_retry_total_seconds = max(0.0, float(read_retry_total_seconds))

    @staticmethod
    def normalized_endpoint(path: str) -> str:
        """Return an endpoint path without query content or resource URIs."""
        parsed = urllib.parse.urlsplit(str(path))
        endpoint = parsed.path or "/"
        # Resource identifiers are intentionally reduced to route placeholders
        # in diagnostics.  Query strings (which carry the OpenViking URI) are
        # always discarded by urlsplit above.
        endpoint = re.sub(r"(/api/v1/sessions/)[^/]+", r"\1:session_id", endpoint)
        endpoint = re.sub(r"(/api/v1/tasks/)[^/]+", r"\1:task_id", endpoint)
        return endpoint

    @staticmethod
    def _read_only_endpoint(path: str) -> bool:
        endpoint = urllib.parse.urlsplit(str(path)).path or "/"
        return endpoint == "/health" or any(
            endpoint.startswith(prefix)
            for prefix in OV_READ_ONLY_ENDPOINTS
            if prefix != "/health"
        )

    @staticmethod
    def _failure_cause(exc: BaseException) -> str:
        """Bound the final cause so server details cannot leak URI/query data."""
        if isinstance(exc, urllib.error.HTTPError):
            return f"HTTP {exc.code}"
        if isinstance(exc, urllib.error.URLError):
            return "URLError"
        if isinstance(exc, TimeoutError):
            return "TimeoutError"
        if isinstance(exc, json.JSONDecodeError):
            return "JSONDecodeError"
        message = str(exc).strip()
        # Runtime errors from read responses may include the server's full
        # payload.  Keep only a short class/code token in the retry metadata.
        if isinstance(exc, RuntimeError):
            match = re.search(r"\b(?:HTTP|status)[ _-]?(\d{3})\b", message, re.I)
            return f"RuntimeError:HTTP {match.group(1)}" if match else "RuntimeError"
        return type(exc).__name__

    @staticmethod
    def _retryable_read_error(exc: BaseException) -> bool:
        """Retry only transient transport/decode failures and HTTP statuses."""
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code in {408, 425, 429} or 500 <= exc.code <= 599
        return isinstance(
            exc,
            (TimeoutError, urllib.error.URLError, OSError, json.JSONDecodeError),
        )

    def _request_once(
        self,
        method: str,
        path: str,
        body: bytes | None,
        headers: dict[str, str],
        *,
        timeout: float | None = None,
    ) -> Any:
        request = urllib.request.Request(
            self.base_url + path, data=body, headers=headers, method=method
        )
        request_timeout = self.timeout if timeout is None else timeout
        with urllib.request.urlopen(request, timeout=request_timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("status") == "error":
            raise RuntimeError("OpenViking response status=error")
        return data.get("result", data) if isinstance(data, dict) else data

    def request(self, method: str, path: str, payload: Any = None) -> Any:
        body = None
        headers = {"Content-Type": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        normalized_method = str(method or "GET").upper()
        retryable = normalized_method == "GET" and self._read_only_endpoint(path)
        attempts_limit = self.read_retry_attempts if retryable else 1
        started = time.monotonic()
        attempts = 0
        final_cause = "unknown"
        while attempts < attempts_limit:
            elapsed = time.monotonic() - started
            # Always make the first request, even when a caller explicitly
            # disables retries with a zero total budget.  Subsequent attempts
            # must fit inside the bounded read budget.
            if retryable and attempts > 0 and elapsed >= self.read_retry_total_seconds:
                break
            attempt_timeout = self.timeout
            if retryable:
                attempt_timeout = min(
                    self.timeout,
                    self.read_retry_attempt_timeout_seconds,
                )
                if self.read_retry_total_seconds > 0:
                    attempt_timeout = min(
                        attempt_timeout,
                        max(0.001, self.read_retry_total_seconds - elapsed),
                    )
            attempts += 1
            try:
                if retryable:
                    return self._request_once(
                        normalized_method,
                        path,
                        body,
                        headers,
                        timeout=attempt_timeout,
                    )
                return self._request_once(normalized_method, path, body, headers)
            except (
                urllib.error.HTTPError,
                urllib.error.URLError,
                TimeoutError,
                OSError,
                json.JSONDecodeError,
                RuntimeError,
            ) as exc:
                final_cause = self._failure_cause(exc)
                elapsed = time.monotonic() - started
                if (
                    not retryable
                    or not self._retryable_read_error(exc)
                    or attempts >= attempts_limit
                    or elapsed >= self.read_retry_total_seconds
                ):
                    break
                delay = min(
                    self.read_retry_backoff_seconds * (2 ** (attempts - 1)),
                    max(0.0, self.read_retry_total_seconds - elapsed),
                )
                if delay > 0:
                    time.sleep(delay)
        elapsed_ms = int(round((time.monotonic() - started) * 1000))
        endpoint = self.normalized_endpoint(path)
        raise RuntimeError(
            "OpenViking request failed: "
            f"method={normalized_method} endpoint={endpoint} attempts={attempts} "
            f"elapsed_ms={elapsed_ms} final_cause={final_cause}"
        )

    def health(self) -> dict[str, Any]:
        result = self.request("GET", "/health")
        return result if isinstance(result, dict) else {}

    def get_session(self, session_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(session_id, safe="")
        result = self.request("GET", f"/api/v1/sessions/{encoded}")
        return result if isinstance(result, dict) else {}

    def get_task(self, task_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(task_id, safe="")
        result = self.request("GET", f"/api/v1/tasks/{encoded}")
        return result if isinstance(result, dict) else {}

    def read_content(self, uri: str) -> str:
        query = urllib.parse.urlencode({"uri": uri, "raw": "true"})
        result = self.request("GET", f"/api/v1/content/read?{query}")
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)

    def list_content(self, uri: str) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {"uri": uri, "output": "agent", "node_limit": 256}
        )
        result = self.request("GET", f"/api/v1/fs/ls?{query}")
        if not isinstance(result, list):
            raise RuntimeError("archive_listing_not_list")
        return [item for item in result if isinstance(item, dict)]

    def wait_reindex_task(
        self,
        task_id: str,
        *,
        wait_seconds: int = REINDEX_WAIT_SECONDS,
        poll_seconds: float = 1.0,
    ) -> dict[str, Any]:
        """Read back one async reindex task without ever resubmitting it."""
        deadline = time.monotonic() + max(1, wait_seconds)
        while True:
            task = self.get_task(task_id)
            status = str(task.get("status") or task.get("state") or "").lower()
            if status == "completed":
                result = task.get("result") if isinstance(task.get("result"), dict) else {}
                return {
                    **result,
                    "status": "completed",
                    "task_id": task_id,
                    "mode": result.get("mode") or task.get("mode") or "vectors_only",
                }
            if status in {"failed", "cancelled"}:
                raise RuntimeError(f"memory_reindex_task_{status}")
            if status not in {"accepted", "queued", "pending", "running", "processing"}:
                raise RuntimeError(f"memory_reindex_task_unknown_status:{status or 'missing'}")
            if time.monotonic() >= deadline:
                raise RuntimeError(f"memory_reindex_task_timeout:{task_id}")
            time.sleep(max(0.0, poll_seconds))

    def reindex_memories(
        self,
        *,
        wait_seconds: int = REINDEX_WAIT_SECONDS,
        on_created: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        # The synchronous endpoint can legitimately exceed the generic HTTP
        # timeout. Submit exactly once, persist the task identity immediately,
        # and use retryable GET polling for the terminal readback.
        result = self.request(
            "POST",
            "/api/v1/content/reindex",
            {
                "uri": "viking://user/default/memories",
                "mode": "vectors_only",
                "wait": False,
            },
        )
        if not isinstance(result, dict) or not result.get("task_id"):
            raise RuntimeError("memory_reindex_task_id_missing")
        if on_created is not None:
            on_created(result)
        return self.wait_reindex_task(str(result["task_id"]), wait_seconds=wait_seconds)

    def ensure_session(self, session_id: str) -> None:
        encoded = urllib.parse.quote(session_id, safe="")
        try:
            self.request("GET", f"/api/v1/sessions/{encoded}")
        except RuntimeError as exc:
            if "404" not in str(exc):
                raise
            policy: dict[str, Any] = {
                "self": {"enabled": True},
                "peer": {"enabled": False},
                "working_memory": {"enabled": False},
            }
            if self.memory_types:
                policy["memory_types"] = self.memory_types
            self.request(
                "POST",
                "/api/v1/sessions",
                {
                    "session_id": session_id,
                    "memory_policy": policy,
                },
            )

    def add_messages(self, session_id: str, messages: list[dict[str, Any]]) -> int:
        if not messages:
            return 0
        self.ensure_session(session_id)
        encoded = urllib.parse.quote(session_id, safe="")
        added = 0
        for start in range(0, len(messages), MAX_BATCH):
            chunk = messages[start : start + MAX_BATCH]
            result = self.request(
                "POST",
                f"/api/v1/sessions/{encoded}/messages/batch",
                {"messages": chunk},
            )
            added += int((result or {}).get("added", len(chunk)))
        return added

    def commit(
        self,
        session_id: str,
        wait: bool = True,
        wait_seconds: int = COMMIT_WAIT_SECONDS,
        on_created: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        encoded = urllib.parse.quote(session_id, safe="")
        result = self.request(
            "POST", f"/api/v1/sessions/{encoded}/commit", {"keep_recent_count": 0}
        )
        if isinstance(result, dict) and on_created is not None:
            on_created(result)
        if not wait or not isinstance(result, dict) or not result.get("task_id"):
            return result if isinstance(result, dict) else {}
        task_id = str(result["task_id"])
        deadline = time.monotonic() + wait_seconds
        task: dict[str, Any] = {}
        while time.monotonic() < deadline:
            try:
                task_result = self.get_task(task_id)
            except RuntimeError:
                # task 查询失败（如 404）不阻塞 hook，返回已观测状态
                break
            task = task_result if isinstance(task_result, dict) else {}
            if task.get("status") in {"completed", "failed", "cancelled"}:
                break
            time.sleep(1)
        task_result = task.get("result") if isinstance(task.get("result"), dict) else {}
        summary = {
            "status": task.get("status") or result.get("status"),
            "task_id": task_id,
            "archive_uri": result.get("archive_uri") or task.get("archive_uri"),
            "memories_extracted": (
                task_result.get("memories_extracted")
                if task_result
                else task.get("memories_extracted")
            ),
            "memory_diff_uri": None,
        }
        if summary["archive_uri"]:
            summary["memory_diff_uri"] = str(summary["archive_uri"]).rstrip("/") + "/memory_diff.json"
        if summary["status"] == "completed" and summary["memories_extracted"]:
            summary["memory_reindex"] = self.reindex_memories()
        return summary


def _record_commit_created(
    state: dict[str, Any],
    created: dict[str, Any],
    persist: Callable[[dict[str, Any]], None] = save_state,
) -> None:
    """Persist commit identity before a caller begins waiting on its task."""
    state["needs_commit"] = True
    state["last_commit"] = dict(created)
    state["in_flight_task_id"] = created.get("task_id")
    state["in_flight_archive_uri"] = created.get("archive_uri")
    state["in_flight_started_at_epoch"] = time.time()
    state["last_updated_epoch"] = time.time()
    persist(state)


def _record_reindex_created(
    state: dict[str, Any],
    created: dict[str, Any],
    persist: Callable[[dict[str, Any]], None] = save_state,
) -> None:
    """Persist async reindex identity before polling its task."""
    state["in_flight_reindex_task_id"] = created.get("task_id")
    state["in_flight_reindex_started_at_epoch"] = time.time()
    state["last_reindex"] = dict(created)
    # Small unit-level callers may exercise acceptance with a partial state;
    # real Session states always carry both identity fields and are persisted.
    if state.get("agent") and state.get("native_session_id"):
        persist(state)


def capture_transcript(
    agent: str,
    native_session_id: str,
    transcript: Path,
    project: Path,
    cwd: str,
    *,
    commit: bool = False,
    max_messages: int = 0,
    commit_wait_seconds: int = HOOK_COMMIT_WAIT_SECONDS,
    source_event: str | None = None,
    client: OVClient | None = None,
) -> dict[str, Any]:
    config = load_config(project)
    reason = bypass_reason(config, agent, cwd, native_session_id)
    if reason:
        return {"status": "bypassed", "reason": reason, "agent": agent}
    state = load_state(agent, native_session_id)
    fingerprints_out: list[str] = []
    messages, cursor, drops, available = read_incremental_chunk(
        transcript,
        agent,
        int(state.get("cursor", 0)),
        max_messages=max_messages,
        cursor_fingerprints=state.get("cursor_fingerprints"),
        cursor_prefix_hash=state.get("cursor_prefix_hash"),
        fingerprints_out=fingerprints_out,
    )
    configured_types = os.environ.get("DIGITAL_ME_SESSION_MEMORY_TYPES", "").strip()
    memory_types = (
        [item.strip() for item in configured_types.split(",") if item.strip()]
        if configured_types
        else [str(item) for item in config.get("memory_types") or []]
    )
    client = client or OVClient(
        str(config.get("openviking_url") or DEFAULT_URL),
        memory_types=memory_types,
    )
    added = client.add_messages(str(state["ov_session_id"]), messages) if messages else 0
    if added == len(messages):
        state["cursor"] = cursor
        state["cursor_fingerprints"] = fingerprints_out
        state["cursor_prefix_hash"] = _cursor_prefix_hash(transcript, cursor)
        if added:
            state["pending_message_fingerprints"] = list(
                state.get("pending_message_fingerprints") or []
            ) + [
                _message_fingerprint(message, include_timestamp=False)
                for message in messages
            ]
        state["needs_commit"] = bool(state.get("needs_commit") or added)
    state["transcript_path_hash"] = hashlib.sha256(str(transcript).encode()).hexdigest()[:16]
    try:
        state["transcript_mtime"] = transcript.stat().st_mtime
    except OSError:
        pass
    if source_event:
        state["last_hook_event"] = source_event
        state["last_hook_event_at"] = now_iso()
    result: dict[str, Any] = {
        "status": "captured",
        "agent": agent,
        "session_id": native_session_id,
        "ov_session_id": state["ov_session_id"],
        "accepted": len(messages),
        "available": available,
        "remaining_messages": max(0, available - len(messages)),
        "added": added,
        "dropped": drops,
        "committed": False,
    }
    if commit and state.get("needs_commit"):
        commit_result = client.commit(
            str(state["ov_session_id"]),
            wait_seconds=commit_wait_seconds,
            on_created=lambda created: _record_commit_created(state, created),
        )
        # completed/ok = 提取完成；skipped = 消息已归档（重复 commit 幂等收敛）
        state["needs_commit"] = commit_result.get("status") not in {
            "completed",
            "ok",
            "skipped",
        }
        state["last_commit"] = commit_result
        state["in_flight_task_id"] = commit_result.get("task_id")
        state["in_flight_archive_uri"] = commit_result.get("archive_uri")
        if not state["needs_commit"]:
            state["last_success_at"] = now_iso()
            state["last_error"] = None
            state["retry_count"] = 0
            state["in_flight_task_id"] = None
            state["in_flight_started_at_epoch"] = 0
            state["pending_message_fingerprints"] = []
        else:
            state["last_error"] = f"commit_status:{commit_result.get('status')}"
        result["committed"] = not state["needs_commit"]
        result["commit"] = commit_result
    save_state(state)
    return result


def recover_orphans(
    agent: str, current_session_id: str | None, client: OVClient
) -> dict[str, Any]:
    directory = state_root() / "sessions" / agent
    recovered = []
    skipped_recent = []
    failed = []
    if not directory.is_dir():
        return {"recovered": recovered, "skipped_recent": skipped_recent, "failed": failed}
    now = time.time()
    states = []
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not data.get("needs_commit") or data.get("native_session_id") == current_session_id:
            continue
        age = now - float(data.get("last_updated_epoch") or 0)
        states.append((path, data, age))
    recent = [item for item in states if item[2] <= ACTIVE_WINDOW_SECONDS]
    candidates = (
        recent
        if len(recent) == 1
        else [item for item in states if item[2] >= ORPHAN_TTL_SECONDS]
    )
    candidate_paths = {item[0] for item in candidates}
    for path, data, age in states:
        if path not in candidate_paths:
            skipped_recent.append({"session_id": data.get("native_session_id"), "age": int(age)})
            continue
        try:
            result = client.commit(
                str(data["ov_session_id"]),
                wait_seconds=HOOK_COMMIT_WAIT_SECONDS,
                on_created=lambda created, state=data, target=path: _record_commit_created(
                    state, created, persist=lambda value: atomic_json(target, value)
                ),
            )
            if result.get("status") not in {"completed", "ok", "skipped"}:
                raise RuntimeError(f"commit status={result.get('status')}")
            data["needs_commit"] = False
            data["last_commit"] = result
            data["in_flight_task_id"] = None
            data["in_flight_started_at_epoch"] = 0
            data["pending_message_fingerprints"] = []
            atomic_json(path, data)
            recovered.append({"session_id": data.get("native_session_id"), "commit": result})
        except Exception as exc:  # keep state for the next retry
            failed.append({"session_id": data.get("native_session_id"), "error": str(exc)})
    return {"recovered": recovered, "skipped_recent": skipped_recent, "failed": failed}


def hook_command(args: argparse.Namespace) -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        payload = {}
    agent = args.agent
    event = args.event
    native_id = str(payload.get("session_id") or payload.get("thread_id") or "unknown")
    cwd = str(payload.get("cwd") or os.getcwd())
    source_project = find_project(Path(cwd))
    project = source_project or find_project(Path.cwd())
    if project is None:
        result = {"decision": "approve", "status": "bypassed", "reason": "not_activated"}
        try:
            append_hook_audit(agent, event, native_id, result)
        except OSError:
            pass
        if agent != "codex":
            print(json.dumps(result))
        return 0
    config = load_config(project)
    reason = bypass_reason(config, agent, cwd, native_id)
    if reason:
        result = {"decision": "approve", "status": "bypassed", "reason": reason}
        try:
            append_hook_audit(
                agent,
                event,
                native_id,
                result,
                project_activated=source_project is not None,
            )
        except OSError:
            pass
        if agent != "codex":
            print(json.dumps(result))
        return 0
    client = OVClient(str(config.get("openviking_url") or DEFAULT_URL))
    entered_session_memory = False
    source_class: str | None = None
    try:
        if event == "session-start":
            result = recover_orphans(agent, native_id, client)
        else:
            transcript_value = payload.get("transcript_path")
            if not transcript_value:
                result = {"status": "bypassed", "reason": "missing_transcript"}
            else:
                transcript_path = Path(str(transcript_value))
                if agent == "codex":
                    _source_id, _source_cwd, source_class, _source_started = history_identity(
                        "codex", transcript_path
                    )
                result = capture_transcript(
                    agent,
                    native_id,
                    transcript_path,
                    project,
                    cwd,
                    commit=event in {"pre-compact", "session-end"},
                    source_event=event,
                    client=client,
                )
                commit_result = result.get("commit") if isinstance(result.get("commit"), dict) else None
                entered_session_memory = (
                    result.get("status") == "captured"
                    and int(result.get("added") or 0) == int(result.get("accepted") or 0)
                    and (
                        commit_result is None
                        or commit_result.get("status") in {"completed", "ok", "skipped"}
                    )
                )
    except Exception as exc:
        result = {"status": "deferred", "error": str(exc)}
    result["decision"] = "approve"
    try:
        append_hook_audit(
            agent,
            event,
            native_id,
            result,
            project_activated=source_project is not None,
            entered_session_memory=entered_session_memory,
            source_class=source_class,
        )
    except OSError:
        pass
    if agent != "codex":
        print(json.dumps(result, ensure_ascii=False))
    return 0


def iter_history_files(agent: str, since: datetime) -> Iterable[Path]:
    if agent == "codex":
        roots = [Path.home() / ".codex/sessions", Path.home() / ".codex/archived_sessions"]
        pattern = "rollout-*.jsonl"
    else:
        roots = [Path.home() / ".claude/projects"]
        pattern = "*.jsonl"
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob(pattern):
            if path.is_file():
                yield path


def codex_source_class(meta: dict[str, Any]) -> str:
    source = meta.get("source") or {}
    if isinstance(source, dict):
        if source.get("subagent") is not None or meta.get("thread_source") == "subagent":
            return "subagent"
        if source.get("automation") is not None:
            return "automation"
        if source.get("user") is not None:
            return "user"
    kind = str(meta.get("thread_source") or "").lower()
    return {
        "subagent": "subagent",
        "agent": "subagent",
        "automation": "automation",
        "scheduled": "automation",
        "user": "user",
        "cli": "user",
        "desktop": "user",
    }.get(kind, "legacy-or-null")


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def history_identity(agent: str, path: Path) -> tuple[str, str, str, datetime | None]:
    native_id = path.stem
    cwd = ""
    source_class = "user"
    started_at = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in range(100):
                line = handle.readline()
                if not line:
                    break
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if agent == "codex" and obj.get("type") == "session_meta":
                    payload = obj.get("payload") or {}
                    return (
                        str(payload.get("id") or native_id),
                        str(payload.get("cwd") or ""),
                        codex_source_class(payload),
                        parse_timestamp(payload.get("timestamp") or obj.get("timestamp")),
                    )
                if agent == "claude" and obj.get("cwd"):
                    started_at = started_at or parse_timestamp(obj.get("timestamp"))
                    return native_id, str(obj.get("cwd")), source_class, started_at
    except OSError:
        pass
    return native_id, cwd, source_class, started_at


def activated_projects(scan_root: Path) -> list[Path]:
    projects = []
    for path in scan_root.rglob(".digital-me/session-memory.json"):
        if any(part in {".git", "node_modules", "archive", "packages"} for part in path.parts):
            continue
        projects.append(path.parent.parent.resolve())
    return sorted(set(projects))


def load_allowlist(path: Path | None, scan_root: Path) -> list[Path]:
    if path is None:
        return activated_projects(scan_root)
    payload = json.loads(path.read_text(encoding="utf-8"))
    values = payload.get("projects") if isinstance(payload, dict) else payload
    if not isinstance(values, list):
        raise ValueError("allowlist must be a JSON list or an object with projects")
    projects = []
    for item in values:
        value = item.get("project") if isinstance(item, dict) else item
        if not isinstance(value, str):
            continue
        project = Path(value).expanduser().resolve()
        if (project / CONFIG_RELATIVE).is_file():
            projects.append(project)
    return sorted(
        set(projects),
        key=lambda item: (len(item.parts), len(str(item))),
        reverse=True,
    )


def match_project(cwd_path: Path, projects: list[Path]) -> Path | None:
    """Return the most specific activated project containing cwd_path."""
    matches = [
        candidate
        for candidate in projects
        if cwd_path == candidate or candidate in cwd_path.parents
    ]
    return max(matches, key=lambda item: (len(item.parts), len(str(item))), default=None)


def _queue_snapshot() -> dict[str, dict[str, int]]:
    ov = Path.home() / "Library/Application Support/Digital Me/openviking/venv/bin/ov"
    result = subprocess.run(
        [str(ov), "status", "-o", "json"], text=True, capture_output=True, timeout=30
    )
    if result.returncode:
        raise RuntimeError(f"queue_status_failed:{result.stderr[:160]}")
    payload = json.loads(result.stdout)
    text = str((((payload.get("result") or {}).get("components") or {}).get("queue") or {}).get("status") or "")
    pattern = re.compile(
        r"\|\s*(Embedding|Semantic|Semantic-Nodes|ExternalParse|AddResource|SessionCommit)\s*\|"
        r"\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|"
    )
    queues = {
        match.group(1): {
            "pending": int(match.group(2)),
            "processing": int(match.group(3)),
            "processed": int(match.group(4)),
            "requeued": int(match.group(5)),
            "errors": int(match.group(6)),
            "total": int(match.group(7)),
        }
        for match in pattern.finditer(text)
    }
    if not queues:
        raise RuntimeError("queue_status_not_found")
    return queues


def _queue_error_delta(before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]) -> dict[str, int]:
    return {
        name: max(0, after.get(name, {}).get("errors", 0) - before.get(name, {}).get("errors", 0))
        for name in ("SessionCommit", "Embedding")
    }


def window_seconds(now: datetime | None = None) -> int:
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Shanghai"))
    if 8 <= local.hour < 23:
        return 0
    end_date = local.date() if local.hour < 8 else (local + timedelta(days=1)).date()
    end = datetime.combine(end_date, datetime.min.time(), tzinfo=local.tzinfo).replace(hour=8)
    return max(0, int((end - local).total_seconds()))


def _content_json(client: OVClient, uri: str) -> dict[str, Any]:
    body = client.read_content(uri)
    value = json.loads(body)
    if not isinstance(value, dict):
        raise RuntimeError("memory_diff_not_object")
    return value


def _active_message_count(session: dict[str, Any]) -> int:
    for key in ("message_count", "active_message_count"):
        value = session.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    messages = session.get("active_messages")
    if isinstance(messages, list):
        return len(messages)
    raise RuntimeError("session_active_message_count_unavailable")


def _archive_message_fingerprints(body: str) -> list[str]:
    fingerprints = []
    for line in body.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError("archive_messages_invalid_jsonl") from exc
        if not isinstance(value, dict):
            raise RuntimeError("archive_message_identity_unavailable")
        message = value.get("message") if isinstance(value.get("message"), dict) else value
        role = message.get("role")
        content = message.get("content")
        if content is None:
            content = message.get("parts")
        if isinstance(content, list):
            content = _text_blocks(content, {"text", "input_text", "output_text"})
        if role not in {"user", "assistant"} or not isinstance(content, str):
            raise RuntimeError("archive_message_identity_unavailable")
        sanitized, _reason = sanitize_text(content)
        if not sanitized:
            raise RuntimeError("archive_message_identity_unavailable")
        fingerprints.append(
            _message_fingerprint(
                {"role": role, "content": sanitized}, include_timestamp=False
            )
        )
    if not fingerprints:
        raise RuntimeError("archived_messages_empty")
    return fingerprints


def _archive_uri_from_reference(value: Any, history_uri: str) -> str | None:
    if not isinstance(value, str):
        return None
    match = re.search(r"/history/(archive_[^/]+)", value.rstrip("/"))
    if not match:
        return None
    uri = value[: match.end()]
    if uri.startswith(history_uri + "/") and "/" not in uri[len(history_uri) + 1 :]:
        return uri
    return None


def _latest_archive_candidates(
    client: OVClient, session_id: str, session: dict[str, Any]
) -> list[str]:
    session_uri = f"viking://user/default/sessions/{urllib.parse.quote(session_id, safe='')}"
    history_uri = session_uri + "/history"
    candidates: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, str):
            archive_uri = _archive_uri_from_reference(value, history_uri)
            if archive_uri:
                candidates.add(archive_uri)
        elif isinstance(value, dict):
            name = value.get("name")
            if isinstance(name, str) and re.fullmatch(r"archive_[^/]+", name):
                candidates.add(history_uri + "/" + name)
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(session)
    try:
        listing = client.list_content(history_uri)
    except RuntimeError as exc:
        if "404" not in str(exc) and not candidates:
            raise
    else:
        for item in listing:
            collect(item)
            name = item.get("name")
            if isinstance(name, str) and re.fullmatch(r"archive_[^/]+", name):
                candidates.add(history_uri + "/" + name)

    def order(uri: str) -> tuple[int, int | str]:
        name = uri.rsplit("/", 1)[-1]
        match = re.fullmatch(r"archive_(\d+)", name)
        return (1, int(match.group(1))) if match else (0, name)

    return sorted(candidates, key=order, reverse=True)


def _archive_acceptance(
    client: OVClient,
    session_id: str,
    archive_uri: str,
    *,
    expected_fingerprints: list[str] | None = None,
    require_empty_session: bool = False,
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    session = session if isinstance(session, dict) else client.get_session(session_id)
    if not isinstance(session, dict):
        raise RuntimeError("session_readback_invalid")
    active_messages = _active_message_count(session)
    if require_empty_session and active_messages != 0:
        raise RuntimeError("session_active_messages_remaining")
    listing = client.list_content(archive_uri)
    uris = {str(item.get("uri") or "") for item in listing}
    messages_uri = archive_uri.rstrip("/") + "/messages.jsonl"
    memory_diff_uri = archive_uri.rstrip("/") + "/memory_diff.json"
    if messages_uri not in uris or memory_diff_uri not in uris:
        raise RuntimeError("archive_files_missing")
    messages_body = client.read_content(messages_uri)
    if not messages_body.strip():
        raise RuntimeError("archived_messages_empty")
    archive_fingerprints = _archive_message_fingerprints(messages_body)
    _content_json(client, memory_diff_uri)
    if expected_fingerprints is not None:
        expected = [str(item) for item in expected_fingerprints if item]
        if not expected:
            raise RuntimeError("pending_message_identity_unavailable")
        actual_counts: dict[str, int] = {}
        for fingerprint in archive_fingerprints:
            actual_counts[fingerprint] = actual_counts.get(fingerprint, 0) + 1
        expected_counts: dict[str, int] = {}
        for fingerprint in expected:
            expected_counts[fingerprint] = expected_counts.get(fingerprint, 0) + 1
        if any(actual_counts.get(key, 0) < count for key, count in expected_counts.items()):
            raise RuntimeError("archive_pending_content_mismatch")
    return {
        "session_verified": True,
        "archive_verified": True,
        "messages_verified": True,
        "active_message_count": active_messages,
        "messages_uri": messages_uri,
        "memory_diff_uri": memory_diff_uri,
        "archive_fingerprints": archive_fingerprints,
    }


def _commit_acceptance(
    client: OVClient,
    state: dict[str, Any],
    commit: dict[str, Any],
    before_queue: dict[str, dict[str, int]],
    *,
    cursor_before: int,
    cursor_after: int,
    source_before: tuple[int, int],
    source_after: tuple[int, int],
) -> dict[str, Any]:
    status = str(commit.get("status") or "")
    if status not in {"completed", "ok", "skipped"}:
        raise RuntimeError(f"commit_not_completed:{status or 'unknown'}")
    archive_uri = str(commit.get("archive_uri") or state.get("in_flight_archive_uri") or "")
    if not archive_uri:
        raise RuntimeError("archive_uri_missing")
    archive_acceptance = _archive_acceptance(
        client,
        str(state["ov_session_id"]),
        archive_uri,
        require_empty_session=True,
    )
    memory_diff_uri = str(commit.get("memory_diff_uri") or archive_acceptance["memory_diff_uri"])
    memory_diff = _content_json(client, memory_diff_uri)
    reindex = _ensure_memory_reindex(client, state, commit)
    after_queue = _queue_snapshot()
    error_delta = _queue_error_delta(before_queue, after_queue)
    if any(error_delta.values()):
        raise RuntimeError(f"queue_error_delta:{error_delta}")
    if any(after_queue.get(name, {}).get(field, 0) for name in ("SessionCommit", "Embedding") for field in ("pending", "processing")):
        raise RuntimeError("queue_work_remaining")
    if cursor_after <= cursor_before:
        raise RuntimeError("cursor_not_advanced")
    if source_before != source_after:
        raise RuntimeError("source_transcript_changed_during_commit")
    summary = memory_diff.get("summary") if isinstance(memory_diff.get("summary"), dict) else {}
    return {
        "task_status": status,
        "task_id": commit.get("task_id"),
        "archive_uri": archive_uri,
        "memory_diff_uri": memory_diff_uri,
        "memory_diff_verified": True,
        **archive_acceptance,
        "memory_operations": sum(int(summary.get(key, 0) or 0) for key in ("total_adds", "total_updates", "total_deletes")),
        "memory_reindex_verified": True,
        "memory_reindex_status": reindex.get("status"),
        "memory_reindex_mode": str(reindex.get("mode") or "vectors_only"),
        "cursor_before": cursor_before,
        "cursor_after": cursor_after,
        "source_unchanged": True,
        "queue_error_delta": error_delta,
        "queue_work_after": 0,
    }


def _finish_state_success(state: dict[str, Any], commit: dict[str, Any], acceptance: dict[str, Any]) -> None:
    state["needs_commit"] = False
    state["last_commit"] = commit
    state["last_acceptance"] = acceptance
    state["last_success_at"] = now_iso()
    state["last_error"] = None
    state["retry_count"] = 0
    state["in_flight_task_id"] = None
    state["in_flight_started_at_epoch"] = 0
    state["last_archive_uri"] = acceptance.get("archive_uri")
    state["in_flight_archive_uri"] = None
    state["in_flight_reindex_task_id"] = None
    state["in_flight_reindex_started_at_epoch"] = 0
    state["pending_message_fingerprints"] = []
    save_state(state)


def _verify_recovery_queue(
    before_queue: dict[str, dict[str, int]] | None,
) -> dict[str, Any]:
    if before_queue is None:
        raise RuntimeError("queue_snapshot_missing")
    after_queue = _queue_snapshot()
    for name in ("SessionCommit", "Embedding"):
        if name not in before_queue or name not in after_queue:
            raise RuntimeError("queue_status_missing")
    error_delta = _queue_error_delta(before_queue, after_queue)
    if any(error_delta.values()):
        raise RuntimeError(f"queue_error_delta:{error_delta}")
    work_after = sum(
        after_queue.get(name, {}).get(field, 0)
        for name in ("SessionCommit", "Embedding")
        for field in ("pending", "processing")
    )
    if work_after:
        raise RuntimeError("queue_work_remaining")
    return {"queue_error_delta": error_delta, "queue_work_after": work_after}


def _verify_reindex_result(result: Any) -> dict[str, Any]:
    """Require an explicit successful memory reindex result."""
    if not isinstance(result, dict):
        raise RuntimeError("memory_reindex_failed")
    status = str(result.get("status") or "").lower()
    if status not in {"completed", "ok", "skipped"}:
        raise RuntimeError("memory_reindex_failed")
    return result


def _ensure_memory_reindex(
    client: OVClient,
    state: dict[str, Any],
    commit: dict[str, Any],
) -> dict[str, Any]:
    """Resume a known reindex task, or submit one new tracked task exactly once."""
    existing = commit.get("memory_reindex")
    if existing is not None:
        return _verify_reindex_result(existing)
    task_id = str(state.get("in_flight_reindex_task_id") or "")
    if task_id:
        result = client.wait_reindex_task(task_id)
    else:
        result = client.reindex_memories(
            on_created=lambda created: _record_reindex_created(state, created)
        )
    verified = _verify_reindex_result(result)
    state["last_reindex"] = dict(verified)
    return verified


def _uat_acceptance_ok(item: dict[str, Any]) -> bool:
    """Require the complete distinct-session UAT acceptance contract."""
    acceptance = item.get("acceptance") if isinstance(item.get("acceptance"), dict) else {}
    if item.get("state_needs_commit", item.get("needs_commit")) is not False:
        return False
    if not all(
        acceptance.get(key) is True
        for key in (
            "session_verified",
            "messages_verified",
            "archive_verified",
            "memory_diff_verified",
            "memory_reindex_verified",
            "source_unchanged",
            "canonical_unchanged",
        )
    ):
        return False
    if acceptance.get("memory_reindex_mode", "vectors_only") != "vectors_only":
        return False
    if acceptance.get("cursor_after") is not None:
        try:
            cursor_after = int(acceptance.get("cursor_after"))
            cursor_before = int(acceptance.get("cursor_before") or 0)
            # A pending commit recovery resumes messages whose transcript
            # cursor was advanced when they were uploaded. Its cursor should
            # remain stable after archive acceptance; a fresh chunk must move.
            # A rewind is never acceptable for either path.
            if cursor_after < cursor_before or (
                not item.get("recovery") and cursor_after == cursor_before
            ):
                return False
        except (TypeError, ValueError):
            return False
    elif not item.get("recovery"):
        return False
    status = str(acceptance.get("task_status") or "")
    # A legacy pending recovery may have no surviving task record.  Its
    # uniquely matched archive is the equivalent evidence; new chunks require
    # an explicitly completed task.
    if item.get("recovery"):
        task_ok = status in {"completed", "ok", "skipped"}
        task_ok = task_ok or bool(
            acceptance.get("archive_sequence_unique")
            and acceptance.get("identity_source") == "archive_to_transcript_sequence"
        )
    else:
        task_ok = status == "completed"
    if not task_ok:
        return False
    delta = acceptance.get("queue_error_delta")
    if not isinstance(delta, dict) or any(int(delta.get(name, 0) or 0) for name in ("SessionCommit", "Embedding")):
        return False
    try:
        if int(acceptance.get("queue_work_after", 0) or 0) != 0:
            return False
    except (TypeError, ValueError):
        return False
    return True


def verify_uat_command(args: argparse.Namespace) -> int:
    """Recheck a completed distinct-session UAT using OV GETs only.

    Recording a successful post-hoc verification changes only the local UAT
    receipt. The original reconcile report and its failure remain untouched.
    """
    state_file = state_root() / "reconcile-state.json"
    try:
        history = json.loads(state_file.read_text(encoding="utf-8"))
        report = history["last_run"]
        target = int(report["uat_target_sessions"])
        results = report["uat_session_results"]
        selected = set(report["uat_selected_sessions"])
        if not isinstance(results, list) or target <= 0 or len(results) != target:
            raise ValueError("uat_report_incomplete")
        hashes = [str(item.get("session_hash") or "") for item in results]
        if len(selected) != target or set(hashes) != selected or len(set(hashes)) != target:
            raise ValueError("uat_session_identity_mismatch")
        if any(not _uat_acceptance_ok(item) for item in results):
            raise ValueError("uat_original_acceptance_incomplete")
        if any(
            not item.get("session_hash") or item.get("session_hash") in selected
            for item in report.get("failed", [])
        ) or any(item.get("session_hash") in selected for item in report.get("blocked", [])):
            raise ValueError("uat_selected_failure_or_blocker")
        report_sha256 = hashlib.sha256(
            json.dumps(report, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        states: dict[str, dict[str, Any]] = {}
        for path in sorted((state_root() / "sessions/codex").glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            native_id = str(data.get("native_session_id") or "")
            if native_id and _session_hash(native_id) in selected:
                session_hash = _session_hash(native_id)
                if session_hash in states:
                    raise ValueError("uat_duplicate_local_state")
                states[session_hash] = data
        if set(states) != selected:
            raise ValueError("uat_local_state_missing")
        client = OVClient()
        verified = []
        for item in results:
            session_hash = str(item["session_hash"])
            state = states[session_hash]
            acceptance = item["acceptance"]
            archive_uri = str(acceptance.get("archive_uri") or "")
            session_id = str(state.get("ov_session_id") or "")
            if not session_id or not archive_uri.startswith(
                f"viking://user/default/sessions/{session_id}/history/archive_"
            ):
                raise ValueError(f"uat_archive_identity_mismatch:{session_hash}")
            if state.get("needs_commit") is not False:
                raise ValueError(f"uat_commit_still_pending:{session_hash}")
            if int(state.get("cursor") or 0) < int(acceptance["cursor_after"]):
                raise ValueError(f"uat_cursor_regressed:{session_hash}")
            archive = _archive_acceptance(
                client, session_id, archive_uri,
                expected_fingerprints=acceptance.get("archive_fingerprints"),
                require_empty_session=True,
            )
            if archive["memory_diff_uri"] != acceptance.get("memory_diff_uri"):
                raise ValueError(f"uat_memory_diff_identity_mismatch:{session_hash}")
            task_id = str(acceptance.get("task_id") or "")
            task = client.get_task(task_id) if task_id else {}
            if str(task.get("status") or "").lower() != "completed":
                raise ValueError(f"uat_commit_task_not_completed:{session_hash}")
            reindex = state.get("last_reindex") or (state.get("last_commit") or {}).get("memory_reindex") or {}
            reindex_id = str(reindex.get("task_id") or "")
            reindex_task = client.get_task(reindex_id) if reindex_id else {}
            reindex_result = reindex_task.get("result") or {}
            if (
                str(reindex_task.get("status") or "").lower() != "completed"
                or str(reindex_result.get("mode") or reindex_task.get("mode") or reindex.get("mode") or "") != "vectors_only"
            ):
                raise ValueError(f"uat_reindex_task_not_completed:{session_hash}")
            verified.append({
                "session_hash": session_hash,
                "result_type": item.get("result_type"),
                "cursor": int(state["cursor"]),
                "commit_task_id": task_id,
                "reindex_task_id": reindex_id,
                "archive_uri": archive_uri,
            })
        queues = _queue_snapshot()
        if any(
            queues.get(name, {}).get(field, 0)
            for name in ("SessionCommit", "Embedding")
            for field in ("pending", "processing")
        ):
            raise ValueError("uat_queue_work_remaining")
        previous = history.get("uat_verification") or {}
        verified_at = (
            previous.get("verified_at")
            if previous.get("report_sha256") == report_sha256 and previous.get("passed") is True
            else now_iso()
        )
        receipt = {
            "passed": True,
            "method": "posthoc_readback",
            "verified_at": verified_at,
            "original_run_completed_at": report.get("completed_at"),
            "report_sha256": report_sha256,
            "distinct_sessions": target,
            "sessions": verified,
            "queue_work_after": 0,
            "original_report_unchanged": True,
        }
        if args.record:
            history["uat_verification"] = receipt
            history["uat_passed_at"] = verified_at
            atomic_json(state_file, history)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(json.dumps({"passed": False, "reason": str(exc)}, ensure_ascii=False))
        return 2


def _latest_matching_archive(
    client: OVClient,
    session_id: str,
    session: dict[str, Any],
    expected_fingerprints: list[str],
    *,
    last_known_archive_uri: str | None = None,
) -> tuple[str, dict[str, Any]]:
    if not expected_fingerprints:
        raise RuntimeError("pending_message_identity_unavailable")
    failures = []
    for archive_uri in _latest_archive_candidates(client, session_id, session):
        try:
            newer_than_last = _archive_newer_than(
                archive_uri, last_known_archive_uri
            )
            if newer_than_last is False:
                raise RuntimeError("archive_not_newer")
            acceptance = _archive_acceptance(
                client,
                session_id,
                archive_uri,
                expected_fingerprints=expected_fingerprints,
                require_empty_session=True,
                session=session,
            )
            acceptance["archive_uri"] = archive_uri
            acceptance["archive_newer_than_last_known"] = newer_than_last
            return archive_uri, acceptance
        except (RuntimeError, json.JSONDecodeError) as exc:
            failures.append(str(exc))
    detail = failures[0] if failures else "session_history_archive_not_found"
    raise RuntimeError(f"latest_archive_not_verified:{detail}")


def recover_pending_state(
    client: OVClient,
    state: dict[str, Any],
    before_queue: dict[str, dict[str, int]] | None = None,
    *,
    legacy_identity: dict[str, Any] | None = None,
    persist_success: bool = True,
) -> dict[str, Any]:
    """Recover a pending commit using task or archive readback evidence.

    ``legacy_identity`` is a staged archive-to-transcript proof produced by
    ``_recover_legacy_cursor_from_archive``.  It lets an old state with no
    ``pending_message_fingerprints`` use the stronger archive sequence proof
    without recommitting an already-empty Session.  Success persistence can be
    deferred to the caller so source/canonical checks remain part of the same
    acceptance transaction.
    """
    task_id = str(state.get("in_flight_task_id") or (state.get("last_commit") or {}).get("task_id") or "")
    archive_uri = str(state.get("in_flight_archive_uri") or (state.get("last_commit") or {}).get("archive_uri") or "")
    commit = dict(state.get("last_commit") or {})
    task: dict[str, Any] = {}
    task_missing = not task_id
    if task_id:
        try:
            task = client.get_task(task_id)
        except RuntimeError as exc:
            if "404" not in str(exc):
                raise
            task_missing = True
    reported_task_id = task.get("task_id") or task.get("id")
    if reported_task_id is not None and task_id and str(reported_task_id) != task_id:
        raise RuntimeError("task_identity_changed_during_recovery")
    task_status = str(task.get("status") or "")
    active_task_states = {"queued", "pending", "running", "processing"}
    archive_recovery = False
    task_evidence = task_status or "missing"
    archive_acceptance: dict[str, Any] = {}
    queue_evidence: dict[str, Any] | None = None

    def use_legacy_archive(observed_status: str, recovered_from: str) -> None:
        nonlocal archive_recovery, task_evidence, archive_acceptance, commit
        if not legacy_identity:
            raise RuntimeError("pending_message_identity_unavailable")
        # Re-read Session state at the point of acceptance.  A legacy proof is
        # valid only while the active message set remains empty.
        session = client.get_session(str(state["ov_session_id"]))
        if _active_message_count(session) != 0:
            raise RuntimeError("session_active_messages_remaining")
        archive_uri_local = str(legacy_identity.get("archive_uri") or "")
        if not archive_uri_local:
            raise RuntimeError("archive_uri_missing")
        archive_acceptance = dict(legacy_identity.get("archive_acceptance") or {})
        archive_acceptance["archive_uri"] = archive_uri_local
        archive_acceptance["identity_source"] = legacy_identity.get(
            "identity_source", "archive_to_transcript_sequence"
        )
        archive_acceptance["archive_sequence_length"] = legacy_identity.get(
            "archive_sequence_length"
        )
        archive_acceptance["archive_sequence_unique"] = bool(
            legacy_identity.get("archive_sequence_unique")
        )
        archive_acceptance["archive_newer_than_last_known"] = legacy_identity.get(
            "archive_newer_than_last_known"
        )
        commit.update(
            {
                "task_id": task_id or commit.get("task_id"),
                "archive_uri": archive_uri_local,
                "recovered_from": recovered_from,
                "observed_task_status": observed_status,
            }
        )
        archive_recovery = True
        task_evidence = observed_status

    if task_missing:
        session = client.get_session(str(state["ov_session_id"]))
        if _active_message_count(session) > 0:
            if legacy_identity:
                raise RuntimeError("session_active_messages_remaining")
            commit = client.commit(
                str(state["ov_session_id"]),
                wait_seconds=COMMIT_WAIT_SECONDS,
                on_created=lambda created: _record_commit_created(state, created),
            )
            commit["recovered_from"] = "recommit_after_missing_task"
        elif legacy_identity:
            use_legacy_archive("missing", "archive_readback_legacy_cursor")
        else:
            accepted_archive_uri, archive_acceptance = _latest_matching_archive(
                client,
                str(state["ov_session_id"]),
                session,
                list(state.get("pending_message_fingerprints") or []),
                last_known_archive_uri=_last_known_archive_uri(state),
            )
            commit.update({
                "task_id": task_id or commit.get("task_id"),
                "archive_uri": accepted_archive_uri,
                "recovered_from": "archive_readback_missing_task",
                "observed_task_status": "missing",
            })
            archive_recovery = True
            task_evidence = "missing"
    elif task_status == "completed":
        task_result = task.get("result") if isinstance(task.get("result"), dict) else {}
        commit.update({
            "status": "completed",
            "task_id": task_id,
            "archive_uri": task_result.get("archive_uri") or task.get("archive_uri") or archive_uri,
            "memories_extracted": task_result.get("memories_extracted") or task.get("memories_extracted"),
        })
    elif task_status in {"failed", "cancelled"}:
        if legacy_identity:
            use_legacy_archive(task_status, "archive_readback_legacy_cursor")
        else:
            commit = client.commit(
                str(state["ov_session_id"]),
                wait_seconds=COMMIT_WAIT_SECONDS,
                on_created=lambda created: _record_commit_created(state, created),
            )
            commit["recovered_from"] = f"recommit_after_{task_status}"
    elif task_status in active_task_states:
        started = float(state.get("in_flight_started_at_epoch") or state.get("last_updated_epoch") or 0)
        if not started or time.time() - started < STALE_TASK_SECONDS:
            return {"status": "pending", "task_id": task_id, "task_status": task_status}
        time.sleep(RECOVERY_RECHECK_SECONDS)
        try:
            second_task = client.get_task(task_id)
        except RuntimeError as exc:
            if "404" not in str(exc):
                raise
            task_missing = True
            second_task = {}
        if not task_missing:
            reported_id = second_task.get("task_id") or second_task.get("id")
            if reported_id is not None and str(reported_id) != task_id:
                raise RuntimeError("task_identity_changed_during_recovery")
            second_status = str(second_task.get("status") or "")
            if second_status == "completed":
                task = second_task
                task_status = second_status
                task_result = task.get("result") if isinstance(task.get("result"), dict) else {}
                commit.update({
                    "status": "completed",
                    "task_id": task_id,
                    "archive_uri": task_result.get("archive_uri") or task.get("archive_uri") or archive_uri,
                    "memories_extracted": task_result.get("memories_extracted") or task.get("memories_extracted"),
                })
            elif second_status in {"failed", "cancelled"}:
                if legacy_identity:
                    use_legacy_archive(second_status, "archive_readback_legacy_cursor")
                else:
                    commit = client.commit(
                        str(state["ov_session_id"]),
                        wait_seconds=COMMIT_WAIT_SECONDS,
                        on_created=lambda created: _record_commit_created(state, created),
                    )
                    commit["recovered_from"] = f"recommit_after_{second_status}"
            elif second_status in active_task_states:
                if task_status in {"running", "processing"} and second_status in {"queued", "pending"}:
                    raise RuntimeError("task_status_regressed_during_recovery")
                if legacy_identity:
                    use_legacy_archive(
                        f"stable_reads:{task_status},{second_status}",
                        "archive_readback_legacy_cursor",
                    )
                    commit.update(
                        {
                            "task_id": task_id,
                            "status": second_status,
                            "task_status_first_read": task_status,
                            "task_status_second_read": second_status,
                        }
                    )
                else:
                    session = client.get_session(str(state["ov_session_id"]))
                    accepted_archive_uri, archive_acceptance = _latest_matching_archive(
                        client,
                        str(state["ov_session_id"]),
                        session,
                        list(state.get("pending_message_fingerprints") or []),
                        last_known_archive_uri=_last_known_archive_uri(state),
                    )
                    commit.update({
                        "task_id": task_id,
                        "status": second_status,
                        "archive_uri": accepted_archive_uri,
                        "recovered_from": "archive_readback_stale_task",
                        "observed_task_status": second_status,
                        "task_status_first_read": task_status,
                        "task_status_second_read": second_status,
                    })
                    archive_recovery = True
                    task_evidence = f"stable_reads:{task_status},{second_status}"
            else:
                return {"status": "pending", "task_id": task_id, "task_status": second_status or "unknown"}
        else:
            session = client.get_session(str(state["ov_session_id"]))
            if _active_message_count(session) > 0:
                if legacy_identity:
                    raise RuntimeError("session_active_messages_remaining")
                commit = client.commit(
                    str(state["ov_session_id"]),
                    wait_seconds=COMMIT_WAIT_SECONDS,
                    on_created=lambda created: _record_commit_created(state, created),
                )
                commit["recovered_from"] = "recommit_after_missing_task"
            elif legacy_identity:
                use_legacy_archive("missing", "archive_readback_legacy_cursor")
            else:
                accepted_archive_uri, archive_acceptance = _latest_matching_archive(
                    client,
                    str(state["ov_session_id"]),
                    session,
                    list(state.get("pending_message_fingerprints") or []),
                    last_known_archive_uri=_last_known_archive_uri(state),
                )
                commit.update({
                    "task_id": task_id,
                    "archive_uri": accepted_archive_uri,
                    "recovered_from": "archive_readback_missing_task",
                    "observed_task_status": "missing",
                })
                archive_recovery = True
                task_evidence = "missing_after_second_read"
    else:
        return {"status": "pending", "task_id": task_id, "task_status": task_status or "unknown"}

    if not archive_recovery and str(commit.get("status")) not in {"completed", "ok", "skipped"}:
        return {"status": "pending", "task_id": commit.get("task_id"), "task_status": commit.get("status")}
    accepted_archive_uri = str(commit.get("archive_uri") or archive_uri)
    if not archive_recovery:
        if not accepted_archive_uri:
            raise RuntimeError("archive_uri_missing")
        archive_acceptance = _archive_acceptance(
            client,
            str(state["ov_session_id"]),
            accepted_archive_uri,
            require_empty_session=True,
        )
    memory_diff_uri = str(
        archive_acceptance["memory_diff_uri"]
        if archive_recovery
        else commit.get("memory_diff_uri") or archive_acceptance["memory_diff_uri"]
    )
    _content_json(client, memory_diff_uri)
    reindex = _ensure_memory_reindex(client, state, commit)
    queue_error_delta = {"SessionCommit": 0, "Embedding": 0}
    queue_work_after = 0
    if archive_recovery:
        queue_evidence = _verify_recovery_queue(before_queue)
    elif before_queue is not None:
        queue_evidence = _verify_recovery_queue(before_queue)
    if queue_evidence is not None:
        queue_error_delta = dict(queue_evidence["queue_error_delta"])
        queue_work_after = int(queue_evidence["queue_work_after"])
    acceptance = {
        "task_status": commit.get("observed_task_status") or commit.get("status"),
        "task_evidence": task_evidence,
        "task_id": commit.get("task_id"),
        "archive_uri": accepted_archive_uri,
        "memory_diff_uri": memory_diff_uri,
        "memory_diff_verified": True,
        **archive_acceptance,
        "memory_reindex_verified": True,
        "memory_reindex_status": reindex.get("status"),
        "memory_reindex_mode": str(reindex.get("mode") or "vectors_only"),
        "queue_error_delta": queue_error_delta,
        "queue_work_after": queue_work_after,
        "recovered": True,
    }
    if persist_success:
        _finish_state_success(state, commit, acceptance)
    return {"status": "recovered", "acceptance": acceptance, "commit": dict(commit)}


def reconcile_sources(args: argparse.Namespace, projects: list[Path]) -> list[dict[str, Any]]:
    since = datetime.fromisoformat(args.since_date).replace(tzinfo=timezone.utc)
    chosen: dict[str, dict[str, Any]] = {}
    for path in iter_history_files("codex", since):
        native_id, cwd, source_class, started_at = history_identity("codex", path)
        if started_at is None or source_class in {"subagent", "automation"}:
            continue
        try:
            project = match_project(Path(cwd).expanduser().resolve(), projects)
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if project is None or bypass_reason(load_config(project), "codex", cwd, native_id):
            continue
        has_state = state_path("codex", native_id).is_file()
        if started_at < since and not has_state and mtime < since.timestamp():
            continue
        item = {
            "native_id": native_id,
            "path": path,
            "cwd": cwd,
            "project": project,
            "started_at": started_at,
            "mtime": mtime,
        }
        old = chosen.get(native_id)
        if old is None or (mtime, path.stat().st_size) > (old["mtime"], old["path"].stat().st_size):
            chosen[native_id] = item
    return sorted(chosen.values(), key=lambda item: (item["started_at"], item["native_id"]))


def _session_hash(native_session_id: str) -> str:
    return hashlib.sha256(str(native_session_id).encode("utf-8")).hexdigest()[:16]


def _is_cursor_identity_error(exc: BaseException) -> bool:
    return isinstance(exc, RuntimeError) and str(exc).startswith("cursor_identity_")


def _pending_commit_task_status(exc: BaseException) -> str | None:
    """Return an active commit status when acceptance timed out waiting for it."""
    if not isinstance(exc, RuntimeError):
        return None
    match = re.fullmatch(
        r"commit_not_completed:(queued|pending|running|processing)",
        str(exc).strip(),
    )
    return match.group(1) if match else None


def _reconcile_error_reason(exc: BaseException) -> str:
    """Return a bounded reason code without exposing paths, IDs, or server text."""
    message = str(exc).strip()
    if message.startswith("cursor_identity_"):
        parts = message.split(":", 1)
        reason = parts[0]
        if len(parts) == 2 and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", parts[1]):
            reason += ":" + parts[1]
        return reason
    return f"{type(exc).__name__}:session_read_failed"


def reconcile_inventory(sources: list[dict[str, Any]], idle_seconds: int) -> dict[str, Any]:
    pending_sessions = 0
    pending_messages = 0
    active_sessions = 0
    identity_unproven_sessions = 0
    identity_unproven: list[dict[str, Any]] = []
    read_failed_sessions = 0
    read_failed: list[dict[str, Any]] = []
    latest_mtime = 0.0
    now = time.time()
    for item in sources:
        latest_mtime = max(latest_mtime, float(item["mtime"]))
        if now - float(item["mtime"]) < idle_seconds:
            active_sessions += 1
            continue
        state = load_state("codex", str(item["native_id"]))
        if (
            int(state.get("cursor", 0)) > 0
            and not state.get("cursor_prefix_hash")
            and not state.get("cursor_fingerprints")
        ):
            identity_unproven_sessions += 1
            identity_unproven.append({
                "session_hash": _session_hash(str(item["native_id"])),
                "reason": "cursor_identity_unproven",
            })
            continue
        try:
            _messages, _cursor, _drops, available = read_incremental_chunk(
                item["path"],
                "codex",
                int(state.get("cursor", 0)),
                max_messages=1,
                cursor_fingerprints=state.get("cursor_fingerprints"),
                cursor_prefix_hash=state.get("cursor_prefix_hash"),
            )
        except RuntimeError as exc:
            if not str(exc).startswith("cursor_identity_"):
                read_failed_sessions += 1
                read_failed.append({
                    "session_hash": _session_hash(str(item["native_id"])),
                    "reason": _reconcile_error_reason(exc),
                })
                continue
            identity_unproven_sessions += 1
            identity_unproven.append({
                "session_hash": _session_hash(str(item["native_id"])),
                "reason": _reconcile_error_reason(exc),
            })
            continue
        except Exception as exc:
            read_failed_sessions += 1
            read_failed.append({
                "session_hash": _session_hash(str(item["native_id"])),
                "reason": _reconcile_error_reason(exc),
            })
            continue
        if available:
            pending_sessions += 1
            pending_messages += available
    return {
        "pending_sessions": pending_sessions,
        "pending_messages": pending_messages,
        "active_sessions": active_sessions,
        "identity_unproven_sessions": identity_unproven_sessions,
        "identity_unproven": identity_unproven,
        "read_failed_sessions": read_failed_sessions,
        "read_failed": read_failed,
        "latest_transcript_at": datetime.fromtimestamp(latest_mtime, timezone.utc).isoformat() if latest_mtime else None,
    }


def _is_transient_read_error(exc: BaseException) -> bool:
    """Identify read failures that can be deferred without changing state."""
    message = str(exc).lower()
    # Keep identity/provenance failures in the blocked bucket.  In particular,
    # ``pending_message_identity_unavailable`` is a permanent evidence gap,
    # not a transport outage.
    if "pending_message_identity" in message:
        return False
    if any(token in message for token in ("timeout", "timed out", "temporarily", "urlerror")):
        return True
    # OVClient's bounded retry error deliberately contains only endpoint and
    # final-cause metadata, so status-code classification is safe here.
    return bool(re.search(r"\b(?:408|425|429|500|502|503|504|521|522|523|524)\b", message))


def _preflight_identity_required(state: dict[str, Any], source: dict[str, Any] | None) -> bool:
    if source is None:
        return bool(state.get("needs_commit") and not state.get("pending_message_fingerprints"))
    try:
        return _cursor_requires_archive_recovery(source["path"], state) or bool(
            state.get("needs_commit") and not state.get("pending_message_fingerprints")
        )
    except (KeyError, OSError, TypeError, ValueError):
        return True


def _preflight_pending_state(
    client: OVClient,
    state: dict[str, Any],
    source: dict[str, Any] | None,
) -> dict[str, Any]:
    """Exercise pending Session read paths without any POST or local writes."""
    session_id = str(state.get("ov_session_id") or "")
    if not session_id:
        raise RuntimeError("session_readback_invalid")
    session = client.get_session(session_id)
    if not isinstance(session, dict):
        raise RuntimeError("session_readback_invalid")
    active_messages = _active_message_count(session)
    task_id = str(
        state.get("in_flight_task_id")
        or (state.get("last_commit") or {}).get("task_id")
        or ""
    )
    archive_uri = str(
        state.get("in_flight_archive_uri")
        or (state.get("last_commit") or {}).get("archive_uri")
        or ""
    )
    task: dict[str, Any] = {}
    task_missing = not task_id
    if task_id:
        try:
            value = client.get_task(task_id)
            task = value if isinstance(value, dict) else {}
        except RuntimeError as exc:
            if "404" not in str(exc):
                raise
            task_missing = True
    task_status = str(task.get("status") or "")
    if not archive_uri:
        task_result = task.get("result") if isinstance(task.get("result"), dict) else {}
        archive_uri = str(task_result.get("archive_uri") or task.get("archive_uri") or "")
    active_task_states = {"queued", "pending", "running", "processing"}
    # A fresh running task is a normal transient condition.  Deferring it is
    # important: it must not stop unrelated ready Sessions from being applied.
    if task_status in active_task_states:
        started = float(state.get("in_flight_started_at_epoch") or state.get("last_updated_epoch") or 0)
        if started and time.time() - started < STALE_TASK_SECONDS:
            return {
                "classification": "deferred_timeout",
                "reason": "task_not_terminal",
                "recovery": True,
                "task_status": task_status,
            }
        # For stale tasks, archive evidence may prove that the commit already
        # completed.  This remains read-only and lets apply recover safely.
        if active_messages == 0:
            expected = list(state.get("pending_message_fingerprints") or [])
            if expected:
                _latest_matching_archive(
                    client,
                    session_id,
                    session,
                    expected,
                    last_known_archive_uri=_last_known_archive_uri(state),
                )
            elif source is not None:
                _recover_legacy_cursor_from_archive(
                    client,
                    state,
                    source["path"],
                    "codex",
                    apply_state=False,
                    persist_state=False,
                    return_details=True,
                )
            else:
                raise RuntimeError("pending_message_identity_unavailable")
            return {"classification": "ready", "recovery": True, "task_status": task_status}
        return {"classification": "ready", "recovery": True, "task_status": task_status}

    if task_status in {"completed", "ok", "skipped"} and archive_uri:
        _archive_acceptance(
            client,
            session_id,
            archive_uri,
            require_empty_session=True,
            session=session,
        )
        return {"classification": "ready", "recovery": True, "task_status": task_status}

    # Missing/failed tasks can be recovered by archive evidence when the
    # active Session is empty.  If messages remain, apply may issue one
    # recommit; the preflight only verifies that the Session is readable.
    if active_messages > 0:
        return {"classification": "ready", "recovery": True, "task_status": task_status or "missing"}
    expected = list(state.get("pending_message_fingerprints") or [])
    if expected:
        _latest_matching_archive(
            client,
            session_id,
            session,
            expected,
            last_known_archive_uri=_last_known_archive_uri(state),
        )
        return {"classification": "ready", "recovery": True, "task_status": task_status or "missing"}
    if source is None:
        raise RuntimeError("pending_message_identity_unavailable")
    _recover_legacy_cursor_from_archive(
        client,
        state,
        source["path"],
        "codex",
        apply_state=False,
        persist_state=False,
        return_details=True,
    )
    return {"classification": "ready", "recovery": True, "task_status": task_status or "missing"}


def _public_preflight(preflight: dict[str, Any]) -> dict[str, Any]:
    """Drop internal native IDs from the report while retaining audit detail."""
    return {
        key: value
        for key, value in preflight.items()
        if not key.startswith("_")
    }


def reconcile_preflight(
    client: OVClient,
    sources: list[dict[str, Any]],
    *,
    idle_seconds: int = DEFAULT_IDLE_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Read-only classification of every pending/legacy Session.

    The returned ``_ready_native_ids``/``_by_native_id`` values are process
    local routing aids and are intentionally removed before serializing the
    report.  No state file is saved and no OpenViking mutation endpoint is
    called from this function.
    """
    reference = time.time() if now is None else float(now)
    source_by_id = {str(item.get("native_id")): item for item in sources}
    entries: list[dict[str, Any]] = []
    by_native_id: dict[str, dict[str, Any]] = {}
    state_paths = sorted((state_root() / "sessions/codex").glob("*.json"))
    state_ids: set[str] = set()
    for path in state_paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            native_id = str(raw.get("native_session_id") or "")
        except (OSError, json.JSONDecodeError):
            continue
        if native_id:
            state_ids.add(native_id)
    candidate_ids = set(source_by_id) | state_ids
    ready_ids: list[str] = []
    for native_id in sorted(candidate_ids):
        source = source_by_id.get(native_id)
        state = load_state("codex", native_id)
        source_class = str(
            (source or {}).get("source_class")
            or state.get("source_class")
            or ""
        ).lower()
        if source_class in {"subagent", "automation"}:
            continue
        pending = bool(state.get("needs_commit"))
        legacy = _preflight_identity_required(state, source)
        if not pending and not legacy:
            continue
        entry: dict[str, Any] = {
            "session_hash": _session_hash(native_id),
            "recovery": pending,
            "source_available": source is not None,
        }
        try:
            if pending:
                result = _preflight_pending_state(client, state, source)
            else:
                if source is None:
                    raise RuntimeError("cursor_identity_unproven:source_not_found")
                _recover_legacy_cursor_from_archive(
                    client,
                    state,
                    source["path"],
                    "codex",
                    apply_state=False,
                    persist_state=False,
                    return_details=True,
                )
                result = {"classification": "ready", "recovery": False}
            classification = str(result.get("classification") or "ready")
            entry.update({k: v for k, v in result.items() if k != "classification"})
        except Exception as exc:
            # Retry exhaustion may be wrapped by archive/identity helpers;
            # inspect transient markers first so one timed-out Session is
            # deferred rather than mislabeled as a permanent identity block.
            if _is_transient_read_error(exc):
                classification = "deferred_timeout"
            elif _is_cursor_identity_error(exc) or any(
                token in str(exc)
                for token in (
                    "archive_sequence",
                    "latest_archive_not_verified",
                    "archive_pending_content_mismatch",
                    "pending_message_identity",
                    "session_active_messages_remaining",
                )
            ):
                classification = "blocked_identity"
            else:
                classification = "hard_failure"
            entry["reason"] = _reconcile_error_reason(exc)
        entry["classification"] = classification
        by_native_id[native_id] = entry
        entries.append(entry)
        if classification == "ready":
            ready_ids.append(native_id)
    counts = {
        "ready": sum(1 for item in entries if item["classification"] == "ready"),
        "blocked_identity": sum(1 for item in entries if item["classification"] == "blocked_identity"),
        "deferred_timeout": sum(1 for item in entries if item["classification"] == "deferred_timeout"),
        "hard_failure": sum(1 for item in entries if item["classification"] == "hard_failure"),
    }
    return {
        "sessions": entries,
        "counts": counts,
        "ready_count": counts["ready"],
        "blocked_identity_count": counts["blocked_identity"],
        "deferred_timeout_count": counts["deferred_timeout"],
        "hard_failure_count": counts["hard_failure"],
        "blocked_count": counts["blocked_identity"],
        "deferred_count": counts["deferred_timeout"],
        "_ready_native_ids": ready_ids,
        "_by_native_id": by_native_id,
    }


def _transcript_fingerprint_entries(
    transcript: Path, agent: str
) -> list[tuple[str, str, int]]:
    parser = PARSERS[agent]
    entries: list[tuple[str, str, int]] = []
    try:
        with transcript.open("rb") as handle:
            while True:
                raw = handle.readline()
                if not raw or not raw.endswith(b"\n"):
                    break
                end_offset = handle.tell()
                try:
                    obj = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(obj, dict):
                    continue
                for message in parser(obj):
                    if message.get("dropped"):
                        continue
                    entries.append((
                        _message_fingerprint(message),
                        _message_fingerprint(message, include_timestamp=False),
                        end_offset,
                    ))
    except OSError as exc:
        raise RuntimeError("cursor_identity_unproven") from exc
    return entries


def _latest_readable_archive_messages(
    client: OVClient, session_id: str, session: dict[str, Any]
) -> tuple[str, list[str]]:
    archive_uri, acceptance = _latest_readable_archive(
        client, session_id, session, require_empty_session=True
    )
    return archive_uri, list(acceptance.get("archive_fingerprints") or [])


def _latest_readable_archive(
    client: OVClient,
    session_id: str,
    session: dict[str, Any],
    *,
    require_empty_session: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Return the newest archive whose required files can be read and verified."""
    failures = []
    for archive_uri in _latest_archive_candidates(client, session_id, session):
        try:
            acceptance = _archive_acceptance(
                client,
                session_id,
                archive_uri,
                require_empty_session=require_empty_session,
                session=session,
            )
            acceptance["archive_uri"] = archive_uri
            return archive_uri, acceptance
        except (RuntimeError, json.JSONDecodeError) as exc:
            failures.append(str(exc))
    detail = failures[0] if failures else "session_history_archive_not_found"
    raise RuntimeError(f"cursor_identity_unproven:{detail}")


def _cursor_requires_archive_recovery(transcript: Path, state: dict[str, Any]) -> bool:
    cursor = int(state.get("cursor", 0))
    if cursor <= 0:
        return False
    try:
        size = transcript.stat().st_size
    except OSError:
        return True
    if cursor > size:
        return True
    expected_prefix = state.get("cursor_prefix_hash")
    if expected_prefix:
        return _cursor_prefix_hash(transcript, cursor) != expected_prefix
    # A legacy byte cursor without any identity evidence cannot distinguish an
    # unchanged transcript from a longer rotated/replaced transcript.
    return not state.get("cursor_fingerprints")


def _archive_number(uri: Any) -> int | None:
    if not isinstance(uri, str):
        return None
    match = re.fullmatch(r"archive_(\d+)", uri.rstrip("/").rsplit("/", 1)[-1])
    return int(match.group(1)) if match else None


def _last_known_archive_uri(state: dict[str, Any]) -> str | None:
    values = [
        state.get("last_archive_uri"),
        state.get("in_flight_archive_uri"),
        (state.get("last_commit") or {}).get("archive_uri")
        if isinstance(state.get("last_commit"), dict)
        else None,
    ]
    known = [value for value in values if isinstance(value, str) and value]
    if not known:
        return None
    numbered = [(number, value) for value in known if (number := _archive_number(value)) is not None]
    if numbered:
        return max(numbered, key=lambda item: item[0])[1]
    return known[0]


def _archive_newer_than(candidate_uri: str, previous_uri: str | None) -> bool | None:
    """Compare archive generations when both URIs expose a numeric suffix."""
    if not previous_uri:
        return None
    candidate_number = _archive_number(candidate_uri)
    previous_number = _archive_number(previous_uri)
    if candidate_number is None or previous_number is None:
        if candidate_uri.rstrip("/") == previous_uri.rstrip("/"):
            return False
        return None
    return candidate_number > previous_number


def _archive_to_transcript_identity(
    client: OVClient,
    state: dict[str, Any],
    transcript: Path,
    agent: str = "codex",
    *,
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read one verified archive and map its message sequence to the transcript."""
    session_id = str(state["ov_session_id"])
    session = session if isinstance(session, dict) else client.get_session(session_id)
    if not isinstance(session, dict):
        raise RuntimeError("session_readback_invalid")
    archive_uri, archive_acceptance = _latest_readable_archive(
        client,
        session_id,
        session,
        require_empty_session=True,
    )
    archive_fingerprints = list(archive_acceptance.get("archive_fingerprints") or [])
    source_entries = _transcript_fingerprint_entries(transcript, agent)
    source_fingerprints = [entry[1] for entry in source_entries]
    sequence_length = len(archive_fingerprints)
    if sequence_length == 0 or sequence_length > len(source_fingerprints):
        raise RuntimeError("cursor_identity_unproven:archive_sequence_not_found")
    matches = [
        start
        for start in range(len(source_fingerprints) - sequence_length + 1)
        if source_fingerprints[start : start + sequence_length] == archive_fingerprints
    ]
    if len(matches) > 1:
        raise RuntimeError("cursor_identity_ambiguous:archive_sequence_repeats")
    if not matches:
        raise RuntimeError("cursor_identity_unproven:archive_sequence_not_found")
    newer_than_last = _archive_newer_than(
        archive_uri, _last_known_archive_uri(state)
    )
    reused_completed_archive = False
    if newer_than_last is False:
        # Cursor-only migration can reuse the already completed archive when
        # it is the sole archive and proves the exact prefix of this source.
        # Pending commits must still prove a NEW archive, or they could be
        # incorrectly closed against an earlier commit.
        last_commit = state.get("last_commit") or {}
        candidates = _latest_archive_candidates(client, session_id, session)
        reused_completed_archive = (
            not state.get("needs_commit")
            and isinstance(last_commit, dict)
            and str(last_commit.get("status") or "") in {"completed", "ok"}
            and str(last_commit.get("archive_uri") or "") == archive_uri
            and len(candidates) == 1
            and matches[0] == 0
            and not state.get("in_flight_task_id")
            and not state.get("in_flight_archive_uri")
        )
        if not reused_completed_archive:
            raise RuntimeError("cursor_identity_unproven:archive_not_newer")
    end_index = matches[0] + sequence_length - 1
    cursor = source_entries[end_index][2]
    cursor_fingerprints = [
        entry[0]
        for entry in source_entries[
            max(0, end_index - CURSOR_FINGERPRINT_WINDOW + 1) : end_index + 1
        ]
    ]
    return {
        "archive_uri": archive_uri,
        "archive_fingerprints": archive_fingerprints,
        "archive_acceptance": archive_acceptance,
        "archive_sequence_length": sequence_length,
        "archive_sequence_unique": True,
        "archive_newer_than_last_known": newer_than_last,
        "reused_completed_archive": reused_completed_archive,
        "source_entries": source_entries,
        "cursor": cursor,
        "cursor_fingerprints": cursor_fingerprints,
        "cursor_prefix_hash": _cursor_prefix_hash(transcript, cursor),
        "identity_source": "archive_to_transcript_sequence",
    }


def _recover_legacy_cursor_from_archive(
    client: OVClient,
    state: dict[str, Any],
    transcript: Path,
    agent: str = "codex",
    *,
    persist_state: bool = False,
    apply_state: bool = True,
    return_details: bool = False,
) -> bool | dict[str, Any]:
    """Migrate a legacy byte cursor only when archive messages map uniquely to source."""
    legacy_pending_without_identity = bool(state.get("needs_commit")) and not bool(
        state.get("pending_message_fingerprints")
    )
    if not _cursor_requires_archive_recovery(transcript, state) and not legacy_pending_without_identity:
        return {} if return_details else False
    if state.get("cursor_fingerprints"):
        return {} if return_details else False
    identity = _archive_to_transcript_identity(client, state, transcript, agent)
    candidate = dict(state)
    candidate.update(
        {
            "cursor": identity["cursor"],
            "cursor_fingerprints": list(identity["cursor_fingerprints"]),
            "cursor_prefix_hash": identity["cursor_prefix_hash"],
            "last_archive_uri": identity["archive_uri"],
        }
    )
    if apply_state:
        state.update(candidate)
    if persist_state:
        save_state(state if apply_state else candidate)
    if return_details:
        identity["state_candidate"] = candidate
        return identity
    return True


def _finish_legacy_identity_success(
    state: dict[str, Any],
    identity: dict[str, Any],
    *,
    source_unchanged: bool = True,
    canonical_unchanged: bool = True,
) -> dict[str, Any]:
    """Persist a cursor-only legacy migration after its readback checks pass."""
    state.update(identity.get("state_candidate") or {})
    archive_acceptance = dict(identity.get("archive_acceptance") or {})
    acceptance = {
        **archive_acceptance,
        "archive_uri": identity.get("archive_uri"),
        "identity_source": identity.get(
            "identity_source", "archive_to_transcript_sequence"
        ),
        "archive_sequence_length": identity.get("archive_sequence_length"),
        "archive_sequence_unique": bool(identity.get("archive_sequence_unique")),
        "archive_newer_than_last_known": identity.get(
            "archive_newer_than_last_known"
        ),
        "reused_completed_archive": bool(identity.get("reused_completed_archive")),
        "source_unchanged": source_unchanged,
        "canonical_unchanged": canonical_unchanged,
        "recovered": True,
    }
    # This is a local cursor identity repair, not a new OV commit. Preserve
    # the real last_commit and its completion time; do not make OV freshness
    # look newer merely because local metadata was repaired.
    state["last_acceptance"] = acceptance
    state["last_identity_recovered_at"] = now_iso()
    state["last_archive_uri"] = identity.get("archive_uri")
    state["last_error"] = None
    state["retry_count"] = 0
    save_state(state)
    return acceptance


def canonical_snapshot(projects: list[Path]) -> dict[str, tuple[int, int]]:
    """Bounded read-only fingerprint of files Session reconcile must never change."""
    snapshot: dict[str, tuple[int, int]] = {}
    for project in projects:
        candidates = [
            project / "AGENTS.md",
            project / ".digital-me/runtime-manifest.md",
            project / CONFIG_RELATIVE,
        ]
        for root in (project / "context", project / "private/persona"):
            if root.is_dir():
                candidates.extend(path for path in root.rglob("*") if path.is_file())
        for path in candidates:
            try:
                stat = path.stat()
            except OSError:
                continue
            snapshot[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return snapshot


def select_uat_sessions(
    sources: list[dict[str, Any]],
    preflight: dict[str, Any],
    *,
    count: int,
    idle_seconds: int,
    now: float | None = None,
) -> list[str]:
    """Select distinct idle user Sessions eligible for one bounded UAT chunk."""
    if count <= 0:
        return []
    reference = time.time() if now is None else float(now)
    by_id = preflight.get("_by_native_id") if isinstance(preflight, dict) else {}
    ready = set(preflight.get("_ready_native_ids") or []) if isinstance(preflight, dict) else set()
    selected: list[str] = []
    # Pending/legacy Sessions are selected only after their read-only preflight
    # has proved that recovery is possible.  Normal Sessions are checked for a
    # local unread message without touching state or OpenViking.
    for item in sorted(sources, key=lambda value: (value.get("started_at") or "", str(value.get("native_id")))):
        native_id = str(item.get("native_id") or "")
        if not native_id or native_id in selected:
            continue
        if str(item.get("source_class") or "").lower() in {"subagent", "automation"}:
            continue
        if reference - float(item.get("mtime") or 0) < idle_seconds:
            continue
        candidate = by_id.get(native_id) if isinstance(by_id, dict) else None
        if candidate is not None:
            if candidate.get("classification") != "ready":
                continue
            # A legacy cursor-only identity migration has no new chunk to
            # process; only a pending recovery may count as a recovery UAT.
            if not candidate.get("recovery"):
                continue
            selected.append(native_id)
            if len(selected) >= count:
                return selected
            continue
        state = load_state("codex", native_id)
        if state.get("needs_commit") or _cursor_requires_archive_recovery(item["path"], state):
            continue
        try:
            _messages, _cursor, _drops, available = read_incremental_chunk(
                item["path"],
                "codex",
                int(state.get("cursor", 0)),
                max_messages=1,
                cursor_fingerprints=state.get("cursor_fingerprints"),
                cursor_prefix_hash=state.get("cursor_prefix_hash"),
            )
        except Exception:
            continue
        if available:
            selected.append(native_id)
            if len(selected) >= count:
                return selected
    # Include pending states whose transcript is not present in the source
    # inventory when their preflight proved archive recovery is possible.
    for native_id in sorted(ready):
        if native_id in selected:
            continue
        source = next((item for item in sources if str(item.get("native_id") or "") == native_id), None)
        if source is not None and reference - float(source.get("mtime") or 0) < idle_seconds:
            continue
        candidate = by_id.get(native_id) if isinstance(by_id, dict) else None
        if candidate and candidate.get("recovery"):
            selected.append(native_id)
            if len(selected) >= count:
                break
    return selected


def _finalize_reconcile_run(
    report: dict[str, Any],
    sources: list[dict[str, Any]],
    inventory_after: dict[str, Any],
    *,
    uat_chunks: int,
    uat_sessions: int,
) -> int:
    """Persist and print a reconcile report after apply or an early failure."""
    if uat_sessions > 0:
        uat_results = list(report.get("uat_session_results") or [])
        selected_hashes = {
            str(value)
            for value in (report.get("uat_selected_sessions") or [])
            if value
        }
        distinct_hashes = {
            str(item.get("session_hash"))
            for item in uat_results
            if item.get("session_hash")
        }
        # Preflight blockers for Sessions outside the explicit UAT target stay
        # visible in the report and still affect the overall return code, but
        # they must not invalidate a complete, independently accepted UAT set.
        selected_failures = [
            item
            for item in (report.get("failed") or [])
            if not item.get("session_hash")
            or str(item.get("session_hash")) in selected_hashes
        ]
        selected_blockers = [
            item
            for item in (report.get("blocked") or [])
            if str(item.get("session_hash") or "") in selected_hashes
        ]
        report["uat_distinct_session_count"] = len(distinct_hashes)
        report["uat_passed"] = (
            not selected_failures
            and not selected_blockers
            and len(distinct_hashes) == uat_sessions
            and len(uat_results) == uat_sessions
            and all(_uat_acceptance_ok(item) for item in uat_results)
        )
        if report["uat_passed"]:
            report["uat_checkpoint"] = "passed"
    elif uat_chunks > 0:
        accepted_chunks = report["processed"][:uat_chunks]
        accepted_hashes = {
            str(item.get("session_hash"))
            for item in accepted_chunks
            if item.get("session_hash")
        }
        report["uat_distinct_session_count"] = len(accepted_hashes)
        # An unrelated legacy identity blocker must not erase evidence that
        # the first UAT chunks passed their own full acceptance contract.
        report["uat_passed"] = (
            len(accepted_chunks) == uat_chunks
            and all(_uat_acceptance_ok(item) for item in accepted_chunks)
            and not any(
                str(item.get("session_hash") or "") in accepted_hashes
                for item in (report.get("failed") or []) + (report.get("blocked") or [])
            )
        )
        if report["uat_passed"]:
            report["uat_checkpoint"] = "passed"
    else:
        report["uat_distinct_session_count"] = 0
        report["uat_passed"] = False
    if (uat_chunks > 0 or uat_sessions > 0) and not report["uat_passed"]:
        report["uat_checkpoint"] = (
            "failed" if report["failed"] or report["blocked"] else "pending"
        )
    report["status"] = "failed" if report["failed"] else "completed"
    if report["blocked"] and not report["failed"]:
        report["status"] = "completed_with_blocked"
    report["completed_at"] = now_iso()
    state_file = state_root() / "reconcile-state.json"
    try:
        history = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        history = {"schema_version": 1, "runs": [], "uat_passed_at": None, "consecutive_fresh_days": 0}
    if report["uat_passed"] and not history.get("uat_passed_at"):
        history["uat_passed_at"] = report["completed_at"]
    latest_transcript = inventory_after.get("latest_transcript_at")
    latest_success = max((str(item.get("last_success_at") or "") for item in (load_state("codex", str(src["native_id"])) for src in sources)), default="") or None
    lag = None
    if latest_transcript and latest_success:
        lag = max(0, int((datetime.fromisoformat(latest_transcript) - datetime.fromisoformat(latest_success)).total_seconds()))
    fresh = (
        inventory_after["pending_sessions"] == 0
        and inventory_after["identity_unproven_sessions"] == 0
        and lag is not None
        and lag <= 86400
    )
    history["consecutive_fresh_days"] = int(history.get("consecutive_fresh_days") or 0) + 1 if fresh else 0
    history["last_run"] = {**report, "latest_ov_session_at": latest_success, "freshness_lag_seconds": lag}
    runs = list(history.get("runs") or [])
    runs.append(history["last_run"])
    history["runs"] = runs[-30:]
    atomic_json(state_file, history)
    print(json.dumps(history["last_run"], ensure_ascii=False, indent=2))
    # The explicit distinct-session UAT is an acceptance gate: an incomplete
    # target is a non-zero result even when no individual Session failed.  The
    # legacy chunk-count mode keeps its historical return behavior.
    return 2 if report["failed"] or report["blocked"] or (
        uat_sessions > 0 and not report["uat_passed"]
    ) else 0


def _manual_uat_limits(
    args: argparse.Namespace,
    uat_sessions: int,
) -> tuple[tuple[int, int, int] | None, str | None]:
    """Resolve bounded manual-UAT limits and reject unsafe combinations."""
    if uat_sessions <= 0:
        return None, "manual_uat_requires_uat_sessions"
    limits = {
        "max_chunks": (uat_sessions, DEFAULT_RECONCILE_CHUNKS),
        "max_messages": (uat_sessions * MAX_BATCH, DEFAULT_RECONCILE_MESSAGES),
        "max_runtime": (MANUAL_UAT_MAX_RUNTIME_SECONDS, DEFAULT_RECONCILE_RUNTIME),
    }
    provided = getattr(args, "_provided_reconcile_options", None)
    # Namespaces constructed directly by callers/tests have no argparse
    # provenance marker; treat their supplied values as explicit constraints.
    if provided is None:
        provided = set(limits)
    resolved: dict[str, int] = {}
    for name, (cap, default) in limits.items():
        try:
            raw = int(getattr(args, name))
        except (AttributeError, TypeError, ValueError):
            return None, f"manual_uat_invalid_{name}"
        value = raw if name in provided else min(default, cap)
        if value <= 0:
            return None, f"manual_uat_invalid_{name}"
        if value > cap:
            return None, f"manual_uat_{name}_exceeds_limit"
        resolved[name] = value
    return (
        resolved["max_chunks"],
        resolved["max_messages"],
        resolved["max_runtime"],
    ), None


def _manual_uat_invalid(reason: str) -> int:
    """Emit a bounded validation result without reading or mutating sources."""
    print(json.dumps({"ok": False, "status": "invalid", "reason": reason}))
    return 2


def reconcile_command(args: argparse.Namespace) -> int:
    manual_uat = bool(getattr(args, "manual_uat", False))
    uat_chunks = max(0, int(getattr(args, "uat_chunks", 0)))
    uat_sessions = max(0, int(getattr(args, "uat_sessions", 0)))
    if manual_uat:
        manual_limits, invalid_reason = _manual_uat_limits(args, uat_sessions)
        if invalid_reason:
            return _manual_uat_invalid(invalid_reason)
        assert manual_limits is not None
        max_chunks, max_messages, max_runtime = manual_limits
    else:
        max_chunks = max(1, min(int(args.max_chunks), DEFAULT_RECONCILE_CHUNKS))
        max_messages = max(1, min(int(args.max_messages), DEFAULT_RECONCILE_MESSAGES))
        max_runtime = max(1, min(int(args.max_runtime), DEFAULT_RECONCILE_RUNTIME))
    chunk_size = max(1, min(int(args.chunk_size), DEFAULT_RECONCILE_CHUNK))
    idle_seconds = max(int(args.idle_seconds), DEFAULT_IDLE_SECONDS)
    remaining_window = window_seconds()
    if (
        not args.dry_run
        and not manual_uat
        and remaining_window < RECONCILE_MIN_REMAINING_SECONDS
    ):
        print(json.dumps({"ok": True, "status": "deferred", "reason": "outside_window_or_insufficient_time", "window_seconds": remaining_window}))
        return 0
    projects = load_allowlist(args.allowlist, args.scan_root.expanduser().resolve())
    sources = reconcile_sources(args, projects)
    source_by_native_id = {str(item["native_id"]): item for item in sources}
    canonical_before = canonical_snapshot(projects)
    inventory_before = reconcile_inventory(sources, idle_seconds)
    report: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": now_iso(),
        "mode": "dry-run" if args.dry_run else "apply",
        "manual_uat": manual_uat,
        "activated_projects": len(projects),
        "sources": len(sources),
        "limits": {"chunk_size": chunk_size, "max_chunks": max_chunks, "max_messages": max_messages, "max_runtime": max_runtime, "idle_seconds": idle_seconds},
        "inventory_before": inventory_before,
        "preflight": {
            "sessions": [],
            "counts": {"ready": 0, "blocked_identity": 0, "deferred_timeout": 0, "hard_failure": 0},
            "ready_count": 0,
            "blocked_identity_count": 0,
            "deferred_timeout_count": 0,
            "hard_failure_count": 0,
        },
        "preflight_ready_count": 0,
        "preflight_blocked_identity_count": 0,
        "preflight_deferred_timeout_count": 0,
        "preflight_hard_failure_count": 0,
        "preflight_blocked_count": 0,
        "preflight_deferred_count": 0,
        "recovered": [],
        "identity_recovered": [],
        "blocked": [],
        "deferred": [],
        "hard_failures": [],
        "processed": [],
        "failed": [],
        "chunks_processed": 0,
        "messages_processed": 0,
        "uat_required": uat_chunks > 0 or uat_sessions > 0,
        "uat_target_sessions": uat_sessions,
        "uat_selected_sessions": [],
        "uat_session_results": [],
        "uat_distinct_session_count": 0,
        "uat_passed": False,
        "uat_checkpoint": "pending" if (uat_chunks > 0 or uat_sessions > 0) else "not_required",
    }
    if args.dry_run:
        report["status"] = "dry_run"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    client = OVClient(memory_types=["preferences", "entities", "events", "profile"])
    preflight = reconcile_preflight(client, sources, idle_seconds=idle_seconds)
    report["preflight"] = _public_preflight(preflight)
    report["preflight_ready_count"] = int(preflight.get("ready_count") or 0)
    report["preflight_blocked_identity_count"] = int(preflight.get("blocked_identity_count") or 0)
    report["preflight_deferred_timeout_count"] = int(preflight.get("deferred_timeout_count") or 0)
    report["preflight_hard_failure_count"] = int(preflight.get("hard_failure_count") or 0)
    report["preflight_blocked_count"] = int(preflight.get("blocked_count") or 0)
    report["preflight_deferred_count"] = int(preflight.get("deferred_count") or 0)
    blocked_cursor_sessions: set[str] = set()
    # Identity blockers remain visible as bounded blocked results; hard
    # failures stop apply before any mutation.  Deferred read timeouts are
    # isolated to their Session and deliberately do not set report["failed"].
    for entry in preflight.get("sessions") or []:
        classification = entry.get("classification")
        if classification == "blocked_identity":
            report["blocked"].append({
                "session_hash": entry.get("session_hash"),
                "reason": entry.get("reason") or "cursor_identity_unproven",
            })
        elif classification == "hard_failure":
            failure = {
                "session_hash": entry.get("session_hash"),
                "reason": entry.get("reason") or "preflight_hard_failure",
                "phase": "preflight",
            }
            report["hard_failures"].append(failure)
            report["failed"].append(failure)
        elif classification == "deferred_timeout":
            report["deferred"].append({
                "session_hash": entry.get("session_hash"),
                "reason": entry.get("reason") or "read_timeout_or_transient",
                "phase": "preflight",
            })
    if report["preflight_hard_failure_count"] > 0:
        # A hard read failure invalidates the apply precondition globally.  Do
        # not select, recover, capture, or otherwise mutate any Session after
        # this point; finalize the read-only report directly.
        report["inventory_after"] = inventory_before
        return _finalize_reconcile_run(
            report,
            sources,
            inventory_before,
            uat_chunks=uat_chunks,
            uat_sessions=uat_sessions,
        )
    uat_selected_ids = select_uat_sessions(
        sources,
        preflight,
        count=uat_sessions,
        idle_seconds=idle_seconds,
    )
    report["uat_selected_sessions"] = [_session_hash(value) for value in uat_selected_ids]
    uat_selected_set = set(uat_selected_ids)
    processed_uat_ids: set[str] = set()
    chunks_attempted = 0
    messages_attempted = 0
    preflight_by_id = preflight.get("_by_native_id") or {}
    deferred_sessions = {
        native_id
        for native_id, entry in preflight_by_id.items()
        if entry.get("classification") == "deferred_timeout"
    }
    blocked_cursor_sessions.update(
        native_id
        for native_id, entry in preflight_by_id.items()
        if entry.get("classification") in {"blocked_identity", "hard_failure", "deferred_timeout"}
    )
    deadline = (
        time.monotonic() + max_runtime
        if manual_uat
        else time.monotonic() + min(max_runtime, max(0, remaining_window - 120))
    )
    for path in sorted((state_root() / "sessions/codex").glob("*.json")):
        try:
            persisted = json.loads(path.read_text(encoding="utf-8"))
            native_id = str(persisted.get("native_session_id") or "")
            if not native_id:
                continue
            state = load_state("codex", native_id)
        except (OSError, json.JSONDecodeError):
            continue
        if not state.get("needs_commit"):
            continue
        native_id = str(state.get("native_session_id") or native_id)
        if native_id in blocked_cursor_sessions:
            continue
        if uat_sessions > 0 and native_id not in uat_selected_set:
            continue
        legacy_identity: dict[str, Any] | None = None
        recovery_cursor_before = int(state.get("cursor", 0))
        try:
            source = source_by_native_id.get(native_id)
            before_queue = _queue_snapshot()
            if source:
                source_stat_before = source["path"].stat()
                source_before = (
                    source_stat_before.st_size,
                    source_stat_before.st_mtime_ns,
                )
                try:
                    if (
                        _cursor_requires_archive_recovery(source["path"], state)
                        or (
                            state.get("needs_commit")
                            and not state.get("pending_message_fingerprints")
                        )
                    ):
                        recovered = _recover_legacy_cursor_from_archive(
                            client,
                            state,
                            source["path"],
                            "codex",
                            persist_state=False,
                            apply_state=False,
                            return_details=True,
                        )
                        if recovered:
                            legacy_identity = recovered
                except Exception as exc:
                    blocked_cursor_sessions.add(native_id)
                    report["blocked"].append({
                        "session_hash": _session_hash(native_id),
                        "reason": _reconcile_error_reason(exc),
                    })
                    continue
            outcome = recover_pending_state(
                client,
                state,
                before_queue,
                legacy_identity=legacy_identity,
                persist_success=False,
            )
            if outcome.get("status") == "pending":
                # A read-only preflight may race with a task that is still
                # running.  Defer this Session and keep independent UAT
                # candidates eligible.
                deferred_sessions.add(native_id)
                report["deferred"].append({
                    "session_hash": _session_hash(native_id),
                    "reason": "task_not_terminal",
                    "phase": "recover",
                })
                continue
            if source:
                source_stat_after = source["path"].stat()
                if (source_stat_after.st_size, source_stat_after.st_mtime_ns) != source_before:
                    raise RuntimeError("source_transcript_changed_during_recovery")
            if canonical_snapshot(projects) != canonical_before:
                raise RuntimeError("canonical_files_changed_during_reconcile")
            if isinstance(outcome.get("acceptance"), dict):
                outcome["acceptance"]["canonical_unchanged"] = True
                outcome["acceptance"]["source_unchanged"] = True
            if legacy_identity:
                state.update(legacy_identity.get("state_candidate") or {})
                report["identity_recovered"].append({
                    "session_hash": _session_hash(native_id),
                    "archive_uri": legacy_identity.get("archive_uri"),
                })
            commit = outcome.pop("commit", None) or dict(state.get("last_commit") or {})
            if isinstance(outcome.get("acceptance"), dict):
                outcome["acceptance"].setdefault("cursor_before", recovery_cursor_before)
                outcome["acceptance"].setdefault("cursor_after", int((legacy_identity or {}).get("cursor") or state.get("cursor", 0)))
            _finish_state_success(state, commit, outcome["acceptance"])
            recovery_item = {
                "session_hash": _session_hash(native_id),
                "result_type": "recovery",
                "recovery": True,
                "state_needs_commit": bool(load_state("codex", native_id).get("needs_commit")),
                "needs_commit": bool(load_state("codex", native_id).get("needs_commit")),
                **outcome,
            }
            report["recovered"].append(recovery_item)
            if uat_sessions > 0 and native_id in uat_selected_set:
                report["uat_session_results"].append(recovery_item)
                processed_uat_ids.add(native_id)
        except Exception as exc:
            report["failed"].append({"reason": str(exc), "phase": "recover"})
            break
    while not report["failed"] and time.monotonic() < deadline:
        progress = False
        for item in sources:
            if chunks_attempted >= max_chunks or messages_attempted >= max_messages or time.monotonic() >= deadline:
                break
            if time.time() - float(item["mtime"]) < idle_seconds:
                continue
            native_id = str(item["native_id"])
            if native_id in blocked_cursor_sessions or native_id in deferred_sessions:
                continue
            if uat_sessions > 0 and native_id not in uat_selected_set:
                continue
            if uat_sessions > 0 and native_id in processed_uat_ids:
                continue
            state = load_state("codex", str(item["native_id"]))
            if state.get("needs_commit"):
                continue
            legacy_identity: dict[str, Any] | None = None
            try:
                if _cursor_requires_archive_recovery(item["path"], state):
                    source_stat_before = item["path"].stat()
                    source_before = (
                        source_stat_before.st_size,
                        source_stat_before.st_mtime_ns,
                    )
                    legacy_identity = _recover_legacy_cursor_from_archive(
                        client,
                        state,
                        item["path"],
                        "codex",
                        persist_state=False,
                        apply_state=False,
                        return_details=True,
                    ) or None
                    if legacy_identity:
                        source_stat_after = item["path"].stat()
                        if (
                            source_stat_after.st_size,
                            source_stat_after.st_mtime_ns,
                        ) != source_before:
                            raise RuntimeError("source_transcript_changed_during_recovery")
                        if canonical_snapshot(projects) != canonical_before:
                            raise RuntimeError("canonical_files_changed_during_reconcile")
                        acceptance = _finish_legacy_identity_success(
                            state, legacy_identity
                        )
                        report["identity_recovered"].append({
                            "session_hash": _session_hash(native_id),
                            "archive_uri": state.get("last_archive_uri"),
                            "acceptance": acceptance,
                        })
            except Exception as exc:
                blocked_cursor_sessions.add(native_id)
                report["blocked"].append({
                    "session_hash": _session_hash(native_id),
                    "reason": _reconcile_error_reason(exc),
                })
                continue
            try:
                messages, _next_cursor, _drops, available = read_incremental_chunk(
                    item["path"],
                    "codex",
                    int(state.get("cursor", 0)),
                    max_messages=min(chunk_size, max_messages - messages_attempted),
                    cursor_fingerprints=state.get("cursor_fingerprints"),
                    cursor_prefix_hash=state.get("cursor_prefix_hash"),
                )
            except Exception as exc:
                blocked_cursor_sessions.add(native_id)
                report["blocked"].append({
                    "session_hash": _session_hash(native_id),
                    "reason": _reconcile_error_reason(exc),
                })
                continue
            if not messages:
                continue
            progress = True
            cursor_before = int(state.get("cursor", 0))
            source_stat = item["path"].stat()
            source_before = (source_stat.st_size, source_stat.st_mtime_ns)
            before_queue = _queue_snapshot()
            try:
                result = capture_transcript(
                    "codex", str(item["native_id"]), item["path"], item["project"], item["cwd"],
                    commit=True, max_messages=len(messages), commit_wait_seconds=COMMIT_WAIT_SECONDS,
                    client=client,
                )
                chunks_attempted += 1
                messages_attempted += int(result.get("added") or 0)
                committed_state = load_state("codex", str(item["native_id"]))
                source_stat = item["path"].stat()
                acceptance = _commit_acceptance(
                    client, committed_state, result.get("commit") or {}, before_queue,
                    cursor_before=cursor_before, cursor_after=int(committed_state.get("cursor", 0)),
                    source_before=source_before, source_after=(source_stat.st_size, source_stat.st_mtime_ns),
                )
                if canonical_snapshot(projects) != canonical_before:
                    raise RuntimeError("canonical_files_changed_during_reconcile")
                acceptance["canonical_unchanged"] = True
                _finish_state_success(committed_state, result.get("commit") or {}, acceptance)
                report["chunks_processed"] += 1
                report["messages_processed"] += int(result.get("added") or 0)
                processed_item = {
                    "session_hash": hashlib.sha256(str(item["native_id"]).encode()).hexdigest()[:16],
                    "project": str(item["project"]), "messages": result.get("added"),
                    "remaining_in_session": max(0, available - int(result.get("added") or 0)),
                    "acceptance": acceptance,
                    "result_type": "new_chunk",
                    "recovery": False,
                    "state_needs_commit": bool(committed_state.get("needs_commit")),
                    "needs_commit": bool(committed_state.get("needs_commit")),
                }
                report["processed"].append(processed_item)
                if uat_sessions > 0 and native_id in uat_selected_set:
                    report["uat_session_results"].append(processed_item)
                    processed_uat_ids.add(native_id)
                if uat_sessions <= 0 and uat_chunks > 0 and report["chunks_processed"] == uat_chunks:
                    report["uat_passed"] = True
                    report["uat_checkpoint"] = "passed"
            except Exception as exc:
                if _is_cursor_identity_error(exc):
                    blocked_cursor_sessions.add(native_id)
                    report["blocked"].append({
                        "session_hash": _session_hash(native_id),
                        "reason": _reconcile_error_reason(exc),
                    })
                    continue
                pending_status = _pending_commit_task_status(exc)
                if pending_status:
                    pending_state = load_state("codex", str(item["native_id"]))
                    pending_commit = pending_state.get("last_commit") if isinstance(pending_state.get("last_commit"), dict) else {}
                    task_id = str(pending_state.get("in_flight_task_id") or pending_commit.get("task_id") or "")
                    if pending_state.get("needs_commit") and task_id:
                        pending_state["in_flight_task_id"] = task_id
                        pending_state["in_flight_archive_uri"] = (
                            pending_state.get("in_flight_archive_uri") or pending_commit.get("archive_uri")
                        )
                        pending_state["last_error"] = None
                        save_state(pending_state)
                        deferred_sessions.add(native_id)
                        report["deferred"].append({
                            "session_hash": _session_hash(native_id),
                            "reason": "commit_task_pending",
                            "task_status": pending_status,
                            "phase": "process",
                        })
                        continue
                failed_state = load_state("codex", str(item["native_id"]))
                # Message upload/commit may have succeeded before archive, reindex, source,
                # or queue acceptance failed. Keep the state explicitly recoverable.
                failed_state["needs_commit"] = True
                failed_state["retry_count"] = int(failed_state.get("retry_count") or 0) + 1
                failed_state["last_error"] = str(exc)
                save_state(failed_state)
                report["failed"].append({"reason": str(exc), "phase": "process", "session_hash": _session_hash(str(item["native_id"]))})
                break
        if not progress or report["failed"] or chunks_attempted >= max_chunks or messages_attempted >= max_messages:
            break
    inventory_after = reconcile_inventory(sources, idle_seconds)
    report["inventory_after"] = inventory_after
    return _finalize_reconcile_run(
        report,
        sources,
        inventory_after,
        uat_chunks=uat_chunks,
        uat_sessions=uat_sessions,
    )


def _hook_audit_records() -> list[dict[str, Any]]:
    path = state_root() / "hook-audit.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def is_observed_codex_hook(
    record: dict[str, Any],
    *,
    now: datetime | None = None,
    freshness_seconds: int = HOOK_OBSERVED_FRESHNESS_SECONDS,
) -> bool:
    if record.get("agent") != "codex":
        return False
    if record.get("event") not in OBSERVED_CODEX_EVENTS:
        return False
    if record.get("project_activated") is not True:
        return False
    if record.get("entered_session_memory") is not True:
        return False
    if record.get("status") != "captured" or record.get("reason"):
        return False
    if record.get("source_class") != "user":
        return False
    observed_at = parse_timestamp(record.get("observed_at"))
    if observed_at is None:
        return False
    reference = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    age_seconds = (reference - observed_at).total_seconds()
    return 0 <= age_seconds <= max(0, freshness_seconds)


def _latest_hook_audit(
    *,
    now: datetime | None = None,
    freshness_seconds: int = HOOK_OBSERVED_FRESHNESS_SECONDS,
) -> dict[str, Any] | None:
    for record in reversed(_hook_audit_records()):
        if is_observed_codex_hook(
            record, now=now, freshness_seconds=freshness_seconds
        ):
            return record
    return None


def _latest_any_hook_audit() -> dict[str, Any] | None:
    records = _hook_audit_records()
    return records[-1] if records else None


def _latest_state_success() -> str | None:
    values = []
    for path in (state_root() / "sessions/codex").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        value = data.get("last_success_at")
        # last_updated_epoch is local metadata mtime. Identity repair updates
        # it without any OV write, so it cannot establish Session freshness.
        if isinstance(value, str) and value:
            values.append(value)
    return max(values, default=None)


def status_command(args: argparse.Namespace) -> int:
    projects = load_allowlist(args.allowlist, args.scan_root.expanduser().resolve())
    configured = 0
    needle = "digital-me-session-memory.py"
    for project in projects:
        try:
            body = (project / ".codex/hooks.json").read_text(encoding="utf-8")
        except OSError:
            continue
        if needle in body and all(event in body for event in ("SessionStart", "Stop", "PreCompact")):
            configured += 1
    sources = reconcile_sources(args, projects) if args.refresh else []
    inventory = reconcile_inventory(sources, args.idle_seconds) if sources else {}
    reconcile_state_path = state_root() / "reconcile-state.json"
    try:
        reconcile_state = json.loads(reconcile_state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        reconcile_state = {}
    last_run = reconcile_state.get("last_run") if isinstance(reconcile_state.get("last_run"), dict) else {}
    if not inventory:
        inventory = last_run.get("inventory_after") if isinstance(last_run.get("inventory_after"), dict) else {}
    preflight = last_run.get("preflight") if isinstance(last_run.get("preflight"), dict) else {}
    preflight_counts = preflight.get("counts") if isinstance(preflight.get("counts"), dict) else {}
    latest_transcript = inventory.get("latest_transcript_at")
    latest_ov = _latest_state_success() or last_run.get("latest_ov_session_at")
    lag = None
    if latest_transcript and latest_ov:
        try:
            lag = max(0, int((datetime.fromisoformat(latest_transcript) - datetime.fromisoformat(latest_ov)).total_seconds()))
        except ValueError:
            pass
    hook = _latest_hook_audit(freshness_seconds=args.hook_freshness_seconds)
    latest_audit_event = _latest_any_hook_audit()
    payload = {
        "configured": configured == len(projects) and bool(projects),
        "configured_projects": configured,
        "activated_projects": len(projects),
        "observed": bool(hook),
        "last_hook": hook,
        "last_audit_event": latest_audit_event,
        "hook_freshness_seconds": args.hook_freshness_seconds,
        "reconciled": last_run.get("status") == "completed",
        "last_reconcile_at": last_run.get("completed_at"),
        "latest_transcript_at": latest_transcript,
        "latest_ov_session_at": latest_ov,
        "freshness_lag_seconds": lag,
        "freshness_ok": lag is not None and lag <= 86400 and not inventory.get("identity_unproven_sessions"),
        "pending_sessions": inventory.get("pending_sessions"),
        "pending_messages": inventory.get("pending_messages"),
        "active_sessions": inventory.get("active_sessions"),
        "identity_unproven_sessions": inventory.get("identity_unproven_sessions"),
        "identity_unproven": inventory.get("identity_unproven"),
        "preflight_ready_count": last_run.get("preflight_ready_count", preflight.get("ready_count", preflight_counts.get("ready"))),
        "preflight_blocked_identity_count": last_run.get("preflight_blocked_identity_count", preflight.get("blocked_identity_count", preflight_counts.get("blocked_identity"))),
        "preflight_deferred_timeout_count": last_run.get("preflight_deferred_timeout_count", preflight.get("deferred_timeout_count", preflight_counts.get("deferred_timeout"))),
        "preflight_hard_failure_count": last_run.get("preflight_hard_failure_count", preflight.get("hard_failure_count", preflight_counts.get("hard_failure"))),
        "preflight_blocked_count": last_run.get("preflight_blocked_count", preflight.get("blocked_count", preflight_counts.get("blocked_identity"))),
        "preflight_deferred_count": last_run.get("preflight_deferred_count", preflight.get("deferred_count", preflight_counts.get("deferred_timeout"))),
        "preflight_snapshot_at": last_run.get("completed_at"),
        "uat_distinct_session_count": last_run.get("uat_distinct_session_count", 0),
        "uat_target_sessions": last_run.get("uat_target_sessions", 0),
        "uat_run_passed": last_run.get("uat_passed") is True,
        "uat_checkpoint": last_run.get("uat_checkpoint", "not_required"),
        "last_nightly": {
            "processed": len(last_run.get("processed") or []),
            "failed": len(last_run.get("failed") or []),
            "unverified": sum(1 for item in (last_run.get("processed") or []) if not (item.get("acceptance") or {}).get("memory_diff_verified")),
        } if last_run else None,
        "uat_passed_at": reconcile_state.get("uat_passed_at"),
        "uat_verification": reconcile_state.get("uat_verification"),
        "consecutive_fresh_days": int(reconcile_state.get("consecutive_fresh_days") or 0),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        def shown(value: Any) -> str:
            return "unknown" if value is None else str(value)
        print("OpenViking Session Memory")
        print(f"configured={str(payload['configured']).lower()} projects={configured}/{len(projects)}")
        print(f"observed={str(payload['observed']).lower()} last_hook={shown((hook or {}).get('observed_at'))}")
        print(f"reconciled={str(payload['reconciled']).lower()} last_run={shown(payload['last_reconcile_at'])}")
        print(f"latest_transcript={shown(latest_transcript)}")
        print(f"latest_ov_session={shown(latest_ov)}")
        print(f"freshness_lag_seconds={shown(lag)} freshness_ok={str(payload['freshness_ok']).lower()}")
        print(f"pending_sessions={shown(payload['pending_sessions'])} pending_messages={shown(payload['pending_messages'])} active_sessions={shown(payload['active_sessions'])}")
        print(f"identity_unproven_sessions={shown(payload['identity_unproven_sessions'])}")
        print(
            f"last_run_preflight_at={shown(payload['preflight_snapshot_at'])} "
            "preflight="
            f"ready:{shown(payload['preflight_ready_count'])} "
            f"blocked_identity:{shown(payload['preflight_blocked_identity_count'])} "
            f"deferred_timeout:{shown(payload['preflight_deferred_timeout_count'])} "
            f"hard_failure:{shown(payload['preflight_hard_failure_count'])}"
        )
        print(
            "uat_distinct_sessions="
            f"{shown(payload['uat_distinct_session_count'])}/"
            f"{shown(payload['uat_target_sessions'])}"
        )
        print(f"uat_run_passed={str(payload['uat_run_passed']).lower()} checkpoint={payload['uat_checkpoint']}")
        verification = payload["uat_verification"] or {}
        print(f"uat_verified={str(verification.get('passed') is True).lower()} verified_at={shown(verification.get('verified_at'))}")
        if payload["last_nightly"]:
            night = payload["last_nightly"]
            print(f"last_nightly=success:{night['processed']} failed:{night['failed']} unverified:{night['unverified']}")
    return 0 if payload["configured"] else 2


def import_history(args: argparse.Namespace) -> int:
    since = datetime.now(timezone.utc) - timedelta(days=args.days)
    projects = load_allowlist(args.allowlist, args.scan_root.expanduser().resolve())
    report = {
        "generated_at": now_iso(),
        "mode": "dry-run" if args.dry_run else "apply",
        "agent": args.agent,
        "since": since.isoformat(),
        "activated_projects": [str(path) for path in projects],
        "files_scanned": 0,
        "excluded_before_window": 0,
        "excluded_unknown_date": 0,
        "excluded_outside_allowlist": 0,
        "excluded_source_class": {},
        "bypassed": {},
        "below_min_messages": 0,
        "already_imported_sessions": 0,
        "eligible_sessions": 0,
        "imported_sessions": 0,
        "accepted_messages": 0,
        "dropped": {},
        "failed": [],
        "sessions": [],
        "longest_path": None,
        "largest_session": None,
    }
    client = OVClient(memory_types=["preferences", "entities", "events", "profile"])
    for path in sorted(iter_history_files(args.agent, since)):
        report["files_scanned"] += 1
        native_id, cwd, source_class, started_at = history_identity(args.agent, path)
        if started_at is None:
            report["excluded_unknown_date"] += 1
            continue
        if started_at < since:
            report["excluded_before_window"] += 1
            continue
        path_meta = {
            "path_length": len(str(path)),
            "source_hash": hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16],
            "file_date": (
                re.search(r"rollout-(\d{4}-\d{2}-\d{2})", path.name).group(1)
                if re.search(r"rollout-(\d{4}-\d{2}-\d{2})", path.name)
                else None
            ),
        }
        if not report["longest_path"] or path_meta["path_length"] > report["longest_path"]["path_length"]:
            report["longest_path"] = {**path_meta, "project": None}
        try:
            cwd_path = Path(cwd).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        project = match_project(cwd_path, projects)
        if project is None:
            report["excluded_outside_allowlist"] += 1
            if report["longest_path"] and report["longest_path"]["source_hash"] == path_meta["source_hash"]:
                report["longest_path"]["ownership"] = "outside_allowlist"
            continue
        if report["longest_path"] and report["longest_path"]["source_hash"] == path_meta["source_hash"]:
            report["longest_path"]["project"] = str(project)
            report["longest_path"]["ownership"] = source_class
        if source_class in {"subagent", "automation"}:
            report["excluded_source_class"][source_class] = (
                report["excluded_source_class"].get(source_class, 0) + 1
            )
            continue
        config = load_config(project)
        reason = bypass_reason(config, args.agent, cwd, native_id)
        if reason:
            report["bypassed"][reason] = report["bypassed"].get(reason, 0) + 1
            continue
        state = load_state(args.agent, native_id)
        messages, new_cursor, drops = read_incremental(
            path,
            args.agent,
            int(state.get("cursor", 0)),
            cursor_fingerprints=state.get("cursor_fingerprints"),
            cursor_prefix_hash=state.get("cursor_prefix_hash"),
        )
        for key, count in drops.items():
            report["dropped"][key] = report["dropped"].get(key, 0) + count
        if len(messages) < args.min_messages:
            if not messages and int(state.get("cursor", 0)) >= new_cursor:
                report["already_imported_sessions"] += 1
            else:
                report["below_min_messages"] += 1
            continue
        report["eligible_sessions"] += 1
        item = {
            "session_hash": hashlib.sha256(native_id.encode("utf-8")).hexdigest()[:16],
            "project": str(project),
            "accepted_messages": len(messages),
            "source_hash": path_meta["source_hash"],
            "session_started_at": started_at.isoformat(),
            "status": "eligible" if args.dry_run else "pending",
        }
        if (
            not report["largest_session"]
            or len(messages) > report["largest_session"]["accepted_messages"]
        ):
            report["largest_session"] = {
                "accepted_messages": len(messages),
                "project": str(project),
                "source_hash": path_meta["source_hash"],
                "session_started_at": started_at.isoformat(),
            }
        if not args.dry_run:
            try:
                result = capture_transcript(
                    args.agent,
                    native_id,
                    path,
                    project,
                    cwd,
                    commit=True,
                    client=client,
                )
                commit = result.get("commit") or {}
                item.update({
                    "status": commit.get("status") or result.get("status"),
                    "added": result.get("added", 0),
                    "commit": commit,
                })
                if commit.get("status") in {"completed", "ok"}:
                    report["imported_sessions"] += 1
                else:
                    report["failed"].append({"session": native_id, "error": str(commit)})
            except Exception as exc:
                item["status"] = "failed"
                report["failed"].append({"session": native_id, "error": str(exc)})
        report["accepted_messages"] += len(messages)
        report["sessions"].append(item)
        if args.limit and report["eligible_sessions"] >= args.limit:
            break
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if not report["failed"] else 2


class _TrackProvidedReconcileOption(argparse.Action):
    """Keep argparse defaults distinguishable from explicit manual-UAT caps."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        setattr(namespace, self.dest, values)
        provided = set(getattr(namespace, "_provided_reconcile_options", ()))
        provided.add(self.dest)
        setattr(namespace, "_provided_reconcile_options", provided)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    hook = sub.add_parser("hook")
    hook.add_argument(
        "--agent", choices=("codex", "claude", "workbuddy", "opencode"), required=True
    )
    hook.add_argument(
        "--event",
        choices=("session-start", "stop", "pre-compact", "session-end"),
        required=True,
    )
    history = sub.add_parser("import-history")
    history.add_argument("--agent", choices=("codex", "claude"), required=True)
    history.add_argument("--days", type=int, default=30)
    history.add_argument("--scan-root", type=Path, default=Path.home() / "Documents")
    history.add_argument("--allowlist", type=Path)
    history.add_argument("--min-messages", type=int, default=2)
    history.add_argument("--limit", type=int, default=0)
    history.add_argument("--dry-run", action="store_true")
    history.add_argument("--report", type=Path)
    reconcile = sub.add_parser("reconcile")
    reconcile.add_argument("--scan-root", type=Path, default=Path.home() / "Documents")
    reconcile.add_argument("--allowlist", type=Path)
    reconcile.add_argument("--since-date", default="2026-08-20")
    reconcile.add_argument("--chunk-size", type=int, default=DEFAULT_RECONCILE_CHUNK)
    reconcile.add_argument(
        "--max-chunks",
        type=int,
        default=DEFAULT_RECONCILE_CHUNKS,
        action=_TrackProvidedReconcileOption,
    )
    reconcile.add_argument(
        "--max-messages",
        type=int,
        default=DEFAULT_RECONCILE_MESSAGES,
        action=_TrackProvidedReconcileOption,
    )
    reconcile.add_argument(
        "--max-runtime",
        type=int,
        default=DEFAULT_RECONCILE_RUNTIME,
        action=_TrackProvidedReconcileOption,
    )
    reconcile.add_argument("--idle-seconds", type=int, default=DEFAULT_IDLE_SECONDS)
    reconcile.add_argument("--uat-chunks", type=int, default=3)
    reconcile.add_argument(
        "--uat-sessions",
        type=int,
        default=0,
        help="Require one accepted chunk or recovery from N distinct idle Sessions",
    )
    reconcile.add_argument(
        "--manual-uat",
        action="store_true",
        help="Permit a bounded distinct-session UAT outside the nightly window",
    )
    reconcile.set_defaults(_provided_reconcile_options=set())
    reconcile.add_argument("--dry-run", action="store_true")
    verify_uat = sub.add_parser("verify-uat", help="Read back the last distinct-session UAT without running reconcile")
    verify_uat.add_argument("--record", action="store_true", help="Persist a separate local post-hoc UAT receipt only after successful readback")
    status = sub.add_parser("status")
    status.add_argument("--scan-root", type=Path, default=Path.home() / "Documents")
    status.add_argument("--allowlist", type=Path)
    status.add_argument("--since-date", default="2026-08-20")
    status.add_argument("--idle-seconds", type=int, default=DEFAULT_IDLE_SECONDS)
    status.add_argument(
        "--hook-freshness-seconds",
        type=int,
        default=HOOK_OBSERVED_FRESHNESS_SECONDS,
    )
    status.add_argument("--refresh", action="store_true")
    status.add_argument("--json", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "hook":
        return hook_command(args)
    if args.command == "reconcile":
        return reconcile_command(args)
    if args.command == "verify-uat":
        return verify_uat_command(args)
    if args.command == "status":
        return status_command(args)
    return import_history(args)


if __name__ == "__main__":
    sys.path.insert(0, "/path/to/Digital Me/scripts")
    from ov_v05_router import dispatch as _ov05_dispatch
    _ov05_code = _ov05_dispatch('session', sys.argv[1:])
    if _ov05_code is not None:
        raise SystemExit(_ov05_code)

    raise SystemExit(main())
