#!/usr/bin/env python3
"""Install or verify the cross-agent Digital Me runtime manifest v10.7."""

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
RUNTIME_VERSION = "10.7"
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
    "This WorkBuddy project uses a configured local Digital Me workspace.",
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
    )
    return [root / relative for relative in required if not (root / relative).is_file()]


def manifest_content(project: Path, root: Path) -> str:
    brief_version = runtime_brief_version(root)
    decision_log = root / "context/decision-log/index.md"
    return f"""# Digital Me Runtime Manifest

- Schema version: `{SCHEMA_VERSION}`
- Runtime contract version: `v{RUNTIME_VERSION}`
- Digital Me root: `{root}`
- Runtime brief version: `{brief_version}`
- Project root: `{project}`
- Decision Log: `{decision_log}`

本文件是该项目供 Codex、Claude 与 WorkBuddy 共同读取的唯一跨 Agent 运行契约。各 adapter 只负责指向本文件，不维护独立完整规则。

## 项目路由

- 先使用当前项目的正式 source、项目规则与本 manifest；需要 Digital Me 背景时再按 L1/L2/L3 路由到 `{root}`。
- OpenViking 只提供参考记忆。正式 source、当前项目文件与已确认 canonical Digital Me 文件优先。
- Decision Log 只保存最小决策索引；需要细节时沿 `source` 回到 canonical 文件核验。

## L1 / L2 / L3

- L1：非简单任务读取 `{root}/context/distilled/runtime-brief.md` 与 `{root}/private/persona/runtime-core.md`；业务沟通任务追加 `{root}/context/distilled/communication-brief.md`。
- L2：项目、材料、proposal、workflow、指标口径或跨项目任务按需读取 `{root}/context/distilled/bootstrap-context.md`、`{root}/context/index.md`、`{root}/skills/index.md` 及匹配的 project/resource 文件。
- L3：仅在用户明确要求个人背景、leadership review、敏感协同、persona/master context 或深层判断时，按 Digital Me 规则读取必要的 private 文件；不得默认展开完整 private。

## Progressive Disclosure (L0 → L2 Hydration)

- Recall 唯一入口：`{root}/scripts/digital-me-context-pack.sh --scope auto --hydrate`；Codex、Claude 与 WorkBuddy 共用这一中央实现，各 adapter 不复制 Persona/Context/Skill。
- 固定流程：简单任务判断 → 固定 L1 加载 → OpenViking L0 Recall（最多 3 个候选）→ hydration gate 判断 → 自动展开最多 2 份相关 canonical 本地 L2 → 需要时核验正式 Source → 基于已读取内容完成任务。
- L2 自动展开条件：项目现状/进度/风险/owner；指标口径/业务规则/日期边界；历史决策/会议结论/方案变化；具体工作流/Skill 使用规则；Persona/管理判断/沟通取舍（走 L3）；用户要求"结合我的情况/根据之前记录"；用户要求引用、证据或来源。简单翻译、格式转换、时间查询、不依赖背景的改写继续跳过。
- Hydration 规则：只读 L0 已返回的候选；优先 canonical 本地 L2；每份 L2 只提取与问题相关的段落；L0 路由摘要约 400 字符 + L2 相关段落约 1,600 字符，总注入约 2,000 字符；L3 Persona 另保留约 800 字符。
- 歧义与证据：top-2 L2 候选分数接近、找不到唯一 L2、内容冲突或证据不足时报告候选，不猜测、不自行选择。
- 数据源优先级：用户指定的正式 Source > 当前项目文件 > 已确认 canonical L2 > OpenViking Resource > OpenViking Session Memory；Session Memory 只提供线索，稳定事实继续核验 canonical 或正式 Source。
- Team OpenViking 路由：个人工作背景走本机 Digital Me OpenViking；Team 业务知识显式调用 `team-knowledge-retrieval` 并返回 Team L2 原文证据包；连接诊断或未配置走 `openviking-team-client.sh`；Team KB 不进入每次对话的默认 Recall。
- Audit：每次 Recall 记录 L0 候选 URI/分数、hydration 是否触发、触发原因、实际读取的 L2 URI、段落 checksum（不记录完整敏感正文）、Source 核验标记、fallback/错误与耗时（recall-audit DB schema v6 的 `hydrations` 表）。
- OpenViking 不可用时 12 秒内回退固定 L1，本次任务继续执行；L2 hydration 只读，OpenViking 内容继续标记为"参考记忆"。

## 数据与知识边界

- `workspace` 保存脱敏、可审计的 context、skills、resources、runs 与 proposals。
- `private` 只在本机按需读取，不得复制到项目 adapter、manifest、Git、团队资产、外部 connector 或远程系统。
- `team-staging` 只接收已脱敏、已 review 且登记 manifest 的候选资产；`team-remote` 必须独立授权和验证，不与本机 private/workspace 混用。
- 不复制完整 private/context，不写入 credentials、token、raw chats、录音、未脱敏 transcript 或本地 MCP 配置。

## Session Memory

- `.digital-me/session-memory.json` 独立控制 Capture；默认 `enabled=true`，可通过 activation `--session-memory off` 关闭。Recall 仍只由 `scripts/digital-me-context-pack.sh --scope auto --hydrate` 触发，Canonical Promotion 仍走 proposal + 人工确认。
- Codex、Claude 与 WorkBuddy 的 thin lifecycle hooks 都调用 `{root}/scripts/digital-me-session-memory.py`；Codex/Claude 的项目级 hooks 由 activation 安装，WorkBuddy 的用户级 hooks 单独安装到 `~/.workbuddy/settings.json`。不复制完整 memory plugin，也不增加第二个 auto recall。
- Session message 不设置 `peer_id`，使用 `self=true / peer=false` 写入共享的 `viking://user/default/memories`；跨 Agent 读取同一 self memory。
- Capture 只允许安全清洗后的 `user` / `assistant` 纯文本。system、developer、tool、附件、环境注入、raw chat/email/transcript、token、credential 命中时整条丢弃。
- WorkBuddy 原生 Memory 需先在 WorkBuddy「设置 → 记忆」中关闭，capture 才允许打开；关闭后由用户级 hooks 接入，不回填 WorkBuddy 历史。
- 本机 OpenViking long-term extractor 必须通过 `{root}/scripts/configure-openviking-session-memory.py --check`：VLM 使用本机 `qwen3.5:4b`，原生记忆提取保持开启，query planner 保持 intent 专用模型。常规摘要与记忆蒸馏默认非 thinking；thinking 是可选推理模式，不作为后台处理硬要求。回退到备份时保留该备份的模型设置。
- scratch、临时测试和 throwaway session 默认 bypass；commit 失败保留 cursor/state，由 SessionStart orphan recovery 重试。

## End-of-Task Distillation Gate

- 每个非简单 turn 预期由 Agent 在最终回复前调用 `{root}/scripts/digital-me-session-distill.py record`，记录本轮实际 outcome 并绑定 exact `thread_id + turn_id`；简单翻译、时间查询与纯格式转换可跳过。
- outcome 统一为 `no_change`、`candidate_created`、`candidate_updated`、`pending_created`、`pending_updated`、`implemented_artifact` 或 `deferred`。未确认信息只能进入 candidate/pending proposal，不得自动修改 Persona、Context 或 Skill canonical。
- Codex 与 Claude 的 `UserPromptSubmit` 提供 best-effort 提醒；`Stop` 按 exact `thread_id + turn_id` 检查 receipt，缺失时自动、幂等地写入 `deferred / missed_distillation` fallback，以 exit 0、空 stdout 返回，不阻塞任务。之后由 Agent 写入的真实 receipt 按 `created_at` 成为最新结果；`SessionEnd` 关闭 session。审计库不可用时仅将短诊断写入 stderr，exit 0，不输出补录命令或伪造 receipt。
- WorkBuddy 仍由 adapter/runtime 指引 Agent 按本轮实际结果记录 receipt 和状态；不宣称有等同的 Stop hook fallback。
- 最终回复固定附加一行由 deterministic mapping 生成的状态：`Digital Me 更新建议：无新增`，或对应的 `candidate`、`pending`、`implemented`、`deferred` 状态。该机制不增加第二次 LLM、额外 Recall 或 subagent。

## 表达规则

- 默认中文为主；专有名词、系统名、职能称呼和常用业务表达可以保留英文。
- SeaTalk、邮件、PMO tracker、会议 update、deck note 等业务沟通遵循 communication brief，优先写当前情况、证据、风险、owner/PIC、待确认项和下一步。
- 不编造数字、owner、source、完成状态或因果；未确认内容明确标记为待确认。
- 除非用户明确要求正式报告、完整分析框架或固定模板，简单问题直接回答，复杂内容才按实际需要分层；不固定使用三段式、三点式或咨询报告式标题。
- 直接陈述判断和定义，避免“不是 A，而是 B”、先否定再定义、重复换句话说、段尾升华和泛化的正确废话。
- 优先使用具体动作、对象、数据、负责人和限制条件，减少抽象名词、高级词、工整排比、过渡词、冒号、括号和过度谨慎限定。
- 输出范围跟随用户当前问题，不主动补齐无关的风险、长期方案、替代路线或额外下一步；内容数量和句子长短由信息本身决定，不为形式凑整。
- 方案必须反映真实约束，包括已有系统、历史限制、成本、owner、日期和执行问题；没有实际依据时不写装饰性完整方案。

## Source / Write / Readback Gate

1. 写入前锁定 source、target、权限边界、precondition、允许范围和验收标准。
2. 只修改明确授权的文件、字段、range 或对象；保留 managed block 外的用户内容和已有未提交改动。
3. 外部写入、发布、发送、删除、覆盖、push 或生产操作必须遵守当前任务的明确授权，不得由 adapter 扩权。
4. 写入后必须按资产类型回读值、结构、格式、视觉布局或用户可见状态；工具调用成功本身不等于交付完成。
5. 重要决策写入 `{decision_log}` 的最小索引，完整证据保留在 source/run/proposal。

## Agent 路由与质量 Gate

- 主 Agent 默认端到端负责 context、工具执行、source/write/readback 与最终验收。
- 每次 delegation 判断前，重新运行 `python3 scripts/resolve-codex-luna-model.py`，以当前 `CODEX_SESSION_ID` 对应 main rollout 的最新 `turn_context.payload.model` 识别实际主模型。明确支持 GPT-5.6 Sol、GPT-6 Sol、GPT-6.1 Sol、GPT-6 Astra；用户在同一 parent session 中切换模型无需重新 activation 或维护 `current_model` 状态。未知主模型 fail closed。
- 当 active main model 为 GPT-5.6 Sol、GPT-6 Sol、GPT-6.1 Sol 或 GPT-6 Astra，且任务命中 bounded execution gate 时，必须自动委派给一个 `luna_executor`：scope、目标和验收证据明确；关键判断与方案选择已由主 Agent 完成；Luna 无需重新解释用户意图或在实质不同的方案间做选择；工作风险低、可逆、可独立验收。除非用户明确禁用 subagent，命中后不得由主 Agent直接完成执行。
- 纯问答、解释、review、diagnosis、planning、简单翻译、时间查询和不需要工具的格式调整由主 Agent直接完成，不为路由而创建 worker。立即阻塞主流程、强耦合、同一资产并发写、高风险或不可逆写入、scope/验收不清楚的任务也不自动委派。
- bounded execution 根据 parent 的完整 model ID 命名空间选择 `GPT-6 Luna`，缺失时回退 `GPT-5.6 Luna`。完整 model ID 的两种形式均有效：无 `--` 的 native slug 仅在与 live registry slug 完全相同时可用；带 `--` 的 qualified ID 保留完整 profile，并只解析同 profile 的 Luna。两种 namespace 不得交叉 fallback；不得根据 family 名猜测 registry 未列出的 model ID。所选 executor 固定 `reasoning_effort = "max"`、`fork_context = false`；每个 turn 最多创建一个 `luna_executor`，只接收 bounded execution brief。parent 为 GPT-5.6 Luna 或 GPT-6 Luna 时，resolver 返回 `DIRECT_EXECUTION: <完整 parent model ID>`，由 parent 直接执行符合边界的任务，不 spawn、不因 self-delegation 标记 BLOCKER。主 Agent 的 reasoning effort 继续由当前用户 / profile 控制。
- 未命中 bounded execution gate 时，只有在两个以上独立并行子任务、大量中间输出隔离、成熟 skill 批量任务或独立交叉验证带来明确收益时才自动委派其他 subagent。用户可要求使用或禁用 subagent，但不得扩大 source、write 或权限边界。
- 每次路由必须在执行前输出 `Routing receipt`，包含 decision、reason、parent model、agent role、resolved model 和 effort；最终验收再回报 changed files、validation 与 unresolved issues。resolver 或 spawn 失败时 receipt 标记 `blocked`，不得静默回到主 Agent 执行。
- 模型路由：GPT-6 Sol 是默认主模型；同一 session 可切换 GPT-5.6 Sol、GPT-6 Sol、GPT-6.1 Sol 与 GPT-6 Astra。四者都直接判断是否委派给同一命名空间的 GPT-6 Luna executor；qualified ID 只使用同 profile target，native ID 只使用无 profile 的精确 registry slug；对应 namespace 下缺失时回退 GPT-5.6 Luna executor；分析、root-cause、架构、冲突与关键取舍由当前主 Agent 保留。高风险外部写入由主 Agent 统一授权和验收。
- `.codex/agents/execution-agent.toml` 仅作为 v10.7 optional bounded worker 的受管配置；activation 只安装或校验配置，不创建运行中的 agent。
- `--check` 检查 manifest、session-memory、lifecycle hooks、activation state、optional worker、managed block 与 checksum；模型输出仍需 source-backed readback 与人工业务验收。
"""


