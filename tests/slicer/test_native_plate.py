"""Offline regressions; optional replay of a private, previously sliced plate."""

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
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pydantic import ConfigDict, validate_call
import trimesh

import fabrication
import native_plate as n
import plate_audit as check


class NativePlate(unittest.TestCase):
    def test_host_gate(self):
        with patch.dict(os.environ, {'SNAPPY_ENABLE_SLICE': '0'}):
            self.assertNotIn('slice_plate', fabrication.tools())
            with self.assertRaises(ValueError):
                n.discover_presets()
        with patch.dict(os.environ, {'SNAPPY_ENABLE_SLICE': '1', 'SNAPPY_SLICER_CONFIG': 'example'}):
            self.assertIn('discover_presets', fabrication.tools())
            self.assertIn('slice_plate', fabrication.tools())

    def test_inventory(self):
        p, f = next(iter(n.PROCESSES)), next(iter(n.FILAMENTS))
        rows = [dict(name=n.MACHINE, nozzle=['0.4']*4),
                dict(name=p, height=n.PROCESSES[p], compatible=[n.MACHINE]),
                dict(name=f, material=['PLA'], compatible=[n.MACHINE])]
        c = dict(install_dir=r'C:\Example', slot_colors=['#ffffff']*4)
        with patch.object(n.native, 'powershell') as query:
            query.return_value = json.dumps(rows)
            self.assertEqual(n.inventory(c)['processes'], {p: .08})
            for key, bad in [('material', ['PETG']), ('compatible', ['Other'])]:
                query.return_value = json.dumps([*rows[:2], dict(rows[2], **{key: bad})])
                with self.assertRaises(ValueError):
                    n.inventory(c)

    def test_strict_requests(self):
        fn = validate_call(config=ConfigDict(strict=True))(n.slice_plate)
        request = dict(manifest='Plate.json', sha256='a'*64, process=next(iter(n.PROCESSES)),
                       filaments=[next(iter(n.FILAMENTS))]*4, execute=True)
        with patch.object(n, 'read_plate') as read:
            for change in (dict(execute=1), dict(execute=False), dict(send=True), dict(slot=4),
                           dict(process='../arbitrary'), dict(filaments=['unknown']*4), dict(filaments=[])):
                with self.assertRaises(ValueError):
                    invalid: dict = {**request, **change}
                    fn(**invalid)
            read.assert_not_called()

    def test_sparse_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            entries = [(SimpleNamespace(assemble_index=i, slot=i), bytes([i])) for i in (1, 4)]
            self.assertEqual(n.stage(out, r'C:\Job', entries), ['part1.stl', 'part4.stl'])
            plate = json.loads((out/'assemble.json').read_bytes())['plates'][0]
            self.assertFalse(plate['need_arrange'])
            self.assertEqual([o['assemble_index'] for o in plate['objects']], [[1], [4]])
            self.assertEqual((out/'part4.stl').read_bytes(), bytes([4]))
            for o in plate['objects']:
                self.assertEqual(o['filaments'], o['assemble_index'])
                self.assertEqual(o['pos_x'] + o['pos_y'] + o['pos_z'], [0, 0, 0])

    def test_lost_outline(self):
        body = SimpleNamespace(id='cube', snow=None)
        raw = trimesh.creation.box([10, 10, 2]).export(file_type='stl')
        corners = [(-5,-5), (-5,5), (5,5), (5,-5), (-5,-5)]
        lines = list(zip(corners, corners[1:]))
        self.assertEqual(check.footprint(body, raw, lines, .2)['first_segments'], 4)
        with self.assertRaisesRegex(ValueError, 'Lost first-layer'):
            check.footprint(body, raw, lines[:-1], .2)
        body.snow = True
        with self.assertRaisesRegex(ValueError, 'hanging hole'):
            check.footprint(body, raw, lines, .2)

    @unittest.skipUnless(os.getenv('SNAPPY_REPLAY_ARGS'), 'Private native replay not configured')
    def test_replay(self):
        args = json.loads(Path(os.environ['SNAPPY_REPLAY_ARGS']).read_bytes())
        receipt = json.loads(Path(os.environ['SNAPPY_REPLAY_RESULT']).read_bytes())
        entries = n.read_plate(args['manifest'], args['sha256'])
        gcode = Path(receipt['gcode'])
        c = dict(process=args['process'], slot_colors=receipt['slot_colors'])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out/'remote').mkdir()
            for f in gcode.parents[1].glob('filament*.json'):
                (out/'remote'/f.name).write_bytes(f.read_bytes())
            path = out/'copy.gcode'
            raw = gcode.read_bytes()
            path.write_bytes(raw)
            result = check.audit(path, out, entries, c, args['filaments'])
            self.assertEqual(result['objects'], receipt['objects'])
            self.assertEqual(result['sha256'], receipt['sha256'])
            for old, new in [(b'CENTER=', b'CENTER=9'), (b'; layer_height = ', b'; layer_height = 9'),
                             (b'SM_PRINT_FLOW_CALIBRATE EXTRUDER=1', b'; omitted'),
                             (b'; filament_settings_id = ', b'; filament_settings_id = other'),
                             (b'EXCLUDE_OBJECT_START NAME=', b'; removed '),
                             (b'M190 S', b'M190 S9')]:
                self.assertIn(old, raw)
                path.write_bytes(raw.replace(old, new, 1))
                with self.assertRaises(ValueError, msg=str(old)):
                    check.audit(path, out, entries, c, args['filaments'])
