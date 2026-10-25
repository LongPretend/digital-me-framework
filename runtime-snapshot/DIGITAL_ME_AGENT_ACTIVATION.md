# Digital Me Agent Activation Card

本接入卡供具备本机文件系统和终端权限的任意本地 Agent 执行。纯 Web Agent 没有本机 workspace、文件或终端权限，不适用本流程。

当前 runtime contract 为 v10.9。主 Agent 默认端到端负责 context、工具执行、source/write/readback 和最终验收；activation 生成独立 Session Memory 状态并管理 Codex/Claude receipt hooks，不安装 Session Memory capture/recall hooks，也不创建或启动运行中的 subagent。Codex、Claude 与 OpenCode 的 Session Memory 由 OpenViking 官方 lifecycle plugin 提供；WorkBuddy capture 由官方 ingest watch 提供，WorkBuddy recall 需通过官方 MCP 显式调用，不保证 prompt 自动注入。

`.digital-me/runtime-manifest.md` 是精简的共享契约。委派判断或 UI 连续操作 gate 前读取固定 Digital Me root 下的 `context/distilled/runtime-routing-reference.md`；手动 hydration、OpenViking 诊断/配置或 receipt/hook 维护前读取 `context/distilled/runtime-ov-reference.md`。任一引用文件缺失时停止实质执行并运行 canonical `--check`。

所有客户端使用 `account=default`、`user=default` 与 `recallPeerScope=all`，共享 self/peer memory；官方 plugin 客户端使用 `plugin.peerSource=none`。WorkBuddy official ingest watch 保留来源 peer attribution，并启用 self 与 peer capture。既有 session log 的回填边界必须由操作者单独确认。

## 给执行 Agent 的指令

当用户明确说“执行附件”“按附件接入 Digital Me”或同等意思时，视为已授权在当前项目内执行本卡规定的 dry-run、安装和 check，无需重复询问是否安装。目标项目路径不明确时只询问一次；任何范围、权限或校验冲突仍须 fail-closed。

## 目标与固定边界

- 将当前打开的 workspace 根目录定义为 `TARGET_PROJECT`，并把它作为唯一目标项目。
- Digital Me root 固定为 `/path/to/Digital Me`。
- canonical activator 固定为 `/path/to/Digital Me/scripts/activate-digital-me-project.py`。
- 只使用当前 workspace 和上述本机 Digital Me root；禁止自行选择其他 Digital Me root，也不要通过 `--root`、环境变量或其他方式改指向。
- 只接入 `codex`、`claude`、`workbuddy` 三个本地 Agent，范围为 `--agents all`。
- 保留目标项目中所有已有用户文件、未提交改动，以及 `AGENTS.md`、`CLAUDE.md`、`.workbuddy/digital-me.md` 的 managed block 外内容。
- 禁止复制或写入 `private/`、raw source、raw chats、transcripts、credentials、tokens、MCP 配置或其他敏感本地配置；禁止 remote、commit、push、发布或外部写入。

## 执行前置条件

1. 使用当前已打开的 workspace 根目录作为 `TARGET_PROJECT`，解析为绝对路径。不要把附件的下载目录、附件所在目录或 Digital Me root 自动当成目标项目。
2. 如果无法确认当前打开的 workspace 根目录，只向用户询问一次目标路径；用户提供后将其作为 `TARGET_PROJECT`。仍无法确认时停止并报告 `blocked`。
3. 将已确认的绝对路径显式写入 `TARGET_PROJECT`，不得保留占位符，然后验证本机 canonical activator 和 Python 入口：

```bash
TARGET_PROJECT="/absolute/path/to/current/workspace"
DIGITAL_ME_ROOT="/path/to/Digital Me"
ACTIVATOR="$DIGITAL_ME_ROOT/scripts/activate-digital-me-project.py"
test "$TARGET_PROJECT" != "/absolute/path/to/current/workspace" || { echo "BLOCKED unresolved TARGET_PROJECT"; exit 1; }
test -d "$TARGET_PROJECT" || { echo "BLOCKED target workspace missing: $TARGET_PROJECT"; exit 1; }
test -f "$ACTIVATOR" || { echo "BLOCKED canonical activator missing: $ACTIVATOR"; exit 1; }
python3 "$ACTIVATOR" --help >/dev/null || { echo "BLOCKED canonical activator cannot run: $ACTIVATOR"; exit 1; }
```

如果 shell、`python3`、目标 workspace、本机脚本或所需文件权限缺失，明确报告 `blocked`、缺失项和未执行的步骤，不切换到其他 root，不使用远程替代路径。

## 固定执行顺序

按以下顺序执行；每一步成功后才进入下一步。命令中的 `--root` 必须保持为固定的 Digital Me root。

### 1. Dry run

```bash
python3 "$ACTIVATOR" "$TARGET_PROJECT" --root "$DIGITAL_ME_ROOT" --agents all --dry-run
```

确认 dry run 输出的计划仅覆盖当前目标项目及其 Digital Me activation 文件。dry run 不应写入文件；若输出显示超出范围、目标路径不正确或出现 unmanaged conflict，停止并报告 blocker。

### 2. 安装

```bash
python3 "$ACTIVATOR" "$TARGET_PROJECT" --root "$DIGITAL_ME_ROOT" --agents all
```

需要关闭该项目 Session Memory 状态时使用 `--session-memory off`。此步骤允许 canonical script 创建或更新 `.digital-me/runtime-manifest.md`、`.digital-me/session-memory.json`、`.digital-me/activation-state.json`、三个 Agent adapter、Codex optional bounded worker，并仅结构化 merge Codex/Claude Stop/SessionEnd receipt hooks。它不安装或改动 WorkBuddy ingest watch、OpenViking host configuration 或 Codex/Claude Session Memory hooks；不得改写 managed block 外内容。WorkBuddy receipt 当前由 runtime 指令强制。

### 3. Check

```bash
python3 "$ACTIVATOR" "$TARGET_PROJECT" --root "$DIGITAL_ME_ROOT" --agents all --check
```

只有命令返回成功并显示 `PASS digital_me_activation_current`，才可报告 activation check 通过。失败时报告完整失败项，不以部分文件存在或命令曾经运行过推断完成。

## 最终 readback 与报告

通过 check 后，重新回读以下文件，确认路径、结构和内容存在：

```bash
sed -n '1,220p' "$TARGET_PROJECT/.digital-me/runtime-manifest.md"
sed -n '1,220p' "$TARGET_PROJECT/.digital-me/session-memory.json"
sed -n '1,220p' "$TARGET_PROJECT/.digital-me/activation-state.json"
sed -n '1,220p' "$TARGET_PROJECT/AGENTS.md"
sed -n '1,220p' "$TARGET_PROJECT/CLAUDE.md"
sed -n '1,220p' "$TARGET_PROJECT/.workbuddy/digital-me.md"
```

报告至少包含：

- `TARGET_PROJECT`、固定 Digital Me root 和 activator 的实际路径。
- dry run、安装、`--check` 三步的返回状态和关键输出。
- manifest、session-memory、activation state、hook merge 和三个 adapter 的 readback 证据；确认 managed block 外内容已保留。
- 是否安装或校验了 Codex optional bounded worker 配置，以及 activation 未创建运行中的 subagent，且未执行 remote、commit、push 或其他外部影响。
- 任何权限、路径、checksum、managed block 或内容风险；有风险就明确标记为 `blocked` 或 `partial`，交由 root Agent 做最终业务验收。
