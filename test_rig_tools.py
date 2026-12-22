import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rig_tools import validate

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


if __name__ == '__main__':
    unittest.main()
