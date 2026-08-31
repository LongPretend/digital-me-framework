# V4.1 First-run Simulation

1. 执行 `core/install-core.sh --dry-run`。
2. 在临时目录安装 Core。
3. 执行 `core/check-core.sh`。
4. 写入一份脱敏 project Context。
5. 执行 Local Index refresh 和 `context-pack-local.py --hydrate`。
6. 创建两个相同 dedup key 的 proposal，确认只保留一份。
7. 刷新 Skill Registry，确认 checksum 和 `portable` 状态。
8. 执行三个 Agent activation 的 dry-run / install / check。
9. 注册 exact turn、执行 recall hydration、写入 receipt，并确认 Stop gate 通过。
10. 确认 optional bounded worker 不固定 model / reasoning。
11. 在没有 `ov` 的环境下确认没有 OpenViking timeout，Session Memory 默认 off。
12. 只在用户明确选择且 Optional OpenViking 检查通过后启用 Session Memory。
