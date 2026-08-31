# V4.1 Package Manifest

## Core

- `core/install-core.sh`：安装 Core-only workspace。
- `core/install_core.py`：Core 安装实现。
- `core/check-core.sh`：检查 Core workspace、SQLite schema、Index 和安全边界。
- `core/check_core.py`：Core 检查实现。
- `core/README.md`：Core 层边界和能力说明。
- `core/activate-project.py`：接入 Codex、Claude、WorkBuddy 项目。
- `core/context-pack-local.py`：Local Index / FTS5 检索、L2 hydration、L3 private 路由和 audit。
- `core/runtime_state.py`：schema 2、session/turn 和 recall/receipt 共用状态。
- `core/session-distill.py`：exact-turn distillation receipt 和 proposal lifecycle。
- `core/recall-hook.py`：turn registration、Stop receipt gate 和 SessionEnd close。
- `core/session-memory.py`：默认关闭、显式启用的安全 Capture adapter。
- `core/local-index-builder.py`：构建和查询本地 SQLite / FTS5 index。
- `core/local-state-schema.sql`：本地 state schema。
- `core/proposal-gate/`：proposal candidate / pending / implemented 管理。
- `core/skill-registry/`：Skill metadata、checksum 和 portability registry。

## Optional OpenViking

- `optional/openviking/install-local-openviking.sh`：检查并准备本机 OV。
- `optional/openviking/check-local-openviking.sh`：health、model、queue、Recall 检查。
- `optional/openviking/enable-low-load.sh`：启用 low-load。
- `optional/openviking/disable-openviking.sh`：停用 OV、回到 local backend。
- `optional/openviking/uninstall-local-openviking.sh`：确认后删除本机 OV runtime。
- `optional/openviking/launchagents/`：夜间和周末维护模板。

## Adapters

- `adapters/codex/`
- `adapters/claude/`
- `adapters/workbuddy/`

## Tests

- `tests/check-package-safety.py`
- `tests/test_core.py`
- `tests/test_local_index.py`
- `tests/test_proposal_gate.py`
- `tests/test_adapters.py`
- `tests/test_runtime_v41.py`
