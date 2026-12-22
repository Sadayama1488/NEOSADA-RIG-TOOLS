#!/usr/bin/env python3
"""Validate the NEOSADA Rig Tools v1 interchange format (standard library only)."""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Issue:
    path: str
    message: str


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path, help='rig JSON file')
    parser.add_argument('--json', action='store_true', help='machine-readable report')
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.file.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        issues = [Issue('$', f'cannot read JSON: {exc}')]
        code = 2
    else:
        issues = validate(data)
        code = 1 if issues else 0
    if args.json:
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
