---
name: digital-employee-starter
description: 安装、升级或接入 V4.1 本地优先 Digital Employee Core；支持无 OpenViking 的 SQLite/FTS5 fallback、exact-turn receipt，以及用户明确选择后的本机 OpenViking 和跨 Agent adapter。
---

# Digital Employee Starter

类型：builder / portable runtime installer  
状态：active  
版本：4.1.0  
默认语言：中文

## 输入

- `bootstrap`：首次安装 Core workspace。
- `activate`：将项目接入同一 runtime manifest。
- Agent：`generic`、`claude`、`workbuddy`、`codex`。
- 可选能力：本机 OpenViking；Team GitLab / Team OpenViking 不在默认安装中。
- 执行级别：`--dry-run`、`--check` 或实际执行。

## 首次安装 Core

```bash
python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic --dry-run

python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic
```

Core 提供：

- L1/L2/L3 路由。
- Local SQLite / FTS5 index。
- Local fallback context pack。
- bounded L0 recall、L2 hydration audit 和 exact-turn receipt。
- Proposal Gate。
- Skill Registry、checksum 和 portable 状态。
- Codex、Claude、WorkBuddy thin adapter。

Core 不调用 OpenViking，不启动本地 VLM，Session Memory Capture 默认关闭，不配置远程仓库。

## 项目 Activation

```bash
python3 scripts/install.py activate \
  --target "$HOME/Documents/Digital Employee" \
  --project "/absolute/path/to/project" \
  --agent generic --dry-run
```

确认后移除 `--dry-run`。Activation 会更新 versioned managed block、manifest、session config、activation state、Codex/Claude receipt hooks 和 optional bounded worker，并保留项目原有内容。

## 可选 OpenViking

```bash
python3 scripts/install.py openviking-check \
  --target "$HOME/Documents/Digital Employee"
```

需要启用本机 OpenViking 时，进入 `assets/starter-template/optional/openviking/` 执行安装。该模块支持 `vectors_only`、low-load、夜间 / 周末 Semantic maintenance 和 local fallback；不包含 endpoint、API key、workspace 或 Team OpenViking 配置。

## Runtime Workflow

1. 加载 L1：`runtime-brief`、`runtime-core`；沟通任务追加 `communication-brief`。
2. Core 模式使用 Local Index / FTS5；OpenViking 模式追加 bounded reference recall。
3. 项目 Context、skills、resources、runs 和 proposals 按需进入 L2。
4. 个人背景、长期判断、leadership review 和 Master Context 按需进入 L3。
5. 正式 Source 和已确认 canonical 本地文件优先于 recall。
6. 新稳定信息先写入 resource、run 或 proposal；核心 Persona、Context、Skill 需人工确认。
7. 非简单 turn 在最终回复前写入 exact-turn distillation receipt。

## Agent Capability Fallback

- 无 OpenViking：使用 Local Index / FTS5，不等待 health timeout，不启动本地 VLM。
- Core-only：Session Memory Capture 保持 off；只有 Optional OpenViking 验证后才显式开启。
- 无 Skill discovery：从 `SKILL.md` 和 `scripts/install.py` 进入。
- 无 shell/Python：只输出人工安装步骤，不声称完成安装。
- Agent 无法创建 execution agent：明确记录 capability gap，不伪造成功。

## 安全与外部写入

- 不复制 private context、raw chat、transcript、credential、token、OAuth client 或本地 MCP 配置。
- Team GitLab、Merge Request、Team OpenViking ingest 和其他外部写入需要明确确认。
- 本 Skill 不执行 merge、force push 或删除 source branch。

## 验收

至少运行 Team schema、package safety、smoke、Core-only、Local Index、receipt、migration 和 adapter tests。
