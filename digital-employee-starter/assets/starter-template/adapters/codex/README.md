# Codex Adapter

项目接入后读取 `AGENTS.md` 和 `.digital-me/runtime-manifest.md`。Codex adapter 是 thin adapter。

入口：

```bash
python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents codex --check
```

Core-only 默认调用 Local Index。Optional OpenViking 只在 runtime config 明确启用时调用。
