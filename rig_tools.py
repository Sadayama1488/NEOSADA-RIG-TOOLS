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
import statistics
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
    comparison: dict[str, Any] | None = None


@dataclass
class RetargetResult:
    data: dict[str, Any] | None
    diagnostics: list[Diagnostic]
    summary: dict[str, Any]


@dataclass
class R7AdapterResult:
    data: dict[str, Any] | None
    diagnostics: list[Diagnostic]
    summary: dict[str, Any]


@dataclass
class R7CompatibilityResult:
    compatible: bool
    diagnostics: list[Diagnostic]
    summary: dict[str, Any]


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
    if issue.path.endswith('.rotation') and 'outside joint limits' in issue.message:
        return 'Adjust the key rotation or review its bone limits; the diagnostic does not change animation data.'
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


def _vector3(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    if not all(finite_number(component) for component in value):
        return None
    return value[0], value[1], value[2]


def _coordinate_distance(first: tuple[float, float, float], second: tuple[float, float, float]) -> float:
    return math.sqrt(sum((first[index] - second[index]) ** 2 for index in range(3)))


def _loop_angle_distance(first: float, last: float) -> float:
    return abs((first - last + 180.0) % 360.0 - 180.0)


def analyze_animation(
        data: Any, *, max_angular_step_degrees: float = 120.0,
        max_angular_speed_degrees_per_second: float = 720.0,
        max_coordinate_step: float | None = None, jump_ratio: float = 10.0,
        min_key_interval_seconds: float = 0.0001,
        max_key_interval_seconds: float = 1.0,
        loop_angle_tolerance_degrees: float = 1.0,
        loop_position_tolerance: float = 0.001) -> list[Diagnostic]:
    """Diagnose animation timing, sampled steps, joint limits, and loop candidates."""
    diagnostics: list[Diagnostic] = []
    clips = data.get('clips', []) if isinstance(data, dict) else []
    if not isinstance(clips, list):
        return diagnostics

    for clip_index, clip in enumerate(clips):
        if not isinstance(clip, dict):
            continue
        duration = clip.get('duration')
        duration_ok = finite_number(duration) and duration > 0
        tracks = clip.get('tracks')
        if not isinstance(tracks, list):
            continue
        loop_declared = clip.get('loop') is True
        loop_eligible = bool(tracks) and duration_ok
        track_records: list[tuple[int, list[dict], bool]] = []

        for track_index, track in enumerate(tracks):
            if not isinstance(track, dict):
                loop_eligible = False
                continue
            keys = track.get('keys')
            if not isinstance(keys, list) or not keys or not all(isinstance(key, dict) for key in keys):
                loop_eligible = False
                continue
            track_path = f'clips[{clip_index}].tracks[{track_index}]'
            valid_keys = [key for key in keys if finite_number(key.get('time'))]
            times = [key['time'] for key in valid_keys]
            strictly_ordered = (
                len(valid_keys) == len(keys)
                and all(times[index] < times[index + 1] for index in range(len(times) - 1))
            )
            if not strictly_ordered:
                loop_eligible = False
                track_records.append((track_index, keys, False))
                continue

            positions: dict[int, tuple[float, float, float]] = {}
            for key_index, key in enumerate(keys):
                if 'position' in key:
                    position = _vector3(key['position'])
                    if position is None:
                        diagnostics.append(Diagnostic(
                            'error', 'invalid_animation_position',
                            f'{track_path}.keys[{key_index}].position',
                            'Animated position must contain three finite numeric coordinates.',
                            'Provide [x, y, z] coordinates in consistent units or remove the optional position field.',
                        ))
                        loop_eligible = False
                    else:
                        positions[key_index] = position

            angle_steps: list[float] = []
            coordinate_steps: list[float] = []
            track_loop_ok = True
            for key_index in range(1, len(keys)):
                previous, current = keys[key_index - 1], keys[key_index]
                interval = current['time'] - previous['time']
                previous_path = f'{track_path}.keys[{key_index - 1}]'
                current_path = f'{track_path}.keys[{key_index}]'
                if interval < min_key_interval_seconds:
                    diagnostics.append(Diagnostic(
                        'warning', 'short_key_interval', f'{current_path}.time',
                        f'Keyframe interval {interval:.6g}s is below the configured minimum '
                        f'{min_key_interval_seconds:.6g}s.',
                        'Review whether the close keyframes are intentional or adjust --min-key-interval.',
                    ))
                if interval > max_key_interval_seconds:
                    diagnostics.append(Diagnostic(
                        'warning', 'long_key_interval', f'{current_path}.time',
                        f'Keyframe interval {interval:.6g}s exceeds the configured maximum '
                        f'{max_key_interval_seconds:.6g}s.',
                        'Add samples if the gap is unintended, or raise --max-key-interval for sparse animation.',
                    ))

                before_rotation, after_rotation = previous.get('rotation'), current.get('rotation')
                if finite_number(before_rotation) and finite_number(after_rotation):
                    angle_step = abs(after_rotation - before_rotation)
                    angle_steps.append(angle_step)
                    angular_speed = angle_step / interval if interval > 0 else math.inf
                    if angle_step > max_angular_step_degrees:
                        diagnostics.append(Diagnostic(
                            'warning', 'angular_step', f'{current_path}.rotation',
                            f'Rotation changes by {angle_step:.6g} degrees between adjacent keys.',
                            'Inspect the neighboring samples and joint limits; adjust --max-angular-step-degrees '
                            'if this motion is intentional.',
                        ))
                    if angular_speed > max_angular_speed_degrees_per_second:
                        diagnostics.append(Diagnostic(
                            'warning', 'angular_speed', f'{current_path}.rotation',
                            f'Sampled angular speed is {angular_speed:.6g} degrees per second.',
                            'Review the timing and interpolation; adjust --max-angular-speed-degrees-per-second '
                            'for intentionally fast motion.',
                        ))
                else:
                    track_loop_ok = False

                if key_index - 1 in positions and key_index in positions:
                    distance = _coordinate_distance(positions[key_index - 1], positions[key_index])
                    coordinate_steps.append(distance)
                    if max_coordinate_step is not None and distance > max_coordinate_step:
                        diagnostics.append(Diagnostic(
                            'warning', 'coordinate_step', f'{current_path}.position',
                            f'Position changes by {distance:.6g} units between adjacent keys.',
                            'Check the sampled coordinates and units, or adjust --max-coordinate-step.',
                        ))

            if len(angle_steps) >= 3:
                median_step = statistics.median(angle_steps)
                for step_index, angle_step in enumerate(angle_steps):
                    if ((median_step > 0 and angle_step > median_step * jump_ratio)
                            or (median_step == 0 and angle_step > 0)):
                        diagnostics.append(Diagnostic(
                            'warning', 'angular_step_outlier',
                            f'{track_path}.keys[{step_index + 1}].rotation',
                            f'Rotation step {angle_step:.6g} degrees is an outlier relative to '
                            f'the track median {median_step:.6g} degrees.',
                            'Review this interval against neighboring samples; adjust --jump-ratio '
                            'for tracks with intentionally uneven motion.',
                        ))
            if len(coordinate_steps) >= 3:
                median_distance = statistics.median(coordinate_steps)
                for step_index, distance in enumerate(coordinate_steps):
                    if ((median_distance > 0 and distance > median_distance * jump_ratio)
                            or (median_distance == 0 and distance > 0)):
                        diagnostics.append(Diagnostic(
                            'warning', 'coordinate_step_outlier',
                            f'{track_path}.keys[{step_index + 1}].position',
                            f'Position step {distance:.6g} units is an outlier relative to '
                            f'the track median {median_distance:.6g} units.',
                            'Review this coordinate transition and units, or adjust --jump-ratio.',
                        ))

            if duration_ok and keys:
                first_time, last_time = keys[0]['time'], keys[-1]['time']
                if first_time > 0 or last_time < duration:
                    diagnostics.append(Diagnostic(
                        'info', 'track_duration_coverage', track_path,
                        f'Track covers {first_time:.6g}s to {last_time:.6g}s of a {duration:.6g}s clip.',
                        'Confirm that the track is intended to hold or be absent outside its sampled interval.',
                    ))
                    if loop_declared:
                        track_loop_ok = False
                        diagnostics.append(Diagnostic(
                            'warning', 'loop_duration_coverage', track_path,
                            'Declared looping track does not include keys at both clip boundaries.',
                            'Add boundary keys or remove the loop declaration if this track should not span the loop.',
                        ))
            if not track_loop_ok:
                loop_eligible = False
            track_records.append((track_index, keys, track_loop_ok))

        if clip.get('loop') is False or not loop_eligible:
            continue
        clip_loop_ok = True
        for track_index, keys, track_loop_ok in track_records:
            if not track_loop_ok or not keys:
                clip_loop_ok = False
                continue
            track_path = f'clips[{clip_index}].tracks[{track_index}]'
            first, last = keys[0], keys[-1]
            if (not finite_number(first.get('time')) or not finite_number(last.get('time'))
                    or first['time'] > 0.001 or abs(last['time'] - duration) > 0.001):
                clip_loop_ok = False
                if loop_declared:
                    diagnostics.append(Diagnostic(
                        'warning', 'loop_boundary_gap', track_path,
                        'Loop endpoints do not coincide with the start and end of the clip.',
                        'Add keys at the clip boundaries or review whether the clip is intended to loop.',
                    ))
                continue
            first_rotation, last_rotation = first.get('rotation'), last.get('rotation')
            if (not finite_number(first_rotation) or not finite_number(last_rotation)
                    or _loop_angle_distance(first_rotation, last_rotation) > loop_angle_tolerance_degrees):
                clip_loop_ok = False
                if loop_declared:
                    diagnostics.append(Diagnostic(
                        'warning', 'loop_rotation_discontinuity',
                        f'{track_path}.keys[{len(keys) - 1}].rotation',
                        'The first and last key rotations do not meet the configured loop tolerance.',
                        'Compare the boundary rotations or increase --loop-angle-tolerance when the step is intended.',
                    ))
            first_position = _vector3(first.get('position')) if 'position' in first else None
            last_position = _vector3(last.get('position')) if 'position' in last else None
            if (first_position is not None and last_position is not None
                    and _coordinate_distance(first_position, last_position) > loop_position_tolerance):
                clip_loop_ok = False
                if loop_declared:
                    diagnostics.append(Diagnostic(
                        'warning', 'loop_position_discontinuity',
                        f'{track_path}.keys[{len(keys) - 1}].position',
                        'The first and last key positions do not meet the configured loop tolerance.',
                        'Compare the boundary positions or increase --loop-position-tolerance when the step is intended.',
                    ))
        if clip_loop_ok:
            code = 'loop_endpoints_match' if loop_declared else 'loop_candidate'
            reason = (
                'Declared loop tracks have matching sampled boundary values.'
                if loop_declared else
                'Clip boundary samples match; this is a loop candidate, not proof of seamless interpolation.'
            )
            diagnostics.append(Diagnostic(
                'info', code, f'clips[{clip_index}]',
                reason,
                'Review interpolation and any unsampled motion at the boundary before treating the clip as seamless.',
            ))
    return diagnostics


def analyze_meshes(
        data: Any, *, weight_tolerance: float = 0.001) -> tuple[list[Diagnostic], dict[str, int]]:
    """Diagnose optional mesh skin bindings and per-vertex weights without mutation."""
    diagnostics: list[Diagnostic] = []
    summary = {
        'meshes': 0, 'vertices': 0, 'skinned_vertices': 0,
        'unbound_vertices': 0, 'weight_influences': 0,
    }
    if not finite_number(weight_tolerance) or weight_tolerance < 0:
        raise ValueError('weight tolerance must be finite and non-negative')

    if not isinstance(data, dict) or 'meshes' not in data:
        diagnostics.append(Diagnostic(
            'info', 'mesh_data_unavailable', 'meshes',
            'No optional mesh data was provided; skin binding and vertex weights were not analyzed.',
            'Provide meshes using the documented v1 extension schema to enable mesh diagnostics.',
        ))
        return diagnostics, summary
    raw_meshes = data['meshes']
    if not isinstance(raw_meshes, list):
        diagnostics.append(Diagnostic(
            'error', 'invalid_mesh_collection', 'meshes',
            'Optional meshes data must be an array.',
            'Provide meshes as an array of mesh objects or omit the optional field.',
        ))
        return diagnostics, summary
    if not raw_meshes:
        diagnostics.append(Diagnostic(
            'info', 'mesh_data_unavailable', 'meshes',
            'The optional meshes array is empty; skin binding and vertex weights were not analyzed.',
            'Add mesh entries if mesh diagnostics are required.',
        ))
        return diagnostics, summary

    raw_bones = data.get('bones', []) if isinstance(data, dict) else []
    rig_bones = {
        bone.get('name') for bone in raw_bones
        if isinstance(raw_bones, list) and isinstance(bone, dict) and name_ok(bone.get('name'))
    } if isinstance(raw_bones, list) else set()
    seen_mesh_names: set[str] = set()

    for mesh_index, mesh in enumerate(raw_meshes):
        mesh_path = f'meshes[{mesh_index}]'
        summary['meshes'] += 1
        if not isinstance(mesh, dict):
            diagnostics.append(Diagnostic(
                'error', 'invalid_mesh', mesh_path,
                'Mesh entry must be an object.',
                'Provide a mesh object with a name, bone bindings, and vertices.',
            ))
            continue
        mesh_name = mesh.get('name')
        if not name_ok(mesh_name):
            diagnostics.append(Diagnostic(
                'error', 'invalid_mesh_name', f'{mesh_path}.name',
                'Mesh name must be a non-empty string.',
                'Provide a unique, non-empty mesh name for actionable diagnostics.',
            ))
        elif mesh_name in seen_mesh_names:
            diagnostics.append(Diagnostic(
                'error', 'duplicate_mesh_name', f'{mesh_path}.name',
                f'Mesh name {mesh_name!r} is duplicated.',
                'Give each mesh a distinct name so report paths can be distinguished.',
            ))
        else:
            seen_mesh_names.add(mesh_name)

        mesh_bones = mesh.get('bones')
        bound_bones: set[str] = set()
        if not isinstance(mesh_bones, list):
            diagnostics.append(Diagnostic(
                'error', 'invalid_mesh_bindings', f'{mesh_path}.bones',
                'Mesh bone bindings must be an array of rig bone names.',
                'Provide a bones array listing each bone bound to this mesh.',
            ))
        else:
            for binding_index, bone_name in enumerate(mesh_bones):
                binding_path = f'{mesh_path}.bones[{binding_index}]'
                if not name_ok(bone_name):
                    diagnostics.append(Diagnostic(
                        'error', 'invalid_mesh_binding', binding_path,
                        'Mesh bone binding must be a non-empty bone name.',
                        'Use the exact name of a bone in the rig.',
                    ))
                    continue
                if bone_name in bound_bones:
                    diagnostics.append(Diagnostic(
                        'error', 'duplicate_mesh_binding', binding_path,
                        f'Bone {bone_name!r} is bound more than once to this mesh.',
                        'Keep each bound bone once in the mesh bones array.',
                    ))
                    continue
                bound_bones.add(bone_name)
                if bone_name not in rig_bones:
                    diagnostics.append(Diagnostic(
                        'error', 'missing_bound_bone', binding_path,
                        f'Bound bone {bone_name!r} does not exist in the rig.',
                        'Correct the binding name or add the intended bone to the rig.',
                    ))

        vertices = mesh.get('vertices')
        if not isinstance(vertices, list):
            diagnostics.append(Diagnostic(
                'error', 'invalid_mesh_vertices', f'{mesh_path}.vertices',
                'Mesh vertices must be an array.',
                'Provide vertex objects with optional positions and weight influences.',
            ))
            continue

        used_bones: set[str] = set()
        for vertex_index, vertex in enumerate(vertices):
            vertex_path = f'{mesh_path}.vertices[{vertex_index}]'
            summary['vertices'] += 1
            if not isinstance(vertex, dict):
                diagnostics.append(Diagnostic(
                    'error', 'invalid_vertex', vertex_path,
                    'Vertex entry must be an object.',
                    'Provide a vertex object with a weights array.',
                ))
                continue
            if 'position' in vertex and _vector3(vertex['position']) is None:
                diagnostics.append(Diagnostic(
                    'error', 'invalid_vertex_position', f'{vertex_path}.position',
                    'Vertex position must contain three finite numeric coordinates.',
                    'Provide [x, y, z] coordinates in consistent mesh units or omit the optional position.',
                ))
            influences = vertex.get('weights')
            if not isinstance(influences, list):
                diagnostics.append(Diagnostic(
                    'warning', 'unbound_vertex', f'{vertex_path}.weights',
                    'Vertex has no weights array and is not bound to any bone.',
                    'Assign intentional skin influences; this may affect skinning, but no visual deformation was assessed.',
                ))
                summary['unbound_vertices'] += 1
                continue
            if not influences:
                diagnostics.append(Diagnostic(
                    'warning', 'unbound_vertex', f'{vertex_path}.weights',
                    'Vertex has an empty weights array and is not bound to any bone.',
                    'Assign intentional skin influences; this may affect skinning, but no visual deformation was assessed.',
                ))
                summary['unbound_vertices'] += 1
                continue

            seen_influences: set[str] = set()
            values: list[float] = []
            invalid_influence = False
            for influence_index, influence in enumerate(influences):
                influence_path = f'{vertex_path}.weights[{influence_index}]'
                if not isinstance(influence, dict):
                    diagnostics.append(Diagnostic(
                        'error', 'invalid_weight_influence', influence_path,
                        'Weight influence must be an object with bone and weight fields.',
                        'Use {"bone": "<rig bone name>", "weight": <finite non-negative number>}.',
                    ))
                    invalid_influence = True
                    continue
                bone_name, weight = influence.get('bone'), influence.get('weight')
                if not name_ok(bone_name):
                    diagnostics.append(Diagnostic(
                        'error', 'invalid_weight_bone', f'{influence_path}.bone',
                        'Weight influence must name a rig bone.',
                        'Provide the exact name of an existing rig bone.',
                    ))
                    invalid_influence = True
                else:
                    if bone_name in seen_influences:
                        diagnostics.append(Diagnostic(
                            'error', 'duplicate_vertex_influence', f'{influence_path}.bone',
                            f'Vertex has more than one influence for bone {bone_name!r}.',
                            'Combine the values into one influence for this bone.',
                        ))
                        invalid_influence = True
                    seen_influences.add(bone_name)
                    used_bones.add(bone_name)
                    if bone_name not in rig_bones:
                        diagnostics.append(Diagnostic(
                            'error', 'missing_weight_bone', f'{influence_path}.bone',
                            f'Weight references bone {bone_name!r}, which is absent from the rig.',
                            'Correct the influence or add the intended bone to the rig.',
                        ))
                        invalid_influence = True
                    if bone_name not in bound_bones:
                        diagnostics.append(Diagnostic(
                            'error', 'weight_bone_not_bound', f'{influence_path}.bone',
                            f'Bone {bone_name!r} has a vertex weight but is not listed in the mesh bindings.',
                            'Add the existing rig bone to meshes[].bones or remove the unintended influence.',
                        ))
                        invalid_influence = True
                if not finite_number(weight) or weight < 0:
                    diagnostics.append(Diagnostic(
                        'error', 'invalid_vertex_weight', f'{influence_path}.weight',
                        'Vertex weight must be a finite, non-negative number.',
                        'Replace invalid values with intentional finite non-negative weights.',
                    ))
                    invalid_influence = True
                else:
                    values.append(weight)
                summary['weight_influences'] += 1

            if invalid_influence:
                continue
            total_weight = sum(values)
            if not math.isfinite(total_weight):
                diagnostics.append(Diagnostic(
                    'error', 'invalid_weight_sum', f'{vertex_path}.weights',
                    'The sum of vertex weights is not finite.',
                    'Use finite weights whose sum can be represented as a finite number.',
                ))
                continue
            if total_weight <= 0:
                diagnostics.append(Diagnostic(
                    'warning', 'unbound_vertex', f'{vertex_path}.weights',
                    'Vertex influences sum to zero, so the vertex has no effective bone binding.',
                    'Assign positive intentional weights; no visual deformation was assessed.',
                ))
                summary['unbound_vertices'] += 1
                continue
            summary['skinned_vertices'] += 1
            if abs(total_weight - 1.0) > weight_tolerance:
                diagnostics.append(Diagnostic(
                    'warning', 'unnormalized_vertex_weights', f'{vertex_path}.weights',
                    f'Vertex weights sum to {total_weight:.6g}, outside the normalization tolerance '
                    f'{weight_tolerance:.6g}.',
                    'Review normalization for the target pipeline; weights were not modified and no visual defect was confirmed.',
                ))

        if isinstance(mesh_bones, list):
            for binding_index, bone_name in enumerate(mesh_bones):
                if name_ok(bone_name) and bone_name in rig_bones and bone_name not in used_bones:
                    diagnostics.append(Diagnostic(
                        'info', 'unused_mesh_binding', f'{mesh_path}.bones[{binding_index}]',
                        f'Bound bone {bone_name!r} is not referenced by any listed vertex weight.',
                        'Confirm that the unused binding is intentional for the mesh.',
                    ))
    return diagnostics, summary


def _validate_analysis_options(
        min_parent_child_ratio: float, max_parent_child_ratio: float,
        max_depth: int, symmetry_tolerance: float,
        position_tolerance: float, symmetry_axis: str,
        max_angular_step_degrees: float = 120.0,
        max_angular_speed_degrees_per_second: float = 720.0,
        max_coordinate_step: float | None = None, jump_ratio: float = 10.0,
        min_key_interval_seconds: float = 0.0001,
        max_key_interval_seconds: float = 1.0,
        loop_angle_tolerance_degrees: float = 1.0,
        loop_position_tolerance: float = 0.001,
        weight_tolerance: float = 0.001) -> None:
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
    if (not finite_number(max_angular_step_degrees) or max_angular_step_degrees < 0
            or not finite_number(max_angular_speed_degrees_per_second)
            or max_angular_speed_degrees_per_second < 0):
        raise ValueError('angular step and speed thresholds must be finite and non-negative')
    if (max_coordinate_step is not None
            and (not finite_number(max_coordinate_step) or max_coordinate_step < 0)):
        raise ValueError('maximum coordinate step must be finite and non-negative')
    if not finite_number(jump_ratio) or jump_ratio <= 1:
        raise ValueError('jump ratio must be finite and greater than 1')
    if (not finite_number(min_key_interval_seconds) or min_key_interval_seconds < 0
            or not finite_number(max_key_interval_seconds)
            or max_key_interval_seconds <= min_key_interval_seconds):
        raise ValueError('key interval thresholds must be finite, non-negative, and increasing')
    if (not finite_number(loop_angle_tolerance_degrees) or loop_angle_tolerance_degrees < 0
            or not finite_number(loop_position_tolerance) or loop_position_tolerance < 0):
        raise ValueError('loop tolerances must be finite and non-negative')
    if not finite_number(weight_tolerance) or weight_tolerance < 0:
        raise ValueError('weight tolerance must be finite and non-negative')


def analyze(
        data: Any, *, min_parent_child_ratio: float = 0.1,
        max_parent_child_ratio: float = 10.0, max_depth: int = 64,
        symmetry_tolerance: float = 0.05, position_tolerance: float = 0.001,
        symmetry_axis: str = 'x', max_angular_step_degrees: float = 120.0,
        max_angular_speed_degrees_per_second: float = 720.0,
        max_coordinate_step: float | None = None, jump_ratio: float = 10.0,
        min_key_interval_seconds: float = 0.0001,
        max_key_interval_seconds: float = 1.0,
        loop_angle_tolerance_degrees: float = 1.0,
        loop_position_tolerance: float = 0.001,
        weight_tolerance: float = 0.001) -> AnalysisResult:
    """Analyze v1 rig structure and available optional bone metadata without mutation."""
    _validate_analysis_options(
        min_parent_child_ratio, max_parent_child_ratio, max_depth,
        symmetry_tolerance, position_tolerance, symmetry_axis,
        max_angular_step_degrees, max_angular_speed_degrees_per_second,
        max_coordinate_step, jump_ratio, min_key_interval_seconds,
        max_key_interval_seconds, loop_angle_tolerance_degrees,
        loop_position_tolerance, weight_tolerance,
    )

    diagnostics: list[Diagnostic] = []
    for issue in validate(data):
        diagnostics.append(Diagnostic(
            'error', 'validation_error', issue.path, issue.message,
            _validation_recommendation(issue),
        ))
    diagnostics.extend(analyze_animation(
        data,
        max_angular_step_degrees=max_angular_step_degrees,
        max_angular_speed_degrees_per_second=max_angular_speed_degrees_per_second,
        max_coordinate_step=max_coordinate_step, jump_ratio=jump_ratio,
        min_key_interval_seconds=min_key_interval_seconds,
        max_key_interval_seconds=max_key_interval_seconds,
        loop_angle_tolerance_degrees=loop_angle_tolerance_degrees,
        loop_position_tolerance=loop_position_tolerance,
    ))
    mesh_diagnostics, mesh_summary = analyze_meshes(data, weight_tolerance=weight_tolerance)
    diagnostics.extend(mesh_diagnostics)

    clips_data = data.get('clips', []) if isinstance(data, dict) else []
    clips_count = len(clips_data) if isinstance(clips_data, list) else 0
    animation_tracks = sum(
        len(clip.get('tracks', []))
        for clip in clips_data if isinstance(clip, dict) and isinstance(clip.get('tracks', []), list)
    ) if isinstance(clips_data, list) else 0
    animation_keys = sum(
        len(track.get('keys', []))
        for clip in clips_data if isinstance(clip, dict) and isinstance(clip.get('tracks', []), list)
        for track in clip.get('tracks', [])
        if isinstance(track, dict) and isinstance(track.get('keys', []), list)
    ) if isinstance(clips_data, list) else 0

    bones = data.get('bones') if isinstance(data, dict) else None
    if not isinstance(bones, list):
        return AnalysisResult(diagnostics, {
            'bones': 0, 'edges': 0, 'roots': 0, 'max_depth': None,
            'max_children': 0, 'proportion_pairs_analyzed': 0,
            'proportion_pairs_skipped_zero_parent': 0,
            'rotation_limits': 0, 'symmetry_pairs': 0,
            'clips': clips_count, 'animation_tracks': animation_tracks,
            'keyframes': animation_keys,
            **mesh_summary,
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
        'clips': clips_count,
        'animation_tracks': animation_tracks,
        'keyframes': animation_keys,
        **mesh_summary,
    }
    return AnalysisResult(diagnostics, summary)


_ANALYSIS_DEFAULTS: dict[str, Any] = {
    'min_parent_child_ratio': 0.1,
    'max_parent_child_ratio': 10.0,
    'max_depth': 64,
    'symmetry_tolerance': 0.05,
    'position_tolerance': 0.001,
    'symmetry_axis': 'x',
    'max_angular_step_degrees': 120.0,
    'max_angular_speed_degrees_per_second': 720.0,
    'max_coordinate_step': None,
    'jump_ratio': 10.0,
    'min_key_interval_seconds': 0.0001,
    'max_key_interval_seconds': 1.0,
    'loop_angle_tolerance_degrees': 1.0,
    'loop_position_tolerance': 0.001,
    'weight_tolerance': 0.001,
}


def load_profile(path: str | Path) -> dict[str, Any]:
    """Load and validate a JSON analysis profile containing optional thresholds."""
    try:
        profile = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError(f'cannot read analysis profile: {exc}') from exc
    if not isinstance(profile, dict):
        raise ValueError('analysis profile must be a JSON object')
    if set(profile) - {'name', 'thresholds'}:
        raise ValueError('analysis profile accepts only name and thresholds fields')
    if 'name' in profile and not name_ok(profile['name']):
        raise ValueError('analysis profile name must be a non-empty string')
    thresholds = profile.get('thresholds', {})
    if not isinstance(thresholds, dict):
        raise ValueError('analysis profile thresholds must be an object')
    unknown = set(thresholds) - set(_ANALYSIS_DEFAULTS)
    if unknown:
        raise ValueError(f'unknown analysis profile threshold(s): {", ".join(sorted(unknown))}')
    options = {**_ANALYSIS_DEFAULTS, **thresholds}
    try:
        _validate_analysis_options(**options)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'invalid analysis profile thresholds: {exc}') from exc
    return options


def compare_rigs(
        source: Any, target: Any,
        bone_mapping: dict[str, str] | None = None) -> AnalysisResult:
    """Compare v1 skeleton topology and sampled source animation against a target rig."""
    diagnostics: list[Diagnostic] = []

    def report(severity: str, code: str, path: str, reason: str, recommendation: str) -> None:
        diagnostics.append(Diagnostic(severity, code, path, reason, recommendation))

    def collect(data: Any, side: str) -> tuple[dict[str, dict], dict[str, str | None]]:
        bones = data.get('bones') if isinstance(data, dict) else None
        by_name: dict[str, dict] = {}
        parents: dict[str, str | None] = {}
        if isinstance(bones, list):
            entries: dict[str, list[dict]] = {}
            for bone in bones:
                if isinstance(bone, dict) and name_ok(bone.get('name')):
                    entries.setdefault(bone['name'], []).append(bone)
            for name, named_bones in entries.items():
                if len(named_bones) != 1:
                    report(
                        'error', 'comparison_ambiguous_bone_name', f'{side}.bones',
                        f'Bone name {name!r} occurs more than once and cannot be mapped unambiguously.',
                        'Make bone names unique before comparing skeletons.',
                    )
                    continue
                bone = named_bones[0]
                by_name[name] = bone
                parent = bone.get('parent')
                parents[name] = parent if isinstance(parent, str) else None
        else:
            report(
                'error', 'comparison_invalid_bones', f'{side}.bones',
                'Rig does not provide a bones array for comparison.',
                'Provide a format-v1 rig with a bones array.',
            )
        return by_name, parents

    source_bones, source_parents = collect(source, 'source')
    target_bones, target_parents = collect(target, 'target')
    for side, rig, code in (
            ('source', source, 'comparison_source_invalid'),
            ('target', target, 'comparison_target_invalid')):
        for issue in validate(rig):
            report(
                'error', code, f'{side}.{issue.path}',
                issue.message,
                f'Correct the {side} rig validation error before checking transfer compatibility.',
            )

    automatic = bone_mapping is None
    mapping: dict[str, str] = {}
    if bone_mapping is None:
        mapping = {
            name: name for name in sorted(source_bones.keys() & target_bones.keys())
        }
    elif not isinstance(bone_mapping, dict):
        report(
            'error', 'invalid_bone_mapping', 'comparison.bone_mapping',
            'Explicit bone mapping must be a JSON object from source names to target names.',
            'Provide a one-to-one object such as {"source_arm": "target_arm"}.',
        )
    else:
        used_targets: set[str] = set()
        for source_name, target_name in bone_mapping.items():
            path = f'comparison.bone_mapping.{source_name}'
            if not name_ok(source_name) or source_name not in source_bones:
                report(
                    'error', 'unknown_source_mapping_bone', path,
                    f'Source mapping key {source_name!r} is not a named source bone.',
                    'Map only existing source bone names.',
                )
                continue
            if not name_ok(target_name) or target_name not in target_bones:
                report(
                    'error', 'unknown_target_mapping_bone', path,
                    f'Target mapping value {target_name!r} is not a named target bone.',
                    'Map to an existing target bone name.',
                )
                continue
            if target_name in used_targets:
                report(
                    'error', 'non_unique_bone_mapping', path,
                    f'Multiple source bones map to target bone {target_name!r}.',
                    'Use a one-to-one mapping so transfer destinations are unambiguous.',
                )
                continue
            used_targets.add(target_name)
            mapping[source_name] = target_name

    for source_name in sorted(source_bones.keys() - mapping.keys()):
        report(
            'warning', 'unmapped_source_bone', f'source.bones.{source_name}',
            f'Source bone {source_name!r} has no target mapping.',
            'Add an explicit mapping if animations using this bone should transfer.',
        )
    mapped_target_names = set(mapping.values())
    for target_name in sorted(target_bones.keys() - mapped_target_names):
        report(
            'info', 'unmapped_target_bone', f'target.bones.{target_name}',
            f'Target bone {target_name!r} is not a destination for any source bone.',
            'Map it only if it represents a source bone needed by the animation transfer.',
        )

    for source_name, target_name in sorted(mapping.items()):
        source_parent = source_parents.get(source_name)
        target_parent = target_parents.get(target_name)
        if source_parent is None:
            if target_parent is not None:
                report(
                    'warning', 'root_topology_mismatch', f'target.bones.{target_name}.parent',
                    f'Source root {source_name!r} maps to target bone {target_name!r}, which has a parent.',
                    'Review the mapping and hierarchy; root structure differs and may affect transfer.',
                )
        elif source_parent not in mapping:
            report(
                'warning', 'unmapped_source_parent', f'source.bones.{source_name}.parent',
                f'Parent {source_parent!r} of mapped source bone {source_name!r} has no mapping.',
                'Map the parent if matching hierarchy is required for transfer.',
            )
        elif mapping[source_parent] != target_parent:
            report(
                'warning', 'hierarchy_mapping_mismatch', f'target.bones.{target_name}.parent',
                f'Mapped source parent {mapping[source_parent]!r} does not match target parent '
                f'{target_parent!r}.',
                'Review the bone map or target hierarchy before transferring animation.',
            )

    clips = source.get('clips', []) if isinstance(source, dict) else []
    checked_tracks = 0
    if isinstance(clips, list):
        for clip_index, clip in enumerate(clips):
            if not isinstance(clip, dict) or not isinstance(clip.get('tracks'), list):
                continue
            for track_index, track in enumerate(clip['tracks']):
                if not isinstance(track, dict):
                    continue
                source_name = track.get('bone')
                path = f'source.clips[{clip_index}].tracks[{track_index}].bone'
                if not name_ok(source_name) or source_name not in mapping:
                    report(
                        'error', 'animation_track_unmapped', path,
                        f'Animation track bone {source_name!r} has no target bone mapping.',
                        'Add a valid one-to-one bone mapping before transferring this track.',
                    )
                    continue
                checked_tracks += 1
                target_name = mapping[source_name]
                limits = target_bones[target_name].get('rotation_limits')
                keys = track.get('keys')
                if not isinstance(limits, list) or len(limits) != 2 or not all(
                        finite_number(value) for value in limits):
                    if isinstance(keys, list) and keys:
                        report(
                            'info', 'target_joint_limits_unavailable', f'target.bones.{target_name}.rotation_limits',
                            f'Target bone {target_name!r} has no usable rotation limits; sampled track range was not checked.',
                            'Add target rotation limits if range compatibility should be assessed.',
                        )
                    continue
                for key_index, key in enumerate(keys if isinstance(keys, list) else []):
                    if not isinstance(key, dict) or not finite_number(key.get('rotation')):
                        continue
                    rotation = key['rotation']
                    if rotation < limits[0] or rotation > limits[1]:
                        report(
                            'warning', 'target_joint_limit_exceeded',
                            f'source.clips[{clip_index}].tracks[{track_index}].keys[{key_index}].rotation',
                            f'Sampled rotation {rotation:g} degrees is outside target bone {target_name!r} '
                            f'limits [{limits[0]:g}, {limits[1]:g}].',
                            'Review the target joint range or retargeting convention; no animation was changed.',
                        )

    diagnostics.append(Diagnostic(
        'info', 'rig_comparison_summary', 'comparison',
        f'Mapped {len(mapping)} of {len(source_bones)} source bones to {len(target_bones)} target bones; '
        f'checked {checked_tracks} mapped animation tracks.',
        'Treat topology and sampled-range findings as compatibility guidance, not proof of identical motion.',
    ))
    return AnalysisResult(diagnostics, {
        'source_bones': len(source_bones),
        'target_bones': len(target_bones),
        'mapped_bones': len(mapping),
        'checked_animation_tracks': checked_tracks,
    }, {
        'automatic_exact_name_mapping': automatic,
        'bone_mapping': mapping,
        'unmapped_source_bones': sorted(source_bones.keys() - mapping.keys()),
        'unmapped_target_bones': sorted(target_bones.keys() - mapped_target_names),
    })


def retarget_animation(
        source: Any, target: Any, bone_mapping: dict[str, str] | None = None,
        *, axis_tolerance_degrees: float = 1.0) -> RetargetResult:
    """Build a retargeted v1 target document without modifying either input.

    Rotations are scalar local channels. Optional ``rest_rotation`` and
    ``rotation_axis`` bone metadata enable rest-offset and axis-sign handling.
    Local key positions are scaled by mapped bone-length ratios when a clip
    explicitly declares ``position_space: "local"`` and both local rest
    positions are supplied.
    """
    diagnostics: list[Diagnostic] = []
    summary: dict[str, Any] = {
        'source_bones': 0, 'target_bones': 0, 'mapped_bones': 0,
        'clips': 0, 'tracks': 0, 'keys': 0, 'scaled_position_keys': 0,
        'automatic_name_mapping': bone_mapping is None,
        'bone_mapping': {},
        'unmapped_source_bones': [],
        'unmapped_target_bones': [],
    }

    def report(severity: str, code: str, path: str, reason: str, recommendation: str) -> None:
        diagnostics.append(Diagnostic(severity, code, path, reason, recommendation))

    if (not finite_number(axis_tolerance_degrees)
            or axis_tolerance_degrees < 0 or axis_tolerance_degrees >= 90):
        raise ValueError('axis tolerance must be finite and in the range [0, 90) degrees')

    for side, rig in (('source', source), ('target', target)):
        for issue in validate(rig):
            report(
                'error', f'invalid_{side}_rig', f'{side}.{issue.path}',
                issue.message, f'Correct the {side} rig validation error before retargeting.',
            )
    if any(item.severity == 'error' for item in diagnostics):
        return RetargetResult(None, diagnostics, summary)

    source_bones = {bone['name']: bone for bone in source['bones']}
    target_bones = {bone['name']: bone for bone in target['bones']}
    summary['source_bones'] = len(source_bones)
    summary['target_bones'] = len(target_bones)
    if bone_mapping is None:
        mapping = {
            name: name for name in sorted(source_bones.keys() & target_bones.keys())
        }
    elif not isinstance(bone_mapping, dict):
        mapping = {}
        report(
            'error', 'invalid_bone_mapping', 'bone_mapping',
            'Bone map must be an object from source bone names to target bone names.',
            'Provide a one-to-one JSON object such as {"source_arm": "target_arm"}.',
        )
    else:
        mapping = {}
        used_targets: set[str] = set()
        for source_name, target_name in bone_mapping.items():
            path = f'bone_mapping.{source_name}'
            if not name_ok(source_name) or source_name not in source_bones:
                report(
                    'error', 'unknown_source_mapping_bone', path,
                    f'Source mapping key {source_name!r} is not a source bone.',
                    'Map only existing source bone names.',
                )
                continue
            if not name_ok(target_name) or target_name not in target_bones:
                report(
                    'error', 'unknown_target_mapping_bone', path,
                    f'Target mapping value {target_name!r} is not a target bone.',
                    'Map to an existing target bone name.',
                )
                continue
            if target_name in used_targets:
                report(
                    'error', 'non_unique_bone_mapping', path,
                    f'Multiple source bones map to target bone {target_name!r}.',
                    'Use a one-to-one map to keep track destinations unambiguous.',
                )
                continue
            mapping[source_name] = target_name
            used_targets.add(target_name)
    summary['mapped_bones'] = len(mapping)
    summary['bone_mapping'] = dict(sorted(mapping.items()))
    summary['unmapped_source_bones'] = sorted(source_bones.keys() - mapping.keys())
    mapped_target_names = set(mapping.values())
    summary['unmapped_target_bones'] = sorted(target_bones.keys() - mapped_target_names)

    for name in summary['unmapped_source_bones']:
        report(
            'warning', 'unmapped_source_bone', f'source.bones.{name}',
            f'Source bone {name!r} has no target mapping.',
            'Map this bone if any source animation track uses it.',
        )
    for name in summary['unmapped_target_bones']:
        report(
            'info', 'unused_target_bone', f'target.bones.{name}',
            f'Target bone {name!r} has no source bone mapping.',
            'Map it if source animation should drive this target bone.',
        )

    clips = source.get('clips', [])
    retargeted_clips: list[dict[str, Any]] = []
    seen_unmapped_tracks: set[str] = set()
    seen_topology_errors: set[str] = set()
    seen_rest_warnings: set[str] = set()
    seen_axis_warnings: set[str] = set()
    seen_frame_warnings: set[str] = set()
    seen_limit_notices: set[str] = set()

    def normalized_axis(vector: tuple[float, float, float] | None) -> tuple[float, float, float] | None:
        if vector is None:
            return None
        scale = max(abs(value) for value in vector)
        if scale == 0:
            return None
        scaled = tuple(value / scale for value in vector)
        magnitude = math.sqrt(sum(value * value for value in scaled))
        return tuple(value / magnitude for value in scaled)

    for clip_index, source_clip in enumerate(clips):
        output_clip = copy.deepcopy(source_clip)
        output_tracks: list[dict[str, Any]] = []
        position_space = source_clip.get('position_space')
        for track_index, source_track in enumerate(source_clip['tracks']):
            source_name = source_track['bone']
            track_path = f'clips[{clip_index}].tracks[{track_index}]'
            target_name = mapping.get(source_name)
            if target_name is None:
                if source_name not in seen_unmapped_tracks:
                    report(
                        'error', 'unmapped_animated_bone', f'{track_path}.bone',
                        f'Animated source bone {source_name!r} has no target mapping.',
                        'Add a valid mapping for every animated bone; no partial animation will be exported.',
                    )
                    seen_unmapped_tracks.add(source_name)
                continue

            source_bone = source_bones[source_name]
            target_bone = target_bones[target_name]
            source_parent = source_bone.get('parent')
            target_parent = target_bone.get('parent')
            mapped_parent = mapping.get(source_parent) if source_parent is not None else None
            if ((source_parent is None and target_parent is not None)
                    or (source_parent is not None and mapped_parent != target_parent)):
                if source_name not in seen_topology_errors:
                    report(
                        'error', 'incompatible_hierarchy', f'{track_path}.bone',
                        f'Source bone {source_name!r} does not have a mapped parent matching '
                        f'target bone {target_name!r}.',
                        'Map the full animated ancestor chain to matching parent relationships; '
                        'this scalar-channel retargeter cannot recompose changed hierarchies.',
                    )
                    seen_topology_errors.add(source_name)
                continue

            source_rest_present = 'rest_rotation' in source_bone
            target_rest_present = 'rest_rotation' in target_bone
            source_rest = source_bone.get('rest_rotation', 0.0)
            target_rest = target_bone.get('rest_rotation', 0.0)
            if source_rest_present != target_rest_present:
                report(
                    'error', 'incomplete_rest_rotation', f'target.bones.{target_name}.rest_rotation',
                    'Only one mapped bone provides rest_rotation, so a rest-relative offset cannot be computed.',
                    'Provide finite rest_rotation values on both mapped bones or omit both to preserve the scalar channel.',
                )
            elif (source_rest_present and
                  (not finite_number(source_rest) or not finite_number(target_rest))):
                report(
                    'error', 'invalid_rest_rotation', f'target.bones.{target_name}.rest_rotation',
                    'Mapped rest_rotation values must be finite scalar degrees.',
                    'Provide finite rest_rotation values on both bones or omit the field on both.',
                )
            elif not source_rest_present and source_name not in seen_rest_warnings:
                report(
                    'warning', 'rest_rotation_unavailable', f'source.bones.{source_name}.rest_rotation',
                    'No rest_rotation metadata is available; scalar rotations will be copied without rest-pose correction.',
                    'Add rest_rotation to both bones when their rest orientations differ.',
                )
                seen_rest_warnings.add(source_name)

            source_axis_present = 'rotation_axis' in source_bone
            target_axis_present = 'rotation_axis' in target_bone
            axis_sign = 1.0
            if source_axis_present != target_axis_present:
                report(
                    'error', 'incomplete_rotation_axis', f'target.bones.{target_name}.rotation_axis',
                    'Only one mapped bone declares a rotation axis.',
                    'Declare compatible finite rotation_axis vectors on both bones, or omit both.',
                )
            elif source_axis_present:
                source_axis = normalized_axis(_vector3(source_bone['rotation_axis']))
                target_axis = normalized_axis(_vector3(target_bone['rotation_axis']))
                if source_axis is None or target_axis is None:
                    report(
                        'error', 'invalid_rotation_axis', f'target.bones.{target_name}.rotation_axis',
                        'rotation_axis must be a non-zero three-component finite vector.',
                        'Provide a finite, non-zero [x, y, z] axis on both mapped bones.',
                    )
                else:
                    dot = sum(source_axis[index] * target_axis[index] for index in range(3))
                    dot = min(1.0, max(-1.0, dot))
                    axis_angle = math.degrees(math.acos(abs(dot)))
                    if axis_angle > axis_tolerance_degrees:
                        report(
                            'error', 'incompatible_rotation_axis', f'target.bones.{target_name}.rotation_axis',
                            f'Mapped scalar rotation axes differ by {axis_angle:.6g} degrees after sign normalization.',
                            'Use a full orientation-aware retargeter or map bones with parallel local rotation axes.',
                        )
                    elif dot < 0:
                        axis_sign = -1.0
            elif source_name not in seen_axis_warnings:
                report(
                    'warning', 'rotation_axis_unavailable', f'source.bones.{source_name}.rotation_axis',
                    'Rotation axes are unspecified; retargeting assumes both scalar channels use the same local axis.',
                    'Add matching rotation_axis vectors when source and target axis conventions differ.',
                )
                seen_axis_warnings.add(source_name)

            local_positions = [
                (key_index, key) for key_index, key in enumerate(source_track['keys'])
                if 'position' in key
            ]
            scale = 1.0
            source_rest_position: tuple[float, float, float] | None = None
            target_rest_position: tuple[float, float, float] | None = None
            if local_positions:
                if position_space != 'local':
                    report(
                        'error', 'unknown_position_space', f'clips[{clip_index}].position_space',
                        'Position keys can only be adapted when the clip declares position_space as "local".',
                        'Declare local coordinates explicitly; global or unspecified coordinates are not rescaled.',
                    )
                else:
                    source_rest_position = _vector3(source_bone.get('rest_position'))
                    target_rest_position = _vector3(target_bone.get('rest_position'))
                    if source_rest_position is None or target_rest_position is None:
                        report(
                            'error', 'missing_rest_position', f'target.bones.{target_name}.rest_position',
                            'Local position retargeting requires finite rest_position vectors on both bones.',
                            'Provide local rest_position data for both mapped bones.',
                        )
                    source_length, target_length = source_bone.get('length'), target_bone.get('length')
                    if not finite_number(source_length) or source_length <= 0:
                        report(
                            'error', 'invalid_source_bone_length', f'source.bones.{source_name}.length',
                            'A positive source bone length is required to scale local position deltas.',
                            'Provide a positive source bone length or remove animated position keys.',
                        )
                    else:
                        scale = target_length / source_length
                        if not finite_number(scale):
                            report(
                                'error', 'invalid_bone_length_ratio',
                                f'target.bones.{target_name}.length',
                                'Target/source bone length ratio is not finite.',
                                'Use finite lengths with a representable target/source ratio.',
                            )
                    source_frame = source_bone.get('coordinate_frame')
                    target_frame = target_bone.get('coordinate_frame')
                    if source_frame is not None and target_frame is not None:
                        if not name_ok(source_frame) or not name_ok(target_frame) or source_frame != target_frame:
                            report(
                                'error', 'incompatible_coordinate_frame', f'target.bones.{target_name}.coordinate_frame',
                                'Local position coordinate_frame identifiers are invalid or differ.',
                                'Use matching local coordinate frames or pre-convert coordinates before retargeting.',
                            )
                    elif source_name not in seen_frame_warnings:
                        report(
                            'warning', 'coordinate_frame_unverified', f'source.bones.{source_name}.coordinate_frame',
                            'Local coordinate-frame identity is not declared; vector components are assumed aligned.',
                            'Declare matching coordinate_frame identifiers or verify axis alignment externally.',
                        )
                        seen_frame_warnings.add(source_name)

            output_track = copy.deepcopy(source_track)
            output_track['bone'] = target_name
            output_keys: list[dict[str, Any]] = []
            limits = target_bone.get('rotation_limits')
            if not isinstance(limits, list) and target_name not in seen_limit_notices:
                report(
                    'info', 'target_joint_limits_unavailable',
                    f'target.bones.{target_name}.rotation_limits',
                    f'Target bone {target_name!r} has no rotation limits; transferred angles cannot be range-checked.',
                    'Add target rotation_limits if joint-range validation is required.',
                )
                seen_limit_notices.add(target_name)
            for key_index, source_key in enumerate(source_track['keys']):
                output_key = copy.deepcopy(source_key)
                source_rotation = source_key['rotation']
                if source_rest_present and target_rest_present and finite_number(source_rest) and finite_number(target_rest):
                    output_rotation = target_rest + axis_sign * (source_rotation - source_rest)
                else:
                    output_rotation = axis_sign * source_rotation
                if not finite_number(output_rotation):
                    report(
                        'error', 'retargeted_rotation_not_finite',
                        f'{track_path}.keys[{key_index}].rotation',
                        'Applying rest offsets produced a non-finite target rotation.',
                        'Review source/target rest rotations and key values.',
                    )
                else:
                    output_key['rotation'] = output_rotation
                    if (isinstance(limits, list) and len(limits) == 2
                            and (output_rotation < limits[0] or output_rotation > limits[1])):
                        report(
                            'error', 'target_rotation_limit_exceeded',
                            f'{track_path}.keys[{key_index}].rotation',
                            f'Retargeted angle {output_rotation:g} degrees exceeds target bone '
                            f'{target_name!r} limits [{limits[0]:g}, {limits[1]:g}].',
                            'Adjust the source motion or target rig deliberately; automatic clamping is not applied.',
                        )

                if 'position' in source_key:
                    source_position = _vector3(source_key['position'])
                    if source_position is None:
                        report(
                            'error', 'invalid_animation_position',
                            f'{track_path}.keys[{key_index}].position',
                            'Animated position must be a three-component finite vector.',
                            'Provide finite [x, y, z] coordinates or remove the unsupported position field.',
                        )
                    elif (position_space == 'local' and source_rest_position is not None
                            and target_rest_position is not None and finite_number(scale)):
                        retargeted_position = [
                            target_rest_position[index]
                            + (source_position[index] - source_rest_position[index]) * scale
                            for index in range(3)
                        ]
                        if not all(finite_number(value) for value in retargeted_position):
                            report(
                                'error', 'retargeted_position_not_finite',
                                f'{track_path}.keys[{key_index}].position',
                                'Scaling the local position delta produced non-finite coordinates.',
                                'Review bone lengths and rest/key positions.',
                            )
                        else:
                            output_key['position'] = retargeted_position
                            summary['scaled_position_keys'] += 1
                output_keys.append(output_key)
            output_track['keys'] = output_keys
            output_tracks.append(output_track)
            summary['tracks'] += 1
            summary['keys'] += len(output_keys)
        output_clip['tracks'] = output_tracks
        retargeted_clips.append(output_clip)
        summary['clips'] += 1

    if not clips:
        report(
            'error', 'no_source_animation', 'clips',
            'Source rig contains no animation clips to retarget.',
            'Provide at least one source animation clip; no empty export was created.',
        )
    if any(item.severity == 'error' for item in diagnostics):
        return RetargetResult(None, diagnostics, summary)

    output = copy.deepcopy(target)
    output['clips'] = retargeted_clips
    report(
        'info', 'retarget_summary', 'clips',
        f'Retargeted {summary["tracks"]} tracks and {summary["keys"]} keys across '
        f'{summary["clips"]} clips; scaled {summary["scaled_position_keys"]} local position keys.',
        'Review warnings for assumptions about absent rest poses, local axes, or coordinate frames.',
    )
    return RetargetResult(output, diagnostics, summary)


_R7_ADAPTER_KEY = '_r7_adapter'


def _r7_preserved_limit_issue(document: dict, issue: Issue) -> bool:
    """Allow lossless handoff of unchanged native R7 samples, not new violations."""
    match = re.fullmatch(r'clips\[(\d+)\]\.tracks\[(\d+)\]\.keys\[(\d+)\]\.rotation', issue.path)
    if not match or not issue.message.startswith('outside joint limits ['):
        return False
    try:
        c, t, k = map(int, match.groups())
        track = document['clips'][c]['tracks'][t]
        key = track['keys'][k]
        meta = key[_R7_ADAPTER_KEY]
        return (meta.get('key_shape') == 'pair'
                and meta.get('original_pair') == [key['time'], key['rotation']]
                and meta.get('original_bone') == track['bone'])
    except (KeyError, IndexError, TypeError, AttributeError):
        return False


def _r7_conversion_diagnostic(document: dict, issue: Issue, code: str) -> Diagnostic:
    if _r7_preserved_limit_issue(document, issue):
        return Diagnostic('warning', 'r7_native_key_outside_limits', issue.path,
                          issue.message + '; original native key preserved (R7 clamps sampled deltas at runtime).',
                          'Review the raw animation before retargeting; no key or joint limit was changed.')
    return Diagnostic('error', code, issue.path, issue.message,
                      'Correct the input before conversion.')

_R7_PASSTHROUGH_FIELDS = ('meshes', 'drawables', 'slots', 'overlays', 'physics')


def import_r7_rig(r7_rig: Any) -> R7AdapterResult:
    """Convert the documented R7 bone dictionary subset into a format-v1 rig."""
    diagnostics: list[Diagnostic] = []
    summary = {'bones': 0, 'opaque_fields_preserved': 0}

    def report(severity: str, code: str, path: str, reason: str, recommendation: str) -> None:
        diagnostics.append(Diagnostic(severity, code, path, reason, recommendation))

    if not isinstance(r7_rig, dict):
        report(
            'error', 'invalid_r7_rig', '$',
            'R7 rig must be a JSON object.',
            'Provide an R7 rig object whose bones property is a name-to-bone dictionary.',
        )
        return R7AdapterResult(None, diagnostics, summary)
    raw_bones = r7_rig.get('bones')
    if not isinstance(raw_bones, dict):
        report(
            'error', 'invalid_r7_bones', 'bones',
            'R7 bones must be a dictionary keyed by bone name.',
            'Provide bones as a JSON object with one bone object per name.',
        )
        return R7AdapterResult(None, diagnostics, summary)

    source_fields = {
        key: copy.deepcopy(value)
        for key, value in r7_rig.items()
        if key in ('version', 'clips', _R7_ADAPTER_KEY)
    }
    converted: dict[str, Any] = {
        key: copy.deepcopy(value)
        for key, value in r7_rig.items()
        if key not in ('bones', 'version', 'clips', _R7_ADAPTER_KEY)
    }
    converted['version'] = 1
    converted['bones'] = []
    converted[_R7_ADAPTER_KEY] = {
        'format': 'NEOSADA_R7_CLEAN_JSON',
        'source_fields': source_fields,
        'bone_order': list(raw_bones),
    }

    mapped_fields = {'parent', 'length', 'restAngle', 'limits'}
    for bone_name, raw_bone in raw_bones.items():
        path = f'bones.{bone_name}'
        if not name_ok(bone_name):
            report(
                'error', 'invalid_r7_bone_name', 'bones',
                f'R7 bone key {bone_name!r} is not a non-empty name.',
                'Use a unique, non-empty dictionary key for every bone.',
            )
            continue
        if not isinstance(raw_bone, dict):
            report(
                'error', 'invalid_r7_bone', path,
                'R7 bone entry must be an object.',
                'Provide a bone object containing parent and length fields.',
            )
            continue
        bone: dict[str, Any] = {'name': bone_name}
        if 'parent' not in raw_bone:
            report(
                'error', 'missing_r7_parent', f'{path}.parent',
                'R7 bone has no parent field.',
                'Specify a parent bone name or null for a root.',
            )
        else:
            bone['parent'] = copy.deepcopy(raw_bone['parent'])
        if 'length' not in raw_bone or not finite_number(raw_bone.get('length')) or raw_bone['length'] < 0:
            report(
                'error', 'invalid_r7_bone_length', f'{path}.length',
                'R7 bone length must be a finite non-negative number.',
                'Provide a finite non-negative length.',
            )
        else:
            bone['length'] = copy.deepcopy(raw_bone['length'])
        if 'restAngle' in raw_bone:
            if not finite_number(raw_bone['restAngle']):
                report(
                    'error', 'invalid_r7_rest_angle', f'{path}.restAngle',
                    'R7 restAngle must be a finite scalar angle.',
                    'Provide a finite restAngle or omit the optional field.',
                )
            else:
                # R7 keys already represent rest-relative deltas, not absolute angles.
                bone['rest_rotation'] = 0
        if 'limits' in raw_bone:
            limits = raw_bone['limits']
            if not (isinstance(limits, list) and len(limits) == 2
                    and all(finite_number(value) for value in limits)
                    and limits[0] <= limits[1]):
                report(
                    'error', 'invalid_r7_limits', f'{path}.limits',
                    'R7 limits must be ordered finite [min, max] scalar angles.',
                    'Provide a valid two-value limits array or omit it.',
                )
            else:
                bone['rotation_limits'] = copy.deepcopy(limits)

        opaque_fields = {
            key: copy.deepcopy(value)
            for key, value in raw_bone.items()
            if key not in mapped_fields
        }
        v1_bone_fields = {
            'name', 'parent', 'length', 'rest_rotation', 'rotation_limits',
            _R7_ADAPTER_KEY,
        }
        bone.update({
            key: copy.deepcopy(value)
            for key, value in opaque_fields.items()
            if key not in v1_bone_fields
        })
        bone[_R7_ADAPTER_KEY] = {'opaque_fields': opaque_fields}
        if 'restAngle' in raw_bone:
            bone[_R7_ADAPTER_KEY]['rest_angle'] = copy.deepcopy(raw_bone['restAngle'])
        summary['opaque_fields_preserved'] += len(opaque_fields)
        if 'pivot' in opaque_fields:
            report(
                'info', 'r7_pivot_preserved', f'{path}.pivot',
                'R7 pivot was preserved verbatim as opaque metadata; it was not coerced into a v1 3D position.',
                'Interpret pivot units and dimensionality in the consuming engine integration.',
            )
        converted['bones'].append(bone)
        summary['bones'] += 1

    for field in _R7_PASSTHROUGH_FIELDS:
        if field in r7_rig:
            report(
                'info', 'r7_field_preserved', field,
                f'R7 {field} data was copied unchanged; its engine-specific semantics were not interpreted.',
                'Use the engine integration layer to interpret this preserved field.',
            )
    if summary['opaque_fields_preserved']:
        report(
            'info', 'r7_opaque_data_preserved', 'bones',
            f'Preserved {summary["opaque_fields_preserved"]} unconverted bone field(s) in the imported v1 document.',
            'Opaque fields are retained for round-trip export, not validated or executed by this tool.',
        )
    for issue in validate(converted):
        report(
            'error', 'invalid_imported_v1_rig', issue.path,
            issue.message, 'Correct the R7 source data so it can be represented as a valid format-v1 rig.',
        )
    if any(item.severity == 'error' for item in diagnostics):
        return R7AdapterResult(None, diagnostics, summary)
    return R7AdapterResult(converted, diagnostics, summary)


def export_r7_rig(v1_rig: Any) -> R7AdapterResult:
    """Convert a v1 rig to an R7 bone dictionary while retaining opaque fields."""
    diagnostics: list[Diagnostic] = []
    summary = {'bones': 0, 'opaque_fields_preserved': 0}

    def report(severity: str, code: str, path: str, reason: str, recommendation: str) -> None:
        diagnostics.append(Diagnostic(severity, code, path, reason, recommendation))

    issues = validate(v1_rig)
    for issue in issues:
        report('error', 'invalid_v1_rig', issue.path, issue.message,
               'Correct the v1 document before exporting it to R7.')
    if issues:
        return R7AdapterResult(None, diagnostics, summary)

    metadata = v1_rig.get(_R7_ADAPTER_KEY, {})
    source_fields = metadata.get('source_fields', {}) if isinstance(metadata, dict) else {}
    if not isinstance(source_fields, dict):
        source_fields = {}
        report(
            'warning', 'invalid_r7_adapter_metadata', _R7_ADAPTER_KEY,
            'R7 source-field metadata is malformed and cannot be restored.',
            'Restore valid adapter metadata or export the v1 fields available.',
        )
    output: dict[str, Any] = copy.deepcopy(source_fields)
    v1_reserved = {'version', 'bones', 'clips', _R7_ADAPTER_KEY}
    for key, value in v1_rig.items():
        if key not in v1_reserved:
            output[key] = copy.deepcopy(value)
    if isinstance(metadata, dict) and 'source_fields' in metadata:
        if 'version' not in source_fields:
            output.pop('version', None)
    bones: dict[str, Any] = {}
    v1_bone_reserved = {
        'name', 'parent', 'length', 'rest_rotation', 'rotation_limits',
        _R7_ADAPTER_KEY,
    }
    for bone in v1_rig['bones']:
        name = bone['name']
        bone_metadata = bone.get(_R7_ADAPTER_KEY, {})
        opaque_fields = (
            bone_metadata.get('opaque_fields', {})
            if isinstance(bone_metadata, dict) else {}
        )
        if not isinstance(opaque_fields, dict):
            opaque_fields = {}
            report(
                'warning', 'invalid_r7_bone_metadata', f'bones.{name}.{_R7_ADAPTER_KEY}',
                'Opaque R7 bone fields are malformed and cannot be restored.',
                'Restore valid per-bone adapter metadata or supply current v1 extension fields.',
            )
        r7_bone = copy.deepcopy(opaque_fields)
        for key, value in bone.items():
            if key not in v1_bone_reserved:
                r7_bone[key] = copy.deepcopy(value)
        if 'name' in r7_bone:
            r7_bone['name'] = name
        r7_bone['parent'] = copy.deepcopy(bone['parent'])
        r7_bone['length'] = copy.deepcopy(bone['length'])
        if 'rest_rotation' in bone:
            if isinstance(bone_metadata, dict) and 'rest_angle' in bone_metadata:
                if bone['rest_rotation'] != 0:
                    report('error', 'unsupported_r7_absolute_rest_rotation', f'bones.{name}.rest_rotation',
                           'Native R7 rotations are rest-relative deltas.', 'Keep rest_rotation at zero; edit native rest-angle metadata explicitly.')
                r7_bone['restAngle'] = copy.deepcopy(bone_metadata['rest_angle'])
            else:
                r7_bone['restAngle'] = copy.deepcopy(bone['rest_rotation'])
        else:
            r7_bone.pop('restAngle', None)
        if 'rotation_limits' in bone:
            r7_bone['limits'] = copy.deepcopy(bone['rotation_limits'])
        else:
            r7_bone.pop('limits', None)
        bones[name] = r7_bone
        summary['bones'] += 1
        summary['opaque_fields_preserved'] += len(opaque_fields)
    output['bones'] = bones
    for field in _R7_PASSTHROUGH_FIELDS:
        if field in output:
            report(
                'info', 'r7_field_preserved', field,
                f'R7 {field} data is retained without interpreting engine-specific semantics.',
                'Use the engine integration layer to interpret this preserved field.',
            )
    if any(item.severity == 'error' for item in diagnostics):
        return R7AdapterResult(None, diagnostics, summary)
    return R7AdapterResult(output, diagnostics, summary)


def import_r7_animation(
        r7_animation: Any, v1_rig: Any, *, name: str | None = None) -> R7AdapterResult:
    """Convert supported R7 ``duration/loop/bones`` animation data to one v1 clip."""
    diagnostics: list[Diagnostic] = []
    summary = {'tracks': 0, 'keys': 0, 'opaque_fields_preserved': 0}

    def report(severity: str, code: str, path: str, reason: str, recommendation: str) -> None:
        diagnostics.append(Diagnostic(severity, code, path, reason, recommendation))

    if not isinstance(v1_rig, dict) or not isinstance(v1_rig.get('bones'), list):
        report(
            'error', 'invalid_v1_rig_for_animation', 'bones',
            'A converted v1 rig is required to validate R7 animation bone references.',
            'Import a valid R7 rig first and pass its v1 document.',
        )
        return R7AdapterResult(None, diagnostics, summary)
    if not isinstance(r7_animation, dict):
        report(
            'error', 'invalid_r7_animation', '$',
            'R7 animation must be a JSON object.',
            'Provide duration and a bones dictionary containing key arrays.',
        )
        return R7AdapterResult(None, diagnostics, summary)
    duration = r7_animation.get('duration')
    if not finite_number(duration) or duration <= 0:
        report(
            'error', 'invalid_r7_animation_duration', 'duration',
            'R7 animation duration must be a finite positive number.',
            'Provide a positive duration in seconds.',
        )
    animation_name = r7_animation.get('name', name)
    if not name_ok(animation_name):
        report(
            'error', 'missing_r7_animation_name', 'name',
            'A non-empty animation name is required to create a v1 clip.',
            'Supply a name in the R7 object or with the API name argument.',
        )
    if 'loop' in r7_animation and type(r7_animation['loop']) is not bool:
        report(
            'error', 'invalid_r7_animation_loop', 'loop',
            'R7 loop must be a boolean when present.',
            'Use true or false for the optional loop flag.',
        )
    r7_tracks = r7_animation.get('bones')
    if not isinstance(r7_tracks, dict):
        report(
            'error', 'invalid_r7_animation_bones', 'bones',
            'R7 animation bones must be a dictionary keyed by bone name.',
            'Provide each track as an array of key objects or an object containing a keys array.',
        )
        return R7AdapterResult(None, diagnostics, summary)

    rig_names = {
        bone.get('name') for bone in v1_rig['bones']
        if isinstance(bone, dict) and name_ok(bone.get('name'))
    }
    mapped_animation_fields = {'name', 'duration', 'loop', 'bones'}
    opaque_animation_fields = {
        key: copy.deepcopy(value)
        for key, value in r7_animation.items()
        if key not in mapped_animation_fields
    }
    clip: dict[str, Any] = {
        'name': animation_name,
        'duration': copy.deepcopy(duration),
        'tracks': [],
        _R7_ADAPTER_KEY: {'source_fields': opaque_animation_fields},
    }
    if 'loop' in r7_animation and type(r7_animation['loop']) is bool:
        clip['loop'] = r7_animation['loop']
    v1_clip_fields = {'name', 'duration', 'loop', 'tracks', _R7_ADAPTER_KEY}
    clip.update({
        key: copy.deepcopy(value)
        for key, value in opaque_animation_fields.items()
        if key not in v1_clip_fields
    })
    summary['opaque_fields_preserved'] += len(opaque_animation_fields)

    for bone_name, raw_track in r7_tracks.items():
        path = f'bones.{bone_name}'
        if not name_ok(bone_name):
            report(
                'error', 'invalid_r7_animation_bone_name', 'bones',
                f'R7 animation bone key {bone_name!r} is not a non-empty name.',
                'Use the exact non-empty name of a rig bone.',
            )
            continue
        if bone_name not in rig_names:
            report(
                'error', 'unknown_r7_animation_bone', path,
                f'Animation track refers to missing rig bone {bone_name!r}.',
                'Correct the track name or add the intended bone to the R7 rig.',
            )
            continue
        if isinstance(raw_track, list):
            raw_keys = raw_track
            track_shape = 'array'
            opaque_track_fields: dict[str, Any] = {}
        elif isinstance(raw_track, dict) and isinstance(raw_track.get('keys'), list):
            raw_keys = raw_track['keys']
            track_shape = 'object'
            opaque_track_fields = {
                key: copy.deepcopy(value)
                for key, value in raw_track.items() if key != 'keys'
            }
        else:
            report(
                'error', 'invalid_r7_animation_track', path,
                'R7 bone track must be an array of key objects or contain a keys array.',
                'Use the documented R7 keyframe representation.',
            )
            continue
        track: dict[str, Any] = {
            'bone': bone_name,
            'keys': [],
            _R7_ADAPTER_KEY: {
                'track_shape': track_shape,
                'source_fields': opaque_track_fields,
            },
        }
        v1_track_fields = {'bone', 'keys', _R7_ADAPTER_KEY}
        track.update({
            key: copy.deepcopy(value)
            for key, value in opaque_track_fields.items()
            if key not in v1_track_fields
        })
        for key_index, raw_key in enumerate(raw_keys):
            key_path = f'{path}.keys[{key_index}]'
            pair_key = isinstance(raw_key, list) and len(raw_key) == 2
            if pair_key:
                raw_key = {'time': raw_key[0], 'angle': raw_key[1]}
            if not isinstance(raw_key, dict):
                report(
                    'error', 'invalid_r7_animation_key', key_path,
                    'R7 keyframe must be an object or a two-element array.',
                    'Provide finite time and angle values in each key object.',
                )
                continue
            angle_key = 'angle' if 'angle' in raw_key else 'rotation'
            if 'angle' in raw_key and 'rotation' in raw_key:
                report(
                    'error', 'ambiguous_r7_key_angle', key_path,
                    'R7 key contains both angle and rotation channels; the adapter cannot safely choose one.',
                    'Keep exactly one scalar angle channel per key.',
                )
                continue
            time_value, angle_value = raw_key.get('time'), raw_key.get(angle_key)
            if not finite_number(time_value):
                report(
                    'error', 'invalid_r7_key_time', f'{key_path}.time',
                    'R7 key time must be finite.',
                    'Provide a finite key time in seconds.',
                )
            if not finite_number(angle_value):
                report(
                    'error', 'invalid_r7_key_angle', f'{key_path}.{angle_key}',
                    'R7 key angle must be a finite scalar.',
                    'Provide a finite angle in degrees.',
                )
            if not finite_number(time_value) or not finite_number(angle_value):
                continue
            opaque_key_fields = {
                key: copy.deepcopy(value)
                for key, value in raw_key.items()
                if key not in {'time', 'angle', 'rotation'}
            }
            v1_key = {
                'time': copy.deepcopy(time_value),
                'rotation': copy.deepcopy(angle_value),
                _R7_ADAPTER_KEY: {'source_fields': opaque_key_fields, 'key_shape': 'pair' if pair_key else angle_key},
            }
            if pair_key:
                v1_key[_R7_ADAPTER_KEY].update(original_pair=[time_value, angle_value], original_bone=bone_name)
            v1_key.update({
                key: copy.deepcopy(value)
                for key, value in opaque_key_fields.items()
                if key != _R7_ADAPTER_KEY
            })
            summary['opaque_fields_preserved'] += len(opaque_key_fields)
            track['keys'].append(v1_key)
            summary['keys'] += 1
        summary['opaque_fields_preserved'] += len(opaque_track_fields)
        summary['tracks'] += 1
        clip['tracks'].append(track)

    adapter_info = {
        'format': 'NEOSADA_R7_CLEAN_JSON',
        'source_fields': opaque_animation_fields,
    }
    if 'name' not in r7_animation:
        adapter_info['generated_name'] = animation_name
    clip[_R7_ADAPTER_KEY] = adapter_info
    check_document = {
        'version': 1,
        'bones': v1_rig['bones'],
        'clips': [clip],
    }
    for issue in validate(check_document):
        diagnostics.append(_r7_conversion_diagnostic(check_document, issue, 'invalid_imported_v1_animation'))
    for field in ('root_x', 'root_y', 'foot_lock_phases'):
        if field in opaque_animation_fields:
            report(
                'info', 'r7_animation_field_preserved', field,
                f'R7 {field} data was copied unchanged; no timing or coordinate conversion was applied.',
                'Interpret this channel in the consuming engine integration.',
            )
    if any(item.severity == 'error' for item in diagnostics):
        return R7AdapterResult(None, diagnostics, summary)
    return R7AdapterResult(clip, diagnostics, summary)


def export_r7_animation(v1_clip: Any) -> R7AdapterResult:
    """Convert a v1 clip to the supported R7 animation dictionary representation."""
    diagnostics: list[Diagnostic] = []
    summary = {'tracks': 0, 'keys': 0, 'opaque_fields_preserved': 0}

    def report(severity: str, code: str, path: str, reason: str, recommendation: str) -> None:
        diagnostics.append(Diagnostic(severity, code, path, reason, recommendation))

    if not isinstance(v1_clip, dict):
        report('error', 'invalid_v1_clip', '$', 'V1 clip must be an object.',
               'Provide a valid v1 clip.')
        return R7AdapterResult(None, diagnostics, summary)
    if (not name_ok(v1_clip.get('name')) or not finite_number(v1_clip.get('duration'))
            or v1_clip['duration'] <= 0 or not isinstance(v1_clip.get('tracks'), list)):
        report(
            'error', 'invalid_v1_clip', '$',
            'V1 clip requires a non-empty name, positive finite duration, and tracks array.',
            'Correct the clip fields before R7 export.',
        )
        return R7AdapterResult(None, diagnostics, summary)
    if 'loop' in v1_clip and type(v1_clip['loop']) is not bool:
        report(
            'error', 'invalid_v1_loop', 'loop',
            'V1 clip loop metadata must be boolean to export to R7.',
            'Use true or false or remove the optional field.',
        )

    metadata = v1_clip.get(_R7_ADAPTER_KEY, {})
    source_fields = metadata.get('source_fields', {}) if isinstance(metadata, dict) else {}
    if not isinstance(source_fields, dict):
        source_fields = {}
        report(
            'warning', 'invalid_r7_animation_metadata', _R7_ADAPTER_KEY,
            'Opaque source animation fields are malformed and cannot be restored.',
            'Restore valid adapter metadata or export the v1 fields available.',
        )
    output = copy.deepcopy(source_fields)
    mapped_clip_fields = {'name', 'duration', 'loop', 'tracks', _R7_ADAPTER_KEY}
    for key, value in v1_clip.items():
        if key not in mapped_clip_fields:
            output[key] = copy.deepcopy(value)
    if not isinstance(metadata, dict) or metadata.get('generated_name') != v1_clip['name']:
        output['name'] = v1_clip['name']
    output['duration'] = copy.deepcopy(v1_clip['duration'])
    output.pop('loop', None)
    if 'loop' in v1_clip and type(v1_clip['loop']) is bool:
        output['loop'] = v1_clip['loop']

    output_bones: dict[str, Any] = {}
    for track_index, track in enumerate(v1_clip['tracks']):
        path = f'tracks[{track_index}]'
        if not isinstance(track, dict) or not name_ok(track.get('bone')) or not isinstance(track.get('keys'), list):
            report(
                'error', 'invalid_v1_track', path,
                'V1 track requires a non-empty bone name and keys array.',
                'Correct the track before R7 export.',
            )
            continue
        bone_name = track['bone']
        if bone_name in output_bones:
            report(
                'error', 'duplicate_r7_animation_track', path,
                f'Multiple v1 tracks target R7 bone {bone_name!r}.',
                'Combine the tracks before export; R7 bones is keyed by unique bone name.',
            )
            continue
        track_metadata = track.get(_R7_ADAPTER_KEY, {})
        track_fields = (
            track_metadata.get('source_fields', {})
            if isinstance(track_metadata, dict) else {}
        )
        if not isinstance(track_fields, dict):
            track_fields = {}
            report(
                'warning', 'invalid_r7_track_metadata', f'{path}.{_R7_ADAPTER_KEY}',
                'Opaque R7 track fields are malformed and cannot be restored.',
                'Restore valid track metadata or export the v1 fields available.',
            )
        r7_track = copy.deepcopy(track_fields)
        for key, value in track.items():
            if key not in {'bone', 'keys', _R7_ADAPTER_KEY}:
                r7_track[key] = copy.deepcopy(value)
        if 'bone' in r7_track:
            r7_track['bone'] = bone_name
        r7_keys: list[Any] = []
        for key_index, key in enumerate(track['keys']):
            key_path = f'{path}.keys[{key_index}]'
            if (not isinstance(key, dict) or not finite_number(key.get('time'))
                    or not finite_number(key.get('rotation'))):
                report(
                    'error', 'invalid_v1_key', key_path,
                    'V1 key requires finite time and rotation values.',
                    'Correct the key before R7 export.',
                )
                continue
            key_metadata = key.get(_R7_ADAPTER_KEY, {})
            key_fields = (
                key_metadata.get('source_fields', {})
                if isinstance(key_metadata, dict) else {}
            )
            if not isinstance(key_fields, dict):
                key_fields = {}
                report(
                    'warning', 'invalid_r7_key_metadata', f'{key_path}.{_R7_ADAPTER_KEY}',
                    'Opaque R7 key fields are malformed and cannot be restored.',
                    'Restore valid key metadata or export the v1 fields available.',
                )
            r7_key = copy.deepcopy(key_fields)
            for field, value in key.items():
                if field not in {'time', 'rotation', _R7_ADAPTER_KEY}:
                    r7_key[field] = copy.deepcopy(value)
            r7_key['time'] = copy.deepcopy(key['time'])
            r7_key.pop('rotation', None)
            key_shape = key_metadata.get('key_shape') if isinstance(key_metadata, dict) else None
            r7_key['rotation' if key_shape == 'rotation' else 'angle'] = copy.deepcopy(key['rotation'])
            if key_shape == 'pair':
                if set(r7_key) != {'time', 'angle'}:
                    report('error', 'unsupported_r7_pair_fields', key_path, 'Pair key cannot preserve extra fields.', 'Use an object key or remove unsupported fields explicitly.')
                    continue
                r7_keys.append([r7_key['time'], r7_key['angle']])
            else:
                r7_keys.append(r7_key)
            summary['keys'] += 1

        shape = track_metadata.get('track_shape') if isinstance(track_metadata, dict) else None
        if shape == 'array':
            output_bones[bone_name] = r7_keys
        else:
            r7_track['keys'] = r7_keys
            output_bones[bone_name] = r7_track
        summary['tracks'] += 1
        summary['opaque_fields_preserved'] += len(track_fields)
    output['bones'] = output_bones
    for field in ('root_x', 'root_y', 'foot_lock_phases'):
        if field in output:
            report(
                'info', 'r7_animation_field_preserved', field,
                f'R7 {field} data is retained unchanged; it was not retargeted or reinterpreted.',
                'Interpret this channel in the consuming engine integration.',
            )
    if any(item.severity == 'error' for item in diagnostics):
        return R7AdapterResult(None, diagnostics, summary)
    return R7AdapterResult(output, diagnostics, summary)


def import_r7_document(
        r7_rig: Any, r7_animations: Any = None) -> R7AdapterResult:
    """Import an R7 rig and zero or more R7 animations into one v1 document."""
    rig_result = import_r7_rig(r7_rig)
    diagnostics = list(rig_result.diagnostics)
    summary: dict[str, Any] = {
        'bones': rig_result.summary.get('bones', 0),
        'clips': 0, 'tracks': 0, 'keys': 0,
    }
    if rig_result.data is None:
        return R7AdapterResult(None, diagnostics, summary)
    if r7_animations is None:
        animations: list[Any] = []
    elif isinstance(r7_animations, list):
        animations = r7_animations
    elif isinstance(r7_animations, dict):
        animations = [r7_animations]
    else:
        diagnostics.append(Diagnostic(
            'error', 'invalid_r7_animation_collection', 'animations',
            'R7 animations must be an object, an array of animation objects, or omitted.',
            'Provide one animation object or an array of them.',
        ))
        return R7AdapterResult(None, diagnostics, summary)

    converted_clips: list[dict[str, Any]] = []
    for animation_index, animation in enumerate(animations):
        generated_name: str | None = None
        if isinstance(animation, dict) and not name_ok(animation.get('name')):
            generated_name = f'animation_{animation_index + 1}'
            diagnostics.append(Diagnostic(
                'info', 'generated_animation_name', f'animations[{animation_index}].name',
                f'Assigned deterministic clip name {generated_name!r} because the R7 animation has no usable name.',
                'Provide an explicit name if this generated label is not suitable.',
            ))
        result = import_r7_animation(
            animation, rig_result.data, name=generated_name,
        )
        diagnostics.extend(
            Diagnostic(
                item.severity, item.code,
                f'animations[{animation_index}].{item.path}',
                item.reason, item.recommendation,
            )
            for item in result.diagnostics
        )
        if result.data is not None:
            converted_clips.append(result.data)
            summary['clips'] += 1
            summary['tracks'] += result.summary.get('tracks', 0)
            summary['keys'] += result.summary.get('keys', 0)
    converted = copy.deepcopy(rig_result.data)
    converted['clips'] = converted_clips
    for issue in validate(converted):
        # Clip validation already reported native limit warnings during import.
        if not _r7_preserved_limit_issue(converted, issue):
            diagnostics.append(_r7_conversion_diagnostic(converted, issue, 'invalid_imported_r7_document'))
    if any(item.severity == 'error' for item in diagnostics):
        return R7AdapterResult(None, diagnostics, summary)
    return R7AdapterResult(converted, diagnostics, summary)


def export_r7_document(v1_document: Any) -> R7AdapterResult:
    """Export a v1 document as an R7 ``rig`` plus ``animations`` JSON envelope."""
    diagnostics: list[Diagnostic] = []
    if not isinstance(v1_document, dict):
        return R7AdapterResult(None, [
            Diagnostic('error', 'invalid_v1_document', '$',
                       'V1 document must be an object.',
                       'Provide a valid v1 rig document.'),
        ], {'bones': 0, 'clips': 0, 'tracks': 0, 'keys': 0})
    for issue in validate(v1_document):
        diagnostics.append(_r7_conversion_diagnostic(v1_document, issue, 'invalid_v1_document'))
    if any(item.severity == 'error' for item in diagnostics):
        return R7AdapterResult(None, diagnostics, {
            'bones': 0, 'clips': 0, 'tracks': 0, 'keys': 0,
        })

    # Full document was checked above; the rig exporter only needs the rig.
    rig_result = export_r7_rig({k: v for k, v in v1_document.items() if k != 'clips'})
    diagnostics.extend(rig_result.diagnostics)
    animations: list[dict[str, Any]] = []
    summary = {
        'bones': rig_result.summary.get('bones', 0),
        'clips': 0, 'tracks': 0, 'keys': 0,
    }
    for clip_index, clip in enumerate(v1_document.get('clips', [])):
        result = export_r7_animation(clip)
        diagnostics.extend(
            Diagnostic(
                item.severity, item.code, f'clips[{clip_index}].{item.path}',
                item.reason, item.recommendation,
            )
            for item in result.diagnostics
        )
        if result.data is not None:
            animations.append(result.data)
            summary['clips'] += 1
            summary['tracks'] += result.summary.get('tracks', 0)
            summary['keys'] += result.summary.get('keys', 0)
    if any(item.severity == 'error' for item in diagnostics):
        return R7AdapterResult(None, diagnostics, summary)
    return R7AdapterResult(
        {'rig': rig_result.data, 'animations': animations},
        diagnostics, summary,
    )


def diagnose_r7_compatibility(
        r7_rig: Any, r7_animations: Any = None) -> list[Diagnostic]:
    """Return import diagnostics without modifying or exporting any input data."""
    return import_r7_document(r7_rig, r7_animations).diagnostics


def diagnose_r7_transfer(
        source_r7_rig: Any, target_r7_rig: Any, source_r7_animations: Any,
        bone_mapping: dict[str, str] | None = None) -> R7CompatibilityResult:
    """Check R7-to-R7 transfer compatibility without producing an export."""
    source_result = import_r7_document(source_r7_rig, source_r7_animations)
    target_result = import_r7_rig(target_r7_rig)
    diagnostics = source_result.diagnostics + target_result.diagnostics
    summary = {
        'source_bones': source_result.summary.get('bones', 0),
        'target_bones': target_result.summary.get('bones', 0),
        'source_clips': source_result.summary.get('clips', 0),
    }
    if source_result.data is None or target_result.data is None:
        summary['compatible'] = False
        return R7CompatibilityResult(False, diagnostics, summary)
    comparison = compare_rigs(
        source_result.data, target_result.data, bone_mapping,
    )
    diagnostics.extend(comparison.diagnostics)
    summary.update(comparison.summary)
    compatible = not any(item.severity == 'error' for item in diagnostics)
    summary['compatible'] = compatible
    return R7CompatibilityResult(compatible, diagnostics, summary)


def retarget_r7_document(
        source_r7_rig: Any, target_r7_rig: Any, source_r7_animations: Any,
        bone_mapping: dict[str, str] | None = None) -> R7AdapterResult:
    """Retarget R7 animation data through v1 and convert it back to an R7 envelope."""
    source_result = import_r7_document(source_r7_rig, source_r7_animations)
    target_result = import_r7_rig(target_r7_rig)
    diagnostics = source_result.diagnostics + target_result.diagnostics
    summary: dict[str, Any] = {
        'source_bones': source_result.summary.get('bones', 0),
        'target_bones': target_result.summary.get('bones', 0),
        'source_clips': source_result.summary.get('clips', 0),
    }
    if source_result.data is None or target_result.data is None:
        return R7AdapterResult(None, diagnostics, summary)
    retargeted = retarget_animation(
        source_result.data, target_result.data, bone_mapping,
    )
    diagnostics.extend(retargeted.diagnostics)
    summary.update(retargeted.summary)
    if retargeted.data is None:
        return R7AdapterResult(None, diagnostics, summary)
    for clip_index, clip in enumerate(source_result.data.get('clips', [])):
        for field in ('root_x', 'root_y', 'foot_lock_phases'):
            if field in clip:
                diagnostics.append(Diagnostic(
                    'warning', 'r7_channel_preserved_not_retargeted',
                    f'animations[{clip_index}].{field}',
                    f'R7 {field} data was preserved verbatim and was not retargeted.',
                    'Review root-motion and foot-lock channels for the target engine before use.',
                ))
    exported = export_r7_document(retargeted.data)
    diagnostics.extend(exported.diagnostics)
    if exported.data is None:
        return R7AdapterResult(None, diagnostics, summary)
    summary['output_clips'] = exported.summary.get('clips', 0)
    return R7AdapterResult(exported.data, diagnostics, summary)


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
    payload = {
        'summary': result.summary,
        'errors': [vars(item) for item in result.diagnostics if item.severity == 'error'],
        'warnings': [vars(item) for item in result.diagnostics if item.severity == 'warning'],
        'info': [vars(item) for item in result.diagnostics if item.severity == 'info'],
    }
    if result.comparison is not None:
        payload['comparison'] = result.comparison
    return payload


def _write_new_json(path: str | Path, data: dict[str, Any]) -> Path:
    destination = Path(path)
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
                mode='wb', prefix=f'.{destination.name}.', suffix='.tmp',
                dir=destination.parent, delete=False) as stream:
            temporary_path = stream.name
            stream.write(_json_bytes(data))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary_path, destination)
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass
    return destination


