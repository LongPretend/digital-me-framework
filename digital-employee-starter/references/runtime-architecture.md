# Runtime Architecture V4.1

## 设计目标

V4.1 提供本地优先、Agent 无关、可迁移的 Digital Employee runtime。Markdown 是规则和知识的可移植接口，Python / shell 是安装与验证入口；Agent-specific discovery 只作为 thin adapter。

## 分层加载

```text
L1 固定运行层
  AGENTS.md
  context/distilled/runtime-brief.md
  private/persona/runtime-core.md
  + communication-brief.md（沟通任务）

L2 按需工作层
  project context / skills / resources / runs / proposals

L3 私有深层
  完整 Persona / Master Context / 授权 private source
```

## Recall 后端

- Core 默认使用本地 SQLite / FTS5 Local Index。
- 唯一自动 Recall 入口执行 bounded L0 recall、hydration gate 和最多两份 canonical L2 展开。
- Recall candidate、hydration checksum 和 exact-turn receipt 写入 schema 2 本地 audit。
- Local backend 不等待 OpenViking health timeout，不启动本地 VLM。
- Optional OpenViking 启用后，只作为 reference memory，health 失败立即回到 Local Index。
- 正式 Source、当前项目文件和已确认 canonical Context 优先。

## 存储边界

- `workspace`：脱敏、可审计的 Context、Skill、resource、run 和 proposal。
- `private`：Persona、Master Context、raw material、credential，只留在本机。
- `team-staging`：已脱敏、完成本地 review 的团队候选。
- Team GitLab / Team OpenViking：独立授权和确认。
- OpenViking config、state、cache 位于 workspace 外。

## Session 与 Agent

- Core-only 默认关闭 Session Memory Capture；Optional OpenViking 验证后才显式开启。
- Codex/Claude activation 合并 receipt hooks并保留用户配置；WorkBuddy 当前按 runtime instruction 执行 receipt。
- optional bounded worker 不固定模型，仅在 scope 清晰且可独立验收时使用。

## Optional OpenViking

- 日常 sync / ingest 使用 `vectors_only`。
- Semantic worker 默认 low-load。
- 工作日前夜为周日到周四 23:00 至次日 08:00。
- 周六 02:00 最长 6 小时，周日 02:00 最长 4 小时。
- 所有维护共用 lock，结束后恢复 low-load。

## 外部动作

Git remote、push、Merge Request、Team OpenViking ingest、外部系统写入、生产操作和通知均需逐项确认。
