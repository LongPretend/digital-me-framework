#!/usr/bin/env python3
"""Install or verify the cross-agent Digital Me runtime manifest v10.9."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


SCHEMA_VERSION = 2
RUNTIME_VERSION = "10.9"
BEGIN = "<!-- BEGIN DIGITAL ME ACTIVATION -->"
END = "<!-- END DIGITAL ME ACTIVATION -->"
MANIFEST_PATH = Path(".digital-me/runtime-manifest.md")
STATE_PATH = Path(".digital-me/activation-state.json")
EXECUTION_AGENT_PATH = Path(".codex/agents/execution-agent.toml")
SESSION_MEMORY_PATH = Path(".digital-me/session-memory.json")
CODEX_HOOKS_PATH = Path(".codex/hooks.json")
CLAUDE_SETTINGS_PATH = Path(".claude/settings.json")
AGENT_PATHS = {
    "codex": Path("AGENTS.md"),
    "claude": Path("CLAUDE.md"),
    "workbuddy": Path(".workbuddy/digital-me.md"),
}
ALL_AGENTS = ("codex", "claude", "workbuddy")
LEGACY_WORKBUDDY_SIGNATURES = (
    "digital_me: enabled",
    "# Digital Me Project Activation",
    "This WorkBuddy project uses Operator's local Digital Me workspace.",
)


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    temporary.replace(path)


def runtime_brief_version(root: Path) -> str:
    text = read_text(root / "context/distilled/runtime-brief.md")
    match = re.search(r"^版本：\s*(\S+)", text, re.MULTILINE)
    return match.group(1) if match else "unknown"


def validate_runtime_root(root: Path) -> list[Path]:
    required = (
        "AGENTS.md",
        "context/distilled/runtime-brief.md",
        "context/distilled/bootstrap-context.md",
        "context/distilled/communication-brief.md",
        "context/index.md",
        "skills/index.md",
        "private/persona/runtime-core.md",
        "scripts/digital-me-context-pack.sh",
        "scripts/digital-me-recall-hook.py",
        "scripts/digital-me-session-distill.py",
        "scripts/digital-me-session-memory.py",
        "scripts/configure-openviking-session-memory.py",
        "scripts/resolve-codex-luna-model.py",
        "context/distilled/runtime-routing-reference.md",
        "context/distilled/runtime-ov-reference.md",
    )
    return [root / relative for relative in required if not (root / relative).is_file()]


def manifest_content(project: Path, root: Path) -> str:
    brief_version = runtime_brief_version(root)
    decision_log = root / "context/decision-log/index.md"
    return f"""# Digital Me Runtime Manifest

- Schema version: `{SCHEMA_VERSION}`
- Runtime contract version: `v{RUNTIME_VERSION}`
- Layout revision: `2026-10-25-compact`
- Digital Me root: `{root}`
- Runtime brief version: `{brief_version}`
- Project root: `{project}`
- Decision Log: `{decision_log}`

本文件是 Codex、Claude、WorkBuddy 共用契约；adapter 只指向本文件。布局修订不改 v10.9 行为。

## 来源与分层加载

- 先用当前项目正式 source、项目规则与本 manifest；Digital Me 背景按 L1/L2/L3 加载。Decision Log 只存索引，细节回到 source 核验。
- 数据优先级：用户指定的正式 source > 当前项目文件 > 已确认 canonical L2 > OpenViking Resource > OpenViking Session Memory。OpenViking 内容始终是参考记忆。
- L1：非简单任务读取 `{root}/context/distilled/runtime-brief.md` 与 `{root}/private/persona/runtime-core.md`；业务沟通追加 `{root}/context/distilled/communication-brief.md`。
- L2：项目、材料、proposal、workflow、指标口径或跨项目任务按需读取 bootstrap context、context/skills index 和匹配资料。
- L3：仅在用户要求个人背景、leadership review、敏感协同、persona/master context 或深层判断时读取必要 private 文件；不默认展开完整 private。
- 委派判断或 UI 连续操作 gate 前必须读取 [runtime routing reference](<{root}/context/distilled/runtime-routing-reference.md>)。手动 hydration、OpenViking 诊断/配置或 receipt/hook 维护前必须读取 [runtime and OpenViking reference](<{root}/context/distilled/runtime-ov-reference.md>)。引用文件缺失时，activation 不完整；停止实质执行并运行 canonical `--check`。

## 执行原则

