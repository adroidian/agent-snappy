"""Generated assemblies plus an optional, digest-pinned slicer interoperability test."""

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
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent
import numpy as np

from assembly import CORE, PROD
from fabrication import Filament, convert_3mf, inspect_3mf
from test_3mf import ROOT, MAIN, PROJECT, SETTINGS, MODEL, MESH, make

OTHER = '3D/Objects/body.model'
SUB = f'<model xmlns="{CORE}" unit="centimeter"><resources><object id="1">{MESH}</object></resources></model>'
BUILD = f'''<model xmlns="{CORE}" xmlns:p="{PROD}" unit="centimeter" requiredextensions="p">
<resources><object id="2">{MESH}</object>
<object id="3"><components><component objectid="1" p:path="/{OTHER}" transform="1 0 0 0 1 0 0 0 1 2 0 2"/></components></object>
<object id="4"><components><component objectid="2"/><component objectid="3"/></components></object></resources>
<build><item objectid="4" transform="0 1 0 -1 0 0 0 0 1 5 4 0"/>
<item objectid="4" transform="1 0 0 0 1 0 0 0 1 8 6 0"/></build></model>'''
CFG = '''<config><object id="4"><metadata key="extruder" value="1"/>
<part id="1" subtype="normal_part"><metadata key="extruder" value="2"/></part></object>
<plate><metadata key="plater_id" value="7"/><model_instance><metadata key="object_id" value="4"/>
<metadata key="instance_id" value="1"/></model_instance></plate>
<plate><metadata key="plater_id" value="9"/><model_instance><metadata key="object_id" value="4"/>
<metadata key="instance_id" value="0"/></model_instance></plate></config>'''
PAL = {'filament_colour': ['#445566', '#112233'], 'filament_type': ['PETG', 'PLA']}
FILES = {MAIN: BUILD, OTHER: SUB, SETTINGS: CFG, PROJECT: json.dumps(PAL)}
SLOTS = [Filament(source=2), Filament(source=1)]


def read_assignments(path):
    # Separate XML reader; use output component IDs rather than metadata order.
    with ZipFile(path) as z:
        model = ET.fromstring(z.read('3D/3dmodel.model'))
        config = ET.fromstring(z.read('Metadata/model_settings.config'))
        output = []
        for i in model.findall('{*}build/{*}item'):
            oid = i.attrib['objectid']
            obj = model.find(f'{{*}}resources/{{*}}object[@id="{oid}"]')
            settings = config.find(f'object[@id="{oid}"]')
            assert obj is not None and settings is not None
            default = settings.find('metadata[@key="extruder"]')
            assert default is not None
            for c in obj.findall('{*}components/{*}component'):
                pid = c.attrib['objectid']
                override = settings.find(f'part[@id="{pid}"]/metadata[@key="extruder"]')
                output.append((pid, int((default if override is None else override).attrib['value'])))
        return output


