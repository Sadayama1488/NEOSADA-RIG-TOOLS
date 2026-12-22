# Changelog

All notable changes to NEOSADA Rig Tools are documented in this file.

## [0.5.0 Stage 6] - Unreleased

### Added
- Support native R7 two-element animation keys with shape-preserving export and regression tests.
- Added a standard-library R7 JSON adapter for importing/exporting bone dictionaries and supported animation channels through the existing format-v1 model.
- Preserved pivot, meshes, drawables, slots, overlays, physics, root-motion/foot-lock channels, and other unsupported fields as opaque data for round trips.
- Added compatibility diagnostics and R7-to-R7 animation transfer using the existing Stage 5 retargeting path, with blocking errors for unsupported or incompatible channel/skeleton data.
- Added `--r7-import` and `--r7-export` CLI conversion modes with create-only JSON output.
- Added synthetic adapter tests for field mapping, round trips, opaque data, errors, transfer, input immutability, and CLI conversion.
- Documented the adapter API and its limits as a JSON boundary for future C++ integration, not a completed engine integration.

### Fixed
- Preserve native R7 out-of-limit pair samples with explicit conversion warnings; strict v1 validation and transfer still reject those violations.
- Correct R7 rest-relative delta semantics, preserving the original restAngle as adapter metadata rather than applying it twice during transfer.
- Preserve absence of an animation name on round-trip export.

### Compatibility
- Kept the format-v1 schema, general validator/repair behavior, and generic Stage 5 retargeting contract unchanged. Corrected R7-specific rest_rotation mapping to zero for delta channels.
- Added no external dependencies; did not modify the MIT license or NEOSADA copyright and included no closed engine source or game assets in the adapter.

## [0.4.0 Stage 5] - Unreleased

### Added
- Added read-only `retarget_animation(source, target, bone_mapping=None)` with exact-name defaults and explicit one-to-one mappings.
- Added local scalar rotation rest-offset and parallel-axis sign adaptation, plus local animated-position scaling from mapped bone-length ratios when explicit rest positions and `position_space: "local"` are supplied.
- Added hierarchy, missing-bone, coordinate-frame, rotation-axis, and target joint-limit checks; blocking issues prevent partial exports and angles are never silently clamped.
- Added CLI preview with `--retarget` and create-only JSON export with `--output`; source and target files remain unchanged and existing output files are not overwritten.
- Added Stage 5 tests for proportional and rest-pose adaptation, mappings, hierarchy/axis incompatibility, joint limits, preview, export, and input immutability.
- Documented the retargeting contract, API, optional metadata, and technical limitations for future NEOSADA ENGINE R7 CLEAN integration.

### Compatibility
- Preserved JSON v1, existing validation/analysis/repair APIs and CLI behavior; retarget-only metadata is optional.
- Added no external dependencies and did not modify the MIT license or NEOSADA copyright.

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
