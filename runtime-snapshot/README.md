# Digital Me runtime snapshot / 运行时源码快照

2026-10-25 的脱敏框架源码快照：Digital Me runtime **v10.9**，包含本地 OpenViking **0.5.1.1** 集成相关代码。用于 review 和后续集成；现有 Digital Employee Starter 4.1.0 保持原样。本目录不是可直接安装的发行包。

This is a sanitized source snapshot, not a turnkey distribution. The existing Starter 4.1.0 is unchanged; root documentation and CI are maintained separately. No private Persona or personal/business Context, raw materials, run records, databases, credentials, MCP configuration, host configuration, or runtime state are included. The two files under `context/distilled/` contain generic runtime operating policies, not personal context. Post-export patches to the captured payload are documented in the validation section below.

## 本轮更新

- v10.9 精简 adapter 和共享 manifest 生成器；按需加载 routing / OpenViking reference。
- 第一性原理、项目 PITFALLS、部署性能验收和 UI 信息密度要求。
- 同 namespace Luna 解析与 bounded execution gate；保留显式模型与 effort 验证。
- 官方 lifecycle plugin / WorkBuddy ingest 的 capture、recall 分工；legacy routing 兼容代码。
- Codex / Claude Stop 与 SessionEnd receipt hook 生成，以及非阻塞的缺失回执处理。
- 官方 OpenViking maintenance adapter、受控资料同步与对应测试。
- 本机 Codex session catalog 审计代码与隔离测试。
- 导出后修复 legacy multi-project refresher 的 v10.9 manifest 校验，并移除 session-memory 测试中随机临时目录名导致的偶发失败。

The official plugins, upstream OpenViking package, and host-local WorkBuddy idle-commit patch are not vendored. Source integration code alone does not reproduce those installed components. Legacy controller, sync, and deployment scripts remain available for compatibility and rollback review; their presence does not mean they are the active capture path.

## 核验与限制

2026-10-25 源 workspace activation v10.9 的 `--check` 通过。导出代码通过 Python 语法检查、5 项 shell 语法检查和现有 Starter 检查；详细测试结果见 `VALIDATION.json`。

**Post-export patch（2026-10-25）：** 导出后发现 legacy multi-project refresher 仍按 v10.8 内联 routing 文本校验，无法用于 v10.9 compact adapter。`scripts/refresh-digital-me-activated-projects.py` 现按 v10.9 读取项目内 `.digital-me/runtime-manifest.md`，校验共享 manifest 的 routing 关键内容；manifest 缺失或校验失败时保持 fail closed。对应测试已改为覆盖 manifest-based routing 和缺失 manifest。另修正 `test_digital_me_session_memory.py`：显式使用 scratch-safe 的临时目录前缀，避免随机生成的 `tmp_*` 目录名触发 hook 的 scratch bypass。`PROVENANCE.json` 保留 frozen source hash，并记录本次 post-export 更新后的 export hash。刷新器仍应只用于明确的项目清单；全目录自动刷新前先执行 canonical activator 的 dry-run、install、check。

The exported snapshot tests ran 305 tests; all passed in three consecutive full-suite runs. The existing Starter's unittest suite passed all 13 tests; its five validation scripts also passed. No live deployment, ingestion, model reconfiguration, service restart, full UI acceptance, or sustained performance benchmark was performed for this publication.

The canonical runtime policy describes a company Gateway path for extraction; the local model configuration observed during the preceding capacity assessment still selected local `qwen3.5:4b` with thinking enabled. This snapshot does not resolve that configuration difference or claim a completed Gateway migration. Do not infer production configuration or service readiness from these source defaults.

## 运行与复核

Set `DIGITAL_ME_ROOT` and the relevant `DIGITAL_ME_*` path overrides before using these scripts with an independently initialized workspace. `examples/` contains inert empty policies. Some legacy defaults and shell shims retain neutral `/Users/operator` or `/path/to/Digital Me` placeholders and macOS-specific entry points; review and configure them before execution. Never execute deployment or rollback commands as part of a source review.

```bash
python3 verify-snapshot.py
```

`PROVENANCE.json` records the frozen source and exported payload SHA-256 separately, including export-only and post-export fixes. The checksum inventory covers every payload file except itself and provenance. Activation tests use synthetic temporary context fixtures. Assertions about the excluded private Persona's prose are omitted from the exported test; runtime activation, policy reference, preservation, and fail-closed behavior assertions remain. Refresh tests also use synthetic context fixtures and validate the v10.9 adapter reference plus the generated runtime manifest.

For unit tests, run each `scripts/test_*.py` in a fresh process, with `DIGITAL_ME_ROOT` and `DIGITAL_ME_WORKSPACE` pointing to this directory, and `DIGITAL_ME_RECALL_AUDIT_DIR` / `PYTHONPYCACHEPREFIX` pointing outside it. The full suite passed 305/305 on 2026-10-25 (three consecutive runs). Do not interpret this snapshot as an upgrade to the Starter installer.
