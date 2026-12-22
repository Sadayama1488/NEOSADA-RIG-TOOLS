#!/usr/bin/env python3
"""Validate and conservatively repair NEOSADA Rig Tools v1 JSON data."""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import stat
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Issue:
    path: str
    message: str


@dataclass(frozen=True)
class FixRecord:
    path: str
    action: str
    before: Any
    after: Any
    status: str


@dataclass
class FixResult:
    data: Any
    fixes: list[FixRecord]
    issues: list[Issue]
    changed: bool


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    code: str
    path: str
    reason: str
    recommendation: str


@dataclass
class AnalysisResult:
    diagnostics: list[Diagnostic]
    summary: dict[str, int | float | None]


@dataclass(frozen=True)
class FileSnapshot:
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int
    mode: int

    @classmethod
    def from_stat(cls, info: os.stat_result) -> FileSnapshot:
        return cls(
            info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, stat.S_IMODE(info.st_mode),
        )


class FixWriteError(Exception):
    def __init__(self, message: str, backup: Path | None = None):
        super().__init__(message)
        self.backup = backup


class ConcurrentFileChangeError(OSError):
    pass


def finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def name_ok(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate(data: Any) -> list[Issue]:
    """Return deterministic, path-specific validation errors; never modify input."""
    issues: list[Issue] = []

    def error(path: str, message: str) -> None:
        issues.append(Issue(path, message))

    if not isinstance(data, dict):
        return [Issue('$', 'expected an object')]
    if type(data.get('version')) is not int or data['version'] != 1:
        error('version', 'expected format version 1')
    bones = data.get('bones')
    if not isinstance(bones, list) or not bones:
        error('bones', 'expected a non-empty array')
        bones = []
    by_name: dict[str, tuple[int, dict]] = {}
    parents: dict[str, str | None] = {}
    limits: dict[str, tuple[float, float]] = {}
    for i, bone in enumerate(bones):
        path = f'bones[{i}]'
        if not isinstance(bone, dict):
            error(path, 'expected an object')
            continue
        name = bone.get('name')
        if not name_ok(name):
            error(path + '.name', 'expected a non-empty name')
            continue
        if name in by_name:
            error(path + '.name', f'duplicate bone {name!r}')
            continue
        by_name[name] = (i, bone)
        parent = bone.get('parent')
        if 'parent' not in bone or (parent is not None and not name_ok(parent)):
            error(path + '.parent', 'expected a bone name or null')
        else:
            parents[name] = parent
        length = bone.get('length')
        if not finite_number(length) or length < 0:
            error(path + '.length', 'expected a finite non-negative length')
        if 'rotation_limits' in bone:
            lim = bone['rotation_limits']
            if not (isinstance(lim, list) and len(lim) == 2 and all(finite_number(x) for x in lim) and lim[0] <= lim[1]):
                error(path + '.rotation_limits', 'expected ordered finite [min, max] in degrees')
            else:
                limits[name] = (lim[0], lim[1])
    for name, parent in parents.items():
        if parent is not None and parent not in by_name:
            error(f'bones[{by_name[name][0]}].parent', f'unknown bone {parent!r}')
    if by_name and not any(p is None for p in parents.values()):
        error('bones', 'expected at least one root bone')
    # Iterative parent-chain traversal handles deeply nested rigs without recursion.
    done: set[str] = set()
    for name in parents:
        chain: list[str] = []
        positions: dict[str, int] = {}
        current: str | None = name
        while current is not None and current in parents and current not in done:
            if current in positions:
                cycle = chain[positions[current]:] + [current]
                error(f'bones[{by_name[current][0]}].parent', 'cycle: ' + ' -> '.join(cycle))
                break
            positions[current] = len(chain)
            chain.append(current)
            current = parents[current]
        done.update(chain)

    clips = data.get('clips', [])
    if not isinstance(clips, list):
        error('clips', 'expected an array')
        return issues
    seen_clips: set[str] = set()
    for ci, clip in enumerate(clips):
        cp = f'clips[{ci}]'
        if not isinstance(clip, dict):
            error(cp, 'expected an object')
            continue
        clip_name = clip.get('name')
        if not name_ok(clip_name):
            error(cp + '.name', 'expected a non-empty name')
        elif clip_name in seen_clips:
            error(cp + '.name', f'duplicate clip {clip_name!r}')
        else:
            seen_clips.add(clip_name)
        duration = clip.get('duration')
        duration_ok = finite_number(duration) and duration > 0
        if not duration_ok:
            error(cp + '.duration', 'expected a finite positive duration in seconds')
        tracks = clip.get('tracks')
        if not isinstance(tracks, list) or not tracks:
            error(cp + '.tracks', 'expected a non-empty array')
            continue
        seen_tracks: set[str] = set()
        for ti, track in enumerate(tracks):
            tp = f'{cp}.tracks[{ti}]'
            if not isinstance(track, dict):
                error(tp, 'expected an object')
                continue
            bone = track.get('bone')
            valid_name = name_ok(bone)
            if not valid_name or bone not in by_name:
                error(tp + '.bone', 'expected a reference to an existing bone')
            if valid_name:
                if bone in seen_tracks:
                    error(tp + '.bone', f'duplicate rotation track for {bone!r}')
                seen_tracks.add(bone)
            keys = track.get('keys')
            if not isinstance(keys, list) or not keys:
                error(tp + '.keys', 'expected a non-empty array')
                continue
            previous = None
            for ki, key in enumerate(keys):
                kp = f'{tp}.keys[{ki}]'
                if not isinstance(key, dict):
                    error(kp, 'expected an object')
                    continue
                time = key.get('time')
                if not finite_number(time):
                    error(kp + '.time', 'expected finite seconds')
                else:
                    if time < 0 or (duration_ok and time > duration):
                        error(kp + '.time', 'outside clip duration')
                    if previous is not None and time <= previous:
                        error(kp + '.time', 'times must be strictly increasing')
                    previous = time
                rotation = key.get('rotation')
                if not finite_number(rotation):
                    error(kp + '.rotation', 'expected finite degrees')
                elif valid_name and bone in limits:
                    lo, hi = limits[bone]
                    if not lo <= rotation <= hi:
                        error(kp + '.rotation', f'outside joint limits [{lo}, {hi}]')
    return issues


def _validation_recommendation(issue: Issue) -> str:
    if issue.path == 'version':
        return 'Use the supported JSON format version 1.'
    if issue.path.endswith('.parent') or 'cycle:' in issue.message:
        return 'Check parent names and ensure the hierarchy is acyclic.'
    if issue.path.endswith('.length'):
        return 'Provide a finite, non-negative length in consistent units.'
    if issue.path.endswith('.rotation_limits'):
        return 'Provide two finite rotation limits with minimum less than or equal to maximum.'
    if issue.path.endswith('.position'):
        return 'Provide three finite coordinates in [x, y, z] order.'
    if issue.path.startswith('clips'):
        return 'Correct the referenced clip or keyframe data, then run validation again.'
    if issue.path == 'bones':
        return 'Check that the bone hierarchy contains valid root bones.'
    return 'Correct the data at this path, then run validation again.'


def _symmetry_side(name: str) -> tuple[str, str] | None:
    separated = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', name)
    separated = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', separated)
    tokens = re.findall(r'[A-Za-z0-9]+', separated.lower())
    side_tokens = {'l': 'left', 'left': 'left', 'r': 'right', 'right': 'right'}
    matches = [(index, side_tokens[token]) for index, token in enumerate(tokens) if token in side_tokens]
    if len(matches) != 1:
        return None
    index, side = matches[0]
    if index not in (0, len(tokens) - 1):
        return None
    base = '_'.join(tokens[:index] + tokens[index + 1:])
    if not base:
        return None
    return base, side


def _bone_position(bone: dict) -> tuple[float, float, float] | None:
    position = bone.get('position')
    if not isinstance(position, list) or len(position) != 3:
        return None
    if not all(finite_number(value) for value in position):
        return None
    return position[0], position[1], position[2]


def _validate_analysis_options(
        min_parent_child_ratio: float, max_parent_child_ratio: float,
        max_depth: int, symmetry_tolerance: float,
        position_tolerance: float, symmetry_axis: str) -> None:
    if (not finite_number(min_parent_child_ratio) or min_parent_child_ratio <= 0
            or not finite_number(max_parent_child_ratio)
            or max_parent_child_ratio <= min_parent_child_ratio):
        raise ValueError('parent-child ratio thresholds must be finite, positive, and increasing')
    if type(max_depth) is not int or max_depth < 1:
        raise ValueError('maximum hierarchy depth must be a positive integer')
    if (not finite_number(symmetry_tolerance) or symmetry_tolerance < 0
            or not finite_number(position_tolerance) or position_tolerance < 0):
        raise ValueError('symmetry and position tolerances must be finite and non-negative')
    if symmetry_axis not in ('x', 'y', 'z'):
        raise ValueError('symmetry axis must be x, y, or z')


def analyze(
        data: Any, *, min_parent_child_ratio: float = 0.1,
        max_parent_child_ratio: float = 10.0, max_depth: int = 64,
        symmetry_tolerance: float = 0.05, position_tolerance: float = 0.001,
        symmetry_axis: str = 'x') -> AnalysisResult:
    """Analyze v1 rig structure and available optional bone metadata without mutation."""
    _validate_analysis_options(
        min_parent_child_ratio, max_parent_child_ratio, max_depth,
        symmetry_tolerance, position_tolerance, symmetry_axis,
    )

    diagnostics: list[Diagnostic] = []
    for issue in validate(data):
        diagnostics.append(Diagnostic(
            'error', 'validation_error', issue.path, issue.message,
            _validation_recommendation(issue),
        ))

    bones = data.get('bones') if isinstance(data, dict) else None
    if not isinstance(bones, list):
        return AnalysisResult(diagnostics, {
            'bones': 0, 'edges': 0, 'roots': 0, 'max_depth': None,
            'max_children': 0, 'proportion_pairs_analyzed': 0,
            'proportion_pairs_skipped_zero_parent': 0,
            'rotation_limits': 0, 'symmetry_pairs': 0,
        })

    by_name: dict[str, dict] = {}
    index_by_name: dict[str, int] = {}
    positions_by_name: dict[str, tuple[float, float, float]] = {}
    for index, bone in enumerate(bones):
        if not isinstance(bone, dict):
            continue
        name = bone.get('name')
        if not name_ok(name) or name in by_name:
            continue
        by_name[name] = bone
        index_by_name[name] = index
        if 'position' in bone and _bone_position(bone) is None:
            diagnostics.append(Diagnostic(
                'error', 'invalid_position', f'bones[{index}].position',
                'position must contain three finite numeric coordinates',
                'Provide [x, y, z] coordinates as finite numbers, or remove the optional position field.',
            ))
        elif 'position' in bone:
            positions_by_name[name] = _bone_position(bone)

    parents: dict[str, str | None] = {}
    children: dict[str, list[str]] = {name: [] for name in by_name}
    for name, bone in by_name.items():
        parent = bone.get('parent')
        if parent is None:
            parents[name] = None
        elif isinstance(parent, str) and parent in by_name:
            parents[name] = parent
            children[parent].append(name)

    roots = [name for name, parent in parents.items() if parent is None]
    edges = sum(len(child_names) for child_names in children.values())
    max_children_count = max((len(child_names) for child_names in children.values()), default=0)
    for name in roots:
        if not children[name]:
            diagnostics.append(Diagnostic(
                'warning', 'isolated_bone', f'bones[{index_by_name[name]}]',
                f'Root bone {name!r} has no parent and no child bones.',
                'Verify that this standalone root is intentional; attach it only if the rig design requires it.',
            ))

    depths: dict[str, int] = {}
    for name in by_name:
        if name in depths:
            continue
        chain: list[str] = []
        seen: set[str] = set()
        current: str | None = name
        while current is not None and current in by_name and current not in depths:
            if current in seen:
                chain = []
                break
            seen.add(current)
            chain.append(current)
            if current not in parents:
                chain = []
                break
            current = parents[current]
        for node in reversed(chain):
            parent = parents.get(node)
            if parent is None:
                depths[node] = 0
            elif parent in depths:
                depths[node] = depths[parent] + 1
            else:
                break
    maximum_depth = max(depths.values(), default=None)
    if maximum_depth is not None and maximum_depth > max_depth:
        diagnostics.append(Diagnostic(
            'warning', 'hierarchy_depth_exceeded', 'bones',
            f'Hierarchy depth {maximum_depth} exceeds the configured threshold {max_depth}.',
            'Review the depth for unintended nesting; increase --max-depth for a deliberately deep rig.',
        ))
    diagnostics.append(Diagnostic(
        'info', 'hierarchy_summary', 'bones',
        f'{len(bones)} bone entries, {edges} parent links, {len(roots)} root bones, '
        f'maximum depth {maximum_depth if maximum_depth is not None else "unavailable"}, '
        f'maximum children per bone {max_children_count}.',
        'Use these structural metrics as descriptive data; multiple roots and deep rigs can be intentional.',
    ))

    ratio_pairs_analyzed = 0
    ratio_pairs_skipped = 0
    for name, parent_name in parents.items():
        if parent_name is None:
            continue
        child_bone = by_name[name]
        parent_bone = by_name[parent_name]
        child_length = child_bone.get('length')
        parent_length = parent_bone.get('length')
        child_index = index_by_name[name]
        if (not finite_number(child_length) or child_length < 0
                or not finite_number(parent_length) or parent_length < 0):
            continue
        if parent_length == 0:
            ratio_pairs_skipped += 1
            continue
        ratio_pairs_analyzed += 1
        ratio = child_length / parent_length
        if ratio < min_parent_child_ratio or ratio > max_parent_child_ratio:
            diagnostics.append(Diagnostic(
                'warning', 'proportion_outlier', f'bones[{child_index}].length',
                f'Child-to-parent length ratio {ratio:.6g} is outside the configured range '
                f'[{min_parent_child_ratio:.6g}, {max_parent_child_ratio:.6g}].',
                'Check the relative lengths or adjust --min-parent-child-ratio and '
                '--max-parent-child-ratio for this non-human or stylized rig.',
            ))

    symmetry_groups: dict[str, dict[str, list[str]]] = {}
    for name in by_name:
        side_name = _symmetry_side(name)
        if side_name is None:
            continue
        base, side = side_name
        symmetry_groups.setdefault(base, {'left': [], 'right': []})[side].append(name)

    symmetry_pairs = 0
    axis_index = {'x': 0, 'y': 1, 'z': 2}[symmetry_axis]
    rotation_limits_count = 0
    for bone in by_name.values():
        limits = bone.get('rotation_limits')
        if (isinstance(limits, list) and len(limits) == 2
                and all(finite_number(value) for value in limits) and limits[0] <= limits[1]):
            rotation_limits_count += 1
            if limits[1] - limits[0] > 360:
                name = bone['name']
                diagnostics.append(Diagnostic(
                    'warning', 'wide_rotation_limits', f'bones[{index_by_name[name]}].rotation_limits',
                    f'Rotation range spans {limits[1] - limits[0]:.6g} degrees.',
                    'Review whether such a wide range is intentional; this is only a rig-parameter warning '
                    'and does not assess mesh deformation.',
                ))

    for base, sides in symmetry_groups.items():
        left_names, right_names = sides['left'], sides['right']
        if len(left_names) > 1 or len(right_names) > 1:
            diagnostics.append(Diagnostic(
                'warning', 'ambiguous_symmetry_pair', 'bones',
                f'Bone names for symmetry group {base!r} do not identify a unique left/right pair.',
                'Use one consistent side marker per bone or review the names manually.',
            ))
            continue
        if not left_names or not right_names:
            name = (left_names or right_names)[0]
            index = index_by_name[name]
            side = 'right' if left_names else 'left'
            diagnostics.append(Diagnostic(
                'warning', 'missing_symmetry_pair', f'bones[{index}].name',
                f'No {side}-side counterpart was found for bone {name!r}.',
                'If this structure is intended to be mirrored, add the counterpart; otherwise document the intentional asymmetry.',
            ))
            continue
        left_name, right_name = left_names[0], right_names[0]
        left_bone, right_bone = by_name[left_name], by_name[right_name]
        symmetry_pairs += 1
        left_index = index_by_name[left_name]
        diagnostics.append(Diagnostic(
            'info', 'symmetry_pair', f'bones[{left_index}]',
            f'Identified {left_name!r} and {right_name!r} as a left/right pair using side-name tokens.',
            'Pairing is based on names; verify that both bones represent corresponding rig elements.',
        ))

        left_length, right_length = left_bone.get('length'), right_bone.get('length')
        if (finite_number(left_length) and left_length >= 0
                and finite_number(right_length) and right_length >= 0):
            denominator = max(abs(left_length), abs(right_length))
            difference = abs(left_length - right_length) / denominator if denominator else 0.0
            if difference > symmetry_tolerance:
                diagnostics.append(Diagnostic(
                    'warning', 'asymmetric_length', f'bones[{left_index}].length',
                    f'Paired bone lengths differ by {difference:.2%}, above the configured '
                    f'{symmetry_tolerance:.2%} tolerance.',
                    'Review the paired lengths or adjust --symmetry-tolerance if the difference is intentional.',
                ))

        left_position, right_position = positions_by_name.get(left_name), positions_by_name.get(right_name)
        if left_position is not None and right_position is not None:
            mirrored = list(right_position)
            mirrored[axis_index] *= -1
            distance = max(abs(left_position[i] - mirrored[i]) for i in range(3))
            if distance > position_tolerance:
                diagnostics.append(Diagnostic(
                    'warning', 'asymmetric_position', f'bones[{left_index}].position',
                    f'Mirrored positions differ by up to {distance:.6g} on the {symmetry_axis.upper()} axis '
                    f'(tolerance {position_tolerance:.6g}).',
                    'Check the coordinate origin, mirror axis, or adjust --position-tolerance.',
                ))
        elif (left_name in positions_by_name) != (right_name in positions_by_name):
            diagnostics.append(Diagnostic(
                'info', 'incomplete_position_data', f'bones[{left_index}].position',
                'Position symmetry could not be checked because only one bone has valid position data.',
                'Provide positions for both paired bones if position symmetry should be analyzed.',
            ))

        def valid_limits(bone: dict) -> list[float] | None:
            limits = bone.get('rotation_limits')
            if (isinstance(limits, list) and len(limits) == 2
                    and all(finite_number(value) for value in limits) and limits[0] <= limits[1]):
                return limits
            return None

        left_limits, right_limits = valid_limits(left_bone), valid_limits(right_bone)
        if left_limits is not None and right_limits is not None:
            expected_left = [-right_limits[1], -right_limits[0]]
            limit_delta = max(abs(left_limits[i] - expected_left[i]) for i in range(2))
            scale = max(1.0, *(abs(value) for value in left_limits + expected_left))
            if limit_delta > symmetry_tolerance * scale:
                diagnostics.append(Diagnostic(
                    'warning', 'asymmetric_rotation_limits', f'bones[{left_index}].rotation_limits',
                    f'Paired rotation limits differ from mirrored limits by up to {limit_delta:.6g} degrees.',
                    'Check the local joint-axis conventions before changing limits; mirrored local axes may not be identical.',
                ))

    if by_name:
        diagnostics.append(Diagnostic(
            'info', 'joint_parameter_summary', 'bones',
            f'Rotation limits are present on {rotation_limits_count} of {len(by_name)} named bones.',
            'Joint analysis is limited to format-v1 rotation limits; it does not inspect meshes or assert deformation.',
        ))

    summary: dict[str, int | float | None] = {
        'bones': len(bones),
        'edges': edges,
        'roots': len(roots),
        'max_depth': maximum_depth,
        'max_children': max_children_count,
        'proportion_pairs_analyzed': ratio_pairs_analyzed,
        'proportion_pairs_skipped_zero_parent': ratio_pairs_skipped,
        'rotation_limits': rotation_limits_count,
        'symmetry_pairs': symmetry_pairs,
    }
    return AnalysisResult(diagnostics, summary)


def _safe_to_rename_bones(data: dict) -> bool:
    bones = data.get('bones')
    if not isinstance(bones, list):
        return False
    names = [bone.get('name') for bone in bones if isinstance(bone, dict)]
    if len(names) != len(bones) or any(not name_ok(name) for name in names):
        return False
    if len(set(names)) != len(names):
        return False
    existing = set(names)
    for bone in bones:
        if 'parent' not in bone:
            return False
        parent = bone.get('parent')
        if parent is not None and (not name_ok(parent) or parent not in existing):
            return False
    clips = data.get('clips', [])
    if not isinstance(clips, list):
        return False
    for clip in clips:
        if not isinstance(clip, dict) or not isinstance(clip.get('tracks'), list):
            return False
        for track in clip['tracks']:
            if not isinstance(track, dict):
                return False
            bone_name = track.get('bone')
            if not name_ok(bone_name) or bone_name not in existing:
                return False
    return True


def fix_data(data: Any) -> FixResult:
    """Return a safe v1 fix candidate without mutating input."""
    initial_issues = validate(data)
    if not initial_issues:
        return FixResult(copy.deepcopy(data), [], [], False)
    if not isinstance(data, dict) or type(data.get('version')) is not int or data.get('version') != 1:
        return FixResult(copy.deepcopy(data), [], initial_issues, False)

    fixed = copy.deepcopy(data)
    fixes: list[FixRecord] = []
    manual_issues: list[Issue] = []
    bones = fixed.get('bones')
    clips = fixed.get('clips', [])

    if isinstance(bones, list) and _safe_to_rename_bones(fixed):
        original_names = [bone['name'] for bone in bones]
        normalized_names = [name.strip() for name in original_names]
        if len(set(normalized_names)) == len(normalized_names):
            rename = dict(zip(original_names, normalized_names))
            for index, (bone, old_name, new_name) in enumerate(zip(bones, original_names, normalized_names)):
                if old_name != new_name:
                    bone['name'] = new_name
                    fixes.append(FixRecord(f'bones[{index}].name', 'trim_name', old_name, new_name, 'planned'))
            for index, bone in enumerate(bones):
                parent = bone.get('parent')
                if parent is not None and rename[parent] != parent:
                    bone['parent'] = rename[parent]
                    fixes.append(FixRecord(
                        f'bones[{index}].parent', 'update_bone_reference', parent, rename[parent], 'planned'
                    ))
            for clip_index, clip in enumerate(clips):
                for track_index, track in enumerate(clip['tracks']):
                    name = track['bone']
                    if rename[name] != name:
                        track['bone'] = rename[name]
                        fixes.append(FixRecord(
                            f'clips[{clip_index}].tracks[{track_index}].bone',
                            'update_bone_reference', name, rename[name], 'planned'
                        ))
        else:
            normalized_counts = Counter(normalized_names)
            for index, (old_name, new_name) in enumerate(zip(original_names, normalized_names)):
                if old_name != new_name and normalized_counts[new_name] > 1:
                    manual_issues.append(Issue(
                        f'bones[{index}].name',
                        f'normalization would create duplicate bone {new_name!r}'
                    ))

    if isinstance(bones, list):
        for index, bone in enumerate(bones):
            if not isinstance(bone, dict):
                continue
            limits = bone.get('rotation_limits')
            if (isinstance(limits, list) and len(limits) == 2
                    and all(finite_number(value) for value in limits) and limits[0] > limits[1]):
                before = limits.copy()
                bone['rotation_limits'] = [limits[1], limits[0]]
                fixes.append(FixRecord(
                    f'bones[{index}].rotation_limits', 'order_rotation_limits',
                    before, bone['rotation_limits'].copy(), 'planned'
                ))

    if isinstance(clips, list):
        clip_names = [
            clip.get('name') for clip in clips
            if isinstance(clip, dict) and name_ok(clip.get('name'))
        ]
        normalized_clip_names = [name.strip() for name in clip_names]
        clip_names_safe = (
            len(clip_names) == len(clips)
            and len(set(clip_names)) == len(clip_names)
            and len(set(normalized_clip_names)) == len(normalized_clip_names)
        )
        if not clip_names_safe:
            normalized_counts = Counter(normalized_clip_names)
            for index, clip in enumerate(clips):
                if not isinstance(clip, dict):
                    continue
                name = clip.get('name')
                if (name_ok(name) and name != name.strip()
                        and normalized_counts.get(name.strip(), 0) > 1):
                    manual_issues.append(Issue(
                        f'clips[{index}].name',
                        f'normalization would create duplicate clip {name.strip()!r}'
                    ))
        for clip_index, clip in enumerate(clips):
            if not isinstance(clip, dict):
                continue
            name = clip.get('name')
            if clip_names_safe and name_ok(name) and name != name.strip():
                clip['name'] = name.strip()
                fixes.append(FixRecord(
                    f'clips[{clip_index}].name', 'trim_name', name, clip['name'], 'planned'
                ))
            tracks = clip.get('tracks')
            if not isinstance(tracks, list):
                continue
            for track_index, track in enumerate(tracks):
                if not isinstance(track, dict):
                    continue
                keys = track.get('keys')
                if not isinstance(keys, list) or not all(isinstance(key, dict) for key in keys):
                    continue
                times = [key.get('time') for key in keys]
                if not all(finite_number(time) for time in times) or len(set(times)) != len(times):
                    continue
                ordered = sorted(keys, key=lambda key: key['time'])
                if ordered != keys:
                    fixes.append(FixRecord(
                        f'clips[{clip_index}].tracks[{track_index}].keys',
                        'sort_keys_by_time', [key.get('time') for key in keys],
                        [key.get('time') for key in ordered], 'planned'
                    ))
                    track['keys'] = ordered

    issues = validate(fixed) + manual_issues
    if issues:
        fixes = [
            FixRecord(record.path, record.action, record.before, record.after, 'not_applied')
            for record in fixes
        ]
        fixes.extend(FixRecord(issue.path, 'manual_review', None, None, 'manual') for issue in issues)
        return FixResult(copy.deepcopy(data), fixes, issues, False)
    return FixResult(fixed, fixes, [], bool(fixes))


def _create_backup(path: Path, contents: bytes, mode: int) -> Path:
    backup = path.with_name(path.name + '.bak')
    suffix = 1
    while True:
        try:
            with backup.open('xb') as stream:
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(backup, mode)
            return backup
        except FileExistsError:
            backup = path.with_name(path.name + f'.bak.{suffix}')
            suffix += 1
        except OSError:
            try:
                backup.unlink()
            except FileNotFoundError:
                pass
            raise


def _read_stable_file(path: Path) -> tuple[bytes, FileSnapshot]:
    with path.open('rb') as stream:
        before = FileSnapshot.from_stat(os.fstat(stream.fileno()))
        contents = stream.read()
        after = FileSnapshot.from_stat(os.fstat(stream.fileno()))
    try:
        current_path = FileSnapshot.from_stat(path.stat())
    except OSError as exc:
        raise ConcurrentFileChangeError('input file changed while being read') from exc
    if before != after or after != current_path or after.size != len(contents):
        raise ConcurrentFileChangeError('input file changed while being read')
    return contents, after


def _assert_file_version(
        path: Path, expected: FileSnapshot, contents: bytes, *, identity_only: bool = False) -> None:
    try:
        current, current_snapshot = _read_stable_file(path)
    except OSError as exc:
        raise OSError('input file changed during repair; refusing to overwrite it') from exc
    same_version = (
        (current_snapshot.device, current_snapshot.inode) == (expected.device, expected.inode)
        if identity_only else current_snapshot == expected
    )
    if not same_version or current != contents:
        raise ConcurrentFileChangeError('input file changed during repair; refusing to overwrite it')


def _assert_file_contents(path: Path, contents: bytes) -> None:
    current, _ = _read_stable_file(path)
    if current != contents:
        raise OSError('file contents do not match expected bytes')


def _atomic_replace(
        path: Path, contents: bytes, mode: int, *,
        expected: FileSnapshot | None = None, expected_contents: bytes | None = None,
        identity_only: bool = False) -> FileSnapshot:
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
                mode='wb', prefix=f'.{path.name}.', suffix='.tmp',
                dir=path.parent, delete=False) as stream:
            temporary_path = stream.name
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary_path, mode)
        staged_snapshot = FileSnapshot.from_stat(os.stat(temporary_path))
        if expected is not None:
            assert expected_contents is not None
            _assert_file_version(
                path, expected, expected_contents, identity_only=identity_only
            )
        os.replace(temporary_path, path)
        temporary_path = None
        return staged_snapshot
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass


