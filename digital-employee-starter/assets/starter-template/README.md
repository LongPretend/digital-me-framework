# Digital Employee One-Click Starter V4.1

面向本机优先 Digital Employee 的可迁移冷启动包。

## 两个入口

### 基础安装：Core only

适用于希望使用 L1/L2/L3 路由、本地 SQLite / FTS5 检索、Proposal Gate 和 Skill Registry，但暂时不部署 OpenViking 的用户。

```bash
cd digital_employee_one_click_starter_v4
./core/install-core.sh --target "$HOME/Documents/Digital Employee"
./core/check-core.sh --target "$HOME/Documents/Digital Employee"
```

### 完整安装：Core + Local OpenViking

先完成 Core 安装，再由用户明确选择并执行：

```bash
./optional/openviking/install-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
./optional/openviking/check-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
```

OpenViking 是可选参考记忆层。Core、canonical Markdown、正式 Source 和人工确认的 Context 始终优先。没有 OpenViking 时，Local Index / FTS5 继续提供本地检索，不等待 health timeout，也不启动本地 VLM。

## V4 架构

```text
Core
├── Local Workspace
├── Runtime Manifest
├── L1/L2/L3 Routing
├── Local SQLite / FTS5 + Recall Audit
├── Exact-turn Distillation Receipt
├── Proposal Gate
├── Skill Registry
└── Codex / Claude / WorkBuddy thin adapters

Optional OpenViking
├── Local Server
├── Vector Recall / L2 Hydration
├── Session Memory
├── Low-load Semantic Mode
└── Night / Weekend Maintenance

Optional Team Layer
├── Team GitLab
├── Team OpenViking
└── Approved team-staging assets
```

## 运行边界

- 普通对话不启用全局 Digital Me；在目标项目运行 activation 后，该项目的新 session 才接入。
- Core 默认使用 `DIGITAL_ME_RECALL_BACKEND=local`。
- 自动 Recall 唯一入口为 `context-pack-local.py --scope auto --hydrate`。
- Core-only 默认关闭 Session Memory Capture；Optional OpenViking 验证通过后才显式开启。
- Codex/Claude activation 安装 exact-turn receipt hooks；WorkBuddy 当前按 runtime instruction 执行。
- OpenViking 只在明确启用后使用，默认 `vectors_only`，默认 low-load。
- 不携带 private context、raw chat、完整 transcript、credential、token、OAuth client、本机 MCP 配置或本机 OpenViking workspace。
- 不配置个人 GitHub，不执行 Git push。
- Team GitLab 和 Team OpenViking 保持显式确认 gate。

## 目录

- `core/`：基础安装、运行契约、Local Index、Recall Audit、Distillation、Proposal Gate、Skill Registry 和通用模板。
- `optional/openviking/`：本机 OpenViking 的可选安装、检查、低负载和维护入口。
- `adapters/`：Codex、Claude、WorkBuddy 的薄适配说明。
- `tests/`：脱敏清单、安全边界、Core、Local Index、Proposal 和 adapter 测试。
- `MIGRATION-V3-TO-V4.md`：V3 到 V4 的迁移边界。

完整步骤见 [QUICKSTART.md](QUICKSTART.md)。