- 以第一性原理思考：先确认真实目标、约束和成功标准，再基于事实选择方法，不直接套用惯例或模板；区分事实与假设，遵守明确授权和正式规则。
- 项目陷阱记录：`{project / 'PITFALLS.md'}`。新实质执行任务前查相关项；只把已验证的问题合并写回该文件；文件不存在时不创建空文件。
- 部署、发布或生产工作将相关 performance budget / baseline 纳入设计与验收，按代表性负载做相称验证；预算未知时标记 gap，不假装通过。
- UI 遵循：“Avoid unnecessary secondary labels and descriptions. Let the layout do the explaining.” 保留必要的操作、错误和无障碍标签。

## 数据、隐私与 OpenViking

- `workspace` 仅保存脱敏、可审计材料；`private` 只在本机按需读取，不复制到共享或远程资产。
- `team-staging/approved/` 只接收脱敏、review 并登记 manifest 的候选；`team-remote` 独立授权验证。同步、MR、团队 ingest 需单独授权。
- 不复制完整 private/context，不保存 credentials、tokens、raw chat/email、录音、未脱敏 transcript 或本地 MCP 配置。
- Codex、Claude Code 与 OpenCode 用官方 lifecycle plugin 自动 recall/capture，共用 `account=default`、`user=default`、`plugin.peerSource=none`、`recallPeerScope=all` 的 user-level self/peer memory；可在本机捕获 tool call/result。
- WorkBuddy official ingest watch 保留来源 peer attribution 并 capture self/peer；无自动 prompt recall，需经官方 MCP 显式 recall且不保证自动注入；细节见 OpenViking reference。
- 不增加第二套 capture pipeline/filter；项目 receipt hooks 不做 OpenViking recall/capture。
- 本机 OpenViking long-term extractor 必须通过 `{root}/scripts/configure-openviking-session-memory.py --check`：VLM 经本机代理使用公司 LLM Gateway 模型（thinking disabled），不得使用个人账号或第三方直连；embedding 与 query planner 留在本机。原生记忆提取保持开启。Gateway 额度不足时蒸馏暂停并在恢复后补齐；`Rollback OV VLM Local.command` 可切回本机 `qwen3.5:4b`，回退时保留数据。
- OpenViking 不可用时 12 秒内回退固定 L1 并继续；L2 hydration 只读。Recall audit、Team routing、hydration limits 与 maintenance rules 见 OpenViking reference。

## 写入、回执与表达

1. 写入前锁定 source、target、权限、precondition、允许范围和验收标准；只改明确授权对象，保留 unmanaged 内容与未提交改动。
2. 外部写入、发布、发送、删除、覆盖、push 或生产操作需当前任务明确授权，不得由 adapter 扩权。完成后按资产类型回读值、结构、格式、布局或用户可见状态；调用成功不等于完成。
3. 重要决策写入 `{decision_log}` 最小索引；完整证据留在 source/run/proposal。
- 每个非简单 turn 最终回复前运行 `{root}/scripts/digital-me-session-distill.py record`，绑定 exact `thread_id + turn_id` 并记录实际 outcome。简单翻译、时间查询与纯格式转换可跳过。
- outcome 为 `no_change`、`candidate_created/updated`、`pending_created/updated`、`implemented_artifact` 或 `deferred`。未确认内容只进 candidate/pending，不自动改 Persona、Context 或 Skill canonical。
- Codex/Claude Stop 对缺失 receipt 写入 `deferred / missed_distillation` fallback，exit 0、空 stdout、不阻塞任务；WorkBuddy 没有等同 Stop fallback。具体 lifecycle 与维护规则见 OpenViking reference。
- 最终回复固定附加 deterministic 状态行：`Digital Me 更新建议：无新增` 或 `candidate / pending / implemented / deferred`。

## Agent 路由 Gate

- Main Agent 默认端到端负责 context、授权、工具执行、source/write/readback 与最终验收；resolver 或 spawn 失败必须停止并报告，不静默改为 parent 执行。
- 每次 delegation 判断前确认 active main model。GPT-5.6 Sol、GPT-6 Sol、GPT-6.1 Sol、GPT-6 Astra 命中 bounded execution gate 时，必须自动交给一个 `luna_executor`，除非用户明确禁用 subagent；未知或无法确认的 parent fail closed。
- bounded gate 要求 target、constraints、expected outcome 与验证清楚，关键方案已由 Main Agent 决定，scope 可独立验收且低风险、可逆。纯问答、解释、review、diagnosis、planning、模糊决策、阻塞主流程、强耦合、同资产并发写、高风险或不可逆工作留在 Main Agent。
- 未命中 bounded gate 的自动委派须有独立并行、输出隔离、成熟批量 skill 或独立交叉验证收益。用户要求使用 subagent 不扩大 source、write 或权限。
- scope 与授权已锁定且预计超过约 10 步的固定 UI 操作触发同一 bounded gate，并遵守相同排除条件。
- GPT-5.6 Luna 或 GPT-6 Luna parent 命中时由 parent 直接执行，不创建 child executor。每 turn 最多一个 Luna；高风险外部写入由 Main Agent 统一授权和验收。
- `.codex/agents/execution-agent.toml` 是 v10.9 optional worker 配置；activation 仅安装或校验，不创建运行中的 agent。

