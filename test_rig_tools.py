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

from rig_tools import Issue, analyze, fix_data, validate

HERE = Path(__file__).resolve().parent


class RigTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((HERE / 'example.json').read_text(encoding='utf-8'))

    def check_error(self, phrase):
        self.assertTrue(any(phrase in i.message for i in validate(self.data)), validate(self.data))

    def mesh_fixture(self):
        return {
            'version': 1,
            'bones': [
                {'name': 'root', 'parent': None, 'length': 0},
                {'name': 'hand', 'parent': 'root', 'length': 0.3},
            ],
            'meshes': [{
                'name': 'body',
                'bones': ['root', 'hand'],
                'vertices': [
                    {'position': [0, 0, 0], 'weights': [
                        {'bone': 'root', 'weight': 0.25},
                        {'bone': 'hand', 'weight': 0.75},
                    ]},
                ],
            }],
        }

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

    def test_analysis_maps_existing_validation_errors_without_duplicate_checks(self):
        self.data['bones'][0]['length'] = -1
        result = analyze(self.data)
        matches = [
            item for item in result.diagnostics
            if item.path == 'bones[0].length' and item.code == 'validation_error'
        ]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].severity, 'error')
        self.assertIn('finite, non-negative', matches[0].recommendation)

    def test_analysis_reports_cycles_and_root_metrics(self):
        self.data['bones'][0]['parent'] = 'forearm'
        result = analyze(self.data)
        self.assertTrue(any('cycle:' in item.reason for item in result.diagnostics))
        self.assertEqual(result.summary['bones'], 3)
        self.assertEqual(result.summary['edges'], 3)

    def test_analysis_reports_isolated_bones_and_multiple_roots(self):
        self.data['bones'].append({'name': 'prop', 'parent': None, 'length': 0.1})
        result = analyze(self.data)
        self.assertEqual(result.summary['roots'], 2)
        self.assertTrue(any(item.code == 'isolated_bone' and item.path == 'bones[3]'
                            for item in result.diagnostics))
        self.assertTrue(any(item.code == 'hierarchy_summary' for item in result.diagnostics))

    def test_analysis_reports_depth_and_complexity(self):
        result = analyze(self.data, max_depth=1)
        self.assertEqual(result.summary['edges'], 2)
        self.assertEqual(result.summary['max_depth'], 2)
        self.assertEqual(result.summary['max_children'], 1)
        self.assertTrue(any(item.code == 'hierarchy_depth_exceeded' for item in result.diagnostics))
        self.assertEqual(analyze(self.data, max_depth=2).summary['max_depth'], 2)

    def test_analysis_configurable_proportion_thresholds(self):
        self.data['bones'][0]['length'] = 0.01
        default_result = analyze(self.data)
        relaxed_result = analyze(self.data, max_parent_child_ratio=50)
        self.assertTrue(any(item.code == 'proportion_outlier' for item in default_result.diagnostics))
        self.assertFalse(any(item.code == 'proportion_outlier' for item in relaxed_result.diagnostics))
        self.assertIn('stylized rig', next(
            item.recommendation for item in default_result.diagnostics
            if item.code == 'proportion_outlier'
        ))

    def test_analysis_invalid_optional_coordinates_are_errors(self):
        self.data['bones'][1]['position'] = [0, float('nan'), 1]
        result = analyze(self.data)
        self.assertTrue(any(
            item.code == 'invalid_position' and item.path == 'bones[1].position'
            and item.severity == 'error' for item in result.diagnostics
        ))

    def test_analysis_supports_multiple_side_naming_conventions(self):
        self.data = {
            'version': 1,
            'bones': [
                {'name': 'root', 'parent': None, 'length': 1},
                {'name': 'L_UpperArm', 'parent': 'root', 'length': 2},
                {'name': 'UpperArm_R', 'parent': 'root', 'length': 2},
                {'name': 'LeftLeg', 'parent': 'root', 'length': 1},
                {'name': 'right_leg', 'parent': 'root', 'length': 1},
            ],
        }
        result = analyze(self.data)
        self.assertEqual(result.summary['symmetry_pairs'], 2)
        self.assertEqual(sum(item.code == 'symmetry_pair' for item in result.diagnostics), 2)

    def test_analysis_reports_missing_symmetry_counterpart(self):
        self.data['bones'].append({'name': 'l_wing', 'parent': 'root', 'length': 0.2})
        result = analyze(self.data)
        self.assertTrue(any(item.code == 'missing_symmetry_pair' for item in result.diagnostics))

    def test_analysis_checks_length_position_and_joint_symmetry(self):
        self.data = {
            'version': 1,
            'bones': [
                {'name': 'root', 'parent': None, 'length': 1, 'position': [0, 0, 0]},
                {'name': 'arm_L', 'parent': 'root', 'length': 2,
                 'rotation_limits': [-90, 90], 'position': [-1, 0, 0]},
                {'name': 'arm_R', 'parent': 'root', 'length': 1.7,
                 'rotation_limits': [-100, 80], 'position': [1.1, 0, 0]},
            ],
        }
        result = analyze(self.data)
        codes = {item.code for item in result.diagnostics}
        self.assertIn('asymmetric_length', codes)
        self.assertIn('asymmetric_position', codes)
        self.assertIn('asymmetric_rotation_limits', codes)

    def test_analysis_uses_configured_axis_and_tolerances(self):
        self.data = {
            'version': 1,
            'bones': [
                {'name': 'root', 'parent': None, 'length': 1},
                {'name': 'left_arm', 'parent': 'root', 'length': 1, 'position': [0, -1, 0]},
                {'name': 'right_arm', 'parent': 'root', 'length': 1, 'position': [0, 1, 0]},
            ],
        }
        result = analyze(self.data, symmetry_axis='y', position_tolerance=0)
        self.assertFalse(any(item.code == 'asymmetric_position' for item in result.diagnostics))
        strict_result = analyze(self.data, symmetry_axis='x', position_tolerance=0)
        self.assertTrue(any(item.code == 'asymmetric_position' for item in strict_result.diagnostics))

    def test_analysis_warns_about_wide_joint_limits_without_mesh_claims(self):
        self.data['bones'][1]['rotation_limits'] = [-200, 200]
        result = analyze(self.data)
        warning = next(item for item in result.diagnostics if item.code == 'wide_rotation_limits')
        self.assertIn('does not assess mesh deformation', warning.recommendation)
        self.assertEqual(result.summary['rotation_limits'], 2)

    def test_analysis_does_not_mutate_input(self):
        original = json.loads(json.dumps(self.data))
        analyze(self.data)
        self.assertEqual(self.data, original)

    def test_analysis_rejects_invalid_thresholds(self):
        with self.assertRaises(ValueError):
            analyze(self.data, min_parent_child_ratio=0)
        with self.assertRaises(ValueError):
            analyze(self.data, min_parent_child_ratio=2, max_parent_child_ratio=1)
        with self.assertRaises(ValueError):
            analyze(self.data, max_depth=0)
        with self.assertRaises(ValueError):
            analyze(self.data, symmetry_axis='q')

    def test_cli_analyze_json_reports_categories_and_preserves_input(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            self.data['bones'][0]['parent'] = 'missing'
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--analyze', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 1, run.stderr)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(set(report), {'summary', 'errors', 'warnings', 'info'})
            self.assertTrue(any(item['path'] == 'bones[0].parent' for item in report['errors']))
            self.assertTrue(all('recommendation' in item and 'reason' in item
                                for group in ('errors', 'warnings', 'info')
                                for item in report[group]))

    def test_cli_analyze_text_has_severity_sections(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            path.write_text(json.dumps(self.data), encoding='utf-8')
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--analyze'],
                capture_output=True, text=True,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn('ANALYSIS:', run.stdout)
            self.assertIn('ERRORS (0)', run.stdout)
            self.assertIn('WARNINGS (0)', run.stdout)
            self.assertIn('INFO (4)', run.stdout)

    def test_cli_analyze_malformed_input_uses_analysis_report(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            path.write_text('{', encoding='utf-8')
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--analyze', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(len(report['errors']), 1)
            self.assertEqual(report['errors'][0]['code'], 'input_error')
            self.assertEqual(report['warnings'], [])

    def test_cli_analyze_validates_options_and_is_exclusive_with_fix(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            path.write_text(json.dumps(self.data), encoding='utf-8')
            bad_ratio = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--analyze',
                 '--min-parent-child-ratio', '4', '--max-parent-child-ratio', '2'],
                capture_output=True, text=True,
            )
            both_modes = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--analyze', '--fix'],
                capture_output=True, text=True,
            )
            self.assertEqual(bad_ratio.returncode, 2)
            self.assertEqual(both_modes.returncode, 2)

    def test_analysis_detects_angular_steps_and_speed(self):
        clip = self.data['clips'][0]
        clip['tracks'][0]['keys'][1]['rotation'] = 150
        clip['tracks'][0]['keys'][1]['time'] = 0.1
        result = analyze(self.data)
        codes = [item.code for item in result.diagnostics]
        self.assertIn('angular_step', codes)
        self.assertIn('angular_speed', codes)

    def test_analysis_detects_coordinate_steps_and_relative_outliers(self):
        track = self.data['clips'][0]['tracks'][0]
        track['keys'] = [
            {'time': 0, 'rotation': 0, 'position': [0, 0, 0]},
            {'time': 0.2, 'rotation': 1, 'position': [1, 0, 0]},
            {'time': 0.4, 'rotation': 2, 'position': [2, 0, 0]},
            {'time': 0.6, 'rotation': 3, 'position': [3, 0, 0]},
            {'time': 0.8, 'rotation': 200, 'position': [30, 0, 0]},
        ]
        result = analyze(self.data, max_coordinate_step=20)
        codes = {item.code for item in result.diagnostics}
        self.assertIn('coordinate_step', codes)
        self.assertIn('coordinate_step_outlier', codes)
        self.assertIn('angular_step_outlier', codes)
        self.assertTrue(any(item.severity == 'warning' for item in result.diagnostics))

    def test_analysis_time_interval_thresholds_are_configurable(self):
        clip = self.data['clips'][0]
        clip['duration'] = 3
        clip['tracks'][0]['keys'] = [
            {'time': 0, 'rotation': 0},
            {'time': 0.00001, 'rotation': 0},
            {'time': 2, 'rotation': 0},
        ]
        result = analyze(self.data)
        codes = {item.code for item in result.diagnostics}
        self.assertIn('short_key_interval', codes)
        self.assertIn('long_key_interval', codes)
        relaxed = analyze(
            self.data, min_key_interval_seconds=0,
            max_key_interval_seconds=3,
        )
        self.assertFalse(any(item.code in {'short_key_interval', 'long_key_interval'}
                             for item in relaxed.diagnostics))

    def test_analysis_reports_track_duration_coverage(self):
        clip = self.data['clips'][0]
        clip['tracks'][0]['keys'] = [
            {'time': 0.2, 'rotation': 0},
            {'time': 0.8, 'rotation': 0},
        ]
        result = analyze(self.data)
        coverage = next(item for item in result.diagnostics if item.code == 'track_duration_coverage')
        self.assertEqual(coverage.severity, 'info')
        self.assertIn('1s clip', coverage.reason)

    def test_analysis_uses_existing_joint_limit_validation_once(self):
        self.data['clips'][0]['tracks'][0]['keys'][1]['rotation'] = 91
        result = analyze(self.data)
        matching = [item for item in result.diagnostics
                    if item.path == 'clips[0].tracks[0].keys[1].rotation']
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0].code, 'validation_error')
        self.assertIn('Adjust the key rotation', matching[0].recommendation)

    def test_analysis_detects_loop_candidates_and_declared_loops(self):
        result = analyze(self.data)
        self.assertTrue(any(item.code == 'loop_candidate' for item in result.diagnostics))

        self.data['clips'][0]['loop'] = True
        closed = analyze(self.data)
        self.assertTrue(any(item.code == 'loop_endpoints_match' for item in closed.diagnostics))

    def test_analysis_warns_about_declared_loop_discontinuities(self):
        clip = self.data['clips'][0]
        clip['loop'] = True
        clip['tracks'][0]['keys'][-1]['rotation'] = 80
        clip['tracks'][0]['keys'][-1]['position'] = [1, 0, 0]
        clip['tracks'][0]['keys'][0]['position'] = [0, 0, 0]
        result = analyze(self.data)
        codes = {item.code for item in result.diagnostics}
        self.assertIn('loop_rotation_discontinuity', codes)
        self.assertIn('loop_position_discontinuity', codes)

    def test_analysis_loop_check_obeys_tolerances(self):
        clip = self.data['clips'][0]
        clip['loop'] = True
        clip['tracks'][0]['keys'][-1]['rotation'] = 0.5
        clip['tracks'][0]['keys'][0]['position'] = [0, 0, 0]
        clip['tracks'][0]['keys'][-1]['position'] = [0.0005, 0, 0]
        result = analyze(self.data)
        self.assertFalse(any(item.code in {'loop_rotation_discontinuity', 'loop_position_discontinuity'}
                             for item in result.diagnostics))

    def test_analysis_rejects_malformed_animated_coordinates(self):
        self.data['clips'][0]['tracks'][0]['keys'][1]['position'] = [0, float('inf'), 1]
        result = analyze(self.data)
        self.assertTrue(any(item.code == 'invalid_animation_position'
                            and item.severity == 'error' for item in result.diagnostics))

    def test_cli_analyze_is_read_only_for_animation_diagnostics(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            clip = self.data['clips'][0]
            self.data['bones'][1]['rotation_limits'] = [-180, 180]
            clip['tracks'][0]['keys'][1]['rotation'] = 150
            original = json.dumps(self.data).encode()
            path.write_bytes(original)
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--analyze', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 0)
            self.assertEqual(path.read_bytes(), original)
            self.assertTrue(any(item['code'] == 'angular_step' for item in report['warnings']))

    def test_analysis_validates_animation_thresholds(self):
        with self.assertRaises(ValueError):
            analyze(self.data, jump_ratio=1)
        with self.assertRaises(ValueError):
            analyze(self.data, max_key_interval_seconds=0)
        with self.assertRaises(ValueError):
            analyze(self.data, max_coordinate_step=float('inf'))

    def test_analysis_accepts_normalized_optional_mesh_weights(self):
        result = analyze(self.mesh_fixture())
        self.assertEqual(result.summary['meshes'], 1)
        self.assertEqual(result.summary['vertices'], 1)
        self.assertEqual(result.summary['skinned_vertices'], 1)
        self.assertEqual(result.summary['weight_influences'], 2)
        self.assertFalse(any(item.severity == 'error' for item in result.diagnostics))
        self.assertFalse(any(item.code == 'unnormalized_vertex_weights'
                             for item in result.diagnostics))

    def test_analysis_reports_mesh_bindings_to_missing_rig_bones(self):
        data = self.mesh_fixture()
        data['meshes'][0]['bones'].append('missing')
        data['meshes'][0]['vertices'][0]['weights'].append(
            {'bone': 'ghost', 'weight': 0.1}
        )
        result = analyze(data)
        codes = {item.code for item in result.diagnostics}
        self.assertIn('missing_bound_bone', codes)
        self.assertIn('missing_weight_bone', codes)
        self.assertIn('weight_bone_not_bound', codes)

    def test_analysis_reports_duplicate_mesh_bindings_and_influences(self):
        data = self.mesh_fixture()
        data['meshes'][0]['bones'].append('hand')
        data['meshes'][0]['vertices'][0]['weights'].append(
            {'bone': 'hand', 'weight': 0.1}
        )
        result = analyze(data)
        codes = {item.code for item in result.diagnostics}
        self.assertIn('duplicate_mesh_binding', codes)
        self.assertIn('duplicate_vertex_influence', codes)

    def test_analysis_reports_invalid_and_unnormalized_vertex_weights(self):
        data = self.mesh_fixture()
        data['meshes'][0]['vertices'][0]['weights'] = [
            {'bone': 'root', 'weight': -0.5},
            {'bone': 'hand', 'weight': float('nan')},
        ]
        result = analyze(data)
        self.assertGreaterEqual(
            sum(item.code == 'invalid_vertex_weight' for item in result.diagnostics), 2
        )
        data = self.mesh_fixture()
        data['meshes'][0]['vertices'][0]['weights'][0]['weight'] = 0.4
        unnormalized = analyze(data)
        self.assertTrue(any(item.code == 'unnormalized_vertex_weights'
                            for item in unnormalized.diagnostics))
        relaxed = analyze(data, weight_tolerance=0.2)
        self.assertFalse(any(item.code == 'unnormalized_vertex_weights'
                             for item in relaxed.diagnostics))

    def test_analysis_detects_unbound_vertices_and_unused_bones(self):
        data = self.mesh_fixture()
        data['bones'].append({'name': 'prop', 'parent': 'root', 'length': 0.1})
        data['meshes'][0]['bones'].append('prop')
        data['meshes'][0]['vertices'].extend([
            {'position': [1, 0, 0], 'weights': []},
            {'weights': [{'bone': 'root', 'weight': 0},
                         {'bone': 'hand', 'weight': 0}]},
        ])
        result = analyze(data)
        self.assertEqual(result.summary['unbound_vertices'], 2)
        self.assertTrue(any(item.code == 'unbound_vertex' for item in result.diagnostics))
        self.assertTrue(any(item.code == 'unused_mesh_binding' for item in result.diagnostics))

    def test_analysis_reports_missing_weights_and_malformed_mesh_data(self):
        data = self.mesh_fixture()
        data['meshes'][0]['vertices'].append({'position': [0, 0, 0]})
        data['meshes'][0]['vertices'].append({'position': [0, 0]})
        result = analyze(data)
        codes = {item.code for item in result.diagnostics}
        self.assertIn('unbound_vertex', codes)
        self.assertIn('invalid_vertex_position', codes)

        data['meshes'] = {}
        self.assertTrue(any(item.code == 'invalid_mesh_collection'
                            for item in analyze(data).diagnostics))

    def test_analysis_handles_meshes_without_data_and_duplicate_names(self):
        no_meshes = analyze(self.data)
        self.assertTrue(any(item.code == 'mesh_data_unavailable'
                            for item in no_meshes.diagnostics))
        data = self.mesh_fixture()
        data['meshes'].append(dict(data['meshes'][0]))
        result = analyze(data)
        self.assertTrue(any(item.code == 'duplicate_mesh_name'
                            for item in result.diagnostics))

    def test_mesh_diagnostics_do_not_claim_visual_defects_or_mutate_data(self):
        data = self.mesh_fixture()
        data['meshes'][0]['vertices'][0]['weights'][0]['weight'] = 0.2
        original = json.loads(json.dumps(data))
        result = analyze(data)
        warning = next(item for item in result.diagnostics
                       if item.code == 'unnormalized_vertex_weights')
        self.assertIn('no visual defect was confirmed', warning.recommendation)
        self.assertEqual(data, original)

    def test_cli_mesh_analysis_is_read_only_and_reports_categories(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rig.json'
            data = self.mesh_fixture()
            data['meshes'][0]['vertices'][0]['weights'][0]['weight'] = 0.2
            original = json.dumps(data).encode()
            path.write_bytes(original)
            run = subprocess.run(
                [sys.executable, str(HERE / 'rig_tools.py'), str(path), '--analyze', '--json'],
                capture_output=True, text=True,
            )
            report = json.loads(run.stdout)
            self.assertEqual(run.returncode, 0)
            self.assertEqual(path.read_bytes(), original)
            self.assertTrue(any(item['code'] == 'unnormalized_vertex_weights'
                                for item in report['warnings']))
            self.assertIn('meshes', report['summary'])

    def test_analysis_rejects_invalid_weight_tolerance(self):
        with self.assertRaises(ValueError):
            analyze(self.mesh_fixture(), weight_tolerance=-0.1)


if __name__ == '__main__':
    unittest.main()
