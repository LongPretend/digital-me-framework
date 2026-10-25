#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from digital_me_recall_audit import record_recall, record_hydration, register_turn, redact, prune, resolve_ids


def _best_effort_audit(function):
    """Keep retrieval available while explicitly reporting missing audit evidence."""
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, sqlite3.Error) as exc:
            print(f"Recall audit unavailable ({type(exc).__name__}); audit evidence incomplete.", file=sys.stderr)
            if function.__name__ == 'register_turn':
                return resolve_ids(args[4], args[5], args[1])
            return None
    return call


register_turn = _best_effort_audit(register_turn)
record_recall = _best_effort_audit(record_recall)
record_hydration = _best_effort_audit(record_hydration)
prune = _best_effort_audit(prune)


ROOT = Path(os.environ.get("DIGITAL_ME_ROOT", str(Path.home() / "digital-me")))
OV_BIN = Path("/Users/operator/Library/Application Support/Digital Me/openviking/venv/bin/ov")
LOCAL_CONFIG = Path(
    os.environ.get(
        "OPENVIKING_LOCAL_CLI_CONFIG_FILE",
        str(Path.home() / ".openviking/ovcli.conf.local"),
    )
)
STATE_PATH = Path(os.environ.get("DIGITAL_ME_OV_STATE_PATH", "/Users/operator/Library/Application Support/Digital Me/openviking-sync/state-v3.json"))
MIGRATION_LOCK = Path(os.environ.get(
    "DIGITAL_ME_OV_MIGRATION_LOCK",
    "/Users/operator/Library/Application Support/Digital Me/openviking-sync/migration.lock",
))
CACHE_DIR = Path(
    os.environ.get(
        "DIGITAL_ME_OV_RECALL_CACHE",
        "/Users/operator/Library/Application Support/Digital Me/openviking-sync/cache",
    )
)
V2_URI = "viking://resources/digital-me/v2"
WORKSPACE_URI = V2_URI + "/context"
MEMORY_URI = "viking://user/default/memories"
PERSONA_URI = V2_URI + "/persona"
SKILLS_URI = V2_URI + "/skills"
TEAM_STAGING_URI = "viking://resources/digital-me/team-staging"
WORKSPACE_MEMORY_LIMIT = 1200
PRIVATE_LIMIT = 800
TOTAL_TIMEOUT_SECONDS = float(os.environ.get("DIGITAL_ME_RECALL_TIMEOUT_SECONDS", "12.0"))
CACHE_TTL_SECONDS = 4 * 60 * 60
CACHE_SCHEMA_VERSION = 7
SIMPLE_PATTERN = re.compile(r"^(?:translate|翻译|现在几点|当前时间|格式化|format)\b", re.I)

# ---------------------------------------------------------------------------
# V10.2 Progressive Disclosure (L0 -> hydration gate -> L2 extraction)
# ---------------------------------------------------------------------------
# L0 routing summary + L2 extracted sections share a ~2,000 char budget;
# L3 persona keeps its own ~800 char budget.
L0_HYDRATE_BUDGET = 400
# V10.8: 100 chars could not fit a single memory URI + abstract, so hydrate-mode
# packs always showed an empty memory section.
MEMORY_HYDRATE_BUDGET = 300
L2_SECTION_BUDGET = 1600
PERSONA_HYDRATE_LIMIT = 800
L2_MAX_FILES = 2
L2_AMBIGUITY_MARGIN = 0.05
# V10.8: a resolvable canonical candidate at or above this raw OV score triggers
# hydration even when no prompt pattern matches; keyword overlap in
# extract_relevant_sections remains the second filter.
L2_CANDIDATE_MIN_SCORE = 0.75

