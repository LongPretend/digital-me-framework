# V3 → V4.1 Migration

## 迁移原则

- V3 原包保留，不直接删除或覆盖。
- V4 重新组织为 Core、Optional OpenViking、Agent adapters。
- V4.1 在 V4.0 基础上追加 schema 2、bounded hydration、exact-turn receipt 与 Session Memory gate。
- Canonical workspace 内容继续使用本地 Markdown、Skill、Project Context 和 Run Record。
- SQLite 只保存 metadata、checksum、index、audit 和 cursor。
- Team GitLab / Team OpenViking 不在安装阶段调用。

## V3 迁移映射

| V3 | V4 | 处理 |
| --- | --- | --- |
| `context/distilled/*` | `core/templates/context/distilled/*` | 保留通用规则，去掉个人实例 |
| `context/index.md` | `core/templates/context/index.md` | 保留路由结构 |
| `scripts/bootstrap_digital_employee.py` | `core/install-core.sh` | 重新实现，支持 Core-only |
| `scripts/activate_digital_employee_project.py` | `core/activate-project.py` | 改为 portable、多 Agent |
| `scripts/digital_employee_context_pack.py` | `core/context-pack-local.py` | 新增 FTS5 fallback |
| `scripts/sync-digital-employee-openviking.py` | `optional/openviking/` | 不复制旧 hard-coded runtime |
| `references/openviking-*` | `optional/openviking/README.md` | 改为可选安装说明 |
| 四个 starter Skills | `core/templates/skills/*` | 保留脱敏 workflow |
| `private/` | 本机安装后生成 | 不携带 payload |
| `team-staging/` | 本机安装后生成 | 只保留 manifest 和空 approved 目录 |

## 明确排除

- private context 原文。
- raw SeaTalk / email / transcript / recording。
- token、API key、credential、OAuth client。
- 本机 OpenViking workspace、queue、LOCK、state/cache。
- 本地 MCP 配置。
- 个人 GitHub remote、GitLab remote 和真实团队 endpoint。

## 迁移结果

V4 安装后，Core 可以独立运行。启用 Optional OpenViking 后，Local Index 仍保留为可回退路径；OpenViking 不会成为唯一事实源。

V4.1 升级器仅自动更新 checksum 属于已知 V3/V4.0 的 package-owned 文件。private、用户内容和 team-staging 始终保留；冲突 fail-closed。被更新文件先写入本地 rollback manifest。