def _json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')


def _persist_fix(
        path: Path, original: bytes, original_snapshot: FileSnapshot,
        result: FixResult) -> Path | None:
    if not result.changed:
        return None
    mode = original_snapshot.mode
    candidate = _json_bytes(result.data)
    _assert_file_version(path, original_snapshot, original)
    backup = _create_backup(path, original, mode)
    try:
        _assert_file_version(path, original_snapshot, original)
    except OSError as exc:
        raise FixWriteError('input file changed during backup; refusing to overwrite it', backup)
    installed_snapshot: FileSnapshot | None = None
    try:
        installed_snapshot = _atomic_replace(
            path, candidate, mode,
            expected=original_snapshot, expected_contents=original,
        )
        persisted_bytes, _ = _read_stable_file(path)
        _assert_file_version(path, installed_snapshot, candidate, identity_only=True)
        persisted = json.loads(persisted_bytes.decode('utf-8'))
        issues = validate(persisted)
        if issues:
            raise ValueError('final validation failed: ' + '; '.join(
                f'{issue.path}: {issue.message}' for issue in issues
            ))
        _assert_file_version(path, installed_snapshot, candidate, identity_only=True)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        if installed_snapshot is None:
            try:
                _assert_file_version(path, original_snapshot, original)
            except OSError as conflict:
                raise FixWriteError(
                    f'{exc}; refusing recovery because the input changed: {conflict}', backup
                ) from exc
            raise FixWriteError(str(exc), backup) from exc
        try:
            _assert_file_version(path, installed_snapshot, candidate, identity_only=True)
            _atomic_replace(
                path, original, mode,
                expected=installed_snapshot, expected_contents=candidate, identity_only=True,
            )
            _assert_file_contents(path, original)
        except ConcurrentFileChangeError as conflict:
            raise FixWriteError(
                f'{exc}; refusing rollback to preserve concurrent file change: {conflict}', backup
            ) from exc
        except OSError as restore_error:
            raise FixWriteError(f'{exc}; failed to restore original: {restore_error}', backup) from exc
        raise FixWriteError(str(exc), backup) from exc
    return backup


