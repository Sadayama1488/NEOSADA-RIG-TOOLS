import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rig_tools import (
    diagnose_r7_transfer, export_r7_document, export_r7_rig,
    import_r7_document, import_r7_rig, retarget_r7_document, validate,
)


HERE = Path(__file__).resolve().parent


class R7AdapterTests(unittest.TestCase):
    def r7_rig(self):
        return {
            'version': 'R7-CLEAN',
            'bones': {
                'root': {
                    'parent': None, 'pivot': [0, 0], 'length': 0,
                    'restAngle': 0, 'limits': [-180, 180],
                    'custom_bone_data': {'tag': 'root-data'},
                },
                'arm': {
                    'parent': 'root', 'pivot': [2, 1], 'length': 2,
                    'restAngle': 10, 'limits': [-90, 90],
                    'rest_rotation': {'legacy': 'opaque'},
                    'rotation_limits': {'legacy': 'opaque'},
                    'custom_bone_data': {'tag': 'arm-data'},
                },
            },
            'meshes': [{'id': 'mesh-ref'}],
            'drawables': [{'id': 'drawable-ref'}],
            'slots': [{'id': 'slot-ref'}],
            'overlays': [{'id': 'overlay-ref'}],
            'physics': {'mass': 1.25, 'custom': True},
            'engine_extension': {'opaque': [1, 2, 3]},
        }

    def r7_animation(self):
        return {
            'name': 'wave',
            'duration': 1.0,
            'loop': True,
            'bones': {
                'root': [
                    {'time': 0, 'angle': 0, 'curve': 'linear'},
                    {'time': 1, 'angle': 5},
                ],
                'arm': {
                    'keys': [
                        {'time': 0, 'angle': 10, 'curve': 'step'},
                        {'time': 1, 'angle': 20, 'curve': 'linear'},
                    ],
                    'interpolation': 'cubic',
                },
            },
            'root_x': {'keys': [0, 2]},
            'root_y': {'keys': [0, 1]},
            'foot_lock_phases': [{'start': 0.1, 'end': 0.4}],
            'event_markers': [{'time': 0.5, 'event': 'contact'}],
        }

    def test_import_export_rig_maps_supported_fields_and_roundtrips_opaque_data(self):
        source = self.r7_rig()
        original = json.loads(json.dumps(source))
        imported = import_r7_rig(source)
        self.assertIsNotNone(imported.data)
        self.assertEqual(imported.data['version'], 1)
        self.assertEqual(imported.data['bones'][1]['name'], 'arm')
        self.assertEqual(imported.data['bones'][1]['length'], 2)
        self.assertEqual(imported.data['bones'][1]['rest_rotation'], 0)
        self.assertEqual(imported.data['bones'][1]['rotation_limits'], [-90, 90])
        self.assertEqual(imported.data['bones'][1]['pivot'], [2, 1])
        self.assertEqual(imported.data['physics'], source['physics'])
        self.assertTrue(any(item.code == 'r7_pivot_preserved'
                            for item in imported.diagnostics))

        exported = export_r7_rig(imported.data)
        self.assertEqual(exported.data, source)
        self.assertEqual(source, original)

    def test_import_export_document_preserves_animation_channels_and_unknown_fields(self):
        rig = self.r7_rig()
        animation = self.r7_animation()
        original = json.loads(json.dumps({'rig': rig, 'animations': [animation]}))
        imported = import_r7_document(rig, [animation])
        self.assertIsNotNone(imported.data)
        self.assertEqual(validate(imported.data), [])
        self.assertEqual(imported.data['clips'][0]['tracks'][1]['keys'][1]['rotation'], 20)
        self.assertEqual(imported.data['clips'][0]['root_x'], animation['root_x'])
        self.assertEqual(imported.data['clips'][0]['foot_lock_phases'], animation['foot_lock_phases'])

        exported = export_r7_document(imported.data)
        self.assertEqual(exported.data, original)
        self.assertTrue(any(item.code == 'r7_animation_field_preserved'
                            for item in imported.diagnostics))

    def test_pair_keys_roundtrip_and_mixed_shapes(self):
        animation = self.r7_animation()
        animation['bones']['root'] = [[0, 0], [1, 5]]
        animation['bones']['arm']['keys'][0] = {'time': 0, 'rotation': 10}
        result = import_r7_document(self.r7_rig(), animation)
        self.assertIsNotNone(result.data)
        self.assertEqual(export_r7_document(result.data).data['animations'][0], animation)

    def test_native_limit_violations_roundtrip_but_block_transfer(self):
        rig = self.r7_rig()
        animation = {'duration': 1, 'bones': {'arm': [[0, 100], [1, 20]]}}
        result = import_r7_document(rig, animation)
        self.assertIsNotNone(result.data)
        self.assertEqual(sum(d.code == 'r7_native_key_outside_limits' for d in result.diagnostics), 1)
        self.assertEqual(len(validate(result.data)), 1)
        exported = export_r7_document(result.data)
        self.assertEqual(exported.data, {'rig': rig, 'animations': [animation]})
        self.assertFalse(diagnose_r7_transfer(rig, rig, animation).compatible)
        self.assertIsNone(retarget_r7_document(rig, rig, animation).data)
        result.data['clips'][0]['tracks'][0]['keys'][0]['rotation'] = 101
        self.assertIsNone(export_r7_document(result.data).data)

    def test_native_delta_transfer_does_not_apply_rest_angle_twice(self):
        source = self.r7_rig()
        target = self.r7_rig()
        target['bones']['arm']['restAngle'] = 80
        animation = {'duration': 1, 'bones': {'arm': [[0, 0], [1, 20]]}}
        result = retarget_r7_document(source, target, animation)
        self.assertIsNotNone(result.data)
        self.assertEqual(result.data['animations'][0], animation)
        self.assertEqual(result.data['rig'], target)

    def test_native_limit_warning_does_not_allow_bad_timing(self):
        animation = {'duration': 1, 'bones': {'arm': [[0, 100], [2, 0]]}}
        self.assertIsNone(import_r7_document(self.r7_rig(), animation).data)

    def test_invalid_pair_keys_rejected(self):
        for key in ([0], [0, 1, 2], [0, True], [0, 'bad']):
            animation = self.r7_animation()
            animation['bones']['root'] = [key]
            self.assertIsNone(import_r7_document(self.r7_rig(), animation).data)

    def test_r7_animation_without_a_name_gets_a_reported_deterministic_name(self):
        animation = self.r7_animation()
        del animation['name']
        imported = import_r7_document(self.r7_rig(), [animation])
        self.assertIsNotNone(imported.data)
        self.assertEqual(imported.data['clips'][0]['name'], 'animation_1')
        self.assertTrue(any(item.code == 'generated_animation_name'
                            for item in imported.diagnostics))

    def test_invalid_r7_fields_and_missing_animation_bones_are_reported(self):
        rig = self.r7_rig()
        rig['bones']['arm']['limits'] = [90, -90]
        result = import_r7_rig(rig)
        self.assertIsNone(result.data)
        self.assertTrue(any(item.code == 'invalid_r7_limits' for item in result.diagnostics))

        animation = self.r7_animation()
        animation['bones']['missing'] = [{'time': 0, 'angle': 0}]
        result = import_r7_document(self.r7_rig(), animation)
        self.assertIsNone(result.data)
        self.assertTrue(any(item.code == 'unknown_r7_animation_bone'
                            for item in result.diagnostics))

    def test_r7_transfer_checks_technical_skeletons_and_retargets_supported_channels(self):
        source_rig = self.r7_rig()
        target_rig = {
            'bones': {
                'base': {'parent': None, 'pivot': [0, 0], 'length': 0, 'restAngle': 0},
                'hand': {
                    'parent': 'base', 'pivot': [1, 1], 'length': 4,
                    'restAngle': -5, 'limits': [-30, 30],
                    'physics': {'preserved': True},
                },
            },
            'meshes': [{'target': 'kept'}],
        }
        source_animation = self.r7_animation()
        mapping = {'root': 'base', 'arm': 'hand'}

        check = diagnose_r7_transfer(source_rig, target_rig, source_animation, mapping)
        self.assertTrue(check.compatible)
        self.assertFalse(any(item.severity == 'error' for item in check.diagnostics))

        incompatible = diagnose_r7_transfer(
            source_rig, target_rig, source_animation,
        )
        self.assertFalse(incompatible.compatible)
        self.assertTrue(any(item.severity == 'error' for item in incompatible.diagnostics))

        result = retarget_r7_document(source_rig, target_rig, source_animation, mapping)
        self.assertIsNotNone(result.data)
        self.assertEqual(result.data['rig']['bones']['hand']['physics'], {'preserved': True})
        transferred = result.data['animations'][0]
        self.assertEqual(transferred['bones']['hand']['keys'][1]['angle'], 20)
        self.assertEqual(transferred['root_x'], source_animation['root_x'])
        self.assertTrue(any(item.code == 'r7_channel_preserved_not_retargeted'
                            for item in result.diagnostics))

    def test_r7_transfer_blocks_incompatible_hierarchy_without_partial_result(self):
        source_rig = self.r7_rig()
        target_rig = self.r7_rig()
        target_rig['bones']['arm']['parent'] = None
        result = retarget_r7_document(
            source_rig, target_rig, self.r7_animation(),
        )
        self.assertIsNone(result.data)
        self.assertTrue(any(item.code == 'incompatible_hierarchy'
                            for item in result.diagnostics))

    def test_cli_r7_import_export_use_separate_outputs_and_preserve_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source_path = folder / 'source-r7.json'
            v1_path = folder / 'converted-v1.json'
            r7_path = folder / 'roundtrip-r7.json'
            source = {'rig': self.r7_rig(), 'animations': [self.r7_animation()]}
            source_path.write_text(json.dumps(source), encoding='utf-8')
            original = source_path.read_bytes()

            imported = subprocess.run(
                [
                    sys.executable, str(HERE / 'rig_tools.py'), str(source_path),
                    '--r7-import', '--output', str(v1_path), '--json',
                ],
                capture_output=True, text=True,
            )
            import_report = json.loads(imported.stdout)
            self.assertEqual(imported.returncode, 0, imported.stderr)
            self.assertTrue(import_report['success'])
            self.assertEqual(json.loads(v1_path.read_text())['version'], 1)

            exported = subprocess.run(
                [
                    sys.executable, str(HERE / 'rig_tools.py'), str(v1_path),
                    '--r7-export', '--output', str(r7_path), '--json',
                ],
                capture_output=True, text=True,
            )
            export_report = json.loads(exported.stdout)
            self.assertEqual(exported.returncode, 0, exported.stderr)
            self.assertTrue(export_report['success'])
            self.assertEqual(json.loads(r7_path.read_text()), source)
            self.assertEqual(source_path.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
