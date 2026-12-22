#!/usr/bin/env python3
"""Validate and conservatively repair NEOSADA Rig Tools v1 JSON data."""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path, help='rig JSON file')
    parser.add_argument('--json', action='store_true', help='machine-readable report')
    parser.add_argument('--fix', action='store_true', help='safely fix supported issues in place')
    parser.add_argument('--dry-run', action='store_true', help='preview fixes without writing files (requires --fix)')
    args = parser.parse_args(argv)
    if args.dry_run and not args.fix:
        parser.error('--dry-run requires --fix')
    try:
        original, original_snapshot = _read_stable_file(args.file)
        data = json.loads(original.decode('utf-8'))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        issues = [Issue('$', f'cannot read JSON: {exc}')]
        code = 2
    else:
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
