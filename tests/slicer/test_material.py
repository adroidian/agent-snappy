"""Generated controls and real CLI/stdio agreement, without a printer."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent
from fabrication import Slice, estimate_material

ROOT = Path(__file__).resolve().parents[2]
PRICES = {'T0': {'price': 20, 'net_g': 1000}, 'T1': {'price': 15, 'net_g': 500}}
MOVES = '''; filament_diameter: 2,2
; filament_density: 1,2
M83
T0
G1 E1
;TYPE:Outer wall
G1 X5 E10
G1 X6 E-2
T1
;TYPE:Support interface
G2 I5 E4
T0
G92 E0
;TYPE:Prime tower
G1 E1
G3 X2 E4
;TYPE:Unknown wall
G1 E5
'''


async def parity(env, args):
    cli = [sys.executable, str(ROOT/'fabrication.py'), 'estimate_material']
    expected = json.loads(subprocess.check_output(cli + [json.dumps(args)], env=env))
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=env)
    async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
        await client.initialize()
        assert 'estimate_material' in {t.name for t in (await client.list_tools()).tools}
        result = await client.call_tool('estimate_material', args)
        content = result.content[0]
        assert isinstance(content, TextContent)
        assert not result.model_dump(by_alias=True)['isError'] and json.loads(content.text) == expected
        for change in ({'print': True}, {'slices': []}, {'slices': [{'file':'a.gcode','repeats':True}]},
                       {'slices': [{'file':'a.gcode','spools':{'T0':{'price':1,'net_g':0}}}]}):
            invalid = {**args, **change}
            refusal = await client.call_tool('estimate_material', invalid)
            assert refusal.model_dump(by_alias=True)['isError']
            assert subprocess.run(cli + [json.dumps(invalid)], env=env, capture_output=True).returncode == 2
    return expected


class Materials(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.env = {'SNAPPY_OUTPUT':folder, 'PATH':os.environ['PATH'], 'TMPDIR':folder}
        self.enterContext(patch.dict(os.environ, self.env))
        self.file = Path(folder)/'a.gcode'

    def report(self, text, **options):
        self.file.write_text(text)
        return estimate_material([Slice(file=self.file.name, **options)], 'USD')['slices'][0]

    def test_roles_and_independent_retractions(self):
        report = self.report(MOVES, spools=PRICES)
        self.assertEqual(report['tool_changes'], 2)
        a, b = report['heads']
        self.assertEqual((a['explicit_mm'], a['recovered_mm'], b['explicit_mm']), (19, 2, 4))
        self.assertEqual({k:v['mm'] for k,v in a['explicit_by_role'].items()},
                         dict(model=10, supports=None, purge=3, unclassified=6))
        self.assertAlmostEqual(b['explicit_by_role']['supports']['g'], 8*math.pi/1000)
        self.assertAlmostEqual(report['plate']['g'], 27*math.pi/1000)
        self.assertEqual(a['basis'], 'explicit_motion_only')

    def test_absolute_global_e_reset_and_mode_switch(self):
        report = self.report('T0\nM82\nG92 E100\nG1 E110\nG1 E106\nT1\nG1 E111\nT0\nG92 E0\nG1 E6\nM83\nG1 E1\nM82\nG1 E9')
        self.assertEqual([h['explicit_mm'] for h in report['heads']], [15, 5])
        self.assertIsNone(report['plate']['g'])

    def test_unknowns(self):
        for code in ('', 'T0\nG1 E9', 'M83\nG1 E5', 'M82\nT0\nG1 E100', 'SM_PRINT_AUTO_FEED EXTRUDER=3'):
            report = self.report(code)
            self.assertIsNone(report['plate']['cost'])
            self.assertIsNone(report['plate']['g'])
        report = self.report('; filament used [g] = 3, 4', spools={'T0':PRICES['T0']})
        self.assertIsNone(report['batch']['cost'])
        self.assertEqual(report['heads'][0]['cost'], .06)
        self.assertIsNone(report['heads'][0]['explicit_mm'])

    def test_reconcile(self):
        common = '; filament used [g] = 3, 4\n; total filament used [g] = '
        self.assertEqual(self.report(common+'7.01')['footer']['status'], 'within_rounding')
        report = self.report(common+'7.02', spools=PRICES)
        self.assertEqual(report['footer']['status'], 'mismatch')
        self.assertIsNone(report['plate']['cost'])
        self.assertIsNone(report['plate']['g'])
        report = self.report(MOVES+'; filament used [mm] = 22,4')
        self.assertIn('explicit_length_differs_from_footer', report['flags'])
        self.assertEqual(report['heads'][0]['explicit_minus_footer_mm'], -3)

    def test_refuse(self):
        for code in ('T4', 'G20', 'G10', 'M200 D2', 'G1 Enan', '; filament used [g] = -2',
                     '; filament used [g] = 1\n; filament used [g] = 2', ';' * 65537):
            with self.assertRaises(ValueError):
                self.report(code)
        for key in ('T4', '1', 't0'):
            with self.assertRaises(ValueError):
                Slice.model_validate(dict(file='a.gcode', spools={key: PRICES['T0']}))
        with self.assertRaises(ValueError):
            estimate_material([Slice.model_validate(dict(file='a.gcode', spools=PRICES))])
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))/'out.gcode'
        outside.write_text(MOVES)
        self.file.with_name('link.gcode').symlink_to(outside)
        with self.assertRaises(ValueError):
            estimate_material([Slice(file='link.gcode')])

    async def test_cli_and_stdio(self):
        self.file.write_text('; filament used [g] = 10,5')
        self.file.with_name('b.gcode').write_text('; filament used [g] = 18,8')
        args = dict(currency='USD', slices=[dict(file='a.gcode', repeats=2, spools=PRICES),
                                           dict(file='b.gcode', units_on_plate=2, spools=PRICES)])
        output = await parity(self.env, args)
        a, b = output['slices']
        self.assertFalse(output['printer_contact'] or output['print_authorized'])
        self.assertEqual(a['sha256'], hashlib.sha256(self.file.read_bytes()).hexdigest())
        self.assertEqual(a['batch'], dict(kind='linear_repeat_estimate', units=2, repeats=2, g=30, cost=.7))
        self.assertEqual(a['heads'][1]['batch'], dict(g=10, cost=.3))
        self.assertEqual(b['plate']['kind'], 'actual_batch_slice')
        self.assertEqual(b['batch']['cost'], .6)
        self.assertEqual(b['per_unit_minus_first'], dict(g=-2, cost=-.05))