def write_retargeted(path: str | Path, result: RetargetResult) -> Path:
    """Create a new JSON export without replacing an existing destination."""
    if result.data is None or any(item.severity == 'error' for item in result.diagnostics):
        raise ValueError('retarget result is not exportable')
    return _write_new_json(path, result.data)


def write_r7_document(path: str | Path, result: R7AdapterResult) -> Path:
    """Create a new R7 JSON document without replacing an existing destination."""
    if result.data is None or any(item.severity == 'error' for item in result.diagnostics):
        raise ValueError('R7 adapter result is not exportable')
    return _write_new_json(path, result.data)


def _adapter_payload(
        result: R7AdapterResult, *, exported_to: str | None = None) -> dict:
    payload: dict[str, Any] = {
        'success': (
            result.data is not None
            and not any(item.severity == 'error' for item in result.diagnostics)
        ),
        'summary': result.summary,
        'errors': [vars(item) for item in result.diagnostics if item.severity == 'error'],
        'warnings': [vars(item) for item in result.diagnostics if item.severity == 'warning'],
        'info': [vars(item) for item in result.diagnostics if item.severity == 'info'],
    }
    if exported_to is not None:
        payload['exported_to'] = exported_to
    return payload


def _print_adapter(
        result: R7AdapterResult, *, as_json: bool = False,
        exported_to: str | None = None) -> None:
    payload = _adapter_payload(result, exported_to=exported_to)
    if as_json:
        print(json.dumps(payload, ensure_ascii=True))
        return
    state = (
        f'EXPORTED: {exported_to}' if exported_to and payload['success']
        else 'ADAPTER: success' if payload['success']
        else 'ADAPTER: blocked'
    )
    print(f'{state} — {result.summary}')
    for severity in ('error', 'warning', 'info'):
        key = 'info' if severity == 'info' else f'{severity}s'
        heading = {'error': 'ERRORS', 'warning': 'WARNINGS', 'info': 'INFO'}[severity]
        items = payload[key]
        print(f'{heading} ({len(items)})')
        for item in items:
            print(f"{item['path']} [{item['code']}]: {item['reason']}")
            print(f"  Recommendation: {item['recommendation']}")


