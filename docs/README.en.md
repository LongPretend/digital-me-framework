# Digital Me Framework Documentation

Language: [中文（默认）](README.md) · **English** · [English root README](../README.en.md)

## Recommended reading order

1. [Runtime Contract v10.3](runtime-contract-v10.3.md): loading layers, local fallback, agent interface, proposal/receipt gate, and security boundary.
2. [`digital-employee-starter/README.md`](../digital-employee-starter/README.md): Starter capabilities, installation entrypoints, and operating modes.
3. [`digital-employee-starter/assets/starter-template/QUICKSTART.md`](../digital-employee-starter/assets/starter-template/QUICKSTART.md): Core installation, project activation, Local Index, and optional OpenViking.
4. [`digital-employee-starter/assets/starter-template/SECURITY-BOUNDARY.md`](../digital-employee-starter/assets/starter-template/SECURITY-BOUNDARY.md): package, local state, and external-write boundaries.
5. [`digital-employee-starter/assets/starter-template/MIGRATION-V3-TO-V4.md`](../digital-employee-starter/assets/starter-template/MIGRATION-V3-TO-V4.md): V3/V4.0 to V4.1 migration boundary.

## Chinese-first localization

The default root README and documentation index are Chinese-first. Starter user documentation is already Chinese-first in the portable release. Code identifiers, function names, CLI/API names, configuration keys, directory names, and test fixtures remain in English so the installer behavior and existing integrations remain compatible.

The exact mapping is declared in [`README.md`](README.md) and validated by `digital-employee-starter/tests/check_localization.py`.
