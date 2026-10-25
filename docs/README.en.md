# Digital Me Framework Documentation

Language: [中文（默认）](README.md) · **English** · [English root README](../README.en.md)

## Recommended reading order

1. [Runtime Contract v10.3](runtime-contract-v10.3.md): loading layers, local fallback, agent interface, proposal/receipt gate, and security boundary for Starter 4.1.0.
2. [`digital-employee-starter/README.md`](../digital-employee-starter/README.md): Starter capabilities, installation entrypoints, and operating modes.
3. [`digital-employee-starter/assets/starter-template/QUICKSTART.md`](../digital-employee-starter/assets/starter-template/QUICKSTART.md): Core installation, project activation, Local Index, and optional OpenViking.
4. [`digital-employee-starter/assets/starter-template/SECURITY-BOUNDARY.md`](../digital-employee-starter/assets/starter-template/SECURITY-BOUNDARY.md): package, local state, and external-write boundaries.
5. [`digital-employee-starter/assets/starter-template/MIGRATION-V3-TO-V4.md`](../digital-employee-starter/assets/starter-template/MIGRATION-V3-TO-V4.md): V3/V4.0 to V4.1 migration boundary.

## Runtime snapshot (v10.9)

- [`../runtime-snapshot/README.md`](../runtime-snapshot/README.md): sanitized 2026-10-25 runtime v10.9 / OpenViking 0.5.1.1 source snapshot, validation results, and known limitations. The directory uses the export as its baseline; post-export fixes, validation, and hash updates are recorded in the snapshot README and provenance.
- [`../runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md`](../runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md): v10.9 local-agent activation card (Chinese-only operational document).
- [`../runtime-snapshot/VALIDATION.json`](../runtime-snapshot/VALIDATION.json): snapshot test and validation record.

The v10.9 snapshot is review-only source. It is not the Starter 4.1.0 installer and does not upgrade the Starter through `scripts/install.py`. The Starter contract remains v10.3.

## Chinese-first localization

The default root README and documentation index are Chinese-first. Starter user documentation is already Chinese-first in the portable release. Code identifiers, function names, CLI/API names, configuration keys, directory names, and test fixtures remain in English so the installer behavior and existing integrations remain compatible.

`runtime-snapshot/README.md` is a single bilingual file; `runtime-snapshot/DIGITAL_ME_AGENT_ACTIVATION.md` is a Chinese-only operational card and does not create a new Chinese/English pair.

The exact mapping is declared in [`README.md`](README.md) and validated by `digital-employee-starter/tests/check_localization.py`.
