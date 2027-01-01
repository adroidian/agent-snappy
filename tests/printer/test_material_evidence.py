"""Real CLI + stdio against a synthetic, GET-only loopback U1."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import asyncio
from functools import wraps
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from urllib.parse import unquote

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

import fabrication  # installs toolkit paths
from material_evidence import event, freshness
from test_snappy_u1 import healthy

ROOT = Path(fabrication.__file__).parent
PLATE = b'T0\nSM_PRINT_AUTO_FEED EXTRUDER=3\n; filament used [g] = 1,2,3,0\n; total filament used [g] = 6\n'
INFO = '/printer/info'
QUERY = ('/printer/objects/query?webhooks=state&virtual_sdcard=is_active&print_stats=state'
         '&heater_bed=temperature,target&filament_feed left&filament_feed right'
         + ''.join(f'&filament_motion_sensor e{i}_filament=filament_detected' for i in range(4)))
CLOCK = '/printer/objects/query?webhooks=state'


def connected(grant=True):
    def decorate(test):
        @wraps(test)
        async def run(self):
            if grant:
                self.env['SNAPPY_PRINTER_CONFIG'] = str(self.cfg)
            params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=self.env)
            async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
                self.client = client
                await self.discover(grant)
                await test(self)
        return run
    return decorate


class Loopback(unittest.IsolatedAsyncioTestCase):
    responses: dict
    client: ClientSession
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        models = root/'models'
        models.mkdir()
        (models/'test.gcode').write_bytes(PLATE)
        (models/'unknown.gcode').write_bytes(b'T2\nM83\nG1 E5\n')
        (root/'outside.gcode').write_bytes(PLATE)
        self.env = dict(PATH=os.environ['PATH'], TMPDIR=str(root), SNAPPY_OUTPUT=str(models))
        self.cfg = root/'config.json'
        self.calls = []
        self.sample: dict = dict(eventtime=100.0, status=healthy())
        self.clock = 100.1
        self.host = 'SIMULATED-U1'
        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def log_request(self, code='-', size='-'):
                case.calls.append((self.command, unquote(self.path)))

            def do_GET(self):
                path = unquote(self.path)
                if path == INFO:
                    data = dict(hostname=case.host, state='ready')
                elif path in getattr(case, 'responses', {}):
                    data = case.responses[path]
                    if data is None:
                        self.send_error(503)
                        return
                elif path == QUERY:
                    data = case.sample
                elif path == CLOCK:
                    data = dict(eventtime=case.clock, status={'webhooks': {'state':'ready'}})
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({'result': data}).encode())

        server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), Handler))
        thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.cfg.write_text(json.dumps(dict(target=f'http://127.0.0.1:{server.server_port}',
            expected_hostname=self.host, materials={str(i):f'PLA color{i}' for i in range(4)})))

    async def discover(self, grant):
        await self.client.initialize()
        names = {t.name for t in (await self.client.list_tools()).tools}
        cli = json.loads((await self.cli('get_capabilities', {})).stdout)
        self.assertEqual(set(cli['tools']), names)
        self.assertEqual('get_materials' in names, grant)
        self.assertEqual('observe_print' in names, grant)
        self.assertFalse(names & {'start_print', 'stage_print', 'preflight_print'})
        self.assertFalse(self.calls)

    async def cli(self, name, args):
        return await asyncio.to_thread(subprocess.run, [sys.executable, str(ROOT/'fabrication.py'),
            name, json.dumps(args)], env=self.env, capture_output=True, timeout=30)


class Evidence(Loopback):
    async def both(self, args, paths, refused=False):
        self.calls.clear()
        cli = await self.cli('get_materials', args)
        result = await self.client.call_tool('get_materials', args)
        self.assertEqual(self.calls, [('GET', p) for p in paths]*2)
        self.assertEqual(cli.returncode, 2 if refused else 0, cli.stderr)
        self.assertEqual(result.model_dump(by_alias=True)['isError'], refused)
        self.assertFalse((self.cfg.parent/'.snappy-kit').exists())
        if refused:
            return {}
        content = result.content[0]
        assert isinstance(content, TextContent)
        a, b = json.loads(cli.stdout), json.loads(content.text)
        for report in (a, b):
            self.assertGreater(report['snapshot'].pop('received_unix_s'), 0)
            self.assertIs(report['start_authorized'], False)
            self.assertIs(report['physical_materials_verified'], False)
            self.assertIsNone(report['readiness'])
            self.assertEqual(report['required_tools'], [0,1,2,3])
            for i, slot in enumerate(report['slots']):
                self.assertEqual((slot['tool'],slot['slot'],slot['declared']), (f'T{i}',i+1,f'PLA color{i}'))
                for key in ('observed_material','observed_color','spool_id','remaining_g','sufficient'):
                    self.assertIsNone(slot[key])
        self.assertEqual(a, b)
        return a

    @connected(False)
    async def test_no_grant(self):
        await self.both({}, [], True)

    @connected()
    async def test_reject_overrides_and_wrong_identity(self):
        for args in ({'target':'override'}, {'file':'../outside.gcode'}, {'file':3}, {'age':0}, {'print':True}):
            await self.both(args, [], True)
        self.host = 'wrong'
        await self.both({}, [INFO], True)

    @connected()
    async def test_mixed_slot_evidence_and_job(self):
        s = self.sample['status']
        s['filament_feed left']['extruder0']['color'] = 'untrusted-extra'
        s['filament_motion_sensor e1_filament']['filament_detected'] = False
        s['filament_feed right']['extruder2']['filament_detected'] = False
        s['filament_motion_sensor e2_filament']['filament_detected'] = False
        del s['filament_feed right']['extruder3']
        r = await self.both({'file':'test.gcode'}, [INFO,QUERY,CLOCK])
        self.assertNotIn('untrusted-extra', json.dumps(r))
        self.assertEqual(r['job']['sha256'], hashlib.sha256(PLATE).hexdigest())
        self.assertEqual([x['presence'] for x in r['slots']], ['detected','conflict','not_detected','unknown'])
        self.assertEqual([x['estimated_need']['g'] for x in r['slots']], [1,2,3,0])
        self.assertEqual(r['slots'][3]['estimated_need']['macro_calls'], {'SM_PRINT_AUTO_FEED':1})
        self.assertIn('firmware_macro_quantity_unknown', r['job']['flags'])
        self.assertIn('macro_without_confirmed_presence', r['slots'][3]['issues'])
        for slot in r['slots'][1:3]:
            self.assertIn('job_demand_without_confirmed_presence', slot['issues'])

    @connected()
    async def test_stale_and_missing_time(self):
        self.clock = 106
        r = await self.both({}, [INFO,QUERY,CLOCK])
        self.assertEqual(r['snapshot']['freshness'], 'stale')
        self.assertTrue(all(x['presence']=='unknown' and x['estimated_need'] is None for x in r['slots']))
        del self.sample['eventtime']
        r = await self.both({'file':'unknown.gcode'}, [INFO,QUERY])
        self.assertEqual(r['snapshot']['freshness'], 'unknown')
        self.assertTrue(all(x['presence']=='unknown' and x['estimated_need']['g'] is None for x in r['slots']))
        self.assertEqual(r['slots'][2]['estimated_need']['explicit_mm'], 5)

    @connected()
    async def test_incomplete_or_unhealthy(self):
        s = self.sample['status']
        s['filament_feed left']['extruder0']['module_exist'] = False
        s['filament_feed left']['extruder1']['channel_error'] = 'fault'
        s['filament_feed right']['extruder2']['channel_state'] = 'loading'
        s['filament_motion_sensor e3_filament']['filament_detected'] = 1
        r = await self.both({}, [INFO,QUERY,CLOCK])
        self.assertTrue(all(x['presence']=='unknown' for x in r['slots']))
        self.assertEqual([x['issues'][0] for x in r['slots']], ['module_absent','channel_not_ok',
                         'load_not_confirmed','missing_or_invalid_sensor_data'])
        self.sample.clear()
        r = await self.both({}, [INFO,QUERY])
        self.assertTrue(all(x['presence']=='unknown' for x in r['slots']))

    def test_clock_boundaries(self):
        for v in (True, -1, '100', float('inf'), None):
            self.assertIsNone(event({'eventtime':v}))
        for v in (None, 0, 1):
            self.assertEqual(freshness(1, v, 1), 'unknown')
        self.assertEqual(freshness(1, 6, 5), 'recent')
        self.assertEqual(freshness(1, 2, 5.1), 'stale')
