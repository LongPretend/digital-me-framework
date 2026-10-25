# Digital Me runtime snapshot / 运行时源码快照

2026-10-25 的脱敏框架源码快照：Digital Me runtime **v10.9**，包含本地 OpenViking **0.5.1.1** 集成相关代码。用于 review 和后续集成；现有 Digital Employee Starter 4.1.0 保持原样。本目录不是可直接安装的发行包。

This is a sanitized source snapshot, not a turnkey distribution. The existing Starter, root documentation, and CI workflow are unchanged. No private Persona or personal/business Context, raw materials, run records, databases, credentials, MCP configuration, host configuration, or runtime state are included. The two files under `context/distilled/` contain generic runtime operating policies, not personal context.

## 本轮更新

- v10.9 精简 adapter 和共享 manifest 生成器；按需加载 routing / OpenViking reference。
- 第一性原理、项目 PITFALLS、部署性能验收和 UI 信息密度要求。
- 同 namespace Luna 解析与 bounded execution gate；保留显式模型与 effort 验证。
- 官方 lifecycle plugin / WorkBuddy ingest 的 capture、recall 分工；legacy routing 兼容代码。
- Codex / Claude Stop 与 SessionEnd receipt hook 生成，以及非阻塞的缺失回执处理。
- 官方 OpenViking maintenance adapter、受控资料同步与对应测试。
- 本机 Codex session catalog 审计代码与隔离测试。

The official plugins, upstream OpenViking package, and host-local WorkBuddy idle-commit patch are not vendored. Source integration code alone does not reproduce those installed components. Legacy controller, sync, and deployment scripts remain available for compatibility and rollback review; their presence does not mean they are the active capture path.

## 核验与限制

2026-10-25 源 workspace activation v10.9 的 `--check` 通过。导出代码通过 Python 语法检查、5 项 shell 语法检查和现有 Starter 检查；详细测试结果见 `VALIDATION.json`。

**已知失败保留：** `test_refresh_digital_me_activated_projects.py::test_routing_check_requires_nonblocking_receipt_fallback` 失败。全项目刷新器仍检查 v10.8 adapter 内联 routing 文本，而 v10.9 adapter 只指向共享 manifest。导出时保留了这个已有兼容性问题和原断言，未为获得绿灯而修改生产行为或放宽断言。不要使用该刷新器做全目录自动刷新；应按明确项目清单逐项执行 canonical activator 的 dry-run、install、check。

The exported snapshot tests ran 305 tests: 304 passed and one legacy refresher regression failed. The existing Starter's unittest suite passed all 13 tests; its five validation scripts also passed. No live deployment, ingestion, model reconfiguration, service restart, full UI acceptance, or sustained performance benchmark was performed for this publication.

The canonical runtime policy describes a company Gateway path for extraction; the local model configuration observed during the preceding capacity assessment still selected local `qwen3.5:4b` with thinking enabled. This snapshot does not resolve that configuration difference or claim a completed Gateway migration. Do not infer production configuration or service readiness from these source defaults.

## 运行与复核

Set `DIGITAL_ME_ROOT` and the relevant `DIGITAL_ME_*` path overrides before using these scripts with an independently initialized workspace. `examples/` contains inert empty policies. Some legacy defaults and shell shims retain neutral `/Users/operator` or `/path/to/Digital Me` placeholders and macOS-specific entry points; review and configure them before execution. Never execute deployment or rollback commands as part of a source review.

```bash
python3 verify-snapshot.py
```

`PROVENANCE.json` records the frozen source and exported payload SHA-256 separately, including export-only changes. The checksum inventory covers every payload file except itself and provenance. Activation tests use synthetic temporary context fixtures. Assertions about the excluded private Persona's prose are omitted from the exported test; runtime activation, policy reference, preservation, and fail-closed behavior assertions remain. Refresh tests also use synthetic context fixtures and preserve their original routing assertions.

For unit tests, run each `scripts/test_*.py` in a fresh process, with `DIGITAL_ME_ROOT` and `DIGITAL_ME_WORKSPACE` pointing to this directory, and `DIGITAL_ME_RECALL_AUDIT_DIR` / `PYTHONPYCACHEPREFIX` pointing outside it. The legacy refresher regression described above is expected to fail on this captured source. Do not interpret this snapshot as an upgrade to the Starter installer.