# L2 自动展开条件（hydration gate）。命中任一条件即触发；persona 条件单独走 L3。
HYDRATION_PATTERNS: list[tuple[str, "re.Pattern[str]"]] = [
    ("project_status", re.compile(
        r"项目现状|项目进度|进度.*(?:如何|怎样)|风险.*(?:如何|盘点)|owner|负责人|里程碑|"
        r"project\s+status|progress\s+update|milestone", re.I)),
    ("metrics_rules", re.compile(
        r"指标口径|口径|业务规则|日期边界|指标定义|统计口径|metric\s+definition|"
        r"kpi\s+口径|target.*actual", re.I)),
    ("decisions_history", re.compile(
        r"历史决策|会议结论|方案变化|为什么.*(?:改|变|选)|上次.*(?:定|决)|之前.*(?:决定|决策|结论)|"
        r"会议.*(?:决策|结论)|decision\s+history|meeting\s+(?:conclusion|notes|outcome)", re.I)),
    ("workflow_skills", re.compile(
        r"工作流|workflow|skill\s*使用|使用.*skill|操作流程|操作步骤|具体流程", re.I)),
    ("persona_judgment", re.compile(
        r"persona|管理判断|沟通取舍|站在我的角度|我的风格|leadership\s+review|"
        r"master\s+context", re.I)),
    ("personal_context", re.compile(
        r"结合我的情况|根据之前记录|我的情况|之前的记录|按我的|结合之前|"
        r"based\s+on\s+my\s+(?:previous|prior)", re.I)),
    ("citations", re.compile(
        r"引用|证据|来源|出处|cite|citation|evidence\s+please|给出.*依据", re.I)),
]

PRIVATE_PATTERN = re.compile(
    r"persona|master context|private|个人背景|偏好|管理风格|leadership|长期记忆|站在我的角度",
    re.I,
)
SKILL_PATTERN = re.compile(
    r"skill|技能|capability|tool routing|skill routing|which\s+skill|what\s+skill|"
    r"tool selection|能力选择|选择(?:哪个|什么)?\s*(?:skill|技能)|"
    r"(?:skill|技能).*(?:选择|选用|路由)|(?:选择|选用).*(?:skill|技能)|路由",
    re.I,
)
TEAM_STAGING_PATTERN = re.compile(r"team-staging|团队候选|审核候选|approved shared candidate", re.I)
TEAM_REMOTE_PATTERN = re.compile(r"团队知识|团队 workflow|team knowledge|team workflow", re.I)
UNCONFIRMED_PATTERN = re.compile(r"proposal|候选|待确认|pending|deferred|建议", re.I)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Build a low-token Digital Me OpenViking context pack")
    result.add_argument(
        "--scope",
        choices=("auto", "workspace", "private", "skills", "team-staging"),
        default="auto",
    )
    result.add_argument("--include-private", action="store_true")
    result.add_argument("--include-unconfirmed", action="store_true")
    result.add_argument("--task-key")
    result.add_argument("--refresh", action="store_true")
    result.add_argument("--simple", action="store_true", help="Record a simple-task skip without OpenViking")
    result.add_argument("--hydrate", action="store_true", help="V10.2: auto-expand up to 2 relevant L2 sections after L0 recall")
    result.add_argument("--thread-id")
    result.add_argument("--turn-id")
    result.add_argument("prompt", nargs="+")
    return result


def determine_scopes(args: argparse.Namespace, prompt: str) -> list[str]:
    """Resolve requested routing layers once so audit records match the actual request."""
    if args.scope == "skills":
        return ["skills"]
    if args.scope == "workspace":
        return ["workspace"]
    if args.scope == "private":
        return ["private"]
    if args.scope == "team-staging":
        return ["team-staging"]
    if SKILL_PATTERN.search(prompt):
        return ["skills"]
    scopes = ["workspace"]
    if args.include_private or PRIVATE_PATTERN.search(prompt):
        scopes.append("private")
    if TEAM_STAGING_PATTERN.search(prompt):
        scopes = ["team-staging"]
    return scopes


def read_state() -> dict[str, Any]:
    selected=STATE_PATH
    active=False
    try:
        active=json.loads((ROOT/".digital-me/ov-runtime-mode.json").read_text()).get("mode")=="v05"
        runtime=Path.home()/"Library/Application Support/Digital Me/openviking-v05"
        alternative=runtime/"materials-state.json"
        if active and alternative.exists(): selected=alternative
        state=json.loads(selected.read_text()) if selected.is_file() else {}
        if active:
            generation=runtime/"recall-generation.json"
            token=generation.read_text() if generation.exists() else "initial"
            state["index_version"]=str(state.get("index_version",""))+":v05:"+hashlib.sha256(token.encode()).hexdigest()
        return state
    except (OSError,json.JSONDecodeError): return {}


