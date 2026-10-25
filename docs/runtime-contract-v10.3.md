# Digital Employee Runtime Contract v10.3

This document describes the portable contract implemented by Digital Employee Starter V4.1.0. It is intentionally generic and contains no personal profile or project state.

> Scope: this contract applies to the installable Starter V4.1.0. The review-only v10.9 runtime snapshot is documented separately in [`../runtime-snapshot/README.md`](../runtime-snapshot/README.md).

## Purpose

Provide a reusable, agent-agnostic local runtime that loads only the context needed for a task, keeps private material local, records auditable task state, and remains usable without a vector service.

## Loading model

```text
L1 Runtime
  minimal runtime, language, communication, and safety rules
        |
        +-- L2 Working Context
        |     project context, skills, resources, runs, and proposals
        |
        +-- L3 Private Context
              user-approved persona, long-term context, and private sources
```

- Ordinary tasks start with L1.
- Project, material, workflow, evidence, or historical-context tasks may hydrate bounded L2 content.
- Persona, long-term judgment, or sensitive collaboration tasks may enter L3 only when required.
- Recall is a routing aid. Current project files, confirmed canonical context, and formal sources remain authoritative.

## Backends and state

- Core default: local SQLite / FTS5 index.
- Optional OpenViking: local reference memory with bounded recall and L2 hydration; health or model failures fall back to Core.
- Runtime state records sessions, turns, recall candidates, hydration checksums, proposal lifecycle, and exact-turn receipts.
- Core-only Session Memory Capture is disabled by default.

## Agent interface

The public installer interface is:

```text
python3 scripts/install.py bootstrap --target <workspace> --agent <generic|codex|claude|workbuddy> [--dry-run|--check]
python3 scripts/install.py activate --target <workspace> --project <project> --agent <generic|codex|claude|workbuddy> [--dry-run|--check]
python3 scripts/install.py openviking-check --target <workspace> --agent <agent>
```

Activation installs a versioned runtime manifest and thin agent adapters while preserving unmanaged user content. It does not create a running subagent, configure a remote repository, or upload data.

## Proposal and receipt gate

New stable information is first recorded as a resource, run record, or proposal. Persona, long-term Context, and runtime Skill changes require human confirmation. Each non-simple turn records an exact `thread_id + turn_id` receipt with a standard outcome.

## Security boundary

Never place real private context, raw chat, email, transcript, recording, token, credential, OAuth client, MCP configuration, or local OpenViking workspace in the portable package. Private data is initialized locally from user-approved material and is never inferred from placeholders.

## External actions and failure behavior

Remote repository writes, Team GitLab, Team OpenViking, publishing, deletion, and production changes are explicit actions outside the default installer. If a target file, managed block, checksum, permission, or dependency conflicts with the expected precondition, the installer fails closed and preserves the user's content.
