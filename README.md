# Digital Me Framework

面向本机优先 Digital Employee runtime 的可迁移框架基线。

语言入口：**中文（默认）** · [English README](README.en.md) · [文档索引](docs/README.md)

- Digital Employee Starter：v4.1.0（runtime contract v10.3）
- 最新 runtime snapshot：v10.9（OpenViking 0.5.1.1，2026-10-25）
- 初始 baseline：2026-08-31
- Repository：`LongPretend/digital-me-framework`（private）
- 中文版本：zh-CN-1.0.0

本仓库只包含可复用的 framework source，不是个人 Digital Me workspace 的副本。仓库不包含真实 Persona、业务 Context、session 数据、credentials 或本机 OpenViking state。代码标识、CLI/API 和兼容接口继续使用英文，以保持 V4.1.0 行为兼容。

仓库包含两个不同产物，请不要混用入口：

- `digital-employee-starter/`：可安装的 Starter 4.1.0，入口为 `scripts/install.py`，目标 workspace 通常是 `$HOME/Documents/Digital Employee`。
- `runtime-snapshot/`：v10.9 的 review-only 源码快照，入口为 `scripts/activate-digital-me-project.py`，Digital Me root 使用占位符 `/path/to/Digital Me`；它不是安装包，也不会把 Starter 升级到 v10.9。

## 快速开始

快速开始要求 Python 3.10 或更新版本（CI 使用 Python 3.11）；如果本机 `python3` 较旧，请显式使用 `python3.12` 等入口。

从 `digital-employee-starter/` 执行 portable Team Skill entrypoint。建议先 dry-run，再执行安装和 check：

```bash
cd digital-employee-starter

python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic --dry-run

python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic

python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic --check
```

Core bootstrap 完成后，可以用 `activate` 将现有项目接入 runtime。可选的本机 OpenViking 使用 `openviking-check` 单独检查；OpenViking 不可用时，Core 自动使用 Local SQLite / FTS5。

```bash
python3 scripts/install.py activate \
  --target "$HOME/Documents/Digital Employee" \
  --project "/absolute/path/to/project" \
  --agent generic --dry-run

python3 scripts/install.py openviking-check \
  --target "$HOME/Documents/Digital Employee"
```

## 仓库结构

- `digital-employee-starter/`：完整 V4.1.0 agent-agnostic release，包括 Core、Local Index、Proposal Gate、exact-turn receipt、Skill Registry、可选 OpenViking、三个 thin adapter、templates、迁移说明和 tests。
- `docs/runtime-contract-v10.3.zh-CN.md`：Starter 4.1.0 的中文优先 portable contract；英文原文见 [`docs/runtime-contract-v10.3.md`](docs/runtime-contract-v10.3.md)。
- `docs/README.md`：中文文档索引、语言边界和中英文件映射。
- `BASELINE-MANIFEST.json`：包含/排除边界、source identity、checksum、验证记录、语言版本和最新快照元数据。
- `runtime-snapshot/`：2026-10-25 的脱敏 runtime v10.9 / OpenViking 0.5.1.1 源码快照，含 inert 配置样例、来源、checksum 和 [validation](runtime-snapshot/VALIDATION.json)；Starter 4.1.0 保持原样，该目录以导出内容为基线，post-export 修复记录在 snapshot README 和 provenance 中。
- `runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md`：v10.9 本机 Agent 接入卡，说明 activation 顺序、receipt hooks 和 readback 要求（中文操作文档）。
- `.github/workflows/validate.yml`：可复现的 Starter 安全、回归、中英映射检查，以及 runtime snapshot 的 checksum 校验。

## Runtime 边界

Starter 4.1.0 采用 local-first 设计。Canonical Markdown 和正式 Source 优先于 Local Index 及可选 OpenViking recall。Private material 保留在用户本机 private layer。Starter 的 Core-only 模式默认关闭 Session Memory；只有在明确验证本机 Optional OpenViking 后，才允许显式启用。

外部 repository、Team GitLab、Team OpenViking、publishing 和 production write 不属于 installer 默认行为，均需要明确授权。安装器遇到 target 文件、managed block、checksum、权限或依赖不满足预条件时会 fail closed，并保留用户内容。

## Runtime snapshot 状态

`runtime-snapshot/` 当前对应 2026-10-25 的 Digital Me runtime v10.9 / OpenViking 0.5.1.1。`verify-snapshot.py` 已通过（56 个 payload 文件、56 条 provenance 记录）；导出测试为 305/305 全部通过（连续三轮）。post-export 修复让 legacy multi-project refresher 改为校验 v10.9 compact adapter 引用和项目内 `.digital-me/runtime-manifest.md`，manifest 缺失或校验失败时保持 fail closed；同时移除了 session-memory 测试中随机临时目录名导致的偶发失败。刷新器仍应只用于明确的项目清单，全目录刷新前先执行 canonical activator 的 dry-run、install、check。该快照仅用于 review 和后续集成，不代表 Starter 4.1.0 已升级到 v10.9，也不是可直接安装的发行包。修复和 hash 更新记录在 `runtime-snapshot/README.md`、`VALIDATION.json` 和 `PROVENANCE.json`。

v10.9 的 Session Memory 由 Codex / Claude / OpenCode 的官方 OpenViking lifecycle plugin 提供，WorkBuddy capture 由官方 ingest watch 提供；activation 负责独立 Session Memory 状态和 Codex/Claude receipt hooks，不安装 capture/recall hooks，也不创建运行中的 subagent。

## 版本与后续迭代

英文基线 `baseline-2026-08-31` 和中文优先文档增量 `baseline-2026-08-31-zh-CN` 保持不变。2026-10-25 的 v10.9 runtime snapshot 已合并到 `main`；它没有改变 Starter 4.1.0 的安装行为，快照使用 tag/release `snapshot-2026-10-25`。后续迭代应同步更新 Starter 或 snapshot version、`BASELINE-MANIFEST.json`、中英文用户文档和兼容/迁移说明，并运行完整 validation suite。

请勿向仓库加入真实 private context、raw chat、transcript、credentials、tokens、OAuth clients、本地 MCP 配置、runtime state 或生成的 archives。