def cache_key(args: argparse.Namespace, prompt: str, index_version: str) -> str:
    task_component = args.task_key or prompt
    raw = "\n".join(
        [str(CACHE_SCHEMA_VERSION), task_component, args.scope, str(args.include_private), str(args.include_unconfirmed), str(getattr(args, "hydrate", False)), index_version]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_cache(key: str) -> dict[str, Any] | None:
    path = CACHE_DIR / f"{key}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if time.time() - float(payload.get("created_at", 0)) > CACHE_TTL_SECONDS:
        return None
    if payload.get("schema_version") != CACHE_SCHEMA_VERSION: return None
    output = payload.get("output")
    return payload if isinstance(output, str) else None


def save_cache(key: str, output: str, event_id: str) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{key}.json"
    payload = {"schema_version": CACHE_SCHEMA_VERSION, "created_at": time.time(), "output": output, "event_id": event_id}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def parse_json_output(text: str) -> dict[str, Any]:
    start = text.find("{")
    if start < 0:
        raise ValueError("OpenViking returned no JSON payload")
    return json.loads(text[start:])


def find(
    prompt: str,
    uri: str,
    limit: int,
    tags: str | None = None,
    timeout: float = TOTAL_TIMEOUT_SECONDS,
    levels: str = "0",
) -> list[dict[str, Any]]:
    command = [
        str(OV_BIN), "-o", "json", "find", prompt, "-u", uri,
        "-L", levels, "-n", str(limit),
    ]
    if tags:
        command.extend(["--tags", tags])
    env = os.environ.copy()
    env["OPENVIKING_CLI_CONFIG_FILE"] = str(LOCAL_CONFIG)
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=max(0.1, timeout),
        check=False,
    )
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "OpenViking recall failed")
    payload = parse_json_output(completed.stdout)
    result = payload.get("result") or {}
    items: list[dict[str, Any]] = []
    for key in ("memories", "resources", "skills"):
        values = result.get(key) or []
        if isinstance(values, list):
            items.extend(value for value in values if isinstance(value, dict))
    return items


def tags_map(item: dict[str, Any]) -> dict[str, str]:
    raw = item.get("tags") or []
    if isinstance(raw, dict):
        return {str(key): str(value) for key, value in raw.items()}
    result: dict[str, str] = {}
    for entry in raw:
        if isinstance(entry, str) and "=" in entry:
            key, value = entry.split("=", 1)
            result[key] = value
        elif isinstance(entry, dict):
            result.update({str(key): str(value) for key, value in entry.items()})
    return result


def layer_boost(uri: str) -> float:
    if "/context/" in uri:
        return 0.08
    if "/skills/" in uri:
        return 0.07
    if "/proposals/implemented/" in uri:
        return 0.03
    if "/managed/resources/" in uri:
        return 0.04
    return 0.0


def rerank(items: list[dict[str, Any]], limit: int, allow_unconfirmed: bool = False) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for item in items:
        uri = str(item.get("uri", ""))
        if not uri:
            continue
        tags = tags_map(item)
        if tags.get("lifecycle") not in {None, "active"}:
            continue
        if not allow_unconfirmed and tags.get("default_recall") not in {None, "true"}:
            continue
        item = dict(item)
        item["_tags"] = tags
        item["_rank"] = float(item.get("score", 0)) + layer_boost(uri)
        previous = unique.get(uri)
        if previous is None or item["_rank"] > previous["_rank"]:
            unique[uri] = item
    return sorted(unique.values(), key=lambda item: item["_rank"], reverse=True)[:limit]


def trim(text: str, limit: int) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 1)].rstrip() + "…"


