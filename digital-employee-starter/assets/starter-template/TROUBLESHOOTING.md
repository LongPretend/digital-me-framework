# Troubleshooting

## Core 检查失败

```bash
./core/check-core.sh --target "$HOME/Documents/Digital Employee"
```

根据失败项检查目标目录是否为有效 Digital Employee workspace、Python 版本和 SQLite FTS5。

## Local Index 没有结果

```bash
python3 "$HOME/Documents/Digital Employee/scripts/local-index-builder.py" \
  --root "$HOME/Documents/Digital Employee" index --rebuild
```

确认材料已经脱敏并位于 `context/`、`skills/`、`resources/`、`proposals/` 或 `runs/`。

## OpenViking 不可用

```bash
./optional/openviking/check-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
./optional/openviking/disable-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
```

停用后继续使用 Core local backend，不影响 L1/L2/L3。

## Agent activation 漂移

```bash
python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents all --check
```

先运行 `--dry-run`，确认只更新 managed block，再执行安装。

## Session Memory 无法开启

`--session-memory on` 只在 `config/runtime.json` 中 OpenViking 已启用且存在成功检查写入的 `verified_at` 时接受。先运行 Optional OpenViking check；Core-only 继续使用默认 off。

## 升级报告 managed_file_conflict

目标文件不再匹配已知 V3/V4.0 package checksum。安装器会停止且不覆盖。保留该文件，人工比较用户修改与 V4.1 模板后再决定如何合并。
