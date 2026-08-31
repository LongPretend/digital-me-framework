# Install Optional Local OpenViking

OpenViking 是可选模块。Core 已经可以在无 OV 环境下完成 L1/L2/L3、Local Index、Proposal Gate 和 Skill Registry。

## 前置检查

```bash
./optional/openviking/install-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee" --check-only
```

安装脚本会检查：

- macOS / Python / Ollama / 磁盘空间。
- OpenViking CLI 是否已安装。
- `127.0.0.1:1933` 是否可用。
- `qwen3-embedding:0.6b` 和 `qwen3.5:4b` 是否存在。

脚本不会把 API key、token 或本机配置写入 package，也不会连接 Team OpenViking。

## 启用

```bash
./optional/openviking/install-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
```

启用后：

- 写入 workspace `config/runtime.json` 的 `openviking.enabled=true`。
- 默认使用 `vectors_only`。
- 默认启用 low-load Semantic worker。
- 安装本机 LaunchAgent。
- 配置周日到周四 23:00、周六 02:00、周日 02:00 的维护窗口。
- 执行 health、queue、Recall 和 Session Memory 检查。
- 检查全部通过后写入 `openviking.verified_at`；此后项目 activation 才接受 `--session-memory on`。

## 关键策略

- 普通材料：`vectors_only`。
- 新项目 Context、核心 Skill、Persona / Master Context、重要业务口径：允许定向 `semantic_and_vectors`。
- 批量 Semantic：low-load + `thinking=false`。
- Session Memory：独立使用 `qwen3.5:4b + thinking=true`。
- Session Memory 仍需在目标项目 activation 中显式开启；Core-only 默认关闭。
- 每次维护结束恢复 low-load。