def section(title: str, items: list[dict[str, Any]], character_limit: int) -> str:
    lines = [f"## {title}"]
    used = len(lines[0]) + 1
    if not items:
        return f"## {title}\n- 无匹配结果"
    for index, item in enumerate(items, start=1):
        tags = item.get("_tags") or tags_map(item)
        meta = f"score={float(item.get('score', 0)):.3f} layer={tags.get('layer', 'unknown')}"
        uri = str(item.get("uri", ""))
        remaining = character_limit - used - len(meta) - len(uri) - 12
        if remaining < 80:
            break
        abstract = trim(str(item.get("abstract") or ""), min(300, remaining))
        block = f"- {index}. {meta}\n  {uri}\n  {abstract}"
        if used + len(block) + 1 > character_limit:
            break
        lines.append(block)
        used += len(block) + 1
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# V10.2 hydration helpers
# ---------------------------------------------------------------------------

def hydration_gate(prompt: str) -> list[str]:
    """Return the L2 auto-expansion trigger reasons hit by the task prompt."""
    return [name for name, pattern in HYDRATION_PATTERNS if pattern.search(prompt)]


def uri_to_local_map() -> dict[str, str]:
    """Invert the OV sync state: content/abstract URI -> canonical local relative path."""
    state = read_state()
    result: dict[str, str] = {}
    for relative, item in (state.get("items") or {}).items():
        if not isinstance(item, dict):
            continue
        for key in ("content_uri", "abstract_uri", "l0_abstract_uri", "overview_uri"):
            uri = item.get(key)
            if isinstance(uri, str) and uri:
                result.setdefault(uri, relative)
    from ov_v05_router import native_parent_mappings
    result.update(native_parent_mappings(state))
    return result


def prompt_keywords(prompt: str) -> list[str]:
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9_]{1,}|[一-鿿]{2,}", prompt.lower())
    stop = {"the", "and", "for", "with", "from", "this", "that", "what", "how", "why", "is", "are"}
    return [t for t in tokens if t not in stop]


def split_md_sections(text: str) -> list[tuple[str, str]]:
    """Split markdown into (heading, body) pairs; unheaded prefix keeps heading ''."""
    parts = re.split(r"(?m)^(#{1,4}\s.+)$", text)
    sections: list[tuple[str, str]] = []
    if parts and parts[0].strip():
        sections.append(("", parts[0]))
    for i in range(1, len(parts) - 1, 2):
        sections.append((parts[i].strip(), parts[i + 1]))
    return sections


def extract_relevant_sections(
    relative: str,
    keywords: list[str],
    budget: int,
) -> tuple[str, list[str], bool]:
    """Extract prompt-relevant sections from one canonical local L2 file.

    Returns (injected_text, section_sha256s, evidence_sufficient).
    Never reads outside ROOT; never returns the full file when sections are usable.
    """
    path = (ROOT / relative).resolve()
    try:
        path.relative_to(ROOT.resolve())
    except ValueError:
        return "", [], False
    if not path.is_file():
        return "", [], False
    text = path.read_text(encoding="utf-8", errors="replace")
    sections = split_md_sections(text)
    scored: list[tuple[int, int, str, str]] = []  # (-score, order, heading, body)
    for order, (heading, body) in enumerate(sections):
        haystack = (heading + " " + body).lower()
        score = sum(1 for kw in keywords if kw in haystack)
        scored.append((-score, order, heading, body))
    scored.sort()
    blocks: list[str] = []
    checksums: list[str] = []
    used = 0
    hit = False
    for neg_score, _order, heading, body in scored:
        if -neg_score <= 0:
            break
        hit = True
        content = trim(re.sub(r"\s+", " ", (heading + "\n" + body).strip()), 600)
        block = f"[{relative}] {content}"
        if used + len(block) + 1 > budget:
            break
        blocks.append(block)
        checksums.append(hashlib.sha256((heading + body).encode("utf-8")).hexdigest())
        used += len(block) + 1
    if not hit:
        return "", [], False
    return "\n".join(blocks), checksums, True


