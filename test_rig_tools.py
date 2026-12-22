import contextlib
import io
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rig_tools import Issue, fix_data, validate

HERE = Path(__file__).resolve().parent


class RigTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((HERE / 'example.json').read_text(encoding='utf-8'))

    def check_error(self, phrase):
        self.assertTrue(any(phrase in i.message for i in validate(self.data)), validate(self.data))

    def test_valid(self):
        self.assertEqual(validate(self.data), [])

    def test_version(self):
        self.data['version'] = True
        self.check_error('version 1')

    def test_duplicate_bone(self):
        self.data['bones'].append(self.data['bones'][0].copy())
        self.check_error('duplicate bone')

    def test_unknown_parent(self):
        self.data['bones'][1]['parent'] = 'missing'
        self.check_error('unknown bone')

    def test_cycle(self):
        self.data['bones'][0]['parent'] = 'forearm'
        self.check_error('cycle:')

    def test_negative_length(self):
        self.data['bones'][0]['length'] = -1
        self.check_error('non-negative length')

    def test_missing_parent(self):
        del self.data['bones'][1]['parent']
        self.check_error('bone name or null')

    def test_invalid_limits(self):
        self.data['bones'][1]['rotation_limits'] = [90, -90]
        self.check_error('ordered finite')

    def test_unknown_track(self):
        self.data['clips'][0]['tracks'][0]['bone'] = 'missing'
        self.check_error('existing bone')

    def test_duplicate_track(self):
        tracks = self.data['clips'][0]['tracks']
        tracks.append(tracks[0])
        self.check_error('duplicate rotation track')

    def test_duplicate_clip(self):
        self.data['clips'].append(self.data['clips'][0])
        self.check_error('duplicate clip')

    def test_time_order(self):
        self.data['clips'][0]['tracks'][0]['keys'][1]['time'] = 0
        self.check_error('strictly increasing')

    def test_time_range(self):
        self.data['clips'][0]['tracks'][0]['keys'][-1]['time'] = 2
        self.check_error('outside clip duration')

    def test_joint_limit(self):
        self.data['clips'][0]['tracks'][0]['keys'][0]['rotation'] = 91
        self.check_error('outside joint limits')

    def test_nan(self):
        self.data['clips'][0]['tracks'][0]['keys'][0]['rotation'] = float('nan')
        self.check_error('finite degrees')

    def test_bad_types(self):
        self.data['clips'][0]['tracks'][0]['bone'] = []
        self.check_error('existing bone')

    def test_huge_integer(self):
        self.data['bones'][0]['length'] = 10 ** 400
        self.check_error('non-negative length')

    def test_deep_hierarchy(self):
        bones = [{'name': str(i), 'parent': str(i+1) if i < 1999 else None, 'length': 1} for i in range(2000)]
        self.assertEqual(validate({'version': 1, 'bones': bones}), [])

    def test_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / 'rig.json'
            for contents, expected in [(json.dumps(self.data), 0), ('{}', 1), ('{', 2)]:
                p.write_text(contents, encoding='utf-8')
                run = subprocess.run([sys.executable, str(HERE / 'rig_tools.py'), str(p), '--json'], capture_output=True, text=True)
                self.assertEqual(run.returncode, expected, run.stderr)
                self.assertEqual(json.loads(run.stdout)['valid'], expected == 0)

    def test_fix_leaves_valid_input_unchanged(self):
        original = json.loads(json.dumps(self.data))
        result = fix_data(self.data)
        self.assertEqual(self.data, original)
        self.assertEqual(result.data, original)
        self.assertEqual(result.fixes, [])
        self.assertEqual(result.issues, [])
        self.assertFalse(result.changed)

    def test_fix_trims_names_and_updates_bone_references(self):
        self.data['bones'][1]['name'] = ' upper_arm '
        self.data['bones'][2]['parent'] = ' upper_arm '
        self.data['clips'][0]['tracks'][0]['bone'] = ' upper_arm '
        self.data['bones'][1]['rotation_limits'] = [90, -90]
        result = fix_data(self.data)
        self.assertEqual(result.issues, [])
        self.assertTrue(result.changed)
        self.assertEqual(result.data['bones'][1]['name'], 'upper_arm')
        self.assertEqual(result.data['bones'][2]['parent'], 'upper_arm')
        self.assertEqual(result.data['clips'][0]['tracks'][0]['bone'], 'upper_arm')
        self.assertTrue(any(record.action == 'update_bone_reference' for record in result.fixes))

    def test_fix_name_collision_is_not_applied(self):
        data = {
            'version': 1,
            'bones': [
                {'name': 'root', 'parent': None, 'length': 0},
                {'name': ' root ', 'parent': None, 'length': 0},
            ],
        }
        data['bones'][0]['length'] = -1
        result = fix_data(data)
        self.assertFalse(result.changed)
        self.assertEqual(result.data, data)
        self.assertTrue(any('duplicate bone' in issue.message for issue in result.issues))

    def test_fix_clip_name_collision_is_not_applied(self):
        self.data['clips'][0]['name'] = ' wave '
        self.data['clips'].append({
            'name': 'wave', 'duration': 1, 'tracks': [
                {'bone': 'root', 'keys': [{'time': 0, 'rotation': 0}]}
            ],
        })
        self.data['bones'][0]['length'] = -1
        original = json.loads(json.dumps(self.data))
        result = fix_data(self.data)
        self.assertFalse(result.changed)
        self.assertEqual(result.data, original)
        self.assertTrue(any('normalization would create duplicate clip' in issue.message
                            for issue in result.issues))

    def test_fix_trims_clip_name_only_when_document_needs_repair(self):
        self.data['clips'][0]['name'] = ' wave '
        self.data['bones'][1]['rotation_limits'] = [90, -90]
        result = fix_data(self.data)
        self.assertEqual(result.issues, [])
        self.assertEqual(result.data['clips'][0]['name'], 'wave')
        self.assertIn('trim_name', [record.action for record in result.fixes])

    def test_fix_does_not_remove_duplicates(self):
        self.data['bones'].append(self.data['bones'][0].copy())
        self.data['clips'].append(self.data['clips'][0].copy())
        self.data['clips'][0]['tracks'].append(self.data['clips'][0]['tracks'][0].copy())
        result = fix_data(self.data)
        self.assertFalse(result.changed)
        self.assertEqual(result.data, self.data)
        messages = [issue.message for issue in result.issues]
        self.assertTrue(any('duplicate bone' in message for message in messages))
        self.assertTrue(any('duplicate clip' in message for message in messages))
        self.assertTrue(any('duplicate rotation track' in message for message in messages))
        self.assertTrue(any(record.status == 'manual' for record in result.fixes))

    def test_fix_orders_rotation_limits(self):
        self.data['bones'][1]['rotation_limits'] = [90, -90]
        result = fix_data(self.data)
        self.assertEqual(result.issues, [])
        self.assertEqual(result.data['bones'][1]['rotation_limits'], [-90, 90])
        self.assertIn('order_rotation_limits', [record.action for record in result.fixes])

    def test_fix_sorts_keys_and_preserves_key_objects(self):
        keys = self.data['clips'][0]['tracks'][0]['keys']
        keys[0], keys[1] = keys[1], keys[0]
        result = fix_data(self.data)
        self.assertEqual(result.issues, [])
        self.assertEqual([key['time'] for key in result.data['clips'][0]['tracks'][0]['keys']], [0, 0.5, 1])
        self.assertIn('sort_keys_by_time', [record.action for record in result.fixes])

    def test_fix_does_not_sort_duplicate_times(self):
        keys = self.data['clips'][0]['tracks'][0]['keys']
        keys[0]['time'] = keys[1]['time']
        result = fix_data(self.data)
        self.assertFalse(result.changed)
        self.assertEqual(result.data, self.data)
        self.assertTrue(any('strictly increasing' in issue.message for issue in result.issues))

    def test_unfixable_issue_prevents_all_fixes(self):
        self.data['bones'][1]['rotation_limits'] = [90, -90]
        self.data['bones'][1]['parent'] = 'missing'
        original = json.loads(json.dumps(self.data))
        result = fix_data(self.data)
        self.assertFalse(result.changed)
        self.assertEqual(result.data, original)
        self.assertTrue(any('unknown bone' in issue.message for issue in result.issues))

    def test_fix_preserves_unknown_fields(self):
        self.data['vendor_extension'] = {'keep': [1, {'opaque': True}]}
        self.data['bones'][1]['rotation_limits'] = [90, -90]
        result = fix_data(self.data)
        self.assertEqual(result.issues, [])
        self.assertEqual(result.data['vendor_extension'], self.data['vendor_extension'])

    def test_fix_is_idempotent(self):
        self.data['bones'][1]['rotation_limits'] = [90, -90]
        first = fix_data(self.data)
        second = fix_data(first.data)
        self.assertTrue(first.changed)
        self.assertFalse(second.changed)
        self.assertEqual(second.data, first.data)

    def test_fix_does_not_touch_unsupported_version(self):
        self.data['version'] = 2
        result = fix_data(self.data)
        self.assertFalse(result.changed)
        self.assertEqual(result.data, self.data)
        self.assertTrue(any(issue.path == 'version' for issue in result.issues))

    def test_cli_fix_creates_backup_and_reports_applied_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            path.write_text(json.dumps(self.data), encoding='utf-8')
            original = path.read_bytes()
            mode = stat.S_IMODE(path.stat().st_mode)
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            path.write_text(json.dumps(self.data), encoding='utf-8')
            original = path.read_bytes()
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(report['fixed'])
            self.assertTrue(report['valid'])
            self.assertEqual(report['fixes'][0]['status'], 'applied')
            backup = Path(report['backup'])
            self.assertEqual(backup.read_bytes(), original)
            self.assertEqual(stat.S_IMODE(backup.stat().st_mode), mode)
            self.assertEqual(validate(json.loads(path.read_text(encoding='utf-8'))), [])

    def test_cli_backup_names_do_not_overwrite_existing_backups(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            path.write_text(json.dumps(self.data), encoding='utf-8')
            first = path.read_bytes()
            first_run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--json'],
                capture_output=True, text=True,
            )
            self.assertEqual(first_run.returncode, 0, first_run.stderr)
            self.assertEqual(path.with_name('rig.json.bak').read_bytes(), first)

            repaired = json.loads(path.read_text(encoding='utf-8'))
            repaired['bones'][1]['rotation_limits'] = [120, -120]
            path.write_text(json.dumps(repaired), encoding='utf-8')
            second = path.read_bytes()
            second_run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--json'],
                capture_output=True, text=True,
            )
            self.assertEqual(second_run.returncode, 0, second_run.stderr)
            self.assertEqual(path.with_name('rig.json.bak').read_bytes(), first)
            self.assertEqual(path.with_name('rig.json.bak.1').read_bytes(), second)

    def test_cli_fix_valid_file_does_not_rewrite_or_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            original = b'{"version":1,"bones":[{"name":"root","parent":null,"length":0}]} \n'
            path.write_bytes(original)
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertFalse(report['fixed'])
            self.assertIsNone(report['backup'])
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(Path(folder).glob('*.bak*')), [])

    def test_cli_dry_run_does_not_write_or_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--dry-run', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(report['dry_run'])
            self.assertFalse(report['fixed'])
            self.assertEqual(report['fixes'][0]['status'], 'preview')
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(Path(folder).glob('*.bak*')), [])

    def test_cli_unfixable_error_leaves_original_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][0]['parent'] = 'missing'
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 1)
            self.assertFalse(report['valid'])
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(Path(folder).glob('*.bak*')), [])

    def test_cli_backup_failure_leaves_original_unchanged(self):
        from rig_tools import main

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            with mock.patch('rig_tools._create_backup', side_effect=PermissionError('denied')):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([str(path), '--fix']), 2)
            self.assertEqual(path.read_bytes(), original)

    def test_cli_does_not_overwrite_concurrent_file_change(self):
        from rig_tools import main

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            concurrent = b'{"external":"update"}'

            def create_backup_then_change_file(target, contents, mode):
                backup = target.with_name(target.name + '.bak')
                backup.write_bytes(contents)
                target.write_bytes(concurrent)
                return backup

            with mock.patch('rig_tools._create_backup', side_effect=create_backup_then_change_file):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([str(path), '--fix']), 2)
            self.assertEqual(path.read_bytes(), concurrent)
            self.assertEqual(path.with_name(path.name + '.bak').read_bytes(), original)

    def test_cli_does_not_overwrite_change_during_fix_analysis(self):
        from rig_tools import main
        from rig_tools import FixResult

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            concurrent = b'{"external":"change-during-analysis"}'

            def change_during_analysis(data):
                path.write_bytes(concurrent)
                fixed = json.loads(json.dumps(data))
                fixed['bones'][1]['rotation_limits'] = [-90, 90]
                return FixResult(fixed, [], [], True)

            with mock.patch('rig_tools.fix_data', side_effect=change_during_analysis):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([str(path), '--fix']), 2)
            self.assertEqual(path.read_bytes(), concurrent)
            self.assertEqual(list(Path(folder).glob('*.bak*')), [])

    def test_cli_does_not_overwrite_change_before_atomic_write(self):
        import rig_tools
        from rig_tools import main

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            concurrent = b'{"external":"change-before-replace"}'
            atomic_replace = rig_tools._atomic_replace

            def race_before_replace(target, contents, mode, **kwargs):
                if contents != original:
                    target.write_bytes(concurrent)
                return atomic_replace(target, contents, mode, **kwargs)

            with mock.patch('rig_tools._atomic_replace', side_effect=race_before_replace):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([str(path), '--fix']), 2)
            self.assertEqual(path.read_bytes(), concurrent)
            self.assertEqual(path.with_name(path.name + '.bak').read_bytes(), original)

    def test_cli_restores_original_after_failed_final_validation(self):
        from rig_tools import main

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            with mock.patch(
                    'rig_tools.validate',
                    side_effect=[
                        [Issue('bones[1].rotation_limits', 'expected ordered finite [min, max] in degrees')],
                        [],
                        [Issue('$', 'simulated final validation failure')],
                    ]):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([str(path), '--fix']), 2)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(path.with_name(path.name + '.bak').read_bytes(), original)

    def test_cli_does_not_rollback_over_external_change_after_validation(self):
        from rig_tools import main

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            concurrent = b'{"external":"changed-after-write"}'
            calls = 0

            def fail_validation_after_external_change(data):
                nonlocal calls
                calls += 1
                if calls == 3:
                    path.write_bytes(concurrent)
                    return [Issue('$', 'simulated final validation failure')]
                if calls == 1:
                    return [Issue('bones[1].rotation_limits', 'invalid limits')]
                return []

            with mock.patch('rig_tools.validate', side_effect=fail_validation_after_external_change):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(main([str(path), '--fix', '--json']), 2)
            self.assertEqual(path.read_bytes(), concurrent)
            backup = path.with_name(path.name + '.bak')
            self.assertEqual(backup.read_bytes(), original)
            report = json.loads(output.getvalue())
            self.assertEqual(report['backup'], str(backup))
            self.assertIn('refusing rollback to preserve concurrent file change', report['issues'][0]['message'])

    def test_cli_does_not_overwrite_change_during_rollback(self):
        import rig_tools
        from rig_tools import main

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][1]['rotation_limits'] = [90, -90]
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            concurrent = b'{"external":"changed-during-rollback"}'
            atomic_replace = rig_tools._atomic_replace
            replace_calls = 0

            def race_during_rollback(target, contents, mode, **kwargs):
                nonlocal replace_calls
                replace_calls += 1
                if replace_calls == 2:
                    target.write_bytes(concurrent)
                return atomic_replace(target, contents, mode, **kwargs)

            with mock.patch(
                    'rig_tools.validate',
                    side_effect=[
                        [Issue('bones[1].rotation_limits', 'invalid limits')],
                        [],
                        [Issue('$', 'simulated final validation failure')],
                    ]), mock.patch('rig_tools._atomic_replace', side_effect=race_during_rollback):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([str(path), '--fix']), 2)
            self.assertEqual(path.read_bytes(), concurrent)
            self.assertEqual(path.with_name(path.name + '.bak').read_bytes(), original)

    def test_cli_invalid_utf8_returns_read_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            path.write_bytes(b'\xff')
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--json'],
                capture_output=True, text=True,
            )
            self.assertEqual(run.returncode, 2)
            self.assertFalse(json.loads(run.stdout)['valid'])

    def test_cli_fix_missing_file_returns_complete_json_report(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'missing.json'
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--fix', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 2)
            self.assertFalse(report['valid'])
            self.assertFalse(report['fixed'])
            self.assertIsNone(report['backup'])

    def test_cli_dry_run_requires_fix(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            path.write_text('{}', encoding='utf-8')
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--dry-run'],
                capture_output=True, text=True,
            )
            self.assertEqual(run.returncode, 2)


if __name__ == '__main__':
    unittest.main()
