# Changelog

All notable changes to NEOSADA Rig Tools are documented in this file.

## [0.3.0 Stages 1-4] - Unreleased

### Added
- Added read-only `--analyze` text and JSON reports with errors, warnings, and informational findings.
- Added hierarchy metrics, isolated-root notices, configurable parent-child proportions, naming-convention-based symmetry pairing, optional position checks, and rotation-limit diagnostics.
- Added tests for each Stage 1 analyzer feature and CLI output while retaining all 47 v0.2 tests.
- Added animation diagnostics for angular/coordinate jumps, timing intervals, track duration coverage, joint-limit recommendations, and loop candidates/discontinuities.
- Added read-only optional keyframe positions and clip loop metadata support without changing the v1 validator schema.
- Added tests for Stage 2 timing, jump, limit reuse, loop handling, and CLI immutability.
- Added optional mesh and skin-weight diagnostics for bindings, missing bones, unbound vertices, malformed influences, and configurable weight-sum tolerance without claiming visual deformation.
- Added validated JSON analysis profiles and skeleton compatibility analysis with exact-name or explicit bone mapping, hierarchy checks, and sampled animation checks against available target rotation limits.
- Expanded automated coverage to 92 tests across skeleton, animation, mesh, profile, and compatibility diagnostics.
- Documented the optional mesh extension, profile format, comparison CLI/API, and diagnostic limitations.

### Compatibility
- Kept JSON format v1, the existing validator and repair APIs, CLI exit behavior, and `--fix` behavior unchanged.
- Added no third-party dependencies and did not modify the MIT license or NEOSADA copyright.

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