def hydrate_l2(
    prompt: str,
    selected: list[dict[str, Any]],
    trigger_reasons: list[str],
) -> dict[str, Any]:
    """V10.8 hydration: resolve up to 2 L0 candidates to canonical L2 sections.

    Trigger: a prompt pattern hit, or a resolvable canonical candidate whose raw
    score reaches L2_CANDIDATE_MIN_SCORE ("candidate_match").
    Ambiguity rule: when the top-2 candidates are within L2_AMBIGUITY_MARGIN of
    each other, expand both and flag ambiguity (never pick one of them).
    """
    result: dict[str, Any] = {
        "triggered": bool(trigger_reasons),
        "trigger_reasons": list(trigger_reasons),
        "l2_candidates": [],
        "l2_selected": [],
        "ambiguity": False,
        "section_sha256s": [],
        "source_verify": None,
        "fallback": False,
        "error": None,
        "text": "",
    }
    uri_map = uri_to_local_map()
    resolvable: list[dict[str, Any]] = []
    seen_canonical: set[str] = set()
    for item in selected:
        uri = str(item.get("uri", ""))
        relative = uri_map.get(uri)
        record = {
            "uri": uri,
            "score": item.get("score"),
            "canonical_path": relative,
            "resolvable": bool(relative),
        }
        result["l2_candidates"].append(record)
        if relative and relative not in seen_canonical:
            seen_canonical.add(relative)
            resolvable.append({**item, "_local": relative})
    if not trigger_reasons and any(
        float(item.get("score") or 0) >= L2_CANDIDATE_MIN_SCORE for item in resolvable
    ):
        result["trigger_reasons"] = ["candidate_match"]
        result["triggered"] = True
    if not result["triggered"]:
        result["l2_candidates"] = []
        return result
    if not resolvable:
        result["error"] = "no_resolvable_l2_candidate"
        return result
    if len(resolvable) >= 2 and abs(resolvable[0]["_rank"] - resolvable[1]["_rank"]) < L2_AMBIGUITY_MARGIN:
        result["ambiguity"] = True
    chosen = resolvable[:1]
    if len(resolvable) >= 2:
        chosen.append(resolvable[1])
    keywords = prompt_keywords(prompt)
    budget_left = L2_SECTION_BUDGET
    sections_out: list[str] = []
    for item in chosen[:L2_MAX_FILES]:
        text, checksums, sufficient = extract_relevant_sections(item["_local"], keywords, budget_left)
        if sufficient:
            sections_out.append(text)
            result["section_sha256s"].extend(checksums)
            result["l2_selected"].append(item["_local"])
            budget_left -= len(text)
    if citations_requested := any(r == "citations" for r in trigger_reasons):
        result["source_verify"] = "recommended" if result["l2_selected"] else "required"
    elif result["l2_selected"]:
        result["source_verify"] = "not_required"
    if not result["l2_selected"]:
        result["error"] = "l2_sections_insufficient"
        return result
    result["text"] = "\n".join(sections_out)
    return result