def adapter_block(agent: str) -> str:
    labels = {"codex": "Codex", "claude": "Claude", "workbuddy": "WorkBuddy"}
    extra = ""
    routing = (
        "- 主 Agent 默认端到端负责 context、source/write/readback 和最终验收；subagent 仅在 deterministic gate 命中或用户明确要求时使用，且必须 scope 清晰、结果可独立验收。\n"
        "- 当前 GPT-5.6 Sol / GPT-6 Sol / GPT-6.1 Sol / GPT-6 Astra 主模型的 bounded execution gate 命中时，低风险、可逆、scope 明确且可独立验收的执行工作必须自动交给一个 `luna_executor`；其他自动委派仍需满足独立并行、输出隔离、成熟批量 skill 或独立交叉验证收益。\n"
        "- 纯问答与需要主 Agent判断的工作直接处理；立即阻塞主流程、强耦合、同一资产并发写、高风险或不可逆写入禁止自动委派。用户不得借 override 扩大 source、write 或权限边界。"
        if agent == "codex"
        else "- 主 Agent 默认端到端负责 context、工具执行、source/write/readback 和最终验收；subagent 仅在 deterministic gate 命中或用户明确要求时使用。\n"
        "- 自动委派前必须 scope 清晰、可独立验收，并满足至少一项收益：两个以上独立并行子任务、大量中间输出隔离、成熟 skill 批量任务、独立交叉验证。\n"
        "- 立即阻塞主流程、强耦合、短任务、同一资产并发写、高风险写入禁止自动委派；用户不得借 override 扩大 source、write 或权限边界。"
    )
    if agent == "codex":
        extra = (
            "\n- Codex 的 bounded worker 由 deterministic gate 或用户明确要求触发；主 Agent 保留最终授权和验收。"
            "\n- Main agent owns reasoning, planning, consequential decisions, ambiguity handling, and final integration/review。"
            "\n- 每次 delegation 判断前重新运行 `python3 scripts/resolve-codex-luna-model.py`，从当前 `CODEX_SESSION_ID` 对应 main rollout 的最新 `turn_context.payload.model` 识别实际主模型。GPT-5.6 Sol、GPT-6 Sol、GPT-6.1 Sol 与 GPT-6 Astra 是明确支持的主模型；同一 parent session 可手动切换，无需重新 activation 或维护 `current_model` 状态。未知主模型 fail closed。"
            "\n- 解析器优先选择同一命名空间的 GPT-6 Luna，仅目标缺失时回退 GPT-5.6 Luna。"
            "\n- 当前主模型为 GPT-5.6 Sol、GPT-6 Sol、GPT-6.1 Sol 或 GPT-6 Astra，且 requested change/target/constraints/expected outcome 明确、关键判断与方案选择已完成、Luna 无需重新解释意图或独立做关键选择、结果可检查、工作低风险且可逆时，命中 bounded execution gate，必须自动委派给 `luna_executor`。除非用户明确禁用 subagent，命中后不得由主 Agent直接完成执行。"
            "\n- `luna_executor` 适合执行已确定方案、已知 root cause 的具体修复、明确的文件编辑/转换、重复性批量修改和直接相关验证。"
            "\n- 纯问答、解释、review、diagnosis、planning、简单翻译、时间查询和不需要工具的格式调整留在主 Agent。需求澄清、架构或产品决策、重大方案比较、多原因 root-cause diagnosis、冲突要求、强耦合工作、高风险或不可逆写入和失败后的 replanning 也留在主 Agent。"
            "\n- 委派时临时生成简短 execution brief，按需包含 `Target`、`Changes`、`Constraints`、`Validation`；复用 `.codex/agents/execution-agent.toml` 中 `name = \"luna_executor\"` 的 native role。每次委派前运行 `python3 scripts/resolve-codex-luna-model.py`，仅从当前 `CODEX_SESSION_ID` 对应 main-agent rollout 文件的最新 `turn_context.payload.model` 取得完整 active model ID；`session_meta` provenance 和 child session 不参与 routing。先核对 parent ID 是否与 live registry 中的完整 slug 精确一致；GPT-5.6 Luna / GPT-6 Luna 的 `DIRECT_EXECUTION` 结果由 parent 直接执行，不传入 spawn_agent。完整 model ID 的两种形式均有效：无 `--` 的 native slug 仅在与 live registry slug 完全相同时可用；带 `--` 的 qualified ID 保留完整 profile，并只解析同 profile 的 Luna。两种 namespace 不得交叉 fallback；不得根据 family 名猜测 registry 未列出的 model ID。仅将解析器 stdout 返回的完整 resolved model ID 显式传给 native `spawn_agent` 的 `model`，同时必须显式传入 `reasoning_effort = \"max\"` 和 `fork_context = false`。找不到可靠的 current main-agent turn context、解析失败、未知非 Luna 主模型、同一命名空间的两种 Luna target 均不存在或所选 target 不支持 `max` 时 fail closed，禁止委派、静默使用默认 effort、降级 effort、手写具体账号或跨 namespace fallback。"
            "\n- Luna 只执行 brief 及直接相关验证，返回 changed files、changes made、tests/command result、git diff summary、validation status、unresolved issues；不得重新设计或猜测 material decision，遇到 material ambiguity 时停止相关部分并回报主 Agent。"
            "\n- 委派流程：Main Agent → execution brief → Luna 执行并验证 → 返回结果 → Main Agent review 并继续。"
            "\n- 每个 turn 最多创建一个 `luna_executor`。委派前输出 `Routing receipt`，包含 decision、reason、parent model、agent role、resolved model 和 effort；最终验收回报 changed files、validation 与 unresolved issues。resolver 或 spawn 失败时标记 `blocked`，不得静默回到主 Agent 执行。parent 为 GPT-5.6 Luna 或 GPT-6 Luna 时，resolver 返回 `DIRECT_EXECUTION: <完整 parent model ID>`，由 parent 直接执行符合边界的任务，不 spawn、不因 self-delegation 标记 BLOCKER。"
        )
    elif agent == "workbuddy":
        extra = (
            "\n- 已 activation 的项目调用 `digital-me-workspace` skill；该 skill 只做 manifest "
            "路由与本机 recall adapter。"
        )
    session_hooks = (
        "\n- Codex/Claude 的 `UserPromptSubmit` 提供 best-effort 提醒；`Stop` 按 exact "
        "`thread_id + turn_id` 检查 receipt，缺失时自动、幂等地写入 "
        "`deferred / missed_distillation` fallback，以 exit 0、空 stdout 返回，不阻塞任务。"
        "之后由 Agent 写入的真实 receipt 按 `created_at` 成为最新结果；`SessionEnd` 关闭 session。"
        "审计库不可用时仅将短诊断写入 stderr，exit 0，不输出补录命令或伪造 receipt。"
        if agent in {"codex", "claude"}
        else "\n- WorkBuddy 由 adapter/runtime 指引 Agent 按本轮实际结果记录 receipt 和状态；"
        "当前不宣称有等同的 Stop hook fallback。"
    )
    session_extra = (
        "\n- Session Capture 与 Recall 分离：本 adapter 只调用中央 lifecycle capture；"
        "`context-pack --hydrate` 是唯一 auto recall 入口（L0 → hydration gate → L2 自动展开）。"
        "\n- 每个非简单 turn 预期由 Agent 在最终回复前记录本轮实际 outcome 的 exact-turn "
        "distillation receipt；简单翻译、时间查询与纯格式转换可跳过。"
        + session_hooks
        + "\n- 最终回复固定附加 `Digital Me 更新建议：...` 状态行。"
    )
    return f"""{BEGIN}
<!-- DIGITAL ME ACTIVATION VERSION: {RUNTIME_VERSION} -->
# Digital Me Runtime Adapter ({labels[agent]})

- Canonical contract: `.digital-me/runtime-manifest.md`
- 做实质性建议、编辑或工具操作前读取并遵循该 manifest；adapter 不复制完整 runtime/private/context。
- manifest 缺失、checksum 漂移或 managed block 校验失败时停止实质执行，并运行 canonical activation `--check`。
- 保留 managed block 外的项目规则和用户内容。{extra}{session_extra}
{routing}

{END}"""