def _retarget_payload(result: RetargetResult, *, exported_to: str | None = None) -> dict:
    payload: dict[str, Any] = {
        'success': (
            result.data is not None
            and not any(item.severity == 'error' for item in result.diagnostics)
        ),
        'summary': result.summary,
        'errors': [vars(item) for item in result.diagnostics if item.severity == 'error'],
        'warnings': [vars(item) for item in result.diagnostics if item.severity == 'warning'],
        'info': [vars(item) for item in result.diagnostics if item.severity == 'info'],
    }
    if exported_to is not None:
        payload['exported_to'] = exported_to
    return payload


def _print_retarget(
        result: RetargetResult, *, as_json: bool = False,
        exported_to: str | None = None) -> None:
    payload = _retarget_payload(result, exported_to=exported_to)
    if as_json:
        print(json.dumps(payload, ensure_ascii=True))
        return
    if payload['success']:
        state = f'EXPORTED: {exported_to}' if exported_to else 'PREVIEW: exportable'
    else:
        state = 'BLOCKED: no animation was exported'
    print(
        f"{state} — {result.summary['clips']} clips, "
        f"{result.summary['tracks']} tracks, {result.summary['keys']} keys; "
        f"{result.summary['scaled_position_keys']} local position keys scaled"
    )
    for severity in ('error', 'warning', 'info'):
        key = 'info' if severity == 'info' else f'{severity}s'
        items = payload[key]
        heading = {'error': 'ERRORS', 'warning': 'WARNINGS', 'info': 'INFO'}[severity]
        print(f'{heading} ({len(items)})')
        for item in items:
            print(f"{item['path']} [{item['code']}]: {item['reason']}")
            print(f"  Recommendation: {item['recommendation']}")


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
    if result.comparison is not None:
        comparison_summary = result.comparison['summary']
        mapping_mode = (
            'exact-name automatic' if result.comparison['automatic_exact_name_mapping']
            else 'explicit'
        )
        print(
            'COMPARISON: '
            f"{comparison_summary['mapped_bones']} mapped bones "
            f"({mapping_mode}), "
            f"{comparison_summary['checked_animation_tracks']} animation tracks checked"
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
    modes.add_argument('--retarget', type=Path, metavar='TARGET',
                       help='retarget source animation onto a target rig')
    modes.add_argument('--r7-import', action='store_true',
                       help='convert an R7 rig JSON or {rig, animations} envelope to v1')
    modes.add_argument('--r7-export', action='store_true',
                       help='convert a v1 document to an R7 {rig, animations} envelope')
    parser.add_argument('--dry-run', action='store_true', help='preview fixes without writing files (requires --fix)')
    parser.add_argument(
        '--output', type=Path,
        help='create a new JSON export file (requires --retarget, --r7-import, or --r7-export)',
    )
    parser.add_argument('--profile', type=Path, help='JSON analysis profile with named diagnostic thresholds')
    parser.add_argument('--compare', type=Path, help='compare source rig against a target rig during analysis')
    parser.add_argument('--bone-map', type=Path, help='JSON object mapping source bone names to target names')
    parser.add_argument('--min-parent-child-ratio', type=float)
    parser.add_argument('--max-parent-child-ratio', type=float)
    parser.add_argument('--max-depth', type=int)
    parser.add_argument('--symmetry-tolerance', type=float)
    parser.add_argument('--position-tolerance', type=float)
    parser.add_argument('--symmetry-axis', choices=('x', 'y', 'z'))
    parser.add_argument('--max-angular-step-degrees', type=float)
    parser.add_argument('--max-angular-speed-degrees-per-second', type=float)
    parser.add_argument('--max-coordinate-step', type=float)
    parser.add_argument('--jump-ratio', type=float)
    parser.add_argument('--min-key-interval-seconds', type=float)
    parser.add_argument('--max-key-interval-seconds', type=float)
    parser.add_argument('--loop-angle-tolerance-degrees', type=float)
    parser.add_argument('--loop-position-tolerance', type=float)
    parser.add_argument('--weight-tolerance', type=float)
    args = parser.parse_args(argv)
    if args.dry_run and not args.fix:
        parser.error('--dry-run requires --fix')
    if (args.profile or args.compare) and not args.analyze:
        parser.error('--profile and --compare require --analyze')
    if args.bone_map and not (args.compare or args.retarget):
        parser.error('--bone-map requires --compare or --retarget')
    adapter_mode = args.r7_import or args.r7_export
    if args.output and not (args.retarget or adapter_mode):
        parser.error('--output requires --retarget, --r7-import, or --r7-export')
    if adapter_mode and args.bone_map:
        parser.error('--bone-map cannot be used with --r7-import or --r7-export')
    if args.retarget and args.profile:
        parser.error('--profile cannot be combined with --retarget')
    if args.output and (args.retarget or adapter_mode):
        output_path = args.output.resolve()
        protected_paths = [args.file.resolve()]
        if args.retarget:
            protected_paths.append(args.retarget.resolve())
        if output_path in protected_paths:
            parser.error('--output must be different from source and target paths')
    analysis_options = dict(_ANALYSIS_DEFAULTS)
    if args.profile:
        try:
            analysis_options = load_profile(args.profile)
        except ValueError as exc:
            parser.error(str(exc))
    for option_name in _ANALYSIS_DEFAULTS:
        option_value = getattr(args, option_name)
        if option_value is not None:
            analysis_options[option_name] = option_value
    if args.analyze:
        try:
            _validate_analysis_options(**analysis_options)
        except ValueError as exc:
            parser.error(str(exc))
    comparison_target: Any = None
    bone_mapping: Any = None
    try:
        if args.compare:
            comparison_target = json.loads(args.compare.read_text(encoding='utf-8'))
        if args.retarget:
            comparison_target = json.loads(args.retarget.read_text(encoding='utf-8'))
        if args.bone_map:
            bone_mapping = json.loads(args.bone_map.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        parser.error(f'cannot read comparison input: {exc}')
    try:
        original, original_snapshot = _read_stable_file(args.file)
        data = json.loads(original.decode('utf-8'))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        if args.retarget:
            failed = RetargetResult(
                None,
                [Diagnostic(
                    'error', 'input_error', '$', f'cannot read source JSON: {exc}',
                    'Check the source path, permissions, encoding, and JSON syntax.',
                )],
                {'source_bones': 0, 'target_bones': 0, 'mapped_bones': 0,
                 'clips': 0, 'tracks': 0, 'keys': 0, 'scaled_position_keys': 0,
                 'automatic_name_mapping': args.bone_map is None,
                 'bone_mapping': {}, 'unmapped_source_bones': [],
                 'unmapped_target_bones': []},
            )
            _print_retarget(failed, as_json=args.json)
            return 2
        if adapter_mode:
            failed = R7AdapterResult(
                None,
                [Diagnostic(
                    'error', 'input_error', '$', f'cannot read JSON: {exc}',
                    'Check the file path, permissions, encoding, and JSON syntax.',
                )],
                {'bones': 0, 'clips': 0, 'tracks': 0, 'keys': 0},
            )
            _print_adapter(failed, as_json=args.json)
            return 2
        if args.analyze:
            result = AnalysisResult(
                [Diagnostic(
                    'error', 'input_error', '$', f'cannot read JSON: {exc}',
                    'Check the file path, permissions, encoding, and JSON syntax.',
                )],
                {'bones': 0, 'edges': 0, 'roots': 0, 'max_depth': None,
                 'max_children': 0, 'proportion_pairs_analyzed': 0,
                 'proportion_pairs_skipped_zero_parent': 0,
                 'rotation_limits': 0, 'symmetry_pairs': 0,
                 'clips': 0, 'animation_tracks': 0, 'keyframes': 0,
                 'meshes': 0, 'vertices': 0, 'skinned_vertices': 0,
                 'unbound_vertices': 0, 'weight_influences': 0},
            )
            _print_analysis(result, as_json=args.json)
            return 2
        issues = [Issue('$', f'cannot read JSON: {exc}')]
        code = 2
    else:
        if args.r7_import:
            if isinstance(data, dict) and isinstance(data.get('rig'), dict):
                result = import_r7_document(data['rig'], data.get('animations'))
            else:
                result = import_r7_document(data)
            exported_to: str | None = None
            export_error = False
            if result.data is not None and args.output:
                try:
                    exported_to = str(write_r7_document(args.output, result))
                except (OSError, ValueError, RecursionError) as exc:
                    result.diagnostics.append(Diagnostic(
                        'error', 'export_failed', str(args.output),
                        f'Could not create v1 import output: {exc}',
                        'Choose a new writable output path; existing files are never replaced.',
                    ))
                    export_error = True
            _print_adapter(result, as_json=args.json, exported_to=exported_to)
            if export_error:
                return 2
            return 1 if any(item.severity == 'error' for item in result.diagnostics) else 0
        if args.r7_export:
            result = export_r7_document(data)
            exported_to = None
            export_error = False
            if result.data is not None and args.output:
                try:
                    exported_to = str(write_r7_document(args.output, result))
                except (OSError, ValueError, RecursionError) as exc:
                    result.diagnostics.append(Diagnostic(
                        'error', 'export_failed', str(args.output),
                        f'Could not create R7 export: {exc}',
                        'Choose a new writable output path; existing files are never replaced.',
                    ))
                    export_error = True
            _print_adapter(result, as_json=args.json, exported_to=exported_to)
            if export_error:
                return 2
            return 1 if any(item.severity == 'error' for item in result.diagnostics) else 0
        if args.analyze:
            result = analyze(data, **analysis_options)
            if args.compare:
                comparison = compare_rigs(data, comparison_target, bone_mapping)
                result.diagnostics.extend(
                    item for item in comparison.diagnostics
                    if item.code != 'comparison_source_invalid'
                )
                result.comparison = {
                    'summary': comparison.summary,
                    **(comparison.comparison or {}),
                }
            _print_analysis(result, as_json=args.json)
            return 1 if any(item.severity == 'error' for item in result.diagnostics) else 0
        if args.retarget:
            result = retarget_animation(data, comparison_target, bone_mapping)
            exported_to: str | None = None
            export_error = False
            if result.data is not None and args.output:
                try:
                    exported = write_retargeted(args.output, result)
                    exported_to = str(exported)
                except (OSError, ValueError, RecursionError) as exc:
                    result.diagnostics.append(Diagnostic(
                        'error', 'export_failed', str(args.output),
                        f'Could not create retarget export: {exc}',
                        'Choose a new writable output path; existing files are never replaced.',
                    ))
                    export_error = True
            _print_retarget(result, as_json=args.json, exported_to=exported_to)
            if export_error:
                return 2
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
