# Digital Employee Runtime Contract v10.3（中文）

语言入口：**中文（默认）** · [English contract](runtime-contract-v10.3.md) · [文档索引](README.md)

本文档描述 Digital Employee Starter V4.1.0 实现的 portable contract。内容保持通用，不包含个人 profile、业务 project state 或本机数据。

> 适用范围：本文档对应可安装的 Starter V4.1.0。review-only 的 v10.9 runtime snapshot 单独记录在 [`../runtime-snapshot/README.md`](../runtime-snapshot/README.md)。

## 目标

提供一套可复用、agent-agnostic、local-first 的 runtime：只加载当前任务需要的 Context，将 private material 留在本机，记录可审计的任务 state，并且在没有 vector service 时仍可运行。

## 加载模型

```text
L1 Runtime
  最小运行、语言、沟通和安全规则
        |
        +-- L2 Working Context
        |     project context、skills、resources、runs 和 proposals
        |
        +-- L3 Private Context
              用户批准的 persona、长期 context 和 private sources
```

- 普通任务从 L1 开始。
- 项目、材料、workflow、evidence 或历史 Context 任务，可以按需 hydrate 有边界的 L2 内容。
- Persona、长期判断或敏感协同任务，只有确有需要时才进入 L3。
- Recall 只用于路由和检索辅助；当前项目文件、已确认的 canonical Context 和正式 Source 仍然是权威来源。

## Backend 与 state

- Core 默认使用本地 SQLite / FTS5 index。
- Optional OpenViking 提供本机 reference memory、bounded recall 和 L2 hydration；health 或 model 失败时回退到 Core。
- Runtime state 记录 session、turn、recall candidate、hydration checksum、proposal lifecycle 和 exact-turn receipt。
- Core-only 模式默认关闭 Session Memory Capture。

## Agent interface

公开 installer interface 保持如下英文命令和参数不变：

```text
python3 scripts/install.py bootstrap --target <workspace> --agent <generic|codex|claude|workbuddy> [--dry-run|--check]
python3 scripts/install.py activate --target <workspace> --project <project> --agent <generic|codex|claude|workbuddy> [--dry-run|--check]
python3 scripts/install.py openviking-check --target <workspace> --agent <agent>
```

Activation 会安装 versioned runtime manifest 和 thin agent adapters，同时保留 unmanaged user content。它不会创建正在运行的 subagent、配置 remote repository 或上传数据。

## Proposal 与 receipt gate

新的稳定信息先记录为 resource、run record 或 proposal。Persona、长期 Context 和 runtime Skill 的修改必须经过人工确认。每个非简单 turn 都记录绑定 `thread_id + turn_id` 的 exact-turn receipt，并使用标准 outcome。

## 安全边界

portable package 不得放入真实 private Context、raw chat、email、transcript、recording、token、credential、OAuth client、MCP configuration 或本机 OpenViking workspace。Private data 只能根据用户批准的材料在本机初始化，不能从 placeholder 推断出来。

## 外部动作与失败行为

Remote repository 写入、Team GitLab、Team OpenViking、publishing、删除和 production change 都是 installer 默认范围之外的显式动作。如果 target file、managed block、checksum、permission 或 dependency 不满足预期前置条件，installer 会 fail closed，并保留用户内容。

## 兼容性说明

本中文文档只提供阅读层本地化，不改变 V4.1.0 的 CLI/API、配置 key、schema、目录名、退出码或安全边界。英文文件 [`runtime-contract-v10.3.md`](runtime-contract-v10.3.md) 是同一 contract 的对应版本；两者的用户可见语义应在同一变更中保持一致。