class Conversion(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder)/'source.3mf'
        self.env = {'SNAPPY_OUTPUT': folder, 'PATH': os.environ['PATH']}
        self.enterContext(patch.dict(os.environ, self.env))
        make(self.path, FILES)

    def test_placement_review(self):
        from convert_3mf import placement_review

        def group(x, z):
            return {'parts': [{'bounds_mm': [[x, 1, z], [x+5, 6, z+5]]}]}

        self.assertEqual(placement_review([group(0.5, 0), group(6, 0)]), [])
        self.assertEqual(placement_review([group(0, 1), group(5, 0)]),
                         ['floating_instance', 'instance_xy_boxes_touch_or_overlap', 'outside_stock_u1_xy'])

    async def test_interfaces(self):
        original = self.path.read_bytes()
        rows = inspect_3mf(self.path.name)['instances']
        self.assertEqual([i['plate_id'] for i in rows], [9, 7])
        self.assertEqual(rows[0]['parts'][1]['bounds_mm'], [[30, 60, 20], [50, 80, 40]])
        self.assertEqual(rows[1]['parts'][1]['bounds_mm'], [[100, 60, 20], [120, 80, 40]])
        args = dict(file=self.path.name, slots=[{'source': 2}, {'source': 1}], plate=9)
        cmd = [sys.executable, str(ROOT/'fabrication.py'), 'convert_3mf']
        cli = json.loads(subprocess.check_output(cmd+[json.dumps(args)], env=self.env))
        self.assertEqual(cli['source_sha256'], hashlib.sha256(original).hexdigest())
        self.assertFalse(cli['printer_contact'] or cli['print_authorized'])
        self.assertEqual(cli['source_build_indices'], [0])
        self.assertEqual(cli['placement_flags'], [])
        self.assertEqual(read_assignments(cli['output']), [('1', 2), ('2', 1)])
        with ZipFile(cli['output']) as z:
            self.assertEqual(len(z.namelist()), 5)
            config = json.loads(z.read('Metadata/project_settings.config'))
            self.assertEqual(config['filament_type'], ['PLA', 'PETG'])
            self.assertEqual(config['filament_colour'], ['#112233', '#445566'])
            model = ET.fromstring(z.read('3D/3dmodel.model'))
            self.assertEqual(model.attrib['unit'], 'millimeter')
            points = model.findall('{*}resources/{*}object[@id="2"]/{*}mesh/{*}vertices/{*}vertex')
            self.assertEqual([[float(p.attrib[k]) for k in 'xyz'] for p in points],
                             [[50,60,20], [50,80,20], [30,60,20], [50,60,40]])
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=self.env)
        async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
            await client.initialize()
            self.assertIn('convert_3mf', {t.name for t in (await client.list_tools()).tools})
            result = await client.call_tool('convert_3mf', args)
            text = result.content[0]
            assert isinstance(text, TextContent)
            remote = json.loads(text.text)
            self.assertNotEqual(remote.pop('output'), cli.pop('output'))
            self.assertEqual(remote, cli)
            for change in [dict(plate=True), dict(print_authorized=True), dict(execute=True), dict(plate=2),
                           dict(slots=[{'source':1,'start':True}]), dict(slots=[{'source':1},{'source':1}])]:
                refusal = await client.call_tool('convert_3mf', {**args, **change})
                self.assertTrue(refusal.model_dump(by_alias=True)['isError'])
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(len(list(self.path.parent.glob('build-*'))), 2)

    def test_refusals(self):
        for extra in [
            {'Metadata/plate_1.gcode': 'M112'}, {'run.py': 'pass'}, {'Metadata/other.config': '{}'},
            {PROJECT: json.dumps(dict(PAL, post_process='x'))}, {PROJECT: json.dumps(dict(PAL, machine_start_gcode='x'))},
            {SETTINGS: CFG.replace('normal_part','negative_part')},
            {PROJECT: json.dumps(dict(PAL, filament_colour=['#FFFFFF']))},
            {SETTINGS: CFG.replace('<config>', '<config>run a script')},
            {SETTINGS: CFG.replace('key="extruder"','key="start_gcode"',1)},
            {SETTINGS: CFG.replace('part id="1"', 'part id="3"')},
            {SETTINGS: CFG.replace('instance_id" value="1','instance_id" value="0')},
            {SETTINGS: CFG.replace('extruder" value="1','extruder" value="0')},
            {SETTINGS: CFG.replace('</object>', '<part id="1"/></object>')},
            {OTHER: SUB.replace('<triangle ', '<triangle paint_color="04" ',1)},
            {OTHER: SUB.replace('<triangle ', '<triangle p1="0" ',1)},
            {OTHER: SUB.replace('v2="2"','v2="8"')}, {OTHER: SUB.replace('x="0"','x="NaN"')},
            {MAIN: BUILD.replace('objectid="3"','objectid="4"')}, {MAIN: BUILD.replace('body.model','absent.model')},
            {MAIN: BUILD.replace('5 4 0','5 4')}, {MAIN: BUILD.replace('5 4 0','50 4 0')},
            {MAIN: BUILD.replace('5 4 0','5 4 inf')}, {MAIN: BUILD.replace('centimeter','furlong')},
            {MAIN: BUILD.replace('0 1 0 -1','0 0 0 -1')}, {MAIN: BUILD.replace('<item ', '<item printable="0" ',1)},
        ]:
            with self.subTest(change=list(extra)):
                make(self.path, {**FILES, **extra})
                with self.assertRaises(ValueError):
                    convert_3mf(self.path.name, SLOTS, 9)
        make(self.path, FILES)
        for slots, plate in [(SLOTS,None), (SLOTS,1), (SLOTS[:1],9), (SLOTS*2,9),
                             ([Filament(source=1,material='PLA'), SLOTS[0]],9)]:
            with self.assertRaises(ValueError):
                convert_3mf(self.path.name, slots, plate)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_expansion(self):
        chain = ''.join(f'<object id="{i+1}"><components>'+f'<component objectid="{i}"/>'*2+'</components></object>'
                        for i in range(1, 23))
        make(self.path, {MAIN: MODEL.replace('</resources>',chain+'</resources>').replace('<item objectid="1"','<item objectid="23"')})
        with self.assertRaises(ValueError):
            inspect_3mf(self.path.name)
        make(self.path, FILES)
        with patch('assembly.LIMIT', 20), self.assertRaises(ValueError):
            convert_3mf(self.path.name, SLOTS, 9)

    @unittest.skipUnless(os.getenv('ORCA_FIXTURE'), 'optional OrcaSliced export')
    def test_slicer(self):
        import trimesh
        shutil.copyfile(os.environ['ORCA_FIXTURE'], self.path)
        digest = 'b72e8c68d84d3996759ee9d9315e4eb017646614541e709a1744cb0aef90ad60'
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), digest)
        slots = [Filament(source=i, material='PLA', color=c) for i,c in
                 [(3,'#FF0000'),(1,'#000000'),(2,'#FFFFFF')]]
        r = convert_3mf(self.path.name, slots)
        self.assertEqual((r['triangles'], len(r['instances'])), (256568, 3))
        self.assertEqual(r['placement_flags'], ['instance_xy_boxes_touch_or_overlap'])
        before, after = [trimesh.load_scene(p, process=False) for p in (self.path, r['output'])]
        left, right = read_assignments(self.path), read_assignments(r['output'])
        self.assertEqual(len(left), 30)

        def world(scene):
            meshes = {}
            for node in scene.graph.nodes_geometry:
                matrix, key = scene.graph[node]
                meshes[key] = scene.geometry[key].copy().apply_transform(matrix)
            return meshes

        a, b = world(before), world(after)
        self.assertEqual(len(a), len(b))
        for (old, source), (new, slot) in zip(left, right, strict=True):
            self.assertEqual(slot, {3:1,1:2,2:3}[source])
            np.testing.assert_allclose(a[old].vertices, b[new].vertices, rtol=0, atol=1e-9)
            np.testing.assert_array_equal(a[old].faces, b[new].faces)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), digest)
