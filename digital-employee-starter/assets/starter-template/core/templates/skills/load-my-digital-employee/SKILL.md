---
name: load-my-digital-employee
description: 将当前项目接入本机 Digital Employee Core，并为 Codex、Claude、WorkBuddy 写入 thin activation adapter。
---

# Load Digital Employee

1. 运行 `scripts/activate-project.py <project> --agents all --dry-run`。
2. 确认只更新 managed block、runtime manifest、session config、activation state 和必要 hooks。
3. 执行安装，再运行同一命令的 `--check`。
4. OpenViking 是可选能力；不可用时继续使用 Local Index。
5. Core-only 保持 Session Memory off；Optional OpenViking 验证后才使用 `--session-memory on`。
6. optional bounded worker 不固定模型，仅在 delegation gate 命中时使用。