def _report_payload(
        issues: list[Issue], fixes: list[FixRecord], *, fixed: bool = False,
        backup: str | None = None, dry_run: bool = False) -> dict:
    return {
        'valid': not issues,
        'issues': [vars(issue) for issue in issues],
        'fixed': fixed,
        'backup': backup,
        'dry_run': dry_run,
        'fixes': [vars(record) for record in fixes],
    }


def _print_fix_report(
        issues: list[Issue], fixes: list[FixRecord], *, fixed: bool = False,
        backup: str | None = None, dry_run: bool = False, as_json: bool = False) -> None:
    payload = _report_payload(issues, fixes, fixed=fixed, backup=backup, dry_run=dry_run)
    if as_json:
        print(json.dumps(payload, ensure_ascii=True))
        return
    if fixed:
        print(f'FIXED: {len([record for record in fixes if record.status == "applied"])} change(s)')
    elif dry_run and not issues:
        print(f'DRY RUN: {len([record for record in fixes if record.status == "preview"])} change(s) would be applied')
    elif not issues:
        print('PASS: no changes needed')
    else:
        print(f'FAIL: {len(issues)} unresolved issue(s); original file was not changed')
    if backup:
        print(f'Backup: {backup}')
    for record in fixes:
        if record.status == 'manual':
            continue
        print(f'{record.path}: {record.action} ({record.status})')
    if issues:
        for issue in issues:
            print(f'{issue.path}: {issue.message}')


