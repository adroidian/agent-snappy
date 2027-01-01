"""In-memory controls; only synthetic identities cross CLI/stdio."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

import fabrication
from print_control import SimulatedControl, WINDOW
from test_material_evidence import Loopback, ROOT

OP = 'simulate_print_control'
CHECKS = dict(ready=True, attended=True, safe=True, feed_verified=True, cause_cleared=True)


def prepare(action='pause', state='printing'):
    sim = SimulatedControl('sim', 'plate.gcode', state)
    r = sim.inspect(**CHECKS)
    sim.grant(action, r, ttl_seconds=2)
    return sim, dict(printer=r.printer, filename=r.filename, run_id=r.run_id, version=r.version, action=action)


class Contract(unittest.TestCase):
    def test_sequence_requires_new_decisions(self):
        sim, args = prepare()
        with self.assertRaises(ValueError):
            fabrication.tools(simulation=lambda: None)
        for action, expected in [('pause', 'paused'), ('resume', 'printing'), ('cancel', 'cancelled')]:
            if action != 'pause':
                with self.assertRaises(ValueError):
                    sim.grant(action, sim.read())  # readback is not a new inspection
                r = sim.inspect(**CHECKS)
                sim.grant(action, r)
                args.update(action=action, version=r.version)
            receipt = sim.request(**args)
            self.assertEqual(receipt['state'], expected)
            self.assertEqual(sim.read().state, expected)
            self.assertTrue(receipt['verified'] and receipt['simulated'])
            self.assertFalse(receipt['retry'])
            with self.assertRaises(ValueError):
                sim.request(**args)
        for action in ('pause', 'resume', 'cancel'):
            with self.assertRaises(ValueError):
                sim.grant(action, sim.inspect(**CHECKS))
        sim, args = prepare('cancel', 'paused')
        self.assertEqual(sim.request(**args)['state'], 'cancelled')

    def test_wrong_binding_burns_grant(self):
        for change in [dict(action='cancel'), dict(printer='SIM'), dict(filename='Plate.gcode'),
                       dict(version=True), dict(version=3), dict(run_id=''), dict(run_id=prepare()[1]['run_id'])]:
            sim, args = prepare()
            with patch.object(sim, '_dispatch') as send:
                for request in (args | change, args):
                    with self.assertRaises(ValueError):
                        sim.request(**request)
                with self.assertRaises(ValueError):
                    sim.grant('pause', sim.read())
                send.assert_not_called()

    def test_unverified_or_invalid(self):
        sim = SimulatedControl('sim', 'plate.gcode', 'paused')
        for key in CHECKS:
            for value in (False, None, 1, 'yes'):
                with self.assertRaises(ValueError):
                    malformed: dict = CHECKS | {key: value}
                    sim.grant('resume', sim.inspect(**malformed))
        for ttl in (0, True, 6, -1):
            with self.assertRaises(ValueError):
                sim.grant('resume', sim.inspect(**CHECKS), ttl_seconds=ttl)
        with self.assertRaises(ValueError):
            sim.grant('pause', sim.inspect(**CHECKS))
        with self.assertRaises(ValueError):
            sim.grant('resume', prepare('resume', 'paused')[0].read())
        sim, args = prepare()
        sim.revoke()
        with self.assertRaises(ValueError):
            sim.request(**args)
        refreshed = sim.inspect(**CHECKS)
        sim.grant('pause', refreshed)
        with self.assertRaises(ValueError):
            sim.request(**args)

    def test_changed_before_dispatch(self):
        for change in [dict(active=False), dict(active=1), dict(run_id='new'), dict(printer='other'),
                       dict(filename='new'), dict(safe=False), dict(state='error'), dict(ready=None)]:
            sim, args = prepare()
            r = sim.read()
            with patch.object(sim, 'read', side_effect=[r, replace(r, **change)]), patch.object(sim, '_dispatch') as send:
                with self.assertRaises(ValueError):
                    sim.request(**args)
                send.assert_not_called()
        sim, args = prepare()
        sim._current = prepare()[0].read()  # same filename, same version, new run
        with self.assertRaises(ValueError):
            sim.request(**args)

    def test_expiry_after_final_read_and_stale_review(self):
        with patch('print_control.monotonic_ns', return_value=100) as clock:
            sim, args = prepare()
            r = sim.read()
            def delayed():
                clock.return_value = 2_000_000_100
                return r
            with patch.object(sim, 'read', side_effect=delayed), patch.object(sim, '_dispatch') as send:
                with self.assertRaises(ValueError):
                    sim.request(**args)
                send.assert_not_called()
            r = sim.inspect(**CHECKS)
            for now in (r.sampled - 1, r.sampled + WINDOW):
                clock.return_value = now
                with self.assertRaises(ValueError):
                    sim.grant('pause', r)

    def test_ambiguous_dispatch_readback_quarantines(self):
        for fault in ('timeout', 'ack_only', 'switch', 'stale', 'unavailable', 'lost_ack'):
            sim, args = prepare()
            apply = sim._dispatch
            def dispatch(target):
                if fault == 'timeout':
                    raise TimeoutError
                if fault == 'ack_only':
                    return
                apply(target)
                if fault == 'switch':
                    sim._current = replace(sim.read(), run_id='different')
                if fault == 'stale':
                    sim._current = replace(sim.read(), sampled=0)
                if fault == 'lost_ack':
                    raise TimeoutError
            with patch.object(sim, '_dispatch', side_effect=dispatch) as send, patch.object(sim, 'read', wraps=sim.read) as read:
                if fault == 'unavailable':
                    read.side_effect = [sim._current, sim._current, OSError()]
                receipt = sim.request(**args)
                self.assertGreaterEqual(read.call_count, 3)
                self.assertFalse(receipt['retry'])
                self.assertEqual(receipt['verified'], fault == 'lost_ack')
                self.assertEqual(receipt['state'], 'paused' if fault == 'lost_ack' else 'unknown')
                with self.assertRaises(ValueError):
                    sim.request(**args)
                if fault != 'lost_ack':
                    with self.assertRaises(ValueError):
                        sim.grant('cancel', sim.inspect(**CHECKS))
                send.assert_called_once()

    def test_concurrent_requests_dispatch_once(self):
        sim, args = prepare()
        def attempt(_):
            try:
                return sim.request(**args)['verified']
            except ValueError:
                return False
        with ThreadPoolExecutor(8) as pool, patch.object(sim, '_dispatch', wraps=sim._dispatch) as send:
            self.assertEqual(sum(pool.map(attempt, range(16))), 1)
            send.assert_called_once()


# Test-only host. No parser or tool in the kit can create its decision.
HOST = '''
import sys
sys.path.insert(0, 'tests/printer')
from test_print_control import prepare, OP
import fabrication, json, sys, pathlib
sim, args = prepare('resume', 'paused')
if sys.argv[1] == 'stdio':
    import snappy_mcp
    server = snappy_mcp.build_server(simulation=sim)
    pathlib.Path(sys.argv[2]).write_text(json.dumps(args))
    server.run(transport='stdio')
else:
    sys.argv = ['host', OP, json.dumps(args | json.loads(sys.argv[1]))]
    fabrication.main(simulation=sim)
'''


class Interfaces(Loopback):
    async def test_discovery_and_dispatch(self):
        self.env.update(SNAPPY_ENABLE_STAGE='1', SNAPPY_ENABLE_CONTROL='1', SNAPPY_PRINTER_CONFIG=str(self.cfg))
        path = self.cfg.parent/'public-request.json'
        for injected in (False, True):
            cmd = ['-c', HOST, 'stdio', str(path)] if injected else [str(ROOT/'snappy_mcp.py')]
            params = StdioServerParameters(command=sys.executable, args=cmd, cwd=str(ROOT), env=self.env)
            async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
                await client.initialize()
                tools = {t.name:t for t in (await client.list_tools()).tools}
                cap = (await client.call_tool('get_capabilities', {})).content[0]
                assert isinstance(cap, TextContent)
                self.assertEqual(set(json.loads(cap.text)['tools']), set(tools))
                self.assertEqual(OP in tools, injected)
                self.assertFalse(set(tools) & {'pause_print', 'cancel_print', 'resume_print', 'start_print'})
                if not injected:
                    self.assertEqual(set(json.loads((await self.cli('get_capabilities', {})).stdout)['tools']), set(tools))
                    self.assertEqual((await self.cli(OP, {})).returncode, 2)
                    self.assertTrue((await client.call_tool(OP, {})).isError)
                    continue
                args = json.loads(path.read_text())
                self.assertEqual(set(tools[OP].inputSchema['properties']), set(args))
                for extra in [dict(approved=True), dict(grant='yes'), dict(ready=True), dict(version='2')]:
                    self.assertTrue((await client.call_tool(OP, args | extra)).isError)
                response = await client.call_tool(OP, args)
                self.assertFalse(response.isError)
                text = response.content[0]
                assert isinstance(text, TextContent)
                self.assertEqual(json.loads(text.text)['state'], 'printing')
                self.assertTrue((await client.call_tool(OP, args)).isError)
        for extra in ({}, {'approved':True}):
            proc = await asyncio.to_thread(subprocess.run, [sys.executable, '-c', HOST, json.dumps(extra)],
                                           cwd=ROOT, env=self.env, timeout=30, capture_output=True)
            self.assertEqual(proc.returncode, 2 if extra else 0, proc.stderr)
            if not extra:
                self.assertEqual(json.loads(proc.stdout)['state'], 'printing')
        self.assertEqual(self.calls, [])
