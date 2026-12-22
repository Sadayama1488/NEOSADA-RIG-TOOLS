# NEOSADA Rig Tools

Version 0.1.0 — independent rig and animation data validator.

A small command-line utility for checking skeletal hierarchies and rotation keyframes before importing them into an animation pipeline. It was written independently for this project and does not include NEOSADA ENGINE R8, LingGuang source code, proprietary character assets, or a runtime engine.

## Quick start

Requires Python 3.10+; no third-party dependencies.

```sh
python rig_tools.py example.json
python rig_tools.py example.json --json
python -m unittest -v
```

Exit codes: `0` valid, `1` validation errors, `2` unreadable or malformed JSON.

## What it checks

- Unique bone and clip names, parent references, root bones, cycles.
- Finite non-negative bone lengths and ordered rotation limits.
- Animation track references, duplicate tracks, strictly increasing keyframe times.
- Keyframe times within clip duration and rotations within joint limits.
- Human-readable errors with exact field paths, or JSON reports for automation.

## Format v1

A top-level JSON object contains `version: 1`, a non-empty `bones` array, and an optional `clips` array. Each bone has `name`, `parent` (name or `null`), and `length` (non-negative value in consistent user-chosen units). Optional `rotation_limits` contains `[min, max]` in degrees. Multiple roots are allowed. Each clip has a unique `name`, positive `duration` in seconds and a non-empty `tracks` array. Each track refers to one existing `bone` and has a non-empty `keys` array of objects containing `time` (seconds) and `rotation` (degrees). Unknown fields are ignored. See `example.json` for a complete example.

## Limitations

This is a data validator, not a renderer, IK solver or complete animation editor. It validates sampled rotation keys, not motion between keys or collisions. It does not import the current NEOSADA ENGINE proprietary rig format directly; an adapter would be needed. No Windows GUI or executable is supplied. Local tests were run using Python 3.13 on Linux; the proposed CI workflow has not yet been run on GitHub.

## License status

A proposed MIT license is supplied in `LICENSE_PROPOSED.txt`. It is not a license grant until the project owner confirms rights to the material, fills in the copyright holder and adopts it as `LICENSE`. Keep the initial repository private until then. No license to NEOSADA ENGINE or third-party assets is implied.
