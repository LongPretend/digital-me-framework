# Digital Employee Starter V4.1

`digital-employee-starter` 是一个 agent-agnostic Team Skill，用于安装或升级 V4.1 Digital Employee Core，或将现有项目接入同一套分层 Context runtime。

## Metadata

- Owner：Jiamin Zhang
- Status：active
- Version：4.1.0
- 默认语言：中文
- 目标路径：`skills/digital-employee-starter/`
- 支持范围：能够读取 Markdown、运行 Python 3.10+ 的 Claude、WorkBuddy、Codex 及其他兼容 Agent

## 目录

- `SKILL.md`：Agent 执行入口与安全规则。
- `scripts/install.py`：跨 Agent bootstrap、activation 和 OpenViking check 入口。
- `assets/starter-template/`：完整、脱敏的 V4.1 starter 源码。
- `agents/openai.yaml`：Codex discovery adapter，不属于核心依赖。
- `references/runtime-architecture.md`：分层加载、Local fallback 和可选 OV 说明。
- `tests/`：Team schema、smoke 与安全检查。

## 快速检查

要求 Python 3.10+；如果本机 `python3` 较旧，请显式使用 `python3.12` 等入口。

```bash
python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic --dry-run
python3 tests/validate_team_schema.py
python3 tests/check_team_package_safety.py
python3 tests/smoke_test.py
```

## 运行模式

- Core only：Local SQLite / FTS5、L1/L2/L3、Recall Audit、exact-turn receipt、Proposal Gate、Skill Registry；Session Memory 默认关闭。
- Core + Local OpenViking：vectors-only、low-load、L2 hydration、Session Memory 和夜间 / 周末维护。
- Team GitLab / Team OpenViking：独立配置，默认不调用。

## 测试 Prompt

```text
使用 $digital-employee-starter，在临时目录 dry-run 安装 V4.1 Core，并说明 Local Index、L1/L2/L3、receipt、Proposal Gate、Skill Registry 和可选 OpenViking 的验收结果。不要配置远程、不要 push。
```

## 已知限制

- 不替代企业权限、数据分级或远程服务配置。
- 无 Python 3.10+ 或本地文件写入能力时，仅能提供人工安装步骤。
- Optional OpenViking 只检查并接入用户本机已有 runtime，不自动配置 Team OpenViking。
