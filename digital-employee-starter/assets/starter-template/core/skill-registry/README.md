# Skill Registry

每个新 Skill 需要：

1. 写入 canonical `skills/`。
2. 运行 `python3 scripts/skill-registry.py --root <workspace> refresh`。
3. 检查 checksum、用途、路径和 `portable` 状态。
4. 需要进入 Team layer 时，再执行脱敏、manifest、portability test 和人工 review。

Registry 只记录 metadata，不复制 private source 或 credential。
