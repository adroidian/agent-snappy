"""Opt-in native slicer acceptance. Only the slicer uses SSH. Printer, camera and reviews are fixtures."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent, TextContent
import print_history as h
import recorder_bridge as recorder
import test_host_bridge
from test_vision import picture


def cli(op, **args):
    raw = subprocess.check_output([sys.executable, 'fabrication.py', op, '-'], input=json.dumps(args).encode())
    return json.loads(raw)


async def mcp(op, **args):
    params = StdioServerParameters(command=sys.executable, args=['snappy_mcp.py'], env=dict(os.environ))
    async with stdio_client(params) as pipes, ClientSession(*pipes) as session:
        await session.initialize()
        names = {tool.name for tool in (await session.list_tools()).tools}
        assert op in names and 'start_print' not in names and 'register' not in names
        reply = await session.call_tool(op, args)
        text = reply.content[0]
        assert isinstance(text, TextContent) and not reply.model_dump(by_alias=True)['isError'], text
        assert isinstance(reply.content[1], ImageContent)
        return json.loads(text.text)


def pin(result):
    return dict(manifest=result['manifest'], sha256=result['sha256'])


@unittest.skipUnless(os.getenv('SNAPPY_NATIVE_JOURNEY') == '1', 'Requires authorized native slicer')
class Journey(unittest.TestCase):
    def test_review_and_replace(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name in ['history', 'vision', 'models']:
            (root/name).mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, SNAPPY_OUTPUT=str(root/'models'),
            SNAPPY_HISTORY_DIR=str(root/'history'), SNAPPY_VISION_DIR=str(root/'vision'),
            SNAPPY_PRINTER_CONFIG='', SNAPPY_ENABLE_STAGE='0', SNAPPY_MOONRAKER_API_KEY=''))
        catalog = cli('discover_presets')
        process = next(k for k, v in catalog['processes'].items() if v == .16)
        filaments = [next(k for k in catalog['filaments'] if k.startswith('Snapmaker '+f+' @'))
                     for f in ['PLA Basic', 'PLA Basic', 'PLA Matte', 'PETG']]
        settings = dict(process=process, filaments=filaments, execute=True)

        def order(name, slot):
            return [dict(id=i, seed=s, confirmed_seed=s, slot=slot) for i, s in [('oak','Winter'), ('pine',name)]]

        original = cli('compose_plate', items=order('Novah', 4))
        first = cli('slice_plate', **pin(original), **settings)
        self.assertEqual(first['model_tools'], [3])
        revision = asyncio.run(mcp('compose_plate', items=order('Nova', 3)))
        old, new = [p['plate']['bodies'] for p in (original, revision)]
        self.assertEqual(old[0]['snow'], new[0]['snow'])
        self.assertNotEqual(old[2]['source_sha256'], new[2]['source_sha256'])
        self.assertIn('#n=Nova&', new[2]['snow']['song'])
        receipt = asyncio.run(mcp('slice_plate', **pin(revision), **settings))
        self.assertEqual((receipt['model_tools'], receipt['layer_mm']), ([2], .16))
        data = Path(receipt['gcode']).read_bytes()
        host = test_host_bridge.Integration('test_start_once')
        self.addCleanup(host.doCleanups)
        result = host.exercise('ok', data)
        assert result is not None
        job_id, filename = result
        key = h.Key(job_id=job_id, printer='ISOLATED-FAKE-U1', revision='Winter-r7', sha256=receipt['sha256'])
        manifest = revision['manifest']
        with self.assertRaises(ValueError):
            h.plate_plan(key, original['manifest'], receipt, data, geometry='pair')
        plan = h.plate_plan(key, manifest, receipt, data, geometry='pair')
        h.register(plan)
        now = int(time.time())
        row = dict(job_id='fixture', filename=filename, status='printing', start_time=now-90)
        run = recorder.provision(plan, data, printer=key.printer, address='fixture', receipt_job=filename,
                                 job=row, producer='archive')
        recorder.archive_tick(run, [recorder.Sample(run, picture(1), now-45, 2, 'printing')])
        recorder.observe(run, address='fixture', job=dict(row, status='completed', end_time=now-5))
        bundle = asyncio.run(mcp('get_review_bundle', run=run))
        self.assertEqual(bundle['key'], key.model_dump())
        self.assertTrue(bundle['missing_terminal_frame'])
        draft = bundle['outcome_draft']
        self.assertEqual(set(draft['parts']), set(plan.parts))
        draft['parts']['oak-left'].update(inspection='pass', repeat='Smooth rim', satisfaction='positive')
        draft['parts']['pine-right'].update(inspection='fail', observed='Loose ring', hypothesis='Poor contact?')
        cli('record_print_outcome', key=bundle['key'], outcome=draft, expected_version=0)
        report, = cli('get_print_history', match=dict(seed='Nova', layer_mm=.16))['records']
        self.assertEqual(report['plan']['materials'], {'T2':filaments[2]})
        self.assertEqual(report['latest']['parts']['pine-left']['inspection'], 'unknown')
        self.assertEqual(report['latest']['parts']['pine-right']['hypothesis'], 'Poor contact?')
        args = dict(key=bundle['key'], expected_version=report['version'], manifest=manifest, body_id='pine-right')
        solo = asyncio.run(mcp('prepare_replacement', **args))
        self.assertEqual(solo['prior'], report)
        self.assertEqual(solo['plate']['bodies'], [new[-1]])
        final = cli('slice_plate', **pin(solo), **settings)
        self.assertEqual([o['stl_sha256'] for o in final['objects']], [new[-1]['sha256']])
        self.assertFalse(final['print_authorized'])
        draft['parts']['pine-left']['corrected_seed'] = 'Novi'
        cli('record_print_outcome', key=bundle['key'], outcome=draft, expected_version=1)
        with self.assertRaisesRegex(ValueError, 'Spelling'):
            h.prepare_replacement(key, 2, manifest, 'pine-right')
        for item in (first, receipt, final):
            print(item['sha256'], item['model_tools'], len(item['objects']), item['estimated_time'], item['grams'])
