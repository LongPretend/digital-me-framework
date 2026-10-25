# Digital Me Framework

Portable baseline for the local-first Digital Employee runtime.

Language: [中文（默认）](README.md) · **English** · [Documentation index](docs/README.en.md)

- Digital Employee Starter: v4.1.0 (runtime contract v10.3)
- Latest runtime snapshot: v10.9 (OpenViking 0.5.1.1, 2026-10-25)
- Initial baseline: 2026-08-31
- Repository: `LongPretend/digital-me-framework` (private)
- Chinese documentation release: zh-CN-1.0.0

This repository contains reusable framework source. It is not a copy of a personal Digital Me workspace and does not contain real Persona, business context, session data, credentials, or local OpenViking state. Code identifiers, CLI/API names, and compatibility interfaces remain in English so the V4.1.0 behavior is unchanged.

The repository contains two distinct artifacts; do not mix their entrypoints:

- `digital-employee-starter/`: the installable Starter 4.1.0, driven by `scripts/install.py`, with the target workspace typically `$HOME/Documents/Digital Employee`.
- `runtime-snapshot/`: a review-only v10.9 source snapshot, driven by `scripts/activate-digital-me-project.py`, using the placeholder Digital Me root `/path/to/Digital Me`. It is not an installer and does not upgrade the Starter to v10.9.

## Quick start

Quick start requires Python 3.10 or newer (CI uses Python 3.11). If the local `python3` is older, invoke an explicit entrypoint such as `python3.12`.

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
- `docs/runtime-contract-v10.3.md`: portable contract for Starter 4.1.0.
- `docs/runtime-contract-v10.3.zh-CN.md`: Chinese-first translation of the same contract.
- `docs/README.en.md`: English documentation index; the default index is [`docs/README.md`](docs/README.md).
- `BASELINE-MANIFEST.json`: included/excluded boundary, source identity, checksums, validation record, language metadata, and latest snapshot metadata.
- `runtime-snapshot/`: sanitized 2026-10-25 runtime v10.9 / OpenViking 0.5.1.1 source snapshot, inert policy examples, provenance, checksums, and [validation](runtime-snapshot/VALIDATION.json); Starter 4.1.0 remains unchanged and this directory uses the export as its baseline, with post-export fixes recorded in the snapshot README and provenance.
- `runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md`: v10.9 local-agent activation card covering activation order, receipt hooks, and readback requirements (Chinese-only operational document).
- `.github/workflows/validate.yml`: reproducible Starter safety, regression, and localization checks plus runtime-snapshot checksum verification.

## Runtime boundary

Starter 4.1.0 is local-first. Canonical Markdown and formal sources take priority over Local Index and optional OpenViking recall. Private material stays in the user's local private layer. Session Memory is off in the Starter's Core-only mode and may be enabled only after the optional local OpenViking runtime is explicitly verified.

External repositories, Team GitLab, Team OpenViking, publishing, and production writes are outside the installer default and require explicit authorization. If a target file, managed block, checksum, permission, or dependency conflicts with the expected precondition, the installer fails closed and preserves the user's content.

## Runtime snapshot status

`runtime-snapshot/` currently corresponds to the 2026-10-25 Digital Me runtime v10.9 / OpenViking 0.5.1.1. `verify-snapshot.py` passes (56 payload files and 56 provenance entries). The exported test suite passed 305/305 in three consecutive runs. A post-export fix makes the legacy multi-project refresher validate the v10.9 compact adapter reference and the project-local `.digital-me/runtime-manifest.md`, failing closed when the manifest is missing or invalid; it also removes a random temp-directory flake in the session-memory tests. The refresher should still be used only with an explicit project list and a canonical activator dry-run, install, and check before any full-directory refresh. The snapshot is for review and later integration only. It does not mean the Starter has been upgraded to v10.9, and it is not a turnkey installer. The fixes and updated hashes are recorded in `runtime-snapshot/README.md`, `VALIDATION.json`, and `PROVENANCE.json`.

v10.9 provides Session Memory through the official OpenViking lifecycle plugins for Codex, Claude, and OpenCode, and WorkBuddy capture through the official ingest watch. Activation manages independent Session Memory state and Codex/Claude receipt hooks; it does not install capture/recall hooks or create a running subagent.

## Versioning and contribution

The English baseline remains `baseline-2026-08-31`, and the Chinese-first documentation increment is tagged `baseline-2026-08-31-zh-CN`. The 2026-10-25 v10.9 runtime snapshot has been merged into `main`; it does not change Starter 4.1.0 installation behavior and uses tag/release `snapshot-2026-10-25`. Future changes should update the Starter or snapshot version, refresh `BASELINE-MANIFEST.json`, keep the mapped Chinese and English user documentation aligned, run the complete validation suite, and record compatibility or migration impact before merging.

Do not add real private context, raw chat or transcript content, credentials, tokens, OAuth clients, local MCP configuration, runtime state, or generated archives to this repository.
