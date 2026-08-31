# Claude Adapter

项目接入后读取 `CLAUDE.md` 和 `.digital-me/runtime-manifest.md`。Claude adapter 是 thin adapter。

入口：

```bash
python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents claude --check
```

Claude 只加载 thin adapter，共享 Core workspace、Local state 和 canonical Skill。