def _analysis_payload(result: AnalysisResult) -> dict:
    return {
        'summary': result.summary,
        'errors': [vars(item) for item in result.diagnostics if item.severity == 'error'],
        'warnings': [vars(item) for item in result.diagnostics if item.severity == 'warning'],
        'info': [vars(item) for item in result.diagnostics if item.severity == 'info'],
    }


def _print_analysis(result: AnalysisResult, *, as_json: bool = False) -> None:
    payload = _analysis_payload(result)
    if as_json:
        print(json.dumps(payload, ensure_ascii=True))
        return
    summary = result.summary
    print(
        'ANALYSIS: '
        f"{summary['bones']} bones, {summary['edges']} parent links, "
        f"{summary['roots']} roots, maximum depth {summary['max_depth']}, "
        f"{summary['symmetry_pairs']} symmetry pairs"
    )
    for severity in ('error', 'warning', 'info'):
        key = 'info' if severity == 'info' else f'{severity}s'
        items = payload[key]
        heading = {'error': 'ERRORS', 'warning': 'WARNINGS', 'info': 'INFO'}[severity]
        print(f'{heading} ({len(items)})')
        for item in items:
            print(f"{item['path']} [{item['code']}]: {item['reason']}")
            print(f"  Recommendation: {item['recommendation']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path, help='rig JSON file')
    parser.add_argument('--json', action='store_true', help='machine-readable report')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--fix', action='store_true', help='safely fix supported issues in place')
    modes.add_argument('--analyze', action='store_true', help='diagnose hierarchy, proportions, symmetry, and joints')
    parser.add_argument('--dry-run', action='store_true', help='preview fixes without writing files (requires --fix)')
    parser.add_argument('--min-parent-child-ratio', type=float, default=0.1)
    parser.add_argument('--max-parent-child-ratio', type=float, default=10.0)
    parser.add_argument('--max-depth', type=int, default=64)
    parser.add_argument('--symmetry-tolerance', type=float, default=0.05)
    parser.add_argument('--position-tolerance', type=float, default=0.001)
    parser.add_argument('--symmetry-axis', choices=('x', 'y', 'z'), default='x')
    args = parser.parse_args(argv)
    if args.dry_run and not args.fix:
        parser.error('--dry-run requires --fix')
    if args.analyze:
        try:
            _validate_analysis_options(
                args.min_parent_child_ratio, args.max_parent_child_ratio,
                args.max_depth, args.symmetry_tolerance,
                args.position_tolerance, args.symmetry_axis,
            )
        except ValueError as exc:
            parser.error(str(exc))
    try:
        original, original_snapshot = _read_stable_file(args.file)
        data = json.loads(original.decode('utf-8'))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        if args.analyze:
            result = AnalysisResult(
                [Diagnostic(
                    'error', 'input_error', '$', f'cannot read JSON: {exc}',
                    'Check the file path, permissions, encoding, and JSON syntax.',
                )],
                {'bones': 0, 'edges': 0, 'roots': 0, 'max_depth': None,
                 'max_children': 0, 'proportion_pairs_analyzed': 0,
                 'proportion_pairs_skipped_zero_parent': 0,
                 'rotation_limits': 0, 'symmetry_pairs': 0},
            )
            _print_analysis(result, as_json=args.json)
            return 2
        issues = [Issue('$', f'cannot read JSON: {exc}')]
        code = 2
    else:
        if args.analyze:
            result = analyze(
                data, min_parent_child_ratio=args.min_parent_child_ratio,
                max_parent_child_ratio=args.max_parent_child_ratio, max_depth=args.max_depth,
                symmetry_tolerance=args.symmetry_tolerance,
                position_tolerance=args.position_tolerance, symmetry_axis=args.symmetry_axis,
            )
            _print_analysis(result, as_json=args.json)
            return 1 if any(item.severity == 'error' for item in result.diagnostics) else 0
        if args.fix:
            result = fix_data(data)
            if result.issues or not result.changed:
                if args.dry_run and result.changed:
                    result.fixes = [
                        FixRecord(record.path, record.action, record.before, record.after, 'preview')
                        for record in result.fixes
                    ]
                _print_fix_report(
                    result.issues, result.fixes, dry_run=args.dry_run, as_json=args.json
                )
                return 1 if result.issues else 0
            if args.dry_run:
                fixes = [
                    FixRecord(record.path, record.action, record.before, record.after, 'preview')
                    for record in result.fixes
                ]
                _print_fix_report([], fixes, dry_run=True, as_json=args.json)
                return 0
            try:
                backup = _persist_fix(args.file, original, original_snapshot, result)
            except (OSError, UnicodeError, ValueError, RecursionError, FixWriteError) as exc:
                issues = [Issue('$', f'cannot safely write fixed JSON: {exc}')]
                failed_fixes = [
                    FixRecord(record.path, record.action, record.before, record.after, 'not_applied')
                    for record in result.fixes
                ]
                backup = str(exc.backup) if isinstance(exc, FixWriteError) and exc.backup else None
                _print_fix_report(issues, failed_fixes, backup=backup, as_json=args.json)
                return 2
            fixes = [
                FixRecord(record.path, record.action, record.before, record.after, 'applied')
                for record in result.fixes
            ]
            _print_fix_report([], fixes, fixed=True, backup=str(backup), as_json=args.json)
            return 0
        issues = validate(data)
        code = 1 if issues else 0
    if args.fix and args.json:
        _print_fix_report(issues, [], dry_run=args.dry_run, as_json=True)
    elif args.fix:
        _print_fix_report(issues, [], dry_run=args.dry_run)
    elif args.json:
        print(json.dumps({'valid': not issues, 'issues': [vars(i) for i in issues]}, ensure_ascii=True))
    elif issues:
        for issue in issues:
            print(f'{issue.path}: {issue.message}')
        print(f'FAIL: {len(issues)} issue(s)')
    else:
        print('PASS: rig and animation data are valid')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
