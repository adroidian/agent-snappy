"""Standalone tests: python -B tests/run_all.py slicer."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
if __package__:
    from slicer import audit, slice
else:
    import audit
    import slice

HERE = Path(__file__).resolve().parents[2] / 'slicer'

class AdapterTests(unittest.TestCase):
    def setUp(self):
        # Keep all test mutations inside the shipped slicer directory.
        self.tmp = tempfile.TemporaryDirectory(dir=HERE, prefix='test-work-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = slice.config_read(HERE/'config.example.json')

    def meshes(self):
        paths = []
        for role in slice.ROLES:
            p = self.root/(role+'.stl')
            p.write_text('solid test\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 10 0 0\nvertex 0 10 1\nendloop\nendfacet\nendsolid test\n')
            paths.append(p)
        return paths

    def test_prepare_mapping_and_common_transform(self):
        paths = self.meshes()
        for slots in [(3,2,1,3),(4,3,2,1)]:
            out = self.root/('job'+''.join(map(str,slots)))
            with patch.object(slice.subprocess, 'run', side_effect=AssertionError('Network forbidden')):
                slice.prepare(paths, out, self.config, slots)
            objects = json.loads((out/'assemble.json').read_text())['plates'][0]['objects']
            self.assertEqual([o['filaments'][0] for o in objects], list(slots))
            self.assertEqual({o['assemble_index'][0] for o in objects}, {1})
            self.assertEqual(len({(o['pos_x'][0],o['pos_y'][0],o['pos_z'][0]) for o in objects}), 1)
            self.assertNotIn('__SCRATCH__', (out/'run.ps1').read_text())
            self.assertIn('Environment.GetEnvironmentVariable', (out/'run.ps1').read_text())

    def test_no_overwrite(self):
        with self.assertRaises(FileExistsError):
            slice.prepare(self.meshes(), self.root, self.config)

    def test_invalid_slots(self):
        for slots in [(0,2,1,3),(5,2,1,3),(3,2,1),(True,2,1,3)]:
            with self.assertRaises(ValueError): slice.slots_valid(slots)

    def test_binary_stl(self):
        p = self.root/'test.stl'
        p.write_bytes(b'\0'*80 + struct.pack('<I',1) + struct.pack('<12fH',0,0,1,0,0,0,2,0,0,0,2,1,0))
        self.assertEqual(slice.bounds(p), [[0,0,0],[2,2,1]])

    def test_nonfinite_stl(self):
        p = self.root/'bad.stl'; p.write_text('vertex 1e999 0 0')
        with self.assertRaises(ValueError): slice.bounds(p)

    def test_config_rejects_host_options_and_relative_paths(self):
        for change in [dict(ssh_target='-oProxyCommand=bad'),dict(remote_root='relative'),dict(machine='../bad')]:
            p = self.root/'config.json'; p.write_text(json.dumps(dict(self.config, **change)))
            with self.assertRaises(ValueError): slice.config_read(p)

    def test_archive_traversal(self):
        for member in ['../escape', '/escape', 'C:/escape', '..\\escape']:
            p = self.root/'bad.zip'
            with zipfile.ZipFile(p,'w') as z: z.writestr(member, 'bad')
            with self.assertRaises(ValueError): slice.unpack(p, self.root/'remote')

    def test_cli_prepare_never_ssh(self):
        paths = self.meshes()
        args = ['slice.py','--config',str(HERE/'config.example.json'),'--out',str(self.root/'cli')]
        for role,p in zip(slice.ROLES,paths): args.extend(['--'+role,str(p)])
        with patch.object(sys,'argv',args), patch.object(slice.subprocess,'run',side_effect=AssertionError('No remote commands')):
            slice.main()
        self.assertTrue((self.root/'cli/assemble.json').is_file())

class ParserTests(unittest.TestCase):
    def test_absolute_e_retractions_comments_and_reset(self):
        text = 'T2 ; tool\nG90\nM82\nG1 X0 Y0 Z0.25\n; printing object test\nG1 X1 E1\nG1 X2 E0.5\nG92 E0\nG1 X3 E1\n; stop printing object test\nG1 X4 E2\n'
        tools, paths = audit.extrusion_paths(text)
        self.assertEqual(tools, {2}); self.assertEqual(len(paths[2]),2)

    def test_reject_unknown_tool_and_macro(self):
        for text in ['T9','ACTIVATE_EXTRUDER EXTRUDER=x','T2 nonsense']:
            with self.assertRaises(ValueError): audit.extrusion_paths(text)

    def test_reject_arc_extrusion(self):
        with self.assertRaises(ValueError):
            audit.extrusion_paths('T1\nM83\nG1 X0 Y0 Z1\n; printing object x\nG2 X1 Y1 E1')

    def test_wrong_mapping(self):
        with self.assertRaises(ValueError): audit.separate([[],[],[(0,0,1,1,1)],[]], (3,3,1,3),140)

    def test_crossing_split(self):
        with self.assertRaises(ValueError): audit.separate([[],[],[(0,139,1,141,1)],[]], (3,2,1,3),140)

@unittest.skipUnless(os.environ.get('WINTER_FIXTURE'), 'Set WINTER_FIXTURE to existing Winter-RBW folder for real offline integration')
class WinterFixtureTests(unittest.TestCase):
    def test_real_fixture_and_wrong_qr_denial(self):
        folder = Path(os.environ['WINTER_FIXTURE'])
        expected = json.loads((folder/'Job.json').read_text())['song']
        gcode = folder/'native/remote/out/plate_1.gcode'
        with tempfile.TemporaryDirectory(dir=HERE,prefix='fixture-work-') as d:
            out = Path(d)/'audit'
            with patch('socket.socket',side_effect=AssertionError('Network forbidden')):
                result = audit.audit(gcode,out,expected,receipt=folder/'native/remote/receipt.json')
                self.assertEqual(result['extruding_moves'], [2740,4485,605,15866])
                self.assertEqual(result['gaussian_kernels_passed'], [3,5,7])
                with self.assertRaisesRegex(ValueError, 'payload mismatch'):
                    audit.audit(gcode,Path(d)/'wrong',expected+'wrong')
            # Exercise the shipped CLI too, not just imported functions.
            p = subprocess.run([sys.executable,'-B',str(HERE/'audit.py'),'--gcode',str(gcode),'--expected-qr',expected,'--out',str(Path(d)/'cli')],capture_output=True,text=True)
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertFalse(json.loads(p.stdout)['printer_contact'])

if __name__ == '__main__':
    unittest.main()
