# Core Layer

Core 是默认安装层，独立于 OpenViking 运行。

包含：

- portable runtime manifest 和 L1/L2/L3 路由。
- Local SQLite / FTS5 index。
- Local fallback context pack。
- bounded L0 recall、hydration gate 和 Recall Audit。
- exact-turn distillation receipt。
- Proposal candidate / pending / implemented 生命周期入口。
- Skill Registry metadata、checksum 和 Agent compatibility。
- Codex、Claude、WorkBuddy activation。

Core 不启动本地 VLM，不访问 OpenViking，Session Memory Capture 默认关闭，不配置远程仓库。
