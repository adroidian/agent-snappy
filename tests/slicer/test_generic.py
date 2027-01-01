"""Offline contract tests; no Windows host, device, or private config is used."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import base64
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

if __package__:
    from slicer import generic
else:
    import generic


class GenericTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.model = self.root / 'a model.stl'
        self.model.write_text('solid test\nfacet normal 0 0 1\nouter loop\n'
                              'vertex -10 -20 -2\nvertex 10 -20 -2\nvertex -10 20 8\n'
                              'endloop\nendfacet\nendsolid test\n')
        self.config = self.root / 'trusted.json'
        self.config.write_text(json.dumps({
            'ssh_target': 'windows-slicer',
            'install_dir': r'C:\Program Files\Snapmaker_Orca',
            'remote_root': r'D:\Slicer Jobs',
        }))
        self.out = self.root / 'new output'
        # Every test fails on accidental unmocked network/process execution.
        self.process = patch('subprocess.run', side_effect=AssertionError('Offline tests: no subprocess'))
        self.process.start()
        self.addCleanup(self.process.stop)
        self.network = patch('socket.socket', side_effect=AssertionError('Offline tests: no network'))
        self.network.start()
        self.addCleanup(self.network.stop)

    def run_slice(self, **kwargs):
        return generic.slice_model(self.model, self.out, self.config, **kwargs)

    def archive(self, exit_code=0, names=('plate_1.gcode',), size=200, member=None):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as z:
            z.writestr('receipt.json', json.dumps({'exit_code': exit_code}).encode('utf-8-sig'))
            for name in names:
                z.writestr('out/' + name, ';' + 'G' * (size - 1))
            if member:
                z.writestr(member, 'bad')
        return base64.b64encode(stream.getvalue())

    def fake_execute(self, data=None):
        return patch.object(generic._native, 'powershell',
                            side_effect=[b'', b'native log', data if data is not None else self.archive()])

    def test_default_is_offline_and_single_model(self):
        original = self.model.read_bytes()
        result = self.run_slice()
        self.assertEqual(result['stage'], 'prepared-offline')
        self.assertIsNone(result['gcode'])
        self.assertFalse(result['printer_contact'])
        self.assertEqual((result['filament_slot'], result['gcode_tool']), (1, 0))
        self.assertEqual(Path(result['output']), self.out.resolve())
        json.dumps(result)
        self.assertEqual(self.model.read_bytes(), original)
        self.assertEqual((self.out / 'model.stl').read_bytes(), original)
        assembly = json.loads((self.out / 'assemble.json').read_text())
        objects = assembly['plates'][0]['objects']
        self.assertEqual(len(objects), 1)
        self.assertEqual(objects[0]['filaments'], [1])
        self.assertEqual([objects[0][key][0] for key in ('pos_x', 'pos_y', 'pos_z')], [135.5, 136.0, 2.0])
        script = (self.out / 'run.ps1').read_text()
        self.assertNotRegex(script, r'__(SCRATCH|INSTALL|MACHINE|PROCESS|FILAMENT|COLORS)__')
        self.assertIn("$filament['from']='user'", script)
        self.assertIn("$filament['name']='Snappy Generic Slot '+($i+1)", script)
        self.assertIn('--load-assemble-list', script)
        self.assertNotIn('Winter', script)
        self.assertNotIn('First Snow', script)

    def test_all_physical_slots(self):
        for slot in range(1, 5):
            with self.subTest(slot=slot):
                result = generic.slice_model(self.model, self.root / str(slot), self.config, slot=slot)
                assembly = json.loads((Path(result['output']) / 'assemble.json').read_text())
                self.assertEqual(assembly['plates'][0]['objects'][0]['filaments'], [slot])
                self.assertEqual(result['gcode_tool'], slot - 1)

    def test_invalid_slots_and_execute_type(self):
        for slot in (0, 5, -1, True, 1.0, '1', None):
            with self.subTest(slot=slot), self.assertRaises(ValueError):
                self.run_slice(slot=slot)
        for execute in ('false', 1, None):
            with self.assertRaises(ValueError):
                self.run_slice(execute=execute)
        self.assertFalse(self.out.exists())

    def test_output_must_be_new(self):
        self.out.mkdir()
        marker = self.out / 'keep'
        marker.write_text('unchanged')
        with self.assertRaises(FileExistsError):
            self.run_slice()
        self.assertEqual(marker.read_text(), 'unchanged')

    def test_binary_stl(self):
        self.model.write_bytes(b'\0' * 80 + struct.pack('<I', 1)
                               + struct.pack('<12fH', 0, 0, 1, 0, 0, 0, 2, 0, 0, 0, 2, 1, 0))
        self.assertEqual(self.run_slice()['stage'], 'prepared-offline')

    def test_invalid_geometry_does_not_create_output(self):
        for content in ('solid empty\nendsolid', 'vertex 1e999 0 0',
                        'vertex 0 0 0\nvertex 231 1 1',
                        'vertex 0 0 0\nvertex 1 1 266',
                        'vertex 0 0 0\nvertex 1 1 0'):
            with self.subTest(content=content):
                self.model.write_text(content)
                with self.assertRaises(ValueError):
                    self.run_slice()
                self.assertFalse(self.out.exists())

    def test_missing_or_wrong_extension_input(self):
        with self.assertRaises(FileNotFoundError):
            generic.slice_model(self.root / 'missing.stl', self.out, self.config)
        wrong = self.root / 'input.obj'
        wrong.write_bytes(self.model.read_bytes())
        with self.assertRaises(ValueError):
            generic.slice_model(wrong, self.out, self.config)
        self.assertFalse(self.out.exists())

    def test_bad_config_does_not_create_output(self):
        data = json.loads(self.config.read_text())
        for changes in ({'ssh_target': '-oProxyCommand=bad'}, {'remote_root': 'relative'},
                        {'machine': '../escape'}):
            self.config.write_text(json.dumps(dict(data, **changes)))
            with self.assertRaises(ValueError):
                self.run_slice()
            self.assertFalse(self.out.exists())

    def test_execution_transfers_generic_files_and_returns_absolute_gcode(self):
        with self.fake_execute() as ps, patch.object(generic.subprocess, 'run') as scp:
            result = self.run_slice(slot=4, execute=True)
        self.assertEqual(ps.call_count, 3)
        self.assertEqual(scp.call_count, 3)
        self.assertEqual([Path(c.args[0][-2]).name for c in scp.call_args_list],
                         ['model.stl', 'assemble.json', 'run.ps1'])
        for call in scp.call_args_list:
            self.assertTrue(call.kwargs['check'])
            self.assertIn('BatchMode=yes', call.args[0])
        self.assertEqual(result['stage'], 'native-sliced')
        gcode = Path(result['gcode'])
        self.assertTrue(gcode.is_absolute())
        self.assertEqual(gcode, (self.out / 'remote/out/plate_1.gcode').resolve())
        self.assertEqual(gcode.stat().st_size, 200)
        self.assertFalse(result['slice_inspected'])
        self.assertFalse(result['printer_contact'])
        self.assertFalse(result['physical_print_verified'])
        json.dumps(result)

    def test_failed_or_ambiguous_native_outputs_rejected(self):
        for i, data in enumerate((self.archive(exit_code=1), self.archive(exit_code=False),
                                  self.archive(names=()), self.archive(size=10),
                                  self.archive(names=('a.gcode', 'b.gcode')),
                                  self.archive(member='../escape'))):
            with self.subTest(case=i), self.fake_execute(data), patch.object(generic.subprocess, 'run'):
                with self.assertRaises(ValueError):
                    generic.slice_model(self.model, self.root / str(i), self.config, execute=True)
        self.assertFalse((self.root / 'escape').exists())

    def test_transport_error_is_not_success(self):
        with patch.object(generic._native, 'powershell', side_effect=TimeoutError('offline mock')):
            with self.assertRaises(TimeoutError):
                self.run_slice(execute=True)
        self.assertTrue((self.out / 'inputs.json').is_file())


if __name__ == '__main__':
    unittest.main()
