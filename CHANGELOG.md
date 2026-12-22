# Changelog

All notable changes to NEOSADA Rig Tools are documented in this file.

## [0.2.0] - 2026-12-22

### Added
- Added `--fix` for conservative format-v1 repair.
- Added `--dry-run` for file-free preview reports.
- Added structured fix records and text/JSON repair reporting.
- Added non-overwriting `.bak` and `.bak.N` backups.
- Added atomic replacement, post-write validation, and rollback of failed repairs.
- Added file identity and byte checks before replacement and conditional rollback that refuses to overwrite a detected external change.
- Added tests for name conflicts, duplicate records, key sorting, rotation limits, backups, dry runs, concurrent write conflicts, and rollback conflicts.
- Added CI coverage for Python 3.10, 3.12, and 3.13.

### Changed
- Updated README documentation and command examples.
- Extended test coverage while retaining all 19 baseline tests.

### Compatibility
- Preserved format v1 and existing validation commands.
- Preserved exit codes, normal JSON report fields, and public Python APIs.
- Preserved the MIT License and `Copyright (c) 2026 NEOSADA`.