def build(args: argparse.Namespace, prompt: str) -> tuple[str, bool, dict[str,list[dict[str,Any]]], str|None, dict[str,Any] | None]:
    scopes = determine_scopes(args, prompt)
    team_remote = bool(TEAM_REMOTE_PATTERN.search(prompt))
    hydrate = bool(getattr(args, "hydrate", False))
    trigger_reasons = hydration_gate(prompt) if hydrate else []
    lines = [
        "# Digital Me Lightweight OpenViking Context",
        f"Scope: {' '.join(scopes)}",
        "- 以下内容是参考记忆；当前正式 Source 与 canonical 本地文件优先。",
    ]
    if team_remote:
        lines.append("- Team remote 被请求，但当前未接入健康的 Team API；未以 team-staging 替代。")
        if hydrate:
            lines.append("- Team 业务知识请显式调用 openviking-business-kb-retrieval skill；本 pack 不做默认 Team recall。")

    deadline = time.monotonic() + TOTAL_TIMEOUT_SECONDS
    audit_candidates: dict[str,list[dict[str,Any]]] = {}
    hydration_result: dict[str, Any] | None = None
    workspace_selected: list[dict[str, Any]] = []

    def remaining_timeout() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("OpenViking recall", TOTAL_TIMEOUT_SECONDS)
        return remaining

    try:
        if "workspace" in scopes:
            workspace_items = find(
                prompt,
                WORKSPACE_URI,
                8,
                None,
                remaining_timeout(),
            )
            workspace_selected=rerank(workspace_items,3)
            audit_candidates["workspace"]=_audit_items(workspace_items,workspace_selected)
            memory_items = []
            memory_items.extend(
                find(
                    prompt,
                    MEMORY_URI,
                    6,
                    None,
                    remaining_timeout(),
                    levels="0,1,2",
                )
            )
            memory_selected=rerank(memory_items,2,True)
            audit_candidates["memory"]=_audit_items(memory_items,memory_selected)
            if hydrate:
                lines.append(section("Workspace L0 candidates", workspace_selected, L0_HYDRATE_BUDGET - 100))
                if memory_selected:
                    lines.append(section("Session memory candidates", memory_selected, MEMORY_HYDRATE_BUDGET))
            else:
                workspace_budget = 700 if memory_selected else WORKSPACE_MEMORY_LIMIT
                memory_budget = WORKSPACE_MEMORY_LIMIT - workspace_budget
                lines.append(section("Workspace L0 candidates", workspace_selected, workspace_budget))
                if memory_selected:
                    lines.append(section("Session memory candidates", memory_selected, memory_budget))
        if "private" in scopes:
            items = find(
                prompt,
                PERSONA_URI,
                5,
                None,
                remaining_timeout(),
            )
            selected=rerank(items,2); audit_candidates["private"]=_audit_items(items,selected)
            lines.append(section("Private L0 candidates", selected, PERSONA_HYDRATE_LIMIT if hydrate else 650))
        if "skills" in scopes:
            items = find(
                prompt,
                SKILLS_URI,
                8,
                None,
                remaining_timeout(),
            )
            selected=rerank(items,3); audit_candidates["skills"]=_audit_items(items,selected); lines.append(section("Skill routing candidates", selected, 1200))
        if "team-staging" in scopes:
            items = find(prompt, TEAM_STAGING_URI, 5, timeout=remaining_timeout())
            selected=rerank(items,3); audit_candidates["team-staging"]=_audit_items(items,selected); lines.append(section("Team-staging candidates", selected, 850))
        include_unconfirmed = args.include_unconfirmed
        if include_unconfirmed and "workspace" in scopes:
            items = find(
                prompt,
                V2_URI + "/context/proposals",
                5,
                None,
                remaining_timeout(),
            )
            selected=rerank(items,2,True); audit_candidates["unconfirmed"]=_audit_items(items,selected); lines.append(section("Unconfirmed proposal candidates", selected, 700))
    except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError) as exc:
        lines.append(f"- OpenViking recall unavailable: {trim(str(exc), 240)}")
        lines.append("- 回退到固定 L1/L2 本地 Context，任务继续执行。")
        recall_ok = False
        error=str(exc)
    else:
        recall_ok = True
        error=None

    if hydrate and recall_ok:
        h_started = time.monotonic()
        hydration_result = hydrate_l2(prompt, workspace_selected, trigger_reasons)
        hydration_result["latency_ms"] = int((time.monotonic() - h_started) * 1000)
        if hydration_result["text"]:
            lines.append("## L2 自动展开（canonical 本地段落）")
            lines.append(hydration_result["text"])
            if hydration_result["ambiguity"]:
                lines.append("- 两个候选分数接近，均已展开、未做取舍；内容冲突时以正式 Source 为准。")
            lines.append("- 以上为已确认 canonical L2 的相关段落；需要完整文件或正式 Source 时继续核验。")
        elif hydration_result.get("error"):
            lines.append(f"## L2 hydration: 证据不足")
            lines.append(f"- {hydration_result['error']}：未找到可唯一定位的 canonical L2 段落；不猜测，请指定文件或收窄问题。")
        if hydration_result.get("source_verify"):
            lines.append(f"- Source 核验标记: {hydration_result['source_verify']}")

    lines.extend(
        [
            "## Next read rule",
            "- 仅在 candidate 与任务直接相关时，读取一份对应的 canonical 本地文件或 L1 overview。",
        ]
    )
    return "\n\n".join(lines) + "\n", recall_ok, audit_candidates, error, hydration_result

