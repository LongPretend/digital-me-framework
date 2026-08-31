---
name: bootstrap-digital-employee
description: 初始化、检查或从 V3/V4.0 升级本机 Digital Employee Core workspace，并保持 private、远程和 OpenViking 边界。
---

# Bootstrap Digital Employee

1. 运行 `core/install-core.sh --dry-run`。
2. 确认目标为空目录或已有有效 V3/V4 Core marker；未知 package-owned 文件冲突时停止。
3. 运行 Core 安装并执行 `core/check-core.sh`。
4. 只生成 private placeholder；真实 Persona / Master Context 通过用户确认后的 proposal 初始化。
5. Core 默认使用 Local Index、Recall Audit 和 exact-turn receipt，不等待 OpenViking。
6. Session Memory Capture 默认关闭；Optional OpenViking 验证后才显式开启。
