# Digital Me Framework 文档

语言入口：**中文（默认）** · [English documentation index](README.en.md) · [English root README](../README.en.md)

## 推荐阅读顺序

1. [Runtime Contract v10.3（中文）](runtime-contract-v10.3.zh-CN.md)：Starter 4.1.0 的 L1/L2/L3、Local fallback、Agent interface、Proposal/receipt gate 和安全边界。
2. [`digital-employee-starter/README.md`](../digital-employee-starter/README.md)：Starter 的能力、安装入口和运行模式。
3. [`digital-employee-starter/assets/starter-template/QUICKSTART.md`](../digital-employee-starter/assets/starter-template/QUICKSTART.md)：安装 Core、接入项目、运行 Local Index 和启用可选 OpenViking。
4. [`digital-employee-starter/assets/starter-template/SECURITY-BOUNDARY.md`](../digital-employee-starter/assets/starter-template/SECURITY-BOUNDARY.md)：确认 package、本地 state 和外部写入边界。
5. [`digital-employee-starter/assets/starter-template/MIGRATION-V3-TO-V4.md`](../digital-employee-starter/assets/starter-template/MIGRATION-V3-TO-V4.md)：查看 V3/V4.0 到 V4.1 的迁移边界。

## Runtime snapshot（v10.9）

- [`../runtime-snapshot/README.md`](../runtime-snapshot/README.md)：2026-10-25 的 v10.9 / OpenViking 0.5.1.1 脱敏源码快照、验证结果和已知限制。该目录以导出内容为基线；post-export 修复、验证和 hash 更新记录在 snapshot README 与 provenance 中。
- [`../runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md`](../runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md)：v10.9 本机 Agent 接入卡（中文操作文档）。
- [`../runtime-snapshot/VALIDATION.json`](../runtime-snapshot/VALIDATION.json)：快照的测试与校验记录。

v10.9 snapshot 是 review-only 源码，不是 Starter 4.1.0 的安装包，也不会通过 `scripts/install.py` 升级 Starter。Starter 的 contract 仍是 v10.3。

## 中英文件映射

| 中文优先入口 | English 对应 | 范围 |
| --- | --- | --- |
| [`../README.md`](../README.md) | [`../README.en.md`](../README.en.md) | 仓库概览、快速开始、边界和版本说明 |
| [`runtime-contract-v10.3.zh-CN.md`](runtime-contract-v10.3.zh-CN.md) | [`runtime-contract-v10.3.md`](runtime-contract-v10.3.md) | Starter 4.1.0 的 v10.3 portable runtime contract |
| [`../digital-employee-starter/README.md`](../digital-employee-starter/README.md) | Starter source 内的英文标识与 CLI/API | Starter 能力和安装入口；运行时标识不翻译 |

`runtime-snapshot/README.md` 为单文件中英双语；`runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md` 是中文-only 操作卡，不构成新的中英配对。

Starter 的现有用户文档已经以中文为主；代码、函数名、CLI/API、配置 key、目录名和测试 fixture 保持英文，以确保安装脚本和已有调用方式不变。中文版本只改变阅读入口和说明文字，不改变 runtime API 或默认安全边界。

## 维护规则

- 新增或修改用户可见说明时，同一提交更新中英映射和 manifest 的语言信息。
- 任何 CLI/API、路径、配置 key、schema 或行为变更，都必须在英文和中文说明中保留原始标识并记录兼容影响。
- 更新 `runtime-snapshot/` 时，同步更新根 README 的 latest snapshot 信息、`BASELINE-MANIFEST.json` 的 snapshot 字段和 CI checksum 校验。
- 只提交 portable、脱敏的 framework source；不得加入 private context、raw chat/transcript、credentials、runtime state 或本机 OpenViking 数据。
- 以仓库根目录的 GitHub Actions 为最终 CI 校验入口。
