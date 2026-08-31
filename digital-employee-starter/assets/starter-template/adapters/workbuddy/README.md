# WorkBuddy Adapter

项目接入后读取 `.workbuddy/digital-me.md` 和 `.digital-me/runtime-manifest.md`。WorkBuddy adapter 是 thin adapter。

入口：

```bash
python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents workbuddy --check
```

WorkBuddy 使用同一 Core 路由。平台不支持本机 hook 时，继续使用显式 activation 和 Local Index，不伪造 Session Memory 接入。
