# NEOSADA Rig Tools

**Version 0.5.0 Stage 6** - independent rig validator, analyzer, conservative repair tool, data-level animation retargeter, and NEOSADA R7 JSON format adapter.

A small command-line utility for checking skeletal hierarchies and rotation keyframes before import into an animation pipeline. It uses only the Python standard library and does not include or use source code, assets, or runtime components from NEOSADA ENGINE or any third-party proprietary product.

## Quick start

Requires Python 3.10+; no third-party dependencies.

```sh
python rig_tools.py example.json
python rig_tools.py example.json --json
python rig_tools.py example.json --analyze
python rig_tools.py example.json --analyze --json
python rig_tools.py rig-with-meshes.json --analyze --weight-tolerance 0.005
python rig_tools.py source-rig.json --analyze --compare target-rig.json
python rig_tools.py source-rig.json --retarget target-rig.json --json
python rig_tools.py engine-r7.json --r7-import --output rig-v1.json --json
python rig_tools.py rig-v1.json --r7-export --output engine-r7.json --json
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

## Skeleton analysis (`--analyze`)

Analysis is read-only and does not change the input file. It reuses existing validation results instead of repeating their checks, then reports additional structural and heuristic diagnostics.

```sh
python rig_tools.py example.json --analyze
python rig_tools.py example.json --analyze --json
python rig_tools.py rig.json --analyze \
  --min-parent-child-ratio 0.05 \
  --max-parent-child-ratio 20 \
  --max-depth 80 \
  --symmetry-tolerance 0.08 \
  --symmetry-axis x \
  --position-tolerance 0.002
```

The report groups findings into `errors`, `warnings`, and `info`. Each finding includes a stable diagnostic `code`, data `path`, `reason`, and `recommendation`. JSON output also contains a `summary` with bone/edge/root counts, maximum hierarchy depth and branching, analyzed/skipped proportions, available rotation limits, and identified symmetry pairs. Read errors use the same report categories and return exit code `2`; analysis errors return `1`; warnings and informational findings alone return `0`.

Example diagnostic entry:

```json
{
  "severity": "warning",
  "code": "proportion_outlier",
  "path": "bones[2].length",
  "reason": "Child-to-parent length ratio 12 is outside the configured range [0.1, 10].",
  "recommendation": "Check the relative lengths or adjust --min-parent-child-ratio and --max-parent-child-ratio for this non-human or stylized rig."
}
```

Analysis covers:

- The existing validator's hierarchy errors (including missing roots and cycles), plus root and edge counts, maximum depth/branching, and isolated singleton roots. Multiple roots and deep hierarchies are not inherently invalid.
- Child-to-parent length ratios. Defaults are the configurable generic range `0.1` to `10`; they are not human-body proportions. Zero-length parents are excluded from ratios, and thresholds can be customized for stylized rigs.
- Left/right name pairs with side markers as tokens at the start or end, including `L_Arm`, `Arm_R`, `LeftArm`, and `right_arm`. Unpaired and ambiguous names are reported as warnings rather than treated as schema errors.
- Pair length differences using `--symmetry-tolerance` (relative fraction, default `0.05`).
- Hierarchy depth warnings above `--max-depth` (default `64`).
- Optional `position: [x, y, z]` coordinates on bone objects. When both sides have valid positions, analysis mirrors the selected `--symmetry-axis` (default `x`) through the coordinate origin and compares with `--position-tolerance` (default `0.001`) in the same units. Invalid provided positions are errors; absent positions are not invented.
- Existing `rotation_limits`, paired mirrored limits, and unusually wide ranges. Joint-axis conventions may differ, so paired-limit findings are warnings to review, not automatic corrections.

The core v1 validator continues to ignore unknown fields. `--analyze` recognizes the optional `position` extension without changing the JSON v1 schema or the existing `--fix` behavior.

## Animation diagnostics

The same read-only `--analyze` command inspects clip tracks and keyframes. Existing checks for finite values, increasing times, clip bounds, and joint limits come from the v0.2 validator and are reported once with targeted recommendations.

```sh
python rig_tools.py animation.json --analyze --json \
  --max-angular-step-degrees 100 \
  --max-angular-speed-degrees-per-second 500 \
  --max-coordinate-step 2 \
  --min-key-interval-seconds 0.0005 \
  --max-key-interval-seconds 0.75
