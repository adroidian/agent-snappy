"""Synthetic U1 traces exercised through independent CLI and stdio processes."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import json
import os
from mcp.types import TextContent
from test_material_evidence import INFO, QUERY, Loopback, connected, healthy

JOB = 'plate.gcode'
STATUS = QUERY.replace('print_stats=state', 'print_stats=state,filename')
PROGRESS = ('/printer/objects/query?print_stats=state,filename,total_duration,print_duration'
            '&virtual_sdcard=progress,is_active,file_position,file_size&display_status=progress&webhooks=state')
PATHS = [INFO, STATUS, PROGRESS]


class Observation(Loopback):
    cursor = None
    tick = 100

    async def check(self, args, paths, refused=False):
        self.calls.clear()
        cli = await self.cli('observe_print', args)
        mcp = await self.client.call_tool('observe_print', args)
        self.assertEqual(self.calls, [('GET', p) for p in paths]*2)
        self.assertEqual(cli.returncode, 2 if refused else 0, cli.stderr)
        self.assertEqual(mcp.isError, refused)
        self.assertFalse((self.cfg.parent/'.snappy-kit').exists())
        if refused:
            return {}
        text = mcp.content[0]
        assert isinstance(text, TextContent)
        a, b = json.loads(cli.stdout), json.loads(text.text)
        self.assertEqual(a, b)
        self.assertFalse(a['start_authorized'])
        self.assertIsNone(a['physical_result'])
        self.assertNotIn('other.gcode', text.text)
        if os.getenv('SNAPPY_TRACE_TEST') == '1':
            print(json.dumps(dict(test=self.id(), args=args, requests=self.calls,
                                  mock=self.responses, cli=a, stdio=b)), flush=True)
        return a

    async def poll(self, state, kinds='', *, first=JOB, second=JOB, motion=True, feed=True,
                   delta=.1, repeat=False, duration=20, outage=False, paths=PATHS, active=None):
        if not repeat:
            self.tick += 10
        s = healthy()
        s['print_stats'] = dict(state=state, filename=first)
        s['virtual_sdcard'] = dict(is_active=state == 'printing')
        s['filament_motion_sensor e1_filament']['filament_detected'] = motion
        s['filament_feed left']['extruder1']['filament_detected'] = feed
        p = dict(print_stats=dict(state=state, filename=second, total_duration=duration),
                 virtual_sdcard=dict(progress=1, is_active=state == 'printing' if active is None else active),
                 display_status=dict(progress=True), webhooks=dict(state='ready'))
        self.responses = {STATUS:dict(status=s, eventtime=self.tick),
                          PROGRESS:None if outage else dict(status=p, eventtime=self.tick+delta)}
        r = await self.check(dict(filename=JOB, cursor=self.cursor), paths)
        self.cursor = r['cursor']
        self.assertEqual([e['kind'] for e in r['transitions']], kinds.split(), r)
        if r['evidence'] == 'recent':
            self.assertEqual(r['state'], state)
            self.assertIsNone(r['progress']['display_fraction'])
            self.assertEqual(r['progress']['sd_fraction'], 1)
        else:
            self.assertEqual((r['state'], r['progress'], r['slots']), ('unknown', None, []))
        return r

    @connected()
    async def test_incidents(self):
        await self.poll('printing')
        absent = dict(motion=False, feed=False)
        r = await self.poll('paused', 'paused possible_runout', **absent)
        self.assertEqual(r['transitions'][1]['slot'], 2)
        await self.poll('paused', **absent)
        await self.poll('paused', motion=False)
        await self.poll('paused', feed=None)
        await self.poll('complete', 'telemetry_lost', delta=6)
        await self.poll('error', delta=6)
        await self.poll('standby')
        await self.poll('paused', 'telemetry_recovered', **absent)
        await self.poll('printing', 'resumed presence_restored')
        await self.poll('printing', 'telemetry_lost', repeat=True)
        await self.poll('printing', outage=True)
        await self.poll('printing', 'telemetry_recovered')
        await self.poll('paused', 'paused')
        self.assertTrue((await self.poll('complete', 'completed'))['stop'])
        await self.poll('complete', paths=[])

    @connected()
    async def test_switch(self):
        await self.poll('printing')
        await self.poll('complete', 'telemetry_lost', second=None)
        await self.poll('error', 'job_changed', second='other.gcode')
        await self.poll('complete', paths=[])
        self.cursor = None
        await self.poll('printing')
        await self.poll('paused', 'job_changed', duration=1)
        self.cursor = None
        await self.poll('complete', 'job_changed', first='other.gcode', second='other.gcode')

    @connected()
    async def test_outcomes(self):
        self.host = 'wrong'
        await self.poll('printing', 'telemetry_lost', paths=[INFO])
        self.host = 'SIMULATED-U1'
        await self.poll('printing', outage=True)
        await self.poll('unknown')
        await self.poll('complete', active=True)
        await self.poll('error', 'telemetry_recovered failed')
        await self.poll('error', paths=[])
        self.cursor = None
        await self.poll('cancelled', 'cancelled')

    @connected()
    async def test_inputs(self):
        await self.poll('printing')
        for args in [dict(filename='other.gcode', cursor=self.cursor), dict(filename=JOB, target='x'),
                     dict(filename=JOB, cursor={}), dict(filename=JOB, cursor='{}'), dict(filename='')]:
            await self.check(args, [], True)
        cfg = json.loads(self.cfg.read_text())
        cfg['expected_hostname'] = 'another'
        self.cfg.write_text(json.dumps(cfg))
        await self.check(dict(filename=JOB, cursor=self.cursor), [], True)

    @connected(False)
    async def test_no_grant(self):
        await self.check(dict(filename=JOB), [], True)
