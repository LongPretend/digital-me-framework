# Digital Me Framework

Portable baseline for the local-first Digital Employee runtime.

- Runtime contract: v10.3
- Digital Employee Starter: v4.1.0
- Snapshot date: 2026-08-31
- Repository: `LongPretend/digital-me-framework`

This repository contains reusable framework source. It is not a copy of a personal Digital Me workspace and does not contain real Persona, business context, session data, credentials, or local OpenViking state.

## Quick start

Run the portable Team Skill entrypoint from `digital-employee-starter/`:

```bash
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

## Repository layout

- `digital-employee-starter/`: complete V4.1.0 agent-agnostic release, including Core, Local Index, Proposal Gate, exact-turn receipt, Skill Registry, optional OpenViking, three thin adapters, templates, migration notes, and tests.
- `docs/runtime-contract-v10.3.md`: portable description of the current runtime contract.
- `BASELINE-MANIFEST.json`: included/excluded boundary, source identity, checksums, and validation record.
- `.github/workflows/validate.yml`: reproducible safety and regression checks.

## Runtime boundary

The framework is local-first. Canonical Markdown and formal sources take priority over Local Index and optional OpenViking recall. Private material stays in the user's local private layer. Session Memory is off in Core-only mode and may be enabled only after the optional local OpenViking runtime is explicitly verified.

External repositories, Team GitLab, Team OpenViking, publishing, and production writes are outside the installer default and require explicit authorization.

## Versioning and contribution

The initial baseline is a clean snapshot tagged `baseline-2026-08-31`. Future changes should update the runtime or starter version, refresh `BASELINE-MANIFEST.json`, run the complete validation suite, and record compatibility or migration impact before merging.

Do not add real private context, raw chat or transcript content, credentials, tokens, OAuth clients, local MCP configuration, runtime state, or generated archives to this repository.
