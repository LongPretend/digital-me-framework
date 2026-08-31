# Install Core

## 前置条件

- macOS、Linux 或兼容 POSIX shell。
- Python 3.10+，标准库包含 SQLite。
- 目标目录为空，或已存在有效的 Digital Employee marker。

## 安装

```bash
./core/install-core.sh --target "$HOME/Documents/Digital Employee"
```

安装过程：

1. 创建 workspace 和脱敏目录结构。
2. 安装 runtime brief、communication brief、bootstrap context、Context index 和 Skill index。
3. 创建 private placeholder；不写入任何真实 Persona、Master Context 或 source。
4. 初始化 schema 2 SQLite，包含 Local Index、turn、recall candidate、hydration、receipt 和 proposal audit。
5. 安装 `scripts/` 下的 local index、context pack、activation、distillation、receipt hook、proposal 和 registry 命令。
6. 写入 Core-only `config/runtime.json`。

## 从 V3 / V4.0 升级

```bash
./core/install-core.sh --target "$HOME/Documents/Digital Employee" --dry-run
./core/install-core.sh --target "$HOME/Documents/Digital Employee"
```

- 只升级 checksum 属于已知 V3/V4.0 的 package-owned 文件。
- 未识别的修改返回 `managed_file_conflict`，不继续写入。
- 被更新文件先备份到 `.digital-me/upgrade-backup/4.0.0-to-4.1.0/`。
- private、用户文件、team-staging 内容和 managed block 外规则全部保留。

## 检查

```bash
./core/check-core.sh --target "$HOME/Documents/Digital Employee"
```

检查包括 workspace、manifest、SQLite schema、Local Index、private payload 隔离和 Core-only OpenViking 状态。

Core 模式不访问 OpenViking，不启动 Ollama，Session Memory Capture 默认关闭，不配置个人 GitHub，不执行远程写入。
