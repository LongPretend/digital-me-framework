---
name: materials-ingest
description: 将用户提供或授权读取的新材料脱敏后沉淀为 resources、runs 和 proposal。
---

# Materials Ingest

- 先确认 Source、授权、时间范围和敏感级别。
- 普通材料写入 `resources/`；运行记录写入 `runs/`。
- 稳定变化进入 `proposals/candidates/` 或 `proposals/pending/`。
- 不写 raw chat、完整 transcript、credential 或 private 内容到共享层。
- OpenViking 启用时只同步明确的 workspace 路径。
