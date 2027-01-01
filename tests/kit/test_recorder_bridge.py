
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

from print_history import Plan, Outcome
import print_vision as v
import recorder_bridge as b
from test_vision import picture, G


class Recorder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = self.root / 'private'
        self.store.mkdir(mode=0o700)
        env = patch.dict(os.environ, SNAPPY_VISION_DIR=str(self.store))
        env.start()
        self.addCleanup(env.stop)
        self.start = int(time.time()) - 300
        self.plan = Plan.model_validate(dict(key=dict(printer='unit', job_id='attempt', revision='v2',
            sha256=v.digest(G)), parts=['left', 'right'], geometry='pair', units_on_plate=2))
        self.job = dict(job_id='abc', start_time=self.start, filename='pair.gcode', status='printing')
        self.folder = self.root / b.lapse_key(self.job)
        self.folder.mkdir()

    def init(self, producer='lapse', capacity=3):
        self.run_id = b.provision(self.plan, G, printer='unit', address='device',
            receipt_job='pair.gcode', job=self.job, producer=producer, capacity=capacity)
        return self.run_id

    def write(self, n):
        data = picture(n)
        path = self.folder / f'{(self.start+n)*10**9}-L{n:06}-{v.digest(data)[:12]}.jpg'
        path.write_bytes(data)
        return path

    def end(self, status):
        return b.observe(self.run_id, address='device', job=dict(self.job, status=status, end_time=self.start+100))

    def test_legacy_incremental_no_completion(self):
        run = self.init()
        (self.folder/'wide.mp4').touch()
        (self.folder/'bad.jpg.part').touch()
        self.assertFalse(b.lapse_tick(run, self.root)['images_jpeg'])
        self.write(2)
        self.write(1)
        for _ in range(2):
            self.assertEqual(b.lapse_tick(run, self.root)['timeline'], [1, 2])
        self.write(3)
        self.write(4)
        self.assertEqual(b.lapse_tick(run, self.root)['timeline'], [2, 3, 4])
        result = self.end('completed')
        self.assertEqual(result['status'], 'completion')
        self.assertTrue(result['missing_terminal_frame'])
        self.assertIsNone(result['terminal_frame'])
        self.assertEqual(v.get_completed_print_evidence(run)['status'], 'no_completed_frame')
        self.assertEqual(v.get_camera_snapshot(run)['status'], 'not_live')
        self.assertEqual(result['key'], self.plan.key.model_dump())
        draft = Outcome.model_validate(result['outcome_draft'])
        self.assertEqual(draft.machine, 'completed')
        self.assertEqual(set(draft.parts), set(self.plan.parts))
        for part in draft.parts.values():
            self.assertEqual(part.inspection, 'unknown')
            self.assertEqual(part.satisfaction, 'unknown')
            self.assertIsNone(part.hypothesis)
        self.assertNotIn('images_jpeg', json.dumps(result['outcome_draft']))
        got = subprocess.check_output([sys.executable, 'fabrication.py', 'get_review_bundle', json.dumps(dict(run=run))])
        self.assertEqual(json.loads(got), result)
        with self.assertRaises(ValueError):
            self.end('error')

    def test_watch_and_stdio(self):
        run = self.init()
        self.write(1)
        rows = iter([self.job, dict(self.job, status='cancelled', end_time=self.start+80)])
        with patch.object(b.time, 'sleep') as sleep:
            events = b.watch(run, address='device', read_job=lambda: next(rows),
                             poll=lambda key: b.lapse_tick(key, self.root))
            self.assertEqual(next(events)['status'], 'rolling')
            self.write(2)
            result = next(events)
            self.assertEqual(result['timeline'], [1, 2])
            self.assertEqual(result['status'], 'failure')
            self.assertEqual(result['outcome_draft']['machine'], 'cancelled')
            self.assertTrue(result['missing_terminal_frame'])
            self.assertIsNone(next(events, None))
            sleep.assert_called_once_with(8)

        async def check():
            server = StdioServerParameters(command=sys.executable, args=['snappy_mcp.py'],
                env={'SNAPPY_VISION_DIR': str(self.store), 'PATH': os.environ['PATH']})
            async with stdio_client(server) as (r,w), ClientSession(r,w) as client:
                await client.initialize()
                answer = await client.call_tool('get_review_bundle', {'run': run})
                text, image = answer.content
                assert isinstance(text, TextContent) and isinstance(image, ImageContent)
                self.assertEqual(image.data, result.pop('images_jpeg')[0])
                self.assertEqual(json.loads(text.text), result)
        asyncio.run(check())

    def test_identity(self):
        for k, val in [('printer', 'other'), ('receipt_job', 'other.gcode')]:
            args = dict(printer='unit', receipt_job='pair.gcode', address='device', job=self.job, producer='archive')
            args[k] = val
            with self.assertRaises(ValueError):
                b.provision(self.plan, G, **args)
        self.plan.key.sha256 = 'a'*64
        with self.assertRaises(ValueError):
            self.init()
        self.plan.key.sha256 = v.digest(G)
        run = self.init()
        for job in [dict(self.job, job_id='new'), dict(self.job, start_time=self.start+1), dict(self.job, filename='other')]:
            with self.assertRaises(ValueError):
                b.observe(run, address='device', job=job)
        with self.assertRaises(ValueError):
            b.observe(run, address='other', job=self.job)
        with self.assertRaises(ValueError):
            b.archive_tick(run, [])
        with self.assertRaises(ValueError):
            v.ingest(run, picture(0), captured=self.start, layer=1, state='complete')
        self.assertFalse(v.get_review_bundle(run)['timeline'])

    def test_corrupt_and_symlink(self):
        run = self.init()
        p = self.write(1)
        p.write_bytes(picture(5))
        with self.assertRaises(ValueError):
            b.lapse_tick(run, self.root)
        p.unlink()
        p.symlink_to(self.write(2))
        with self.assertRaises(OSError):
            b.lapse_tick(run, self.root)
        self.assertFalse(v.get_review_bundle(run)['timeline'])

    def test_archive_time_binding(self):
        run = self.init('archive')
        for key, t, state in [('other', 1, 'printing'), (run, -1, 'printing'), (run, 500, 'printing'), (run, 3, 'complete')]:
            with self.assertRaises(ValueError):
                b.archive_tick(run, [b.Sample(key, picture(0), self.start+t, state=state)])
        self.end('completed')
        for t in (99, 150):
            with self.assertRaises(ValueError):
                b.archive_tick(run, [b.Sample(run, picture(0), self.start+t, state='complete')])
        result = b.archive_tick(run, [b.Sample(run, picture(0), self.start+101, state='complete')])
        self.assertEqual(result['terminal_frame'], 1)
        self.assertTrue(v.get_completed_print_evidence(run)['images_jpeg'])

    def test_failure_lowered_bed(self):
        run = self.init('archive', 10)
        frames = [b.Sample(run, picture(n), self.start+n, n, 'printing',
                  dict(bed_z_mm=n*20, coverage='visible' if n<=2 else 'partial')) for n in range(1,9)]
        self.assertEqual(b.archive_tick(run, frames)['status'], 'rolling')
        self.end('error')
        shot = b.Sample(run, picture(10), self.start+101, 8, 'failed', dict(bed_z_mm=220, coverage='out_of_view'))
        result = b.archive_tick(run, [shot])
        self.assertEqual(result, b.archive_tick(run, [shot]))
        self.assertEqual(result['status'], 'failure')
        self.assertEqual(result['last_visible_in_print'], 2)
        self.assertEqual(result['sampled'][0]['id'], 2)
        self.assertIn('limited_bed_view', result['sampled'][-1]['warnings'])
        self.assertEqual(result['outcome_draft']['inspection'], 'unknown')
        self.assertEqual(result['verdict'], 'unreviewed')

    def test_stock_offline(self):
        run = self.init('stock')
        camera = b.u1_camera
        with patch.object(camera, 'address', return_value='device'), patch.object(camera, '_get', side_effect=AssertionError), \
             patch.object(camera, '_job', return_value=(run, 'printing', 1)) as job, patch.object(camera, '_shot') as shot:
            shot.return_value = picture(1), time.time()-60
            with self.assertRaises(ValueError):
                b.stock_tick(run)
            shot.return_value = picture(2), time.time()-5
            self.assertEqual(b.stock_tick(run)['timeline'], [1])
            job.return_value = run, 'complete', 2
            shot.return_value = picture(3), time.time()-1
            with self.assertRaises(ValueError):
                b.stock_tick(run)
            shot.side_effect = lambda ip: (picture(4), time.time())
            self.assertEqual(b.stock_tick(run)['terminal_frame'], 2)
            shot.reset_mock()
            self.assertEqual(b.stock_tick(run)['status'], 'completion')
            shot.assert_not_called()