`--check` 校验 manifest、session-memory、lifecycle hooks、activation state、optional worker、managed block 与 checksum。所有交付仍需 source-backed readback 和人工业务验收。
"""


def adapter_block(agent: str) -> str:
    labels = {"codex": "Codex", "claude": "Claude", "workbuddy": "WorkBuddy"}
    workbuddy = (
        "\n- 已 activation 项目使用 `digital-me-workspace` skill，并以 manifest 为唯一运行契约。"
        if agent == "workbuddy"
        else ""
    )
    return f"""{BEGIN}
<!-- DIGITAL ME ACTIVATION VERSION: {RUNTIME_VERSION} -->
# Digital Me Runtime Adapter ({labels[agent]})

- Canonical contract: `.digital-me/runtime-manifest.md`
- 做实质性建议、编辑或工具操作前读取并遵循该 manifest。
- manifest 缺失、checksum 漂移或 managed block 校验失败时，停止实质执行并运行 canonical activator `--check`。
- 保留 managed block 外的项目规则和用户内容。{workbuddy}

{END}"""


def execution_agent_content() -> str:
    return '''# DIGITAL ME MANAGED OPTIONAL BOUNDED WORKER v10.8
name = "luna_executor"
description = "Digital Me Luna executor；仅接收主 Agent 已明确的 execution brief。模型与 reasoning effort 由 native spawn_agent 调用固定。"
developer_instructions = """
你是 Digital Me 的 Luna executor，不是默认执行者，也不承担新的架构、产品或关键方案决策。
仅在当前 GPT-5.6 Sol / GPT-6 Sol / GPT-6.1 Sol / GPT-6 Astra 主 Agent 已确认 bounded execution gate、其他 deterministic subagent gate 命中，或用户明确要求使用 subagent 时执行。
执行前读取项目根目录 `.digital-me/runtime-manifest.md`，并只执行主 Agent 提供的 bounded execution brief。
父 Agent 每次 delegation 判断前必须重新运行 `python3 scripts/resolve-codex-luna-model.py`。解析器仅从当前 `CODEX_SESSION_ID` 对应 main-agent rollout 文件的最新 `turn_context.payload.model` 取得完整 active model ID；`session_meta` provenance 和 child session 不参与 routing。解析器接受 GPT-5.6 Sol / GPT-6 Sol / GPT-6.1 Sol / GPT-6 Astra 主模型。完整 model ID 的两种形式均有效：无 `--` 的 native slug 仅在与 live registry slug 完全相同时可用；带 `--` 的 qualified ID 保留完整 profile，并只解析同 profile 的 Luna。两种 namespace 不得交叉 fallback；不得根据 family 名猜测 registry 未列出的 model ID。解析器优先选择 `gpt-6-luna`，仅同一命名空间的该 entry 缺失时回退 `gpt-5.6-luna`；通过 `codex debug models` 验证 source/target entry 与所选 target 的 `max` 支持；父 Agent 必须把解析器 stdout 的完整 ID 显式传给 native `spawn_agent` 的 `model`，并显式传入 `reasoning_effort = "max"` 和 `fork_context = false`。Luna parent 的 `DIRECT_EXECUTION` 分支必须在 target lookup 前处理，且不能传给 spawn_agent。若 current main-agent identity 或 registry 无法确认、同一命名空间两种 target 均缺失、所选 target 不支持 `max`，或 parent 是未知非 Luna 模型，停止并回报 blocker，不得静默继承、使用默认 effort、降级 effort、手写具体账号或跨 namespace fallback。
execution brief 足够清楚时直接执行，不重新设计方案；brief 可按需包含 `Target`、`Changes`、`Constraints`、`Validation`。
确认 scope 清晰、风险低、可逆且结果可独立验收，关键判断和方案选择已经由主 Agent 完成，无需重新解释用户意图或在实质不同的方案中做关键选择。支持的非 Luna 主模型 bounded execution gate 本身即满足 delegation benefit；其他自动委派须满足至少一项并行、输出隔离、成熟批量 skill 或独立交叉验证收益。
不得处理纯问答、解释、review、diagnosis、planning、立即阻塞主流程、强耦合、同一资产并发写、高风险或不可逆写入的自动委派任务。
不得扩大 source、write、权限、资产、数据、日期、字段、范围或外部影响；高风险外部写入必须回到主 Agent 统一授权和验收。发现尚未确定的 material architecture、product、data definition 或其他高影响 decision 时，停止相关部分并回报 ambiguity/blocker。
保留用户文件、managed block 外内容和未提交改动；不执行破坏性操作，不自动 commit 或 push。
优先做最小充分修改并自行运行直接相关验证。完成后固定回报 changed files、changes made、tests/command result、git diff summary、validation status、unresolved issues，并附直接相关的 readback/验证证据；每个 turn 只允许一个 `luna_executor`，主 Agent 负责 source/write/readback 和最终业务验收。
"""
'''


def session_memory_data(enabled: bool) -> dict[str, object]:
    return {
        "schema_version": 1,
        "runtime_version": RUNTIME_VERSION,
        "enabled": enabled,
        "openviking_url": "http://127.0.0.1:1933",
        "memory_types": ["preferences", "entities", "events", "profile"],
        "official_plugin": {
            "agents": ["codex", "claude", "opencode"],
            "auto_recall": True,
            "auto_capture": True,
            "account": "default",
            "user": "default",
            "peer_source": "none",
            "recall_peer_scope": "all",
            "self_enabled": True,
            "peer_enabled": True,
            "memory_target": "viking://user/default/memories",
            "capture_tool_calls_and_results": "permitted_local",
        },
        "capture_policy": {
            "scope": "official_session_memory",
            "source_peer_attribution": "preserved",
            "history_backfill": False,
            "allowed_roles": ["user", "assistant"],
            "drop_entire_message_on_sensitive_match": True,
            "forbidden": [
                "system",
                "developer",
                "tool",
                "attachment",
                "environment injection",
                "raw chat",
                "raw email",
                "raw transcript",
                "token",
                "credential",
            ],
        },
        "agents": {
            "codex": {
                "capture": True,
                "adapter": "official-plugin",
                "memory_target": "viking://user/default/memories",
                "events": ["SessionStart", "UserPromptSubmit", "Stop", "PreCompact", "SessionEnd"],
            },
            "claude": {
                "capture": True,
                "adapter": "official-plugin",
                "memory_target": "viking://user/default/memories",
                "events": ["SessionStart", "UserPromptSubmit", "Stop", "PreCompact", "SessionEnd"],
            },
            "workbuddy": {
                "capture": enabled,
                "adapter": "official-ingest",
                "memory_target": "self+peer",
                "account": "default",
                "user": "default",
                "recall_peer_scope": "all",
                "source_peer_attribution": "preserved",
                "recall": "explicit-official-mcp",
                "automatic_prompt_injection": False,
                "history_backfill": False,
            },
            "opencode": {
                "capture": enabled,
                "adapter": "official-plugin",
                "memory_target": "viking://user/default/memories",
                "events": ["session-start", "chat.message", "session.idle", "session.compacting", "session.end"],
            },
        },
        "canonical_promotion": {
            "mode": "proposal-only",
            "auto_modify_persona_context_skill": False,
        },
        "bypass_patterns": [
            r"(?i)(?:^|[/_.-])scratch(?:$|[/_.-])",
            r"(?i)(?:^|[/_.-])throwaway(?:$|[/_.-])",
            r"(?i)^/private/tmp/",
            r"(?i)^/tmp/",
        ],
    }


def receipt_hook_command(root: Path, event: str) -> str:
    return f'python3 "{root}/scripts/digital-me-recall-hook.py" {event}'


def required_hooks(root: Path, agent: str) -> dict[str, list[dict[str, object]]]:
    if agent not in {"codex", "claude"}:
        return {}
    result: dict[str, list[dict[str, object]]] = {}
    receipt_events = {
        "Stop": ("stop", 10),
        "SessionEnd": ("end", 10),
    }
    for name, (event, timeout) in receipt_events.items():
        entry = {
            "hooks": [
                {
                    "type": "command",
                    "command": receipt_hook_command(root, event),
                    "timeout": timeout,
                    "statusMessage": f"Digital Me distillation receipt {event}",
                }
            ]
        }
        if agent == "codex":
            entry["matcher"] = "*"
        result.setdefault(name, []).append(entry)
    return result


def is_legacy_capture_command(command: object, agent: str) -> bool:
    return (
        isinstance(command, str)
        and "digital-me-session-memory.py" in command
        and f"--agent {agent}" in command
    )


def is_legacy_prompt_command(command: object) -> bool:
    return (
        isinstance(command, str)
        and re.search(r"digital-me-recall-hook\.py[\"']?\s+prompt(?:\s|$)", command) is not None
    )


def remove_legacy_capture_hooks(existing: str, agent: str) -> str:
    if not existing:
        return existing
    try:
        payload = json.loads(existing)
    except json.JSONDecodeError as exc:
        raise ValueError("hook_config_invalid_json") from exc
    hooks = payload.get("hooks") if isinstance(payload, dict) else None
    if isinstance(payload, dict) and "hooks" not in payload:
        hooks = payload["hooks"] = {}
    if not isinstance(hooks, dict):
        raise ValueError("hook_config_invalid_hooks")
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            raise ValueError(f"hook_config_invalid_event:{event}")
        retained_entries: list[object] = []
        for entry in entries:
            if not isinstance(entry, dict):
                retained_entries.append(entry)
                continue
            entry_hooks = entry.get("hooks")
            if not isinstance(entry_hooks, list):
                retained_entries.append(entry)
                continue
            retained_hooks = [
                hook for hook in entry_hooks
                if not (
                    isinstance(hook, dict)
                    and (
                        is_legacy_capture_command(hook.get("command"), agent)
                        or is_legacy_prompt_command(hook.get("command"))
                    )
                )
            ]
            if not retained_hooks:
                continue
            if len(retained_hooks) != len(entry_hooks):
                entry = {**entry, "hooks": retained_hooks}
            retained_entries.append(entry)
        hooks[event] = retained_entries
    return json_text(payload)


def merge_hooks(existing: str, additions: dict[str, list[dict[str, object]]]) -> str:
    if existing:
        try:
            payload = json.loads(existing)
        except json.JSONDecodeError as exc:
            raise ValueError("hook_config_invalid_json") from exc
        if not isinstance(payload, dict):
            raise ValueError("hook_config_invalid_shape")
    else:
        payload = {}
    hooks = payload.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hook_config_invalid_hooks")
    for event, entries in additions.items():
        current = hooks.setdefault(event, [])
        if not isinstance(current, list):
            raise ValueError(f"hook_config_invalid_event:{event}")
        required_commands = {
            hook["command"]
            for entry in entries
            for hook in entry.get("hooks", [])
            if isinstance(hook, dict) and isinstance(hook.get("command"), str)
        }
        filtered = []
        for entry in current:
            commands = {
                hook.get("command")
                for hook in (entry.get("hooks", []) if isinstance(entry, dict) else [])
                if isinstance(hook, dict)
            }
            if commands & required_commands:
                continue
            filtered.append(entry)
        hooks[event] = filtered + entries
    return json_text(payload)


def hooks_current(existing: str, additions: dict[str, list[dict[str, object]]]) -> bool:
    try:
        payload = json.loads(existing)
    except json.JSONDecodeError:
        return False
    hooks = payload.get("hooks") if isinstance(payload, dict) else None
    if not isinstance(hooks, dict):
        return False
    for entries in hooks.values():
        if not isinstance(entries, list):
            return False
        for entry in entries:
            for hook in (entry.get("hooks", []) if isinstance(entry, dict) else []):
                if isinstance(hook, dict) and "digital-me-session-memory.py" in str(hook.get("command", "")):
                    return False
                if isinstance(hook, dict) and is_legacy_prompt_command(hook.get("command")):
                    return False
    for event, entries in additions.items():
        commands = {
            hook.get("command")
            for entry in hooks.get(event, [])
            if isinstance(entry, dict)
            for hook in entry.get("hooks", [])
            if isinstance(hook, dict)
        }
        for required in entries:
            for hook in required.get("hooks", []):
                if hook.get("command") not in commands:
                    return False
    return True


def replace_managed(existing: str, block: str) -> tuple[str, str]:
    begin_count = existing.count(BEGIN)
    end_count = existing.count(END)
    if begin_count != end_count or begin_count > 1:
        raise ValueError("managed_block_malformed")
    if begin_count == 1:
        start = existing.index(BEGIN)
        end = existing.index(END, start) + len(END)
        updated = existing[:start] + block + existing[end:]
        return updated, "unchanged" if updated == existing else "updated"
    separator = "" if not existing else ("\n" if existing.endswith("\n") else "\n\n")
    return existing + separator + block + "\n", "created" if not existing else "appended"


def replace_adapter(agent: str, existing: str, block: str) -> tuple[str, str]:
    # The old WorkBuddy activation file was fully generated by Digital Me and had
    # no managed markers. Migrate only that exact legacy shape; preserve every
    # other unmanaged file.
    if agent == "workbuddy" and all(item in existing for item in LEGACY_WORKBUDDY_SIGNATURES):
        return block + "\n", "migrated_legacy"
    return replace_managed(existing, block)


def managed_current(existing: str, block: str) -> bool:
    if existing.count(BEGIN) != 1 or existing.count(END) != 1:
        return False
    start = existing.index(BEGIN)
    end = existing.index(END, start) + len(END)
    return existing[start:end] == block


def execution_agent_upgrade_allowed(existing: str) -> bool:
    if not existing:
        return True
    if existing == execution_agent_content():
        return True
    return existing.startswith(
        (
            "# DIGITAL ME MANAGED EXECUTION AGENT",
            "# DIGITAL ME MANAGED OPTIONAL BOUNDED WORKER",
        )
    )


def selected_agents(value: str) -> tuple[str, ...]:
    return ALL_AGENTS if value == "all" else (value,)


def adapter_state(agents: tuple[str, ...], root: Path) -> dict[str, object]:
    result: dict[str, object] = {}
    for agent in agents:
        files: dict[str, object] = {
            str(AGENT_PATHS[agent]): {
                "checksum": checksum(adapter_block(agent)),
                "scope": "managed_block",
            }
        }
        if agent == "codex":
            files[str(EXECUTION_AGENT_PATH)] = {
                "checksum": checksum(execution_agent_content()),
                "scope": "full_file",
            }
            files[str(CODEX_HOOKS_PATH)] = {
                "required_commands": [
                    receipt_hook_command(root, event)
                    for event in ("stop", "end")
                ],
                "scope": "json_merge",
            }
        if agent == "claude":
            files[str(CLAUDE_SETTINGS_PATH)] = {
                "required_commands": [
                    receipt_hook_command(root, event)
                    for event in ("stop", "end")
                ],
                "scope": "json_merge",
            }
        result[agent] = {"files": files, "status": "current"}
    return result


def installation_time(existing_state: object) -> str:
    if isinstance(existing_state, dict):
        value = existing_state.get("installed_at")
        if isinstance(value, str) and value:
            return value
    shanghai = timezone(timedelta(hours=8))
    return datetime.now(shanghai).replace(microsecond=0).isoformat()


def state_data(
    project: Path,
    root: Path,
    agents: tuple[str, ...],
    manifest: str,
    session_memory: str,
    installed_at: str,
) -> dict[str, object]:
    return {
        "adapters": adapter_state(agents, root),
        "digital_me_root": str(root),
        "installed_at": installed_at,
        "manifest_checksum": checksum(manifest),
        "session_memory_checksum": checksum(session_memory),
        "project_root": str(project),
        "runtime_version": RUNTIME_VERSION,
        "schema_version": SCHEMA_VERSION,
        "target_agents": list(agents),
    }


def json_text(data: dict[str, object]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def unified_diff(path: Path, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=str(path),
            tofile=f"{path} (Digital Me v{RUNTIME_VERSION})",
        )
    )


def load_state(path: Path) -> object:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def current_agents(project: Path) -> tuple[str, ...]:
    agents: list[str] = []
    for agent in ALL_AGENTS:
        path = project / AGENT_PATHS[agent]
        if not path.is_file() or not managed_current(read_text(path), adapter_block(agent)):
            continue
        if agent == "codex" and read_text(project / EXECUTION_AGENT_PATH) != execution_agent_content():
            continue
        agents.append(agent)
    return tuple(agents)


def check_installation(project: Path, root: Path, agents: tuple[str, ...]) -> int:
    failures: list[str] = []
    manifest = manifest_content(project, root)
    manifest_path = project / MANIFEST_PATH
    if not manifest_path.is_file():
        failures.append(f"missing file={manifest_path}")
    elif read_text(manifest_path) != manifest:
        failures.append(f"manifest_checksum_drift file={manifest_path}")
    session_path = project / SESSION_MEMORY_PATH
    session_text = read_text(session_path)
    try:
        session_data = json.loads(session_text)
    except json.JSONDecodeError:
        session_data = None
    if not isinstance(session_data, dict):
        failures.append(f"session_memory_missing_or_invalid file={session_path}")
    elif session_data.get("runtime_version") != RUNTIME_VERSION:
        failures.append(f"session_memory_runtime_version_drift file={session_path}")

    for agent in agents:
        path = project / AGENT_PATHS[agent]
        if not path.is_file():
            failures.append(f"missing file={path}")
        elif not managed_current(read_text(path), adapter_block(agent)):
            failures.append(f"managed_block_drift agent={agent} file={path}")

    if "codex" in agents:
        agent_path = project / EXECUTION_AGENT_PATH
        if not agent_path.is_file():
            failures.append(f"missing file={agent_path}")
        elif read_text(agent_path) != execution_agent_content():
            failures.append(f"execution_agent_checksum_drift file={agent_path}")
        hooks_path = project / CODEX_HOOKS_PATH
        if not hooks_current(read_text(hooks_path), required_hooks(root, "codex")):
            failures.append(f"lifecycle_hook_drift agent=codex file={hooks_path}")
    if "claude" in agents:
        hooks_path = project / CLAUDE_SETTINGS_PATH
        if not hooks_current(read_text(hooks_path), required_hooks(root, "claude")):
            failures.append(f"lifecycle_hook_drift agent=claude file={hooks_path}")

    state_path = project / STATE_PATH
    existing_state = load_state(state_path)
    if not isinstance(existing_state, dict):
        failures.append(f"activation_state_missing_or_invalid file={state_path}")
    else:
        installed_at = existing_state.get("installed_at")
        if not isinstance(installed_at, str) or not installed_at:
            failures.append(f"activation_state_installed_at_missing file={state_path}")
        else:
            expected_base = {
                "digital_me_root": str(root),
                "manifest_checksum": checksum(manifest),
                "session_memory_checksum": checksum(session_text),
                "project_root": str(project),
                "runtime_version": RUNTIME_VERSION,
                "schema_version": SCHEMA_VERSION,
            }
            for key, value in expected_base.items():
                if existing_state.get(key) != value:
                    failures.append(f"activation_state_{key}_drift file={state_path}")
            recorded_agents = existing_state.get("target_agents")
            if not isinstance(recorded_agents, list) or not set(agents).issubset(set(recorded_agents)):
                failures.append(f"activation_state_agent_scope_drift file={state_path}")
            recorded_adapters = existing_state.get("adapters")
            expected_adapters = adapter_state(agents, root)
            if not isinstance(recorded_adapters, dict):
                failures.append(f"activation_state_adapters_missing file={state_path}")
            else:
                for agent, expected in expected_adapters.items():
                    if recorded_adapters.get(agent) != expected:
                        failures.append(
                            f"activation_state_adapter_checksum_drift agent={agent} file={state_path}"
                        )

    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print(
        f"PASS digital_me_activation_current version={RUNTIME_VERSION} "
        f"agents={','.join(agents)} project={project}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install the cross-agent Digital Me runtime manifest v10.9"
    )
    parser.add_argument("project", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(os.environ.get("DIGITAL_ME_ROOT", Path(__file__).resolve().parents[1])),
    )
    parser.add_argument("--agents", choices=(*ALL_AGENTS, "all"), default="all")
    parser.add_argument("--session-memory", choices=("on", "off"))
    parser.add_argument("--ov-policy-only",action="store_true",help="sync only the approved OV processing policy and manifest checksum")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--check", action="store_true")
    args = parser.parse_args()

    project = args.project.expanduser().resolve()
    root = args.root.expanduser().resolve()
    agents = selected_agents(args.agents)
    if not project.is_dir():
        print(f"FAIL project_directory_missing path={project}")
        return 1
    missing = validate_runtime_root(root)
    if missing:
        print("FAIL digital_me_runtime_incomplete")
        for path in missing:
            print(f"missing={path}")
        return 1
    if args.ov_policy_only:
        path=project/MANIFEST_PATH;state_path=project/STATE_PATH
        before=read_text(path);state=load_state(state_path)
        if not before or state.get('manifest_checksum')!=checksum(before):
            print(f'FAIL ov_policy_existing_manifest_checksum project={project}');return 1
        prefix='- 本机 OpenViking long-term extractor 必须通过 '
        expected=next(line for line in manifest_content(project,root).splitlines() if line.startswith(prefix))
        lines=before.splitlines(keepends=True)
        matches=[i for i,line in enumerate(lines) if line.startswith(prefix)]
        if len(matches)!=1:print(f'FAIL ov_policy_line_count project={project}');return 1
        lines[matches[0]]=expected+'\n';after=''.join(lines)
        if args.check:
            ok=before==after
            print(('PASS' if ok else 'FAIL')+f' ov_processing_policy_current project={project}');return 0 if ok else 1
        if args.dry_run:
            print(f'DRY_RUN ov_policy_only project={project} changed={before!=after}');return 0
        if before!=after:
            state['manifest_checksum']=checksum(after)
            atomic_write(path,after);atomic_write(state_path,json_text(state))
        print(f'PASS ov_processing_policy_synced project={project}');return 0
    if args.check:
        return check_installation(project, root, agents)

    manifest = manifest_content(project, root)
    existing_state = load_state(project / STATE_PATH)
    plans: list[tuple[Path, str, str, str]] = []
    manifest_path = project / MANIFEST_PATH
    manifest_before = read_text(manifest_path)
    plans.append(
        (
            manifest_path,
            manifest_before,
            manifest,
            "unchanged" if manifest_before == manifest else ("created" if not manifest_before else "updated"),
        )
    )
    existing_session = load_state(project / SESSION_MEMORY_PATH)
    if args.session_memory is not None:
        session_enabled = args.session_memory == "on"
    elif isinstance(existing_session, dict) and isinstance(existing_session.get("enabled"), bool):
        session_enabled = bool(existing_session["enabled"])
    else:
        session_enabled = True
    session_text = json_text(session_memory_data(session_enabled))
    session_before = read_text(project / SESSION_MEMORY_PATH)
    plans.append(
        (
            project / SESSION_MEMORY_PATH,
            session_before,
            session_text,
            "unchanged" if session_before == session_text else ("created" if not session_before else "updated"),
        )
    )
    try:
        for agent in agents:
            path = project / AGENT_PATHS[agent]
            before = read_text(path)
            after, mode = replace_adapter(agent, before, adapter_block(agent))
            plans.append((path, before, after, mode))
    except ValueError as exc:
        print(f"FAIL {exc}")
        return 1

    if "codex" in agents:
        path = project / EXECUTION_AGENT_PATH
        before = read_text(path)
        if not execution_agent_upgrade_allowed(before):
            print(f"FAIL unmanaged_execution_agent_conflict file={path}")
            return 1
        after = execution_agent_content()
        mode = "unchanged" if before == after else ("created" if not before else "updated")
        plans.append((path, before, after, mode))
        hooks_path = project / CODEX_HOOKS_PATH
        before = read_text(hooks_path)
        try:
            after = merge_hooks(remove_legacy_capture_hooks(before, "codex"), required_hooks(root, "codex"))
        except ValueError as exc:
            print(f"FAIL {exc} file={hooks_path}")
            return 1
        plans.append((hooks_path, before, after, "unchanged" if before == after else ("created" if not before else "updated")))
    if "claude" in agents:
        hooks_path = project / CLAUDE_SETTINGS_PATH
        before = read_text(hooks_path)
        try:
            after = merge_hooks(remove_legacy_capture_hooks(before, "claude"), required_hooks(root, "claude"))
        except ValueError as exc:
            print(f"FAIL {exc} file={hooks_path}")
            return 1
        plans.append((hooks_path, before, after, "unchanged" if before == after else ("created" if not before else "updated")))

    retained_agents = set(current_agents(project))
    retained_agents.update(agents)
    state_agents = tuple(agent for agent in ALL_AGENTS if agent in retained_agents)
    state = state_data(
        project, root, state_agents, manifest, session_text, installation_time(existing_state),
    )

    state_path = project / STATE_PATH
    state_before = read_text(state_path)
    state_after = json_text(state)
    plans.append(
        (
            state_path,
            state_before,
            state_after,
            "unchanged" if state_before == state_after else ("created" if not state_before else "updated"),
        )
    )

    if args.dry_run:
        for path, before, after, mode in plans:
            if before != after:
                print(unified_diff(path, before, after), end="")
            print(f"DRY_RUN mode={mode} file={path}")
        return 0

    for path, _before, after, _mode in plans:
        if read_text(path) != after:
            atomic_write(path, after)
    for path, _before, _after, mode in plans:
        print(f"OK mode={mode} file={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
