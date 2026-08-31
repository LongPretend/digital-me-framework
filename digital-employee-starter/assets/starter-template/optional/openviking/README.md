# Optional Local OpenViking

这个模块只负责本机 OpenViking 的可选接入，不配置 Team OpenViking。

## 默认路径

- Endpoint：`http://127.0.0.1:1933`
- Runtime：`~/Library/Application Support/Digital Me/openviking`
- Digital Me state：`~/Library/Application Support/Digital Me/state-v4`
- Local CLI config：由用户通过环境变量或本机 `ov` profile 提供

## 模式

- Core only：`DIGITAL_ME_RECALL_BACKEND=local`
- Core + Local OpenViking：`DIGITAL_ME_RECALL_BACKEND=openviking`

OpenViking 失败时 context pack 回退 Local Index。日常 sync 使用 `vectors_only`，Semantic worker 默认 low-load。

Optional runtime 检查成功后会在 workspace config 写入 `verified_at`。Session Memory Capture 不会自动开启；需要重新执行目标项目 activation 并传入 `--session-memory on`。

## 维护窗口

- 周日到周四 23:00 至次日 08:00。
- 周六 02:00，最长 6 小时。
- 周日 02:00，最长 4 小时。
- 共用 lock，结束后恢复 low-load。

本包不携带 OpenViking workspace、queue database、LOCK、API key、token 或 config payload。
