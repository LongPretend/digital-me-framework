# Disable OpenViking

暂停本机 OpenViking，但保留 Core、Local Index、Proposal 和 Skill Registry：

```bash
./optional/openviking/disable-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee"
```

停用后：

- `DIGITAL_ME_RECALL_BACKEND=local`
- 不调用 OpenViking。
- 不等待 health timeout。
- 不启动本地 VLM。
- L1/L2/L3 仍由本地 Markdown 和 Local Index 提供。

该操作不删除 OpenViking runtime、queue database、LOCK 或 workspace。删除需要显式执行：

```bash
./optional/openviking/uninstall-local-openviking.sh \
  --workspace "$HOME/Documents/Digital Employee" --confirm
```