```

Animation analysis can report large adjacent rotation changes and angular speeds, optional animated coordinate jumps, unusually short/long key intervals, incomplete track coverage of the clip duration, and loop discontinuities. Relative jump outliers are considered when a track has at least three transitions and are controlled by `--jump-ratio`.

The v1 `rotation` key remains a scalar in degrees. An optional keyframe field `position: [x, y, z]` enables coordinate-jump and loop-position checks; values use the rig's own coordinate units. An optional clip field `"loop": true` asks diagnostics to check sampled boundary continuity. Without that declaration, matching first/last samples are reported only as a **loop candidate**. Endpoint matching does not prove continuity of interpolation or unsampled motion.

Defaults are `120` degrees per angular step, `720` degrees/second, `0.0001` seconds minimum interval, `1` second maximum interval, `10` for relative jump ratio, `1` degree loop-angle tolerance, and `0.001` coordinate-unit loop-position tolerance. `--max-coordinate-step` has no absolute default because coordinate units are user-defined. Threshold findings are warnings, not automatic fixes; joint-limit violations are the existing validator's errors and are not duplicated by this analysis.

## Mesh and skin-weight diagnostics

Mesh data is an optional read-only extension. Existing JSON v1 files without a `meshes` field remain valid and receive an informational message that mesh analysis was unavailable. The base validator continues to ignore this extension.

```json
{
  "version": 1,
  "bones": [
    {"name": "root", "parent": null, "length": 1.0}
  ],
  "meshes": [{
    "name": "body",
    "bones": ["root"],
    "vertices": [
      {
        "position": [0.0, 0.0, 0.0],
        "weights": [{"bone": "root", "weight": 1.0}]
      }
    ]
  }]
}
```

Each optional mesh has a unique `name`, a `bones` array of rig bone names bound to it, and a `vertices` array. A vertex may include a finite three-number `position` and a `weights` array of `{ "bone": "<rig bone name>", "weight": <finite non-negative number> }` influences. Positions are not needed for weight diagnostics. Weights are expected to sum to `1` within the configurable absolute `--weight-tolerance` (default `0.001`); the analyzer never normalizes or changes them.

Diagnostics cover malformed or duplicate bindings/influences, references to missing or unbound bones, vertices without effective weights, unused mesh bindings, and weight sums outside tolerance. For example:

```sh
python rig_tools.py character.json --analyze --json --weight-tolerance 0.01
```

Unbound vertices and normalization findings are warnings, while malformed data and missing references are errors. These checks reason only about supplied binding and weight records: they do not inspect render geometry, execute skinning, or confirm an actual visual deformation defect. `--fix` does not modify mesh data.

## Profiles and rig compatibility

Analysis thresholds can be stored in a JSON profile and reused across rigs. Profiles accept a `name` and a `thresholds` object containing the same options exposed by the analysis CLI; unknown keys and invalid values are rejected. CLI threshold flags override values in the profile.

```json
{
  "name": "deep stylized rigs",
  "thresholds": {
    "max_depth": 100,
    "min_parent_child_ratio": 0.02,
    "max_parent_child_ratio": 50,
    "weight_tolerance": 0.01
  }
}
```

```sh
python rig_tools.py source.json --analyze --profile studio-profile.json
```

Compare source animation with a target skeleton using `--compare`. Without a map, only unique exact bone-name matches are made; no fuzzy name or anatomy assumptions are applied. Supply a JSON object with `--bone-map` to map differing names explicitly:

```json
{"root": "base", "upper_arm_L": "arm_left"}
```

```sh
python rig_tools.py source.json --analyze --compare target.json \
  --bone-map bone-map.json --profile studio-profile.json --json
```

The report includes the selected mapping, unmapped bones, hierarchy mismatches, and checks whether sampled source rotations exceed available target rotation limits. Findings do not modify either rig or animation. A missing target limit is reported as unavailable data, not inferred. Compatibility is structural and based on sampled rotations; it does not calculate transforms, retarget coordinate systems, compare bind poses, or guarantee equivalent motion. The Python API exposes `load_profile(path)` and `compare_rigs(source, target, bone_mapping=None)` for integration without introducing another engine.

## Animation retargeting (Stage 5)

Retargeting creates an in-memory v1 document using the target skeleton and the source clips. It never edits the source or target objects/files. Preview first; export is optional and writes a new file without replacing an existing path:

```sh
python rig_tools.py source-animation.json --retarget target-rig.json --json
python rig_tools.py source-animation.json --retarget target-rig.json \
  --bone-map bone-map.json --output retargeted-animation.json --json
