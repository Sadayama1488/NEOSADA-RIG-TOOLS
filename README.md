# NEOSADA Rig Tools

**Version 0.2.0** - independent rig and animation data validator with conservative repair support.

A small command-line utility for checking skeletal hierarchies and rotation keyframes before import into an animation pipeline. It uses only the Python standard library and does not include or use source code, assets, or runtime components from NEOSADA ENGINE or any third-party proprietary product.

## Quick start

Requires Python 3.10+; no third-party dependencies.

```sh
python rig_tools.py example.json
python rig_tools.py example.json --json
python rig_tools.py rig.json --fix --dry-run
python rig_tools.py rig.json --fix --dry-run --json
python rig_tools.py rig.json --fix
python -m unittest -v
```

Exit codes are preserved for compatibility: `0` for valid input or successful repair, `1` for validation or unresolved repair errors, and `2` for unreadable input or unsafe write failures.

## What it checks

- Unique bone and clip names, parent references, root bones, cycles.
- Finite non-negative bone lengths and ordered rotation limits.
- Animation track references, duplicate tracks, strictly increasing keyframe times.
- Keyframe times within clip duration and rotations within joint limits.
- Human-readable errors with exact field paths, or JSON reports for automation.

## Automatic repair mode

`--fix` makes only deterministic repairs and writes a document only when every remaining validation check passes. A valid document is never rewritten. `--dry-run` previews repairs without creating a backup or writing to the input file.

Supported repairs:

- Trim surrounding whitespace from unique bone and clip names.
- Update bone `parent` references and track `bone` references after safe bone-name normalization.
- Reorder reversed finite two-value rotation limits.
- Sort keyframes by time only when all times are finite and unique.

Duplicate bones, clips, and tracks are reported but never removed or merged. Unknown references, conflicting names, cycles, missing required fields, duplicate key times, invalid numbers, and unsupported versions require manual attention.

Before a successful write, the original bytes are copied to a non-overwriting sibling backup (`rig.json.bak`, then `rig.json.bak.1`, etc.). The candidate is written atomically and revalidated from disk. If validation fails or the input changed concurrently, the original or external current bytes are protected from accidental overwrite as described in the CLI report.

With `--json`, normal reports retain `valid` and `issues`. Fix reports additionally contain `fixed`, `backup`, `dry_run`, and an ordered `fixes` array with `path`, `action`, `before`, `after`, and `status`.

## Format v1

A top-level JSON object contains `version: 1`, a non-empty `bones` array, and an optional `clips` array. Each bone has `name`, `parent` (name or `null`), and `length` (non-negative value in consistent user-chosen units). Optional `rotation_limits` contains `[min, max]` in degrees. Multiple roots are allowed. Each clip has a unique `name`, positive `duration` in seconds and a non-empty `tracks` array. Each track refers to one existing `bone` and has a non-empty `keys` array of objects containing `time` (seconds) and `rotation` (degrees). Unknown fields are ignored. See `example.json` for a complete example.

## Limitations

This is a data validator and conservative repair tool, not a renderer, IK solver or complete animation editor. It validates sampled rotation keys, not motion between keys or collisions. It does not import NEOSADA ENGINE proprietary rig formats directly. No Windows GUI or executable is supplied.

## MIT License

This project is licensed under the MIT License in [`LICENSE`](LICENSE). The copyright notice is `Copyright (c) 2026 NEOSADA`. No license to NEOSADA ENGINE or third-party assets is implied.
