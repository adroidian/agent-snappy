"""Original tetrahedron fixtures; no printer credentials or slicer required."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from fabrication import inspect_3mf
from project_3mf import MAIN, PROJECT, SETTINGS, SLICE, MIB, palette

ROOT = Path(__file__).resolve().parents[2]
MESH = '''<mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/>
<vertex x="0" y="2" z="0"/><vertex x="0" y="0" z="2"/></vertices><triangles>
<triangle v1="0" v2="2" v3="1"/><triangle v1="0" v2="1" v3="3"/>
<triangle v1="1" v2="2" v3="3"/><triangle v1="2" v2="0" v3="3"/></triangles></mesh>'''
MODEL = f'''<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" unit="millimeter">
<metadata name="LicenseTerms">Example only</metadata><resources><object id="1" name="Tile">{MESH}</object>
</resources><build><item objectid="1"/></build></model>'''
MULTI = MODEL.replace('<triangle ', '<triangle paint_color="04" ', 1).replace(
    '</resources>', '<object id="2"><components><component objectid="1"/></components></object></resources>').replace(
    '</build>', '<item objectid="2"/></build>')
CONFIG = '''<config><object id="2"><metadata key="extruder" value="1"/>
<part id="1"><metadata key="name" value="Tip"/><metadata key="extruder" value="2"/></part></object>
<plate><metadata key="plater_id" value="3"/><model_instance><metadata key="object_id" value="2"/></model_instance></plate>
<plate><metadata key="plater_id" value="7"/><model_instance><metadata key="object_id" value="1"/></model_instance></plate></config>'''
PROJECT_FILES = {MAIN: MULTI, SETTINGS: CONFIG, SLICE: '<config><plate><metadata key="prediction" value="91"/></plate></config>',
                 PROJECT: json.dumps({'filament_colour': ['#112233', '#abcdef'], 'filament_type': ['PLA','PETG']})}


def make(path, files):
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/></Types>')
        archive.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" Target="/3D/3dmodel.model"/></Relationships>')
        for name, raw in files.items():
            archive.writestr('3D/3dmodel.model' if name == MAIN else name, raw)


class Inspection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)/'assets'
        self.work.mkdir()
        self.path = self.work/'item.3mf'
        self.env = {'SNAPPY_OUTPUT': str(self.work), 'PATH': os.environ['PATH']}
        self.enterContext(patch.dict(os.environ, self.env))

    def test_plain(self):
        make(self.path, {MAIN: MODEL})
        result = inspect_3mf(self.path.name)
        self.assertEqual(result['triangles'], 4)
        self.assertEqual(result['objects'][0]['name'], 'Tile')
        self.assertFalse(result['mapping_proposal'] or result['paint_or_face_properties'])
        self.assertEqual(result['license_claims'], ['Example only'])

    def test_too_many_colors(self):
        make(self.path, {MAIN: MODEL, PROJECT: json.dumps({'filament_colour': ['#ABCDEF']*5})})
        rows = inspect_3mf(self.path.name)['mapping_proposal']
        self.assertEqual([r['slot'] for r in rows], [1,2,3,4,None])
        self.assertIsNone(rows[-1]['gcode_tool'])

    def test_invalid(self):
        link = ZipInfo('link')
        link.external_attr = 0o120777 << 16
        for extra in [{MAIN: '<model>'}, {MAIN: '<!DOCTYPE model [<!ENTITY e "x">]>'+MODEL},
                      {MAIN: MODEL.replace('objectid="1"','objectid="9"')}, {MAIN: '<model/>'},
                      {'../out': 'no'}, {'/absolute': ''}, {'bad\\name': ''}, {'3D/3DMODEL.model': MODEL},
                      {link:'foo'}, {PROJECT:'{"a":1,"a":2}'}, {PROJECT:'{"filament_type":"PLA"}'},
                      {SETTINGS: '<config>'}, {SLICE:'<a>'*50+'</a>'*50}, {'bomb': b'X'*MIB},
                      {PROJECT: ' '* (MIB+1)}, {str(k): '' for k in range(512)}]:
            with self.subTest(keys=list(extra)[:2]):
                make(self.path, {MAIN: MODEL, **extra})
                with self.assertRaises(ValueError):
                    inspect_3mf(self.path.name)
        make(self.path, {'other': 'nothing'})
        with self.assertRaises(ValueError):
            inspect_3mf(self.path.name)
        self.assertFalse((self.work.parent/'out').exists())

    def test_boundaries(self):
        for n in (31, 32, 1000):
            raw = ('{"x":' + '['*n + '"[]"' + ']'*n + '}').encode()
            if n == 31:
                self.assertEqual(palette(raw), ([], []))
            else:
                with self.assertRaises(ValueError):
                    palette(raw)
        with self.path.open('wb') as stream:
            stream.truncate(50_000_001)
        with self.assertRaisesRegex(ValueError, 'too large'):
            inspect_3mf(self.path.name)
        outside = self.work.parent/'outside.3mf'
        make(outside, {MAIN: MODEL})
        with self.assertRaises(ValueError):
            inspect_3mf('../outside.3mf')
        if os.name == 'posix':
            (self.work/'link.3mf').symlink_to(outside)
            with self.assertRaises(ValueError):
                inspect_3mf('link.3mf')

    async def test_real_interfaces(self):
        make(self.path, PROJECT_FILES)
        before = self.path.read_bytes()
        args = {'file': self.path.name}
        command = [sys.executable, str(ROOT/'fabrication.py'), 'inspect_3mf']
        cli = json.loads(subprocess.check_output(command+[json.dumps(args)], env=self.env))
        self.assertEqual(cli['sha256'], hashlib.sha256(before).hexdigest())
        self.assertEqual(cli['objects'][1]['parts'][0]['filament'], 2)
        self.assertEqual(cli['plates'][0]['object_ids'], [2])
        self.assertEqual([p['id'] for p in cli['plates']], [3,7])
        self.assertEqual(cli['source_predictions'], ['91'])
        self.assertTrue(cli['paint_or_face_properties'] and cli['requires_review'])
        self.assertFalse(cli['printer_contact'] or cli['print_authorized'])
        self.assertEqual(cli['mapping_proposal'][1], dict(filament=2, slot=2, gcode_tool=1, color='#abcdef', material='PETG'))
        (self.work/'bad.3mf').write_bytes(before[:-12])
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=self.env)
        async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            self.assertIn('inspect_3mf', names)
            self.assertFalse(names.intersection({'stage_print','start_print','get_printer_status'}))
            result = await client.call_tool('inspect_3mf', args)
            self.assertFalse(result.model_dump(by_alias=True)['isError'])
            text = result.content[0]
            assert isinstance(text, TextContent)
            self.assertEqual(json.loads(text.text), cli)
            for bad in [{'file':'bad.3mf'}, {**args, 'execute':True}, {**args, 'print_authorized':True}]:
                rejected = await client.call_tool('inspect_3mf', bad)
                self.assertTrue(rejected.model_dump(by_alias=True)['isError'], bad)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.work.iterdir()), ['bad.3mf','item.3mf'])
