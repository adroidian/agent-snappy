"""Real FastMCP dispatcher → host-owned decision → loopback printer, no hardware."""
import asyncio
import json
import os
from unittest.mock import patch
import unittest

from host_bridge import attended_handler
from snappy_mcp import build_server
import test_approval as fixture


class Integration(unittest.TestCase):
    def exercise(self, mode):
        host = fixture.Host('test_text_without_threading')
        fixture.Host.setUpClass()
        self.addCleanup(fixture.Host.tearDownClass)
        host.setUp()
        self.addCleanup(host.tearDown)
        host.mode = mode
        models = host.cfg.parent / 'models'
        models.mkdir()
        host.files.clear()
        host.calls.clear()
        host.gcode.rename(models / 'selected.gcode')
        sha = host.job['sha256']
        with patch.dict(os.environ, {'SNAPPY_OUTPUT':str(host.cfg.parent/'models'),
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
            with self.assertRaises(Exception):
                invoke('stage_print', file='selected.gcode', sha256='0'*64)
            self.assertFalse(host.calls)
            staged = invoke('stage_print', file='selected.gcode', sha256=sha)
            job = staged['job_id']
            review = invoke('preflight_print', job_id=job)
            self.assertFalse(review['start_authorized'])
            self.assertEqual(host.posts('/printer/print/start'), 0)
            ledger[job] = (review['receipt_path'], 'Winter-r7', sha)
            plan = {'job_id':job,'revision':'Winter-r7','sha256':sha}
            def request(**kwargs):
                return asyncio.run(server.call_tool('start_print',dict(plan,**kwargs)))
            with self.assertRaises(Exception):
                request(sha256='0'*64)
            self.assertFalse(host.sent)
            if mode == 'ok':
                result = request()
                self.assertTrue(json.loads(result[0].text)['started_verified'])
            with self.assertRaises(Exception):
                request()
            self.assertEqual(host.posts('/printer/print/start'), int(mode == 'ok'))

    def test_start_once(self):
        self.exercise('ok')

    def test_cancel(self):
        self.exercise('cancel')

    def test_changed_file(self):
        self.exercise('reslice')
