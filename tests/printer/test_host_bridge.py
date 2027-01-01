"""Real FastMCP dispatcher → host-owned decision → loopback printer, no hardware."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import asyncio
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch
import unittest

from host_bridge import attended_handler
from snappy_mcp import build_server
import test_approval as fixture



class Integration(unittest.TestCase):
    def exercise(self, mode, payload=None):
        host = fixture.Host('test_text_without_threading')
        fixture.Host.setUpClass()
        self.addCleanup(fixture.Host.tearDownClass)
        fixture.fixture.PrinterFixture.setUp(host)  # No preliminary stage or discarded requests.
        self.addCleanup(host.tearDown)
        host.setup_transport({})
        host.mode = mode
        models = host.cfg.parent / 'models'
        models.mkdir()
        if payload is not None:
            host.gcode.write_bytes(payload)
        data = host.gcode.read_bytes()
        host.gcode.rename(models / 'selected.gcode')
        sha = hashlib.sha256(data).hexdigest()
        remote = f'snappy-{sha}.gcode'
        if mode == 'wrapped':
            host.upload_reply = lambda obj: json.dumps({'result': obj}).encode()
        if mode == 'lost_upload':
            host.upload_reply = lambda obj: None
        host.drop_start = mode == 'lost_start'
        with patch.dict(os.environ, {'SNAPPY_OUTPUT':str(models), 'SNAPPY_MOONRAKER_API_KEY':'',
                                     'SNAPPY_ENABLE_STAGE':'1','SNAPPY_PRINTER_CONFIG':str(host.cfg)}):
            ledger = {}
            start = attended_handler(ledger.__getitem__,
                                     lambda:host.route, lambda route:host.transport)
            server = build_server(start)
            self.assertNotIn('start_print', [t.name for t in asyncio.run(build_server().list_tools())])
            self.assertIn('start_print', [t.name for t in asyncio.run(server.list_tools())])

            def invoke(op, **args):
                result = asyncio.run(server.call_tool(op, args))
                return json.loads(result[0].text)

            with self.assertRaisesRegex(Exception, 'HOLD'):
                invoke('stage_print', file='selected.gcode', sha256=sha, start=True)
            with self.assertRaisesRegex(Exception, 'HOLD'):
                invoke('stage_print', file='selected.gcode', sha256='0'*64)
            self.assertFalse(host.calls)
            if mode == 'lost_upload':
                root = host.root / '.snappy-kit'
                before = set(root.glob('*'))
                with self.assertRaisesRegex(Exception, 'HOLD'):
                    invoke('stage_print', file='selected.gcode', sha256=sha)
                self.assertEqual(host.files, {remote: data})
                directory, = set(root.iterdir()) - before
                self.assertFalse((directory / 'stage.json').exists())
                checks = host.root / '.snappy-u1-state' / (remote + '.upload.checks')
                proof = json.loads(checks.read_text())
                self.assertIs(proof['receipt_valid'], False)
                self.assertEqual(proof['observed'], dict(path_size=True, bytes=True, idle=True, queue_empty=True))
                with self.assertRaisesRegex(Exception, 'HOLD'):
                    invoke('preflight_print', job_id=directory.name)
                with self.assertRaisesRegex(Exception, 'HOLD'):
                    invoke('start_print', job_id=directory.name, revision='Winter-r7', sha256=sha)
                self.assertFalse(host.sent)
                self.assertEqual([p for m,p in host.calls if m == 'POST'], ['/server/files/upload'])
                return
            staged = invoke('stage_print', file='selected.gcode', sha256=sha)
            self.assertEqual(host.files, {remote: data})
            job = staged['job_id']
            review = invoke('preflight_print', job_id=job)
            host.job = json.loads(Path(review['receipt_path']).read_text())
            self.assertFalse(review['start_authorized'])
            self.assertEqual(host.posts('/printer/print/start'), 0)
            ledger[job] = (review['receipt_path'], 'Winter-r7', sha)
            plan = {'job_id':job,'revision':'Winter-r7','sha256':sha}

            def request(**kwargs):
                return invoke('start_print', **dict(plan, **kwargs))

            with self.assertRaisesRegex(Exception, 'HOLD'):
                request(approved=True)
            with self.assertRaisesRegex(Exception, 'HOLD'):
                request(sha256='0'*64)
            self.assertFalse(host.sent)
            if mode in ('ok', 'wrapped'):
                self.assertEqual(request(), dict(started_verified=True, job=remote, sha256=sha))
            else:
                with self.assertRaisesRegex(Exception, 'HOLD'):
                    request()
            self.assertEqual(len(host.sent), 2)
            posts = ['/server/files/upload']
            if mode in ('ok', 'wrapped', 'lost_start'):
                posts.append('/printer/print/start')
                self.assertEqual(host.status['print_stats'], dict(state='printing', filename=remote))
                host.status = fixture.fixture.healthy()  # Replay must fail even if the printer looks idle.
            with self.assertRaisesRegex(Exception, 'HOLD'):
                request()
            self.assertEqual(len(host.sent), 2)
            self.assertEqual([p for m,p in host.calls if m == 'POST'], posts)
            return job, remote

    def test_start_once(self): self.exercise('ok')
    def test_wrapped(self): self.exercise('wrapped')
    def test_cancel(self): self.exercise('cancel')
    def test_changed_file(self): self.exercise('reslice')
    def test_expired(self): self.exercise('expired')
    def test_wrong_operator(self): self.exercise('operator')
    def test_wrong_printer(self): self.exercise('identity')
    def test_hot(self): self.exercise('hot')
    def test_queue_changed(self): self.exercise('queue')
    def test_upload_response_lost(self): self.exercise('lost_upload')
    def test_start_response_lost(self): self.exercise('lost_start')