def execution_agent_content() -> str:
    return '''# DIGITAL ME MANAGED OPTIONAL BOUNDED WORKER v10.7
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
        "recall": {
            "auto_entrypoint": "scripts/digital-me-context-pack.sh --scope auto",
            "unique_auto_recall": True,
        },
        "capture_policy": {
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
                "adapter": "thin-hook",
                "memory_target": "self",
                "events": ["SessionStart", "Stop", "PreCompact"],
            },
            "claude": {
                "capture": True,
                "adapter": "thin-hook",
                "memory_target": "self",
                "events": ["SessionStart", "Stop", "PreCompact", "SessionEnd"],
            },
            "workbuddy": {
                "capture": enabled,
                "adapter": "thin-hook",
                "memory_target": "self",
                "events": ["SessionStart", "Stop", "PreCompact", "SessionEnd"],
                "history_backfill": False,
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


def hook_command(root: Path, agent: str, event: str) -> str:
    return (
        f'python3 "{root}/scripts/digital-me-session-memory.py" '
        f"hook --agent {agent} --event {event}"
    )


def receipt_hook_command(root: Path, event: str) -> str:
    return f'python3 "{root}/scripts/digital-me-recall-hook.py" {event}'


def required_hooks(root: Path, agent: str) -> dict[str, list[dict[str, object]]]:
    if agent == "codex":
        events = {
            "SessionStart": ("startup|clear|resume", "session-start", 30),
            "Stop": ("*", "stop", 45),
            "PreCompact": ("*", "pre-compact", 180),
        }
    elif agent == "claude":
        events = {
            "SessionStart": ("", "session-start", 30),
            "Stop": ("", "stop", 45),
            "PreCompact": ("", "pre-compact", 180),
            "SessionEnd": ("", "session-end", 180),
        }
    else:
        return {}
    result: dict[str, list[dict[str, object]]] = {}
    for name, (matcher, event, timeout) in events.items():
        entry: dict[str, object] = {
            "hooks": [
                {
                    "type": "command",
                    "command": hook_command(root, agent, event),
                    "timeout": timeout,
                    "statusMessage": f"Digital Me session memory {event}",
                }
            ]
        }
        if matcher:
            entry["matcher"] = matcher
        result[name] = [entry]
    receipt_events = {
        "UserPromptSubmit": ("prompt", 10),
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
                    hook_command(root, "codex", event)
                    for event in ("session-start", "stop", "pre-compact")
                ]
                + [
                    receipt_hook_command(root, event)
                    for event in ("prompt", "stop", "end")
                ],
                "scope": "json_merge",
            }
        if agent == "claude":
            files[str(CLAUDE_SETTINGS_PATH)] = {
                "required_commands": [
                    hook_command(root, "claude", event)
                    for event in ("session-start", "stop", "pre-compact", "session-end")
                ]
                + [
                    receipt_hook_command(root, event)
                    for event in ("prompt", "stop", "end")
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
        description="Install the cross-agent Digital Me runtime manifest v10.7"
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
            after = merge_hooks(before, required_hooks(root, "codex"))
        except ValueError as exc:
            print(f"FAIL {exc} file={hooks_path}")
            return 1
        plans.append((hooks_path, before, after, "unchanged" if before == after else ("created" if not before else "updated")))
    if "claude" in agents:
        hooks_path = project / CLAUDE_SETTINGS_PATH
        before = read_text(hooks_path)
        try:
            after = merge_hooks(before, required_hooks(root, "claude"))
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
