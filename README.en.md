# Digital Me Framework

Portable baseline for the local-first Digital Employee runtime.

Language: [中文（默认）](README.md) · **English** · [Documentation index](docs/README.en.md)

- Runtime contract: v10.3
- Digital Employee Starter: v4.1.0
- Snapshot date: 2026-08-31
- Repository: `LongPretend/digital-me-framework` (private)
- Chinese documentation release: zh-CN-1.0.0

This repository contains reusable framework source. It is not a copy of a personal Digital Me workspace and does not contain real Persona, business context, session data, credentials, or local OpenViking state. Code identifiers, CLI/API names, and compatibility interfaces remain in English so the V4.1.0 behavior is unchanged.

## Quick start

Run the portable Team Skill entrypoint from `digital-employee-starter/`:

```bash
cd digital-employee-starter

python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic --dry-run

python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic

python3 scripts/install.py bootstrap \
  --target "$HOME/Documents/Digital Employee" \
  --agent generic --check
```

After Core bootstrap, an existing project can be connected with `activate`. Optional local OpenViking is checked separately with `openviking-check`; Core uses Local SQLite / FTS5 when it is unavailable.

```bash
python3 scripts/install.py activate \
  --target "$HOME/Documents/Digital Employee" \
  --project "/absolute/path/to/project" \
  --agent generic --dry-run

python3 scripts/install.py openviking-check \
  --target "$HOME/Documents/Digital Employee"
```

## Repository layout

- `digital-employee-starter/`: complete V4.1.0 agent-agnostic release, including Core, Local Index, Proposal Gate, exact-turn receipt, Skill Registry, optional OpenViking, three thin adapters, templates, migration notes, and tests.
- `docs/runtime-contract-v10.3.md`: portable description of the current runtime contract.
- `docs/runtime-contract-v10.3.zh-CN.md`: Chinese-first translation of the same contract.
- `docs/README.en.md`: English documentation index; the default index is [`docs/README.md`](docs/README.md).
- `BASELINE-MANIFEST.json`: included/excluded boundary, source identity, checksums, validation record, and language metadata.
- `runtime-snapshot/`: sanitized runtime 10.7 / OpenViking 0.5 source snapshot, inert policy examples, provenance, and checksums; Starter 4.1.0 remains unchanged. See the [runtime snapshot](runtime-snapshot/README.md).
- `.github/workflows/validate.yml`: reproducible safety, regression, and localization checks.

## Runtime boundary

The framework is local-first. Canonical Markdown and formal sources take priority over Local Index and optional OpenViking recall. Private material stays in the user's local private layer. Session Memory is off in Core-only mode and may be enabled only after the optional local OpenViking runtime is explicitly verified.

External repositories, Team GitLab, Team OpenViking, publishing, and production writes are outside the installer default and require explicit authorization. If a target file, managed block, checksum, permission, or dependency conflicts with the expected precondition, the installer fails closed and preserves the user's content.

## Versioning and contribution

The initial baseline is a clean snapshot tagged `baseline-2026-08-31`. The Chinese-first documentation increment is tagged `baseline-2026-08-31-zh-CN`. Future changes should update the runtime or starter version, refresh `BASELINE-MANIFEST.json`, keep the mapped Chinese and English user documentation aligned, run the complete validation suite, and record compatibility or migration impact before merging.

Do not add real private context, raw chat or transcript content, credentials, tokens, OAuth clients, local MCP configuration, runtime state, or generated archives to this repository.