```

By default only unique exact bone names are matched. A custom `--bone-map` uses the same source-name to target-name JSON object as `--compare`. Every animated bone must map one-to-one, and each animated bone's parent must map to the target bone's actual parent. Incompatible/missing mappings, unsupported pose data, and target joint-limit violations block the complete export; tracks are never silently dropped or clamped. A successful export contains the target rig and its non-animation data, with `clips` replaced by the retargeted source clips. `--output` refuses to overwrite an existing file.

The scalar rotation-channel convention remains format v1. Optional `rest_rotation` (degrees) on both mapped bones applies a rest-relative offset; if neither provides it, the scalar is copied without pose correction and a warning is emitted. Optional finite `rotation_axis: [x, y, z]` vectors on both bones permit sign correction for parallel or antiparallel axes. Non-parallel axes block export because one scalar cannot represent a general orientation conversion.

Animated `position: [x, y, z]` keys are scaled only when the source clip explicitly declares `"position_space": "local"`. The source and target bones must then provide finite local `rest_position` vectors; position deltas from source rest are scaled by `target.length / source.length` and offset from target rest. Optional matching `coordinate_frame` identifiers validate the coordinate frame; absent identifiers cause a warning and components are assumed aligned. The mapped parent hierarchy must match, so the tool does not compose or decompose transforms across changed hierarchies.

The Python API is `retarget_animation(source, target, bone_mapping=None, *, axis_tolerance_degrees=1.0)`, returning a `RetargetResult` with diagnostics, a summary including the selected mapping, and `.data` only when no blocking errors occurred. `write_retargeted(path, result)` performs the create-only JSON export. The API is intended as a documented data-level integration boundary for future NEOSADA ENGINE R7 CLEAN integration, not as engine code.

**Retargeting limits:** this implementation does not evaluate world transforms, quaternions, multi-axis rotations, IK, bind poses, interpolation between samples, root-motion semantics, or arbitrary coordinate-basis rotations. Local position adaptation assumes aligned coordinate components and a compatible one-to-one hierarchy. It is not a general-purpose animation engine and does not guarantee visually equivalent motion.

## NEOSADA ENGINE R7 JSON adapter (Stage 6)

The adapter translates the supported structural subset between format v1 and synthetic/documented NEOSADA ENGINE R7 CLEAN JSON. It is a data-format boundary for future C++ integration, **not** an engine runtime or completed engine integration. It uses no proprietary engine source or game assets.

The Python API includes `import_r7_rig(r7_rig)`, `import_r7_document(r7_rig, r7_animations=None)`, `export_r7_rig(v1_rig)`, `export_r7_document(v1_document)`, `diagnose_r7_compatibility(r7_rig, r7_animations=None)`, `diagnose_r7_transfer(source_r7_rig, target_r7_rig, source_r7_animations, bone_mapping=None)`, and `retarget_r7_document(...)`. Conversion and retargeting return an `R7AdapterResult`; `.data` is `None` if a blocking error prevents a safe result. Transfer diagnostics return an `R7CompatibilityResult` with `.compatible`, diagnostics, and a summary; they do not produce an export. `write_r7_document(path, result)` creates a new file and refuses to replace an existing destination.

The CLI accepts either an R7 rig object or an envelope with a rig and animations:

```json
{
  "rig": {
    "bones": {
      "root": {"parent": null, "pivot": [0, 0], "length": 0, "restAngle": 0}
    },
    "meshes": [],
    "drawables": [],
    "slots": [],
    "overlays": [],
    "physics": {}
  },
  "animations": [{
    "name": "idle",
    "duration": 1,
    "loop": true,
    "bones": {"root": [{"time": 0, "angle": 0}, {"time": 1, "angle": 0}]}
  }]
}
```

```sh
python rig_tools.py engine-r7.json --r7-import --output rig-v1.json --json
python rig_tools.py rig-v1.json --r7-export --output engine-r7-roundtrip.json --json
```

The supported mapping is an R7 `bones` object keyed by bone name, with `parent`, finite non-negative `length`, optional finite scalar `restAngle`, and optional ordered finite `[min, max]` `limits`. Parent, length and limits map to the corresponding format-v1 fields. R7 rotation samples are already rest-relative deltas; imported bones with restAngle use zero rest_rotation and preserve the original reference orientation in adapter metadata for export. This prevents double application of rest offsets. R7 animations use `duration`, optional `loop`, and a `bones` object mapping bone names to key arrays or `{ "keys": [...] }` tracks; keys use finite `time` and scalar `angle` (input `rotation` is also accepted), or native R7 `[time, angle]` pairs. Imported key shapes are preserved on export. Clips without names get a deterministic internal name and a diagnostic; unchanged generated names are omitted when exporting to R7. Input keys containing both `angle` and `rotation` are rejected as ambiguous.

`pivot`, `meshes`, `drawables`, `slots`, `overlays`, `physics`, `root_x`, `root_y`, `foot_lock_phases`, and other unrecognized fields are preserved as opaque JSON data where possible. The adapter does not infer pivot units/dimensionality, execute engine semantics, validate opaque payload internals, or retarget root-motion/foot-lock channels; preservation is not a claim that those channels are compatible. Retargeting checks the underlying v1 skeleton mapping and supported scalar channels, and reports preserved-but-not-retargeted channels. Import/export round-trips the documented JSON structures without mutating input objects or files.

Native pair samples outside joint limits can be imported and exported unchanged with explicit warnings: R7 clamps sampled deltas at runtime. Ordinary v1 validation remains strict, and retargeting is blocked for these invalid source samples. Editing a preserved out-of-range key or changing its bone removes the conversion exception. This does not simulate interpolation or runtime clamping, and does not certify visual quality.

The adapter is intended for JSON handoff to a future C++ integration. It does not expose a C++ binding, load engine runtime types, or guarantee compatibility with undocumented R7 variants. The format details above are explicit adapter assumptions; unsupported or malformed structures produce diagnostics rather than being silently normalized.

## Automatic repair mode

`--fix` makes only deterministic repairs and writes a document only when every remaining validation check passes. A valid document is never rewritten. `--dry-run` previews repairs without creating a backup or writing to the input file.

Supported repairs:

- Trim surrounding whitespace from unique bone and clip names.
- Update bone `parent` references and track `bone` references after safe bone-name normalization.
- Reorder reversed finite two-value rotation limits.
- Sort keyframes by time only when all times are finite and unique.

Duplicate bones, clips, and tracks are reported but never removed or merged. Unknown references, conflicting names, cycles, missing required fields, duplicate key times, invalid numbers, and unsupported versions require manual attention.

Before a successful write, the original bytes are copied to a non-overwriting sibling backup (`rig.json.bak`, then `rig.json.bak.1`, etc.). The candidate is written atomically and revalidated from disk. Before replacement, the tool checks the original file's bytes and identity again. If validation fails, it restores the original only if the path still points to the exact file identity and bytes installed by this repair. If an external change is detected, the tool refuses to roll back over it and reports the backup path.

**Concurrency limitation:** Python's portable standard library does not provide an atomic compare-and-swap operation for replacing a file. Another process can still change the file in the small interval between the final identity check and `os.replace` (and similarly between the rollback check and rollback replacement). The tool narrows these race windows, checks the file after replacement, and will not knowingly overwrite a detected external change; it cannot guarantee protection against a simultaneous non-cooperating writer in those intervals. Avoid running repair mode while another program is actively editing the same file.

With `--json`, normal reports retain `valid` and `issues`. Fix reports additionally contain `fixed`, `backup`, `dry_run`, and an ordered `fixes` array with `path`, `action`, `before`, `after`, and `status`.

## Format v1

A top-level JSON object contains `version: 1`, a non-empty `bones` array, and an optional `clips` array. Each bone has `name`, `parent` (name or `null`), and `length` (non-negative value in consistent user-chosen units). Optional `rotation_limits` contains `[min, max]` in degrees. Multiple roots are allowed. Each clip has a unique `name`, positive `duration` in seconds and a non-empty `tracks` array. Each track refers to one existing `bone` and has a non-empty `keys` array of objects containing `time` (seconds) and `rotation` (degrees). Unknown fields are ignored. See `example.json` for a complete example.

## Limitations

This is a data validator, structural analyzer, compatibility checker, conservative repair tool, and limited JSON format adapter, not a renderer, IK solver or complete animation editor. Ratio and symmetry diagnostics are configurable heuristics; they do not impose a canonical anatomy and cannot determine design intent. Position symmetry assumes the selected axis and coordinate origin represent a mirror plane. Mesh diagnostics analyze only optional binding, vertex-position, and weight metadata; they do not perform skinning or confirm visual deformation. Rig comparison uses explicit or exact-name bone mapping and sampled rotation values; it does not retarget transforms or prove equivalent motion. It validates sampled animation keys, not motion between keys or collisions. The R7 adapter handles only its documented JSON subset and does not constitute engine integration. No Windows GUI or executable is supplied.

## MIT License

This project is licensed under the MIT License in [`LICENSE`](LICENSE). The copyright notice is `Copyright (c) 2026 NEOSADA`. No license to NEOSADA ENGINE or third-party assets is implied.
