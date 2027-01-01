"""Offline only. Layer metadata fixture contains no machine instructions."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent, TextContent
import numpy as np
from PIL import Image
import trimesh

import fabrication as fab
import repair

ROOT = Path(__file__).resolve().parents[2]
ARGS = dict(report='case.json', file='piece.gcode', model='piece.stl')
DIAG = 'diagnose_stopped_print'
MAKE = 'make_repair_part'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(root):
    mesh = trimesh.creation.box([32, 18, 8]).apply_translation([41, 53, 4])
    mesh.export(root/'piece.stl')
    (root/'piece.gcode').write_bytes(''.join(
        f';LAYER_CHANGE\n;Z:{n/5:.2f}\n' for n in range(1, 41)).encode())
    job = dict(printer='fixture', filename='piece.gcode', run_id='attempt-2', sha256=sha(root/'piece.gcode'))
    return dict(job=job, observation=dict(job=job.copy(), state='error', attempted_layer=16),
                measurement=dict(job=job.copy(), flat_intact=True, height_um=3010, uncertainty_um=30),
                placement=dict(model_sha256=sha(root/'piece.stl'), slice_sha256=job['sha256'],
                               single_unmodified_mm=True, bounds_mm=[25, 44, 0, 57, 62, 8],
                               matrix=[1,0,0,0, 0,1,0,0, 0,0,1,0]))


class Repair(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, SNAPPY_OUTPUT=str(self.root)))
        self.case = fixture(self.root)
        self.report = self.root/'case.json'
        self.save()

    def save(self, pin=True):
        self.report.write_text(json.dumps(self.case))
        if pin:
            os.environ['SNAPPY_REPAIR_SHA256'] = sha(self.report)

    def hold(self, reason):
        result = fab.diagnose_stopped_print(**ARGS)
        self.assertIn(reason, result['reasons'])
        self.assertIsNone(result['cut_mm'])
        with self.assertRaises(ValueError):
            fab.make_repair_part(**ARGS)
        self.assertFalse(list(self.root.glob('build-*')))

    def test_host_binding(self):
        del os.environ['SNAPPY_REPAIR_SHA256']
        self.assertNotIn(MAKE, fab.tools())
        self.hold('host_review_required')
        self.save()
        self.case['measurement']['height_um'] = 2800
        self.save(pin=False)
        self.hold('host_review_required')

    def test_identity(self):
        for k in self.case['job']:
            for record in ('observation', 'measurement'):
                with patch.dict(self.case[record]['job'], {k: 'f'*64 if k == 'sha256' else 'other.gcode'}):
                    self.save()
                    with self.assertRaisesRegex(ValueError, 'identity'):
                        fab.make_repair_part(**ARGS)
        self.save()
        for name in ['piece.gcode', 'piece.stl']:
            path = self.root/name
            data = path.read_bytes()
            path.write_bytes(data+b' ')
            with self.assertRaisesRegex(ValueError, 'identity'):
                fab.diagnose_stopped_print(**ARGS)
            path.write_bytes(data)
        self.assertFalse(list(self.root.glob('build-*')))

    def test_uncertainty(self):
        for group, key, value, reason in [
            ('measurement','uncertainty_um',190,'no_unique_interior_layer'),
            ('measurement','height_um',3100,'no_unique_interior_layer'),
            ('measurement','height_um',8000,'no_unique_interior_layer'),
            ('measurement','height_um',3400,'height_exceeds_attempted_layer'),
            ('measurement','flat_intact',False,'measure_flat_intact_base'),
            ('observation','attempted_layer',None,'unknown_or_invalid_stop_layer'),
            ('observation','attempted_layer',41,'unknown_or_invalid_stop_layer'),
            ('observation','state','paused','terminal_failure_unconfirmed'),
            ('placement','matrix',[1,0,0,1,0,1,0,0,0,0,1,0],'alignment_unverified'),
            ('placement','bounds_mm',[0]*6,'alignment_unverified'),
            ('placement','single_unmodified_mm',False,'alignment_unverified')]:
            with self.subTest(key=key, value=value), patch.dict(self.case[group], {key:value}):
                self.save()
                self.hold(reason)
        self.case.update(observation=None, placement=None, measurement=None)
        self.save()
        self.hold('measure_flat_intact_base')

    def test_bad_records(self):
        for field in ({'height_um':True}, {'uncertainty_um':-1}, {'cut_mm':3}, {'flat_intact':'yes'}):
            with patch.dict(self.case['measurement'],field):
                self.save()
                with self.assertRaises(ValueError):
                    fab.make_repair_part(**ARGS)
        self.report.write_bytes(b'{"job":1,"job":2}')
        with self.assertRaises(ValueError):
            fab.diagnose_stopped_print(**ARGS)

    def test_bad_mesh(self):
        box = trimesh.creation.box().apply_translation([0,0,.5])
        hole = box.copy()
        hole.update_faces(np.arange(11))
        for mesh in [hole, box.copy().apply_translation([0,0,1]), trimesh.creation.icosphere(subdivisions=1),
                     box + box.copy().apply_translation([2,0,0]), box.copy().apply_scale([1,1,2])]:
            mesh.export(self.root/'piece.stl')
            self.case['placement']['model_sha256'] = sha(self.root/'piece.stl')
            self.save()
            self.hold('alignment_unverified' if mesh.extents.tolist() == [1,1,2] else 'unsupported_mesh')

    def test_asymmetric_prism(self):
        # A triangular footprint catches mirrors and unintended XY recentering.
        ring = [[25,44], [57,44], [31,62]]
        vertices = [[x,y,z] for z in [0,8] for x,y in ring]
        faces = [[0,2,1], [3,4,5], [0,1,4], [0,4,3], [1,2,5], [1,5,4], [2,0,3], [2,3,5]]
        path = self.root/'piece.stl'
        trimesh.Trimesh(vertices, faces).export(path)
        self.case['placement']['model_sha256'] = sha(path)
        self.save()
        result = fab.make_repair_part(**ARGS)
        checked = trimesh.load_mesh(result['file'])
        self.assertEqual(checked.volume, 1440)
        for height in (0,5):
            self.assertEqual(set(map(tuple, checked.vertices[checked.vertices[:,2] == height,:2])),
                             set(map(tuple,ring)))

    def test_layers(self):
        one = b';LAYER_CHANGE\n;Z:0.24\n'
        self.assertEqual(repair.layers(one + one.replace(b'.24', b'.4')), [240,400])
        for data in [one*2, one+b';LAYER_CHANGE', b';Z:1', one+b'; CHANGE_LAYER', one+b';Z:nan']:
            self.assertEqual(repair.layers(data), [])

    async def test_stdio_cli(self):
        env = {k:os.environ[k] for k in ('PATH','SNAPPY_OUTPUT','SNAPPY_REPAIR_SHA256')}
        before = {p:sha(p) for p in self.root.iterdir()}
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=env)
        proof = {}
        async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            self.assertTrue({DIAG,MAKE} <= names)
            self.assertNotIn('start_print',names)
            for name in (DIAG,MAKE):
                for invalid in (False, True):
                    args = dict(ARGS, resume=True) if invalid else ARGS
                    cli = subprocess.run([sys.executable, str(ROOT/'fabrication.py'), name, json.dumps(args)],
                                         env=env, capture_output=True, timeout=30)
                    response = await client.call_tool(name, args)
                    self.assertEqual(cli.returncode, 2 if invalid else 0, cli.stderr)
                    self.assertEqual(response.isError, invalid)
                    if invalid:
                        continue
                    text = response.content[0]
                    assert isinstance(text, TextContent)
                    a, b = json.loads(cli.stdout), json.loads(text.text)
                    self.assertEqual(a['cut_mm'],3)
                    self.assertEqual(a['possible_layers'],[15])
                    self.assertFalse(a['start_authorized'])
                    if name == MAKE:
                        image = response.content[1]
                        assert isinstance(image, ImageContent)
                        png = base64.b64decode(image.data, validate=True)
                        self.assertEqual(png, Path(b['preview']).read_bytes())
                        self.assertEqual(png, Path(a['preview']).read_bytes())
                        with Image.open(io.BytesIO(png)) as pic:
                            self.assertEqual(pic.size,(640,640))
                            self.assertGreater(np.asarray(pic).std(),5)
                            # The illuminated horizontal face is above the sides.
                            blue = np.asarray(pic)[:,:,2]
                            self.assertLess(np.where((blue>150)&(blue<220))[0].mean(),
                                            np.where(blue<140)[0].mean())
                        self.assertNotEqual(a['file'],b['file'])
                        for record in (a,b):
                            path = Path(record.pop('file'))
                            record.pop('preview')
                            self.assertEqual(sha(path),record['sha256'])
                            mesh = trimesh.load_mesh(path)
                            self.assertTrue(mesh.is_volume and mesh.is_watertight and mesh.is_winding_consistent)
                            np.testing.assert_array_equal(mesh.bounds,[[25,44,0],[57,62,5]])
                            self.assertEqual(mesh.volume,32*18*5)
                            bottom = mesh.triangles[:,:,2].max(axis=1)==0
                            self.assertEqual(mesh.area_faces[bottom].sum(),32*18)
                            self.assertTrue((mesh.face_normals[bottom,2]==-1).all())
                        if os.getenv('SNAPPY_REPAIR_PROOF'):
                            folder = Path(os.environ['SNAPPY_REPAIR_PROOF'])
                            (folder/'upper.png').write_bytes(png)
                            (folder/'upper.stl').write_bytes(path.read_bytes())
                    self.assertEqual(a,b)
                    proof[name] = a
            self.case['measurement']['uncertainty_um'] = 300
            self.save(pin=False)
            self.assertTrue((await client.call_tool(MAKE, ARGS)).isError)
            self.assertEqual(len(list(self.root.glob('build-*'))),2)
        for path, original in before.items():
            if path != self.report:
                self.assertEqual(sha(path),original)
        if os.getenv('SNAPPY_REPAIR_PROOF'):
            print(json.dumps(proof))
