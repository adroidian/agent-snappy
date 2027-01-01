"""Real CLI + stdio; all geometry and names are fictional fixtures."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Callable
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent, TextContent
from PIL import Image
from pydantic import validate_call
import trimesh

import plate

ROOT = Path(__file__).resolve().parents[2]
BOX = dict(id='block', file='box.stl', slot=1)
PAIR = dict(id='pine', seed='Nova', confirmed_seed='Nova', slot=4, right_slot=3)
ORDER = [dict(id='oak', seed='Winter', confirmed_seed='Winter', slot=2), PAIR]
compose: Callable[..., dict] = validate_call(plate.compose_plate)


class Plates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = dict(SNAPPY_OUTPUT=str(self.root), PATH=os.environ['PATH'],
                        SNAPPY_MELODY_URL='https://example.org/snow')
        self.enterContext(patch.dict(os.environ, self.env))
        trimesh.creation.box((20, 10, 4)).export(self.root/'box.stl')

    def cli(self, op, fail=False, **args):
        call = subprocess.run([sys.executable, ROOT/'fabrication.py', op, '-'], env=self.env,
                              input=json.dumps(args), capture_output=True, text=True, timeout=60)
        self.assertEqual(call.returncode, 2 if fail else 0, call.stderr)
        if not fail:
            return json.loads(call.stdout)

    def test_transports(self):
        result = self.cli('compose_plate', items=ORDER)
        manifest = Path(result['manifest'])
        self.assertEqual(json.loads(manifest.read_bytes()), result['plate'])
        self.assertEqual(len(list(manifest.parent.glob('*.stl'))), 4)
        before = {f: f.read_bytes() for f in manifest.parent.iterdir()}
        rows = result['plate']['bodies']
        self.assertEqual([r['slot'] for r in rows], [2, 2, 4, 3])
        self.assertEqual([r['assemble_index'] for r in rows], [1, 2, 3, 4])
        for row in rows:
            mesh = trimesh.load(manifest.parent / row['file'])
            assert isinstance(mesh, trimesh.Trimesh)
            self.assertTrue(mesh.is_volume and mesh.body_count == 1)
            self.assertAlmostEqual(mesh.extents[2], 1.6, places=5)
            self.assertEqual(mesh.bounds.tolist(), row['bounds_mm'])
            info = row['snow']
            self.assertEqual(parse_qs(urlsplit(info['song']).fragment),
                             dict(n=[info['confirmed_seed']], m=['pair'], t=['1.6']))
        args = dict(manifest=str(manifest), sha256=result['sha256'], body_id='pine-right', slot=1)
        single = self.cli('reprint_piece', **args)
        self.assertEqual(single['plate']['bodies'], [dict(rows[-1], slot=1)])
        self.assertEqual(single['plate']['parent_sha256'], result['sha256'])
        self.assertEqual(len(list(Path(single['manifest']).parent.glob('*.stl'))), 1)
        self.assertEqual(plate.read_plate(single['manifest'], single['sha256'])[0][1],
                         before[manifest.parent / rows[-1]['file']])
        self.cli('compose_plate', fail=True, items=[dict(PAIR, seed='Novah')])
        asyncio.run(self.stdio(result, single, args))
        self.assertEqual(before, {f: f.read_bytes() for f in manifest.parent.iterdir()})

    async def stdio(self, result, single, args):
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=self.env)
        async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            self.assertTrue({'compose_plate', 'reprint_piece'} <= names)
            self.assertNotIn('start_print', names)

            async def call(op, **kw):
                reply = await client.call_tool(op, kw)
                self.assertFalse(reply.model_dump(by_alias=True)['isError'], reply.content[0])
                text, image = reply.content
                assert isinstance(text, TextContent) and isinstance(image, ImageContent)
                data = json.loads(text.text)
                png = base64.b64decode(image.data, validate=True)
                self.assertEqual(png, Path(data['preview']).read_bytes())
                Image.open(io.BytesIO(png)).verify()
                return data

            self.assertEqual((await call('compose_plate', items=ORDER))['sha256'], result['sha256'])
            self.assertEqual((await call('reprint_piece', **args))['sha256'], single['sha256'])
            changed = await call('compose_plate', items=[ORDER[0], dict(PAIR, seed='Novah', confirmed_seed='Novah'), BOX])
            old, new = result['plate']['bodies'], changed['plate']['bodies']
            self.assertEqual(old[0]['source_sha256'], new[0]['source_sha256'])
            self.assertNotEqual(old[2]['source_sha256'], new[2]['source_sha256'])
            self.assertNotEqual(old[2]['snow']['design_id'], new[2]['snow']['design_id'])
            self.assertIn('#n=Novah&', new[2]['snow']['song'])
            self.assertIsNone(new[-1]['snow'])
            for bad in [dict(items=[BOX], execute=True), dict(items=[dict(PAIR, confirmed_seed='nova')]),
                        dict(items=[dict(BOX, slot=True)])]:
                reply = await client.call_tool('compose_plate', bad)
                self.assertTrue(reply.model_dump(by_alias=True)['isError'])
            reply = await client.call_tool('reprint_piece', dict(args, body_id='missing'))
            self.assertTrue(reply.model_dump(by_alias=True)['isError'])

    def test_placement(self):
        items = [dict(BOX, id='item'+str(i)) for i in range(12)]
        bodies = compose(items=items)['plate']['bodies']
        self.assertGreater(bodies[0]['bounds_mm'][0][1], bodies[-1]['bounds_mm'][0][1])
        mixed = compose(items=[dict(BOX, center_mm=[70, 70]), dict(PAIR, center_mm=[140, 150])])
        self.assertEqual(mixed['plate']['bodies'][0]['bounds_mm'], [[60,65,0],[80,75,4]])

    def test_refusals(self):
        a = dict(BOX, center_mm=[100, 100])
        for items in [[], [BOX, BOX], [dict(BOX, slot=0)], [dict(BOX, slot=5)], [dict(BOX, slot='1')],
                      [dict(BOX, center_mm=[0, 10])], [a, dict(a, id='near', center_mm=[122,100])],
                      [a, dict(a, id='same')], [a, dict(BOX, id='auto')], [dict(PAIR, confirmed_seed='Nova ')],
                      [dict(PAIR, seed='../x', confirmed_seed='../x')], [dict(BOX, id='../x')],
                      [dict(BOX, center_mm=[float('nan'), 10])], [dict(BOX, print=True)],
                      [dict(id='a', slot=4, seed='Winter')]]:
            with self.subTest(items=items), self.assertRaises(ValueError):
                compose(items=items)
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other)/'external.stl'
            outside.write_bytes((self.root/'box.stl').read_bytes())
            with self.assertRaises(ValueError):
                compose(items=[dict(BOX, file=str(outside))])

    def test_bad_mesh(self):
        box = trimesh.creation.box()
        open_mesh = box.copy()
        open_mesh.update_faces([0, 1])
        inverted = box.copy()
        inverted.invert()
        for mesh in [open_mesh, inverted, trimesh.creation.box((10, 10, 266)),
                     trimesh.util.concatenate([box, box.copy().apply_translation([3,0,0])])]:
            mesh.export(self.root/'box.stl')
            with self.assertRaises(ValueError):
                compose(items=[BOX])

    def test_tamper(self):
        result = compose(items=[BOX, dict(BOX, id='other')])
        path = Path(result['manifest'])
        with self.assertRaises(ValueError):
            plate.read_plate(str(path), '0'*64)
        for key, bad in [('file','../box.stl'), ('bounds_mm', []), ('assemble_index', 1), ('slot', True)]:
            data = json.loads(path.read_bytes())
            data['bodies'][1][key] = bad
            target = path.parent/'invalid.json'
            target.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                plate.read_plate(str(target), plate.digest(target.read_bytes()))
        (path.parent/'body-other.stl').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            plate.reprint_piece(str(path), result['sha256'], 'block')
