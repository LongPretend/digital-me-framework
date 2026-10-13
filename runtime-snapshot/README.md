# Digital Me runtime snapshot / 运行时源码快照

这是一个脱敏的 Digital Me runtime 10.7 与本地 OpenViking 0.5 代码快照，供 review 和后续集成评估使用。Digital Employee Starter 4.1.0 保持原样。它不包含个人 Persona、Context、business skills、run records、OpenViking state、生产配置、备份、credentials 或 MCP 配置，也不是可直接安装的发行包。

This sanitized snapshot contains Digital Me runtime 10.7 and local OpenViking 0.5 source for review and later integration assessment. Digital Employee Starter 4.1.0 remains unchanged. This is not a turnkey installer and contains no personal Persona or Context, business skills, run records, OpenViking state, production configuration, backups, credentials, or local MCP configuration.

## 状态记录 / Status record

以下状态来自 2026-10-12 的本地验收记录，描述当日证据，不代表当前实时状态：

- Runtime activation 10.7 检查通过；本地 OpenViking 0.5 health 正常。
- 10/12 native summary 曾显示完成，后续确认只有 metadata 变化，因此该摘要验收无效。Native cancellation 返回 `cancelled`，该取消结果有效。
- Preference quality 未通过：继承了错误规则，并遗漏 keyboard 规则。
- Gateway 的隔离 API identity/models 连接已验证；完整回复和 resource injection、完整 UI、battery sleep/wake 均未验证。

These observations are dated 2026-10-12 and do not establish current live status:

- Runtime activation 10.7 checks passed; local OpenViking 0.5 health was healthy.
- A native summary on 10/12 reported completion, then was invalidated after readback showed metadata-only change. The native cancellation result was `cancelled` and valid.
- Preference quality failed because it inherited the wrong rule and omitted the keyboard rule.
- The isolated Gateway API identity/models connection was verified; full replies and resource injection, full UI, and battery sleep/wake remain unverified.

## 范围与配置 / Scope and configuration

`scripts/` contains the allowlisted runtime and v0.5 code, direct local dependencies, and isolated unit tests. The live hydration integration test and original host-specific rollback launchers are excluded. Generic rollback CLI equivalents appear below. `examples/` contains inert policy examples authored from the code schema; both rulesets are empty by default and require review before use.

Set `DIGITAL_ME_ROOT` to an initialized workspace that supplies its own approved context, skills, and runtime state. Configure `DIGITAL_ME_OV_SYNC_POLICY` and `DIGITAL_ME_OV_SEMANTIC_POLICY` to reviewed policy files, plus `DIGITAL_ME_OV_BIN`, `DIGITAL_ME_OV_APP_DIR`, `DIGITAL_ME_OV_BACKUP_DIR`, `DIGITAL_ME_OV_STATE_DIR`, and `OPENVIKING_LOCAL_CLI_CONFIG_FILE` where applicable. The OpenViking deployment and LaunchAgent helpers are macOS-specific and can alter local services when explicitly invoked.

`PROVENANCE.json` records source-relative paths, source/export hashes, and redactions. `SHA256SUMS` covers every payload file and the snapshot verifier; it excludes the provenance manifest and checksum file to avoid self-reference. Run `python3 verify-snapshot.py` to verify hashes. The manifest records hashes of the 44 raw source files frozen at its capture timestamp, separately from each exported file hash. The pre-refresh hash of `scripts/activate-digital-me-project.py` was unavailable after that source changed; the snapshot now uses the frozen refresh capture.

清单分别记录 capture 时间点冻结的 44 个原始源文件哈希和导出文件哈希。`scripts/activate-digital-me-project.py` 复制后发生源变化，旧版本哈希无法恢复；当前快照已使用冻结的 refresh capture 重导出。

## Compatibility notes / 兼容说明

The snapshot renames a personal-named distillation CLI confirmation option to the neutral `--operator-confirmed`. Several copied scripts also use `.local/share/digital-me` and `.local/state/digital-me` defaults, while the original macOS runtime uses `~/Library/Application Support/Digital Me`; some scripts retain macOS-style defaults. Set the relevant `DIGITAL_ME_*` path overrides explicitly before use.

快照将一个带个人标识的 distillation CLI 确认参数改为中性的 `--operator-confirmed`。部分复制脚本还将默认目录改为 `.local/share/digital-me` 和 `.local/state/digital-me`，而原 macOS runtime 使用 `~/Library/Application Support/Digital Me`；也有部分脚本保留 macOS 默认目录。使用前请显式设置相关 `DIGITAL_ME_*` 路径覆盖。

## 本地隔离验证 / Isolated local validation

From this directory, run the copied unit tests. They use temporary fixtures and mocked service calls; the live hydration integration suite is intentionally absent. Run each test file in a fresh Python process because some source tests share imported module globals. Keep the audit database and bytecode cache outside the snapshot payload:

```bash
audit_dir="$(mktemp -d)"
pycache_dir="$(mktemp -d)"
test_failures=0
for file in scripts/test_*.py; do
  if ! DIGITAL_ME_RECALL_AUDIT_DIR="$audit_dir" \
    PYTHONPYCACHEPREFIX="$pycache_dir" \
    python3 "$file"; then
    test_failures=1
  fi
done
exit "$test_failures"
```

Python and shell syntax checks:

```bash
pycache_dir="$(mktemp -d)"
PYTHONPYCACHEPREFIX="$pycache_dir" python3 -m py_compile scripts/*.py
for file in scripts/*.sh; do bash -n "$file"; done
```

## Rollback command equivalents / 回退命令等价写法

The host-specific `.command` launchers were omitted. After configuring the workspace and backup directory, the equivalent entry points are:

```bash
DIGITAL_ME_ROOT="/path/to/workspace" \
DIGITAL_ME_OV_BACKUP_DIR="/path/to/approved/rollback-backup" \
python3 scripts/ov-v05-deploy.py rollback

DIGITAL_ME_ROOT="/path/to/workspace" \
DIGITAL_ME_OV_BACKUP_DIR="/path/to/approved/rollback-backup" \
python3 scripts/ov-v05-deploy.py rollback-native
```

These commands were documented only; they were not run during snapshot preparation.
