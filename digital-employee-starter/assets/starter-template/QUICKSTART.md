# Quickstart

## 1. 安装 Core

```bash
./core/install-core.sh --target "$HOME/Documents/Digital Employee"
./core/check-core.sh --target "$HOME/Documents/Digital Employee"
```

Core 安装会创建 workspace、L1/L2/L3 模板、Local SQLite / FTS5 状态、Proposal / Skill Registry 目录，以及不含真实个人内容的 private placeholder。

已有 V3 或 V4.0 workspace 使用同一命令升级。先运行 `--dry-run`；package-owned 文件只有在 checksum 属于已知版本时才更新，private 和用户内容保留。

## 2. 接入新项目

```bash
python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents all --dry-run

python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents all

python3 "$HOME/Documents/Digital Employee/scripts/activate-project.py" \
  "/absolute/path/to/project" --agents all --check
```

Activation 管理 runtime manifest、session-memory config、activation state、Codex/Claude receipt hooks 和 optional bounded worker；保留 managed block 外内容。Core-only 默认 `--session-memory off`。

## 3. 运行本地检索

```bash
python3 "$HOME/Documents/Digital Employee/scripts/local-index-builder.py" \
  --root "$HOME/Documents/Digital Employee" init

python3 "$HOME/Documents/Digital Employee/scripts/local-index-builder.py" \
  --root "$HOME/Documents/Digital Employee" index

python3 "$HOME/Documents/Digital Employee/scripts/context-pack-local.py" \
  --root "$HOME/Documents/Digital Employee" \
  --task-key "example-task" \
  --hydrate \
  "检查当前项目 workflow 和验收标准"
```

非简单 turn 结束前记录 receipt：

```bash
python3 "$HOME/Documents/Digital Employee/scripts/session-distill.py" \
  --root "$HOME/Documents/Digital Employee" record \
  --thread-id "<thread-id>" --turn-id "<turn-id>" --outcome no_change
```

## 4. 初始化 Skill Registry 和 Proposal Gate

```bash
python3 "$HOME/Documents/Digital Employee/scripts/skill-registry.py" \
  --root "$HOME/Documents/Digital Employee" refresh

python3 "$HOME/Documents/Digital Employee/scripts/proposal_gate.py" \
  --root "$HOME/Documents/Digital Employee" list
```

## 5. 可选启用本地 OpenViking

```bash
./optional/openviking/install-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
./optional/openviking/check-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
```

启用前确认本机 OpenViking、Ollama、模型和端口条件。Team OpenViking 不由本包配置。

Optional OpenViking 检查成功并写入 `verified_at` 后，才可在项目 activation 中显式使用 `--session-memory on`。
