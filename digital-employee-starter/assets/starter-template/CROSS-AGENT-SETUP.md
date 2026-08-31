# Cross-Agent Setup

## 共同原则

Codex、Claude 和 WorkBuddy 共享：

- 同一个 Core workspace。
- 同一个 `.digital-me/runtime-manifest.md`。
- 同一个本地 SQLite / FTS5 状态目录。
- 同一个 Recall Audit 和 exact-turn distillation contract。
- 同一套 Proposal Gate 和 Skill Registry。

三个 Agent 只安装 thin adapter，不复制 Persona、Master Context、Skill 正文、private source 或 OpenViking workspace。

## 接入

```bash
python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents all
```

验证：

```bash
python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents all --check
```

## Agent 差异

- Codex：读取 `AGENTS.md`，按当前项目规则调用 Core context pack。
- Claude：读取 `CLAUDE.md`，复用同一 runtime manifest。
- WorkBuddy：读取 `.workbuddy/digital-me.md`，使用相同 Core 路由；receipt 当前由 runtime instruction 强制，不宣称 hook-enforced。

Core-only 模式下三个 Agent 都使用 Local Index，Session Memory Capture 默认关闭。启用并验证本机 OpenViking 后，可通过 activation `--session-memory on` 为 Codex/Claude 显式开启 Capture；Team OpenViking 仍需显式 skill 和权限。
