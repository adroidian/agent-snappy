"""Isolated loopback fixtures only. Never imports guard.fetch or a live target."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
from typing import Any, cast
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import snappy_u1 as app

HERE = Path(__file__).resolve().parents[2] / 'printer'



def healthy():
    s: dict[str, Any] = {'webhooks': {'state': 'ready'}, 'virtual_sdcard': {'is_active': False},
         'print_stats': {'state': 'standby'}, 'heater_bed': {'temperature': 23, 'target': 0},
         'filament_feed left': {}, 'filament_feed right': {}}
    for i in range(4):
        s[f'filament_motion_sensor e{i}_filament'] = {'filament_detected': True}
        s['filament_feed ' + ('left' if i < 2 else 'right')]['extruder' + str(i)] = {
            'filament_detected': True, 'module_exist': True, 'channel_error': 'ok', 'channel_state': 'load_finish'}
    return s


class FixtureServer(ThreadingHTTPServer):
    fixture: Any


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def reply(self, obj, status=200, raw=False):
        data = obj if raw else json.dumps({'result': obj}).encode()
        self.send_response(status); self.send_header('Content-Length', str(len(data))); self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        f = cast(FixtureServer, self.server).fixture
        f.calls.append(('GET', self.path))
        if self.path == '/printer/info':
            if f.redirect:
                self.send_response(302); self.send_header('Location', '/should-not-follow'); self.end_headers(); return
            self.reply({'hostname': f.hostname, 'state': 'ready'})
        elif self.path == '/server/files/list?root=gcodes':
            self.reply(getattr(f, 'listing', [{'path': k, 'size': len(v)} for k, v in f.files.items()]))
        elif self.path == '/server/job_queue/status':
            self.reply(getattr(f, 'queue', {'queued_jobs': [], 'queue_state': 'ready'}))
        elif self.path.startswith('/printer/objects/query?'):
            self.reply({'status': f.status})
        elif self.path.startswith('/server/files/gcodes/'):
            self.reply(f.files.get(self.path.rsplit('/', 1)[1], b''), raw=True)
        else:
            self.reply({}, 404)

    def do_POST(self):
        f = cast(FixtureServer, self.server).fixture
        body = self.rfile.read(int(self.headers['Content-Length']))
        f.calls.append(('POST', self.path))
        if self.path == '/server/files/upload':
            msg = BytesParser(policy=default).parsebytes(('Content-Type: ' + self.headers['Content-Type'] + '\r\n\r\n').encode() + body)
            fields = {p.get_param('name', header='content-disposition'): p for p in msg.iter_parts()}
            assert fields['print'].get_payload(decode=True) == b'false'
            assert fields['root'].get_payload(decode=True) == b'gcodes'
            job = fields['file'].get_filename()
            payload = fields['file'].get_payload(decode=True)
            assert isinstance(payload, bytes)
            assert fields['checksum'].get_payload(decode=True) == app.digest(payload).encode()
            f.files[job] = payload + (b';changed' if f.corrupt else b'')
            receipt = {'action': 'create_file', 'print_started': False, 'print_queued': False,
                       'item': {'path': job, 'root': 'gcodes', 'size': len(payload)}}
            response = getattr(f, 'upload_reply', lambda obj: json.dumps(obj).encode())(receipt)
            if response is not None:
                self.reply(response, 201, raw=True)
        elif self.path == '/printer/print/start':
            if f.start_failure:
                self.reply({}, 500); return
            job = json.loads(body)['filename']
            f.status['print_stats'] = {'state': 'printing', 'filename': job}
            f.status['virtual_sdcard']['is_active'] = True
            if not getattr(f, 'drop_start', False):
                self.reply('ok')
        else:
            self.reply({}, 404)


class PrinterFixture(unittest.TestCase):
    upload_reply: object
    drop_start: bool = False

    @classmethod
    def setUpClass(cls):
        cls.server = FixtureServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True); cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=HERE, prefix='.fixture-')
        self.root = Path(self.temp.name)
        self.status, self.calls, self.files = healthy(), [], {}
        self.corrupt = self.redirect = self.start_failure = False
        self.hostname = 'ISOLATED-FAKE-U1'
        self.server.fixture = self
        self.cfg = self.root / 'config.json'
        self.cfg.write_text(json.dumps({'target': f'http://127.0.0.1:{self.server.server_port}',
                                       'expected_hostname': self.hostname,
                                       'materials': {str(i): f'fixture PLA color{i}' for i in range(4)}}))
        self.client = app.Client(app.config(self.cfg))
        self.gcode = self.root / 'fixture.gcode'
        self.gcode.write_bytes(b'PRINT_START\nSM_PRINT_AUTO_FEED EXTRUDER=3\nT2\nG1 X1\nPRINT_END\n')
        self.stage_path, self.pre_path = self.root / 'stage.json', self.root / 'pre.json'

    def tearDown(self):
        self.temp.cleanup()

    def cli(self, *args):
        env = dict(os.environ, HTTP_PROXY='http://127.0.0.1:1', HTTPS_PROXY='http://127.0.0.1:1')
        return subprocess.run([sys.executable, str(HERE / 'snappy_u1.py'), '--config', str(self.cfg), *map(str, args)],
                              capture_output=True, text=True, env=env, timeout=15)

    def ready(self):
        app.stage(self.client, self.gcode, self.stage_path)
        return app.preflight(self.client, self.stage_path, self.pre_path)

    def attended(self, answer=None):
        r = app.load(self.pre_path)
        with patch.object(sys.stdin, 'isatty', return_value=True), patch.object(sys.stdout, 'isatty', return_value=True), \
             patch('builtins.input', return_value=answer if answer is not None else app.confirmation(self.client.c, r)), \
             patch('sys.stdout', new=io.StringIO()) as out:
            # Replaced stdout must itself report a terminal.
            out.isatty = lambda: True
            return app.start(self.client, self.pre_path)

    def posts(self, endpoint):
        return sum(c == ('POST', endpoint) for c in self.calls)


class WorkflowTests(PrinterFixture):
    def test_invalid_receipts_never_promote_verified_bytes(self):
        cases = [lambda r: b'{', lambda r: b'[]', lambda r: b'['*2000 + b']'*2000,
                 lambda r: b'{"print_queued":true,' + json.dumps(r).encode()[1:],
                 lambda r: json.dumps({'result': r, 'error': None}).encode(),
                 lambda r: json.dumps({'result': r, 'print_started': True}).encode(),
                 lambda r: json.dumps({k:v for k,v in r.items() if k != 'print_queued'}).encode()]
        for delta in ({'action':'modify_file'}, {'print_started':0}, {'print_started':True},
                      {'print_queued':True}, {'print_queued':'false'}, {'item':None}):
            cases.append(lambda r, d=delta: json.dumps(r | d).encode())
        for field in ({'path':'other.gcode'}, {'root':'config'}, {'size':1}, {'size':True}):
            cases.append(lambda r, d=field: json.dumps(r | {'item': r['item'] | d}).encode())
        for i, reply in enumerate(cases):
            with self.subTest(case=i):
                self.upload_reply = reply
                self.gcode.write_bytes(f'T0 ; case {i}\n'.encode())
                with self.assertRaisesRegex(app.Hold, "receipt_valid=False.*'bytes': True"):
                    app.stage(self.client, self.gcode, self.stage_path)
                self.assertFalse(self.stage_path.exists())
                with self.assertRaisesRegex(app.Hold, 'unresolved'):
                    app.stage(self.client, self.gcode, self.stage_path)
        self.assertEqual([p for m,p in self.calls if m == 'POST'], ['/server/files/upload'] * len(cases))
        self.assertNotIn(('GET', '/server/files/gcodes/other.gcode'), self.calls)

    def test_unsafe_readback(self):
        self.queue = {'queue_state':'ready', 'queued_jobs':['unexpected']}
        self.status['virtual_sdcard']['is_active'] = True
        with self.assertRaisesRegex(app.Hold, "'idle': False, 'queue_empty': False"):
            app.stage(self.client, self.gcode, self.stage_path)
        self.assertFalse(self.stage_path.exists())

    def test_invalid_inventory_and_existing_job(self):
        job = 'snappy-' + app.digest(self.gcode.read_bytes()) + '.gcode'
        for listing in (None, {}, [{}], [{'path':'./'+job}], [{'path':job.upper()}], [{'path':job}]):
            self.listing = listing
            with self.assertRaises(app.Hold): app.stage(self.client, self.gcode, self.stage_path)
        self.assertFalse(any(m == 'POST' for m,p in self.calls))

    def test_json_limits(self):
        inner = json.dumps('"' + '['*2000).encode()
        app.moonraker_json(b'['*100 + inner + b']'*100)
        for body in (b'['*101 + inner + b']'*101, b'{]', b'NaN'):
            with self.assertRaises(app.Hold): app.moonraker_json(body)

    def test_no_arguments_and_offline_inspection(self):
        self.assertEqual(self.cli().returncode, 0)
        self.gcode.write_bytes(b'PRINT_START\nSM_PRINT_AUTO_FEED EXTRUDER=3\nT0\nT1\nT2\nG1 X1\nPRINT_END\n')
        result = self.cli('inspect', self.gcode)
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info['explicit_tools'], [0, 1, 2])
        self.assertEqual(info['required_tools'], [0, 1, 2, 3])
        self.assertEqual(info['referenced_tools'], [0, 1, 2, 3])
        self.assertEqual(self.calls, [])

    def test_cli_status_stage_preflight_readback(self):
        for args in [('status',), ('stage', self.gcode, '--receipt', self.stage_path, '--allow-upload'),
                     ('preflight', '--stage', self.stage_path, '--receipt', self.pre_path)]:
            result = self.cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.posts('/server/files/upload'), 1)
        self.assertEqual(self.posts('/printer/print/start'), 0)
        self.assertEqual(app.load(self.pre_path)['materials'], self.client.c['materials'])

    def test_upload_flag_required(self):
        self.assertNotEqual(self.cli('stage', self.gcode, '--receipt', self.stage_path).returncode, 0)
        self.assertEqual(self.calls, [])

    def test_exact_upload_corruption_rejected(self):
        self.corrupt = True
        with self.assertRaises(app.Hold): app.stage(self.client, self.gcode, self.stage_path)
        self.assertFalse(self.stage_path.exists())
        self.assertEqual(self.posts('/server/files/upload'), 1)

    def test_identity_mismatch(self):
        self.hostname = 'wrong'
        with self.assertRaises(app.Hold): app.stage(self.client, self.gcode, self.stage_path)
        self.assertEqual(self.posts('/server/files/upload'), 0)

    def test_redirect_refused(self):
        self.redirect = True
        self.assertEqual(self.cli('status').returncode, 2)
        self.assertEqual(self.calls, [('GET', '/printer/info')])

    def test_invalid_targets_fail_before_network(self):
        for target in ['http://example.com', 'http://8.8.8.8', 'http://0.0.0.0', 'http://127.0.0.1/a',
                       'http://user:secret@127.0.0.1', 'file:///etc/passwd']:
            value = app.load(self.cfg); value['target'] = target; self.cfg.write_text(json.dumps(value))
            self.assertEqual(self.cli('status').returncode, 2, target)
        self.assertEqual(self.calls, [])

    def test_reject_unknown_commands_tools_and_dynamic_syntax(self):
        for raw in [b'T4', b'ACTIVATE_EXTRUDER EXTRUDER=extruder', b'SM_PRINT_AUTO_FEED EXTRUDER=4\nT0',
                    b'T0\nRUN_SHELL_COMMAND CMD=oops', b'T0\nG1 X{var}', b'T0\nM104 T9 S200', b'G1 X2']:
            with self.subTest(raw=raw), self.assertRaises(app.Hold): app.inspect_bytes(raw)
        self.assertEqual(app.inspect_bytes(b'T2 ; T3\n')['required_tools'], [0, 1, 2, 3])

    def test_guard_denials_all_four_tools_and_bed(self):
        mutations = [('heater_bed', 'target', 1), ('heater_bed', 'temperature', 45),
                     ('heater_bed', 'temperature', float('nan')), ('heater_bed', 'temperature', True),
                     ('print_stats', 'state', 'paused'), ('virtual_sdcard', 'is_active', True),
                     ('webhooks', 'state', 'shutdown')]
        for obj, field, value in mutations:
            s = healthy(); s[obj][field] = value
            with self.subTest(obj=obj, value=value), self.assertRaises(app.Hold): app.check_status(s)
        for i in range(4):
            s = healthy(); s[f'filament_motion_sensor e{i}_filament']['filament_detected'] = False
            with self.assertRaises(app.Hold): app.check_status(s)
            for field, value in [('module_exist', False), ('filament_detected', False),
                                 ('channel_error', 'jam'), ('channel_state', 'loading')]:
                s = healthy(); s['filament_feed ' + ('left' if i < 2 else 'right')]['extruder' + str(i)][field] = value
                with self.assertRaises(app.Hold): app.check_status(s)

    def test_missing_telemetry_fails_closed_cli(self):
        del self.status['filament_feed right']
        self.assertEqual(self.cli('status').returncode, 2)

    def test_start_piped_rejected(self):
        self.ready()
        self.assertEqual(self.cli('start', '--preflight', self.pre_path).returncode, 2)
        self.assertEqual(self.posts('/printer/print/start'), 0)

    def test_wrong_confirmation_rejected(self):
        self.ready()
        with self.assertRaises(app.Hold): self.attended('yes')
        self.assertEqual(self.posts('/printer/print/start'), 0)

    def test_expired_future_preflight_rejected(self):
        r = self.ready()
        for at in [time.time() - 100, time.time() + 100]:
            r['preflight_at'], r['expires_at'] = at, at + app.TTL
            self.pre_path.write_text(json.dumps(r))
            with self.assertRaises(app.Hold): self.attended()
        self.assertEqual(self.posts('/printer/print/start'), 0)

    def test_changed_stage_or_materials_target_rejected(self):
        r = self.ready()
        self.files[r['job']] += b';mutation'
        with self.assertRaises(app.Hold): self.attended()
        self.files[r['job']] = self.gcode.read_bytes()
        self.client.c['materials']['3'] = 'different ABS'
        with self.assertRaises(app.Hold): self.attended()
        self.assertEqual(self.posts('/printer/print/start'), 0)

    def test_state_changes_after_confirmation_block_start(self):
        r = self.ready()
        def answer(prompt):
            self.status['heater_bed']['target'] = 60
            return app.confirmation(self.client.c, r)
        with patch.object(sys.stdin, 'isatty', return_value=True), patch.object(sys.stdout, 'isatty', return_value=True), \
             patch('builtins.input', side_effect=answer), patch('builtins.print'):
            with self.assertRaises(app.Hold): app.start(self.client, self.pre_path)
        self.assertEqual(self.posts('/printer/print/start'), 0)

    def test_success_single_start_and_copied_receipt_denied(self):
        self.ready()
        self.assertTrue(self.attended()['started_verified'])
        other = self.root / 'copy'; other.mkdir(); copy_path = other / 'copy.json'
        copy_path.write_bytes(self.pre_path.read_bytes()); self.pre_path = copy_path
        with self.assertRaises(app.Hold): self.attended()
        self.assertEqual(self.posts('/printer/print/start'), 1)

    def test_failed_start_consumed_no_retry(self):
        self.ready(); self.start_failure = True
        with self.assertRaises(app.Hold): self.attended()
        with self.assertRaises(app.Hold): self.attended()
        self.assertEqual(self.posts('/printer/print/start'), 1)

    def test_ambiguous_start_readback_stays_consumed(self):
        self.ready()
        original = self.client.request
        def request(method, path, *args, **kwargs):
            if path == '/printer/objects/query?print_stats=state,filename':
                return {'status': {'print_stats': {'filename': 'other.gcode', 'state': 'standby'}}}
            return original(method, path, *args, **kwargs)
        with patch.object(self.client, 'request', side_effect=request):
            with self.assertRaises(app.Hold): self.attended()
        with self.assertRaises(app.Hold): self.attended()
        self.assertEqual(self.posts('/printer/print/start'), 1)

    def test_timeout_never_retries(self):
        self.ready()
        original = self.client.opener.open
        attempts = []
        def opened(req, *args, **kwargs):
            if req.full_url.endswith('/printer/print/start'):
                attempts.append(req.full_url)
                raise TimeoutError('fixture timeout')
            return original(req, *args, **kwargs)
        with patch.object(self.client.opener, 'open', side_effect=opened):
            with self.assertRaises(app.Hold): self.attended()
            with self.assertRaises(app.Hold): self.attended()
        self.assertEqual(len(attempts), 1)

    def test_receipts_not_overwritten(self):
        self.ready()
        with self.assertRaises(app.Hold): app.stage(self.client, self.gcode, self.stage_path)
        with self.assertRaises(app.Hold): app.preflight(self.client, self.stage_path, self.pre_path)
        self.assertEqual(self.posts('/server/files/upload'), 1)

    @unittest.skipUnless(os.name == 'posix', 'PTY integration requires POSIX; CLI is stdlib portable')
    def test_real_cli_attended_terminal_start(self):
        import pty
        r = self.ready()
        master, slave = pty.openpty()
        proc = subprocess.Popen([sys.executable, str(HERE / 'snappy_u1.py'), '--config', str(self.cfg),
                                 'start', '--preflight', str(self.pre_path)], stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        output = b''; sent = False; deadline = time.monotonic() + 15
        try:
            while time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try: chunk = os.read(master, 65536)
                    except OSError: break
                    if not chunk: break
                    output += chunk
                    if b'> ' in output and not sent:
                        os.write(master, (app.confirmation(self.client.c, r) + '\n').encode()); sent = True
                if proc.poll() is not None: break
            self.assertEqual(proc.wait(timeout=2), 0, output.decode(errors='replace'))
            self.assertTrue(sent)
            self.assertEqual(self.posts('/printer/print/start'), 1)
        finally:
            if proc.poll() is None: proc.kill(); proc.wait()
            os.close(master)


if __name__ == '__main__':
    unittest.main(verbosity=2)