def _audit_items(all_items:list[dict[str,Any]], selected:list[dict[str,Any]]) -> list[dict[str,Any]]:
    ranks={str(x.get('uri')):i for i,x in enumerate(selected,1)}
    return [{"uri":x.get("uri"),"score":x.get("score"),"layer":tags_map(x).get("layer"),"tags":tags_map(x),"abstract":x.get("abstract",""),"selected":str(x.get("uri")) in ranks,"selected_rank":ranks.get(str(x.get("uri")))} for x in all_items]


def main() -> int:
    args = parser().parse_args()
    prompt = " ".join(args.prompt).strip()
    if not prompt:
        return 2
    state = read_state()
    index_version = str(state.get("index_version") or "unmanaged")
    started=time.monotonic(); workspace=str(Path.cwd()); simple=bool(args.simple or SIMPLE_PATTERN.search(prompt)); thread,turn=register_turn(workspace,args.task_key or "",prompt,simple,args.thread_id,args.turn_id)
    requested = determine_scopes(args, prompt) if not simple else []
    if simple:
        out="# Digital Me Lightweight OpenViking Context\n\n- 简单任务：按规则跳过 OpenViking recall。\n"
        record_recall(thread_id=thread,turn_id=turn,workspace=workspace,task_key=args.task_key,query=prompt,scope="skip",requested_layers=requested,index_version=index_version,origin="skip",injected_text=out,latency_ms=int((time.monotonic()-started)*1000)); print(out,end=""); return 0
    if MIGRATION_LOCK.exists():
        output="# Digital Me Lightweight OpenViking Context\n- OpenViking migration in progress; use fixed L1/L2 local context.\n"
        record_recall(thread_id=thread,turn_id=turn,workspace=workspace,task_key=args.task_key,query=prompt,scope=args.scope,requested_layers=requested,index_version=index_version,origin="fallback",fallback=True,error="migration lock active",injected_text=output,latency_ms=int((time.monotonic()-started)*1000)); print(output,end=""); return 0
    key = cache_key(args, prompt, index_version)
    if not args.refresh:
        cached = load_cache(key)
        if cached is not None:
            record_recall(thread_id=thread,turn_id=turn,workspace=workspace,task_key=args.task_key,query=prompt,scope=args.scope,requested_layers=requested,index_version=index_version,origin="cache",cache_source_event_id=cached.get("event_id"),injected_text=cached["output"],latency_ms=int((time.monotonic()-started)*1000)); print(cached["output"], end="")
            return 0
    if not OV_BIN.is_file() or not LOCAL_CONFIG.is_file():
        output="# Digital Me Lightweight OpenViking Context\n- OpenViking runtime unavailable; use fixed L1/L2 local context.\n"; record_recall(thread_id=thread,turn_id=turn,workspace=workspace,task_key=args.task_key,query=prompt,scope=args.scope,requested_layers=requested,index_version=index_version,origin="fallback",fallback=True,error="runtime unavailable",injected_text=output,latency_ms=int((time.monotonic()-started)*1000)); print(output,end="")
        return 0
    output, recall_ok, candidates, error, hydration_result = build(args, prompt)
    eid=record_recall(thread_id=thread,turn_id=turn,workspace=workspace,task_key=args.task_key,query=prompt,scope=args.scope,requested_layers=requested,index_version=index_version,origin="real" if recall_ok else "fallback",fallback=not recall_ok,error=error,injected_text=output,scope_candidates=candidates,latency_ms=int((time.monotonic()-started)*1000))
    if hydration_result is not None and eid is not None:
        record_hydration(
            event_id=eid,
            thread_id=thread,
            turn_id=turn,
            triggered=hydration_result.get("triggered", False),
            trigger_reasons=hydration_result.get("trigger_reasons", []),
            l2_candidates=hydration_result.get("l2_candidates", []),
            l2_selected=hydration_result.get("l2_selected", []),
            ambiguity=hydration_result.get("ambiguity", False),
            section_sha256s=hydration_result.get("section_sha256s", []),
            source_verify=hydration_result.get("source_verify"),
            fallback=hydration_result.get("fallback", False),
            error=hydration_result.get("error"),
            latency_ms=hydration_result.get("latency_ms", 0),
        )
    if recall_ok and eid is not None:
        try:
            save_cache(key, output, eid)
        except OSError:
            pass
    print(output, end="")
    try: prune(14)
    except OSError: pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
