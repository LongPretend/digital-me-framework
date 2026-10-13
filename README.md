# Digital Me Framework

面向本机优先 Digital Employee runtime 的可迁移框架基线。

语言入口：**中文（默认）** · [English README](README.en.md) · [文档索引](docs/README.md)

- Runtime contract：v10.3
- Digital Employee Starter：v4.1.0
- Snapshot date：2026-08-31
- Repository：`LongPretend/digital-me-framework`（private）
- 中文版本：zh-CN-1.0.0

本仓库只包含可复用的 framework source，不是个人 Digital Me workspace 的副本。仓库不包含真实 Persona、业务 Context、session 数据、credentials 或本机 OpenViking state。代码标识、CLI/API 和兼容接口继续使用英文，以保持 V4.1.0 行为兼容。

## 快速开始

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
- `docs/runtime-contract-v10.3.zh-CN.md`：中文优先的 v10.3 runtime contract；英文原文见 [`docs/runtime-contract-v10.3.md`](docs/runtime-contract-v10.3.md)。
- `docs/README.md`：中文文档索引、语言边界和中英文件映射。
- `BASELINE-MANIFEST.json`：包含/排除边界、source identity、checksum、验证记录和语言版本信息。
- `runtime-snapshot/`：脱敏的 runtime 10.7 / OpenViking 0.5 源码快照、inert 配置样例、来源与校验清单；Starter 4.1.0 保持原样，详情见 [runtime snapshot](runtime-snapshot/README.md)。
- `.github/workflows/validate.yml`：可复现的安全、回归和中英映射检查。

## Runtime 边界

框架采用 local-first 设计。Canonical Markdown 和正式 Source 优先于 Local Index 及可选 OpenViking recall。Private material 保留在用户本机 private layer。Core-only 模式默认关闭 Session Memory；只有在明确验证本机 Optional OpenViking 后，才允许显式启用。

外部 repository、Team GitLab、Team OpenViking、publishing 和 production write 不属于 installer 默认行为，均需要明确授权。安装器遇到 target 文件、managed block、checksum、权限或依赖不满足预条件时会 fail closed，并保留用户内容。

## 版本与后续迭代

英文基线保持在 `baseline-2026-08-31`；本次中文优先文档增量标记为 `baseline-2026-08-31-zh-CN`。后续迭代应同步更新 runtime 或 Starter version、`BASELINE-MANIFEST.json`、中英文用户文档和兼容/迁移说明，并运行完整 validation suite。

请勿向仓库加入真实 private context、raw chat、transcript、credentials、tokens、OAuth clients、本地 MCP 配置、runtime state 或生成的 archives。
