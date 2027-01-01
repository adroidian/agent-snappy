"""Simulation only: real driver gates, an in-memory Moonraker transport.

No sockets, hardware, private configuration, or start requests are used.
Run with printer on sys.path: python3.11 tests/run_all.py printer.
"""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
from copy import deepcopy
from email.parser import BytesParser
from email.policy import default
import inspect
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import kit
import snappy_u1 as driver
from test_snappy_u1 import healthy


class KitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / 'jobs'
        self.config = self.root / 'config.json'
        self.config.write_text(json.dumps({
            'target': 'http://127.0.0.1:1', 'expected_hostname': 'SIMULATED-U1',
            'materials': {str(i): f'SIMULATED PLA color{i}' for i in range(4)}}))
        self.gcode = self.root / 'test.gcode'
        self.gcode.write_bytes(b'PRINT_START\nT0\nG1 X1\nPRINT_END\n')
        self.status = healthy()
        self.files, self.requests = {}, []
        self.hostname = 'SIMULATED-U1'
        self.corrupt = False

        def request(client, method, path, data=None, content_type=None, raw=False):
            self.requests.append((method, path))
            if method == 'GET' and path == '/printer/info':
                return {'hostname': self.hostname, 'state': 'ready'}
            if path == '/server/files/list?root=gcodes' and method == 'GET':
                return [{'path': k, 'size': len(v)} for k, v in self.files.items()]
            if path == '/server/job_queue/status' and method == 'GET':
                return {'queued_jobs': [], 'queue_state': 'ready'}
            if method == 'GET' and path.startswith('/printer/objects/query?'):
                return {'status': deepcopy(self.status)}
            if method == 'GET' and path.startswith('/server/files/gcodes/'):
                return self.files[path.rsplit('/', 1)[1]]
            if method == 'POST' and path == '/server/files/upload':
                assert isinstance(content_type, str) and isinstance(data, bytes)
                msg = BytesParser(policy=default).parsebytes(
                    ('Content-Type: ' + content_type + '\r\n\r\n').encode() + data)
                fields = {p.get_param('name', header='content-disposition'): p
                          for p in msg.iter_parts()}
                self.assertEqual(fields['print'].get_payload(decode=True), b'false')
                self.assertEqual(fields['root'].get_payload(decode=True), b'gcodes')
                name = fields['file'].get_filename()
                self.files[name] = fields['file'].get_payload(decode=True)
                if self.corrupt:
                    self.files[name] += b';changed'
                return {'action': 'create_file', 'print_started': False, 'print_queued': False,
                        'item': {'path': name, 'root': 'gcodes', 'size': len(self.files[name])}}
            self.fail(f'Forbidden simulated request: {method} {path}')

        self.addCleanup(patch.stopall)
        patch.object(driver.Client, 'request', new=request).start()
        patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('No networking')).start()
        patch.object(driver, 'start', side_effect=AssertionError('No start')).start()
        patch.object(driver, '_finish_start', side_effect=AssertionError('No start')).start()

    def invoke(self, operation, **kwargs):
        result = kit.call(operation, self.config, self.work, **kwargs)
        self.assertIs(result['start_authorized'], False)
        json.dumps(result, allow_nan=False)
        return result

    def stage(self):
        return self.invoke('stage_print', gcode=self.gcode)

    def preflight(self, staged):
        return self.invoke('preflight_print', job_id=staged['job_id'])

    def test_public_signature_and_allowlist(self):
        signature = inspect.signature(kit.call)
        self.assertEqual(list(signature.parameters), ['operation', 'config', 'work', 'job_id', 'gcode', 'expected_sha256'])
        self.assertEqual(signature.parameters['expected_sha256'].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIs(signature.parameters['config'].annotation, Path)
        self.assertEqual(signature.parameters['job_id'].annotation, str | None)
        self.assertEqual(signature.parameters['gcode'].annotation, Path | None)
        self.assertIs(signature.return_annotation, dict)
        self.assertEqual(kit.OPERATIONS, {'get_printer_status', 'get_materials',
                                        'get_print_progress', 'stage_print', 'preflight_print'})

    def test_readers_do_not_write_or_require_idle(self):
        self.status['print_stats'] = {'state': 'printing', 'filename': 'sim.gcode', 'print_duration': 10}
        self.status['virtual_sdcard'] = {'progress': .25, 'is_active': True}
        self.status['display_status'] = {'progress': .25}
        self.assertEqual(self.invoke('get_printer_status')['status'], self.status)
        materials = self.invoke('get_materials')
        self.assertFalse(materials['physical_materials_verified'])
        self.assertEqual(set(materials['materials']), {'0', '1', '2', '3'})
        self.assertIn('filament_feed right', materials['telemetry'])
        progress = self.invoke('get_print_progress')
        self.assertEqual(progress['status']['virtual_sdcard']['progress'], .25)
        self.assertIn('print_duration', self.requests[-1][1])
        self.assertTrue(all(method == 'GET' for method, _ in self.requests))
        self.assertFalse(self.work.exists())

    def test_stage_and_preflight_receipts_are_host_usable(self):
        staged = self.stage()
        self.assertRegex(staged['job_id'], r'^[0-9a-f]{32}$')
        stage_path = Path(staged['receipt_path'])
        self.assertTrue(stage_path.is_absolute())
        self.assertEqual(stage_path.parent, self.work / staged['job_id'])
        self.assertEqual(driver.load(stage_path), staged['receipt'])
        result = self.preflight(staged)
        self.assertEqual(result['job_id'], staged['job_id'])
        self.assertEqual(result['stage_receipt_path'], str(stage_path))
        self.assertEqual(driver.load(result['receipt_path']), result['receipt'])
        driver.fresh(result['receipt'])
        self.assertEqual(result['receipt']['sha256'], staged['receipt']['sha256'])
        self.assertEqual(result['receipt']['inspection']['required_tools'], [0, 1, 2, 3])
        self.assertEqual(result['receipt']['expires_at'] - result['receipt']['preflight_at'], driver.TTL)
        if os.name == 'posix':
            self.assertEqual(stage_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(stage_path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual([r for r in self.requests if r[0] == 'POST'], [('POST', '/server/files/upload')])

    def test_same_bytes_fresh_job_ids_and_fresh_preflight_receipts(self):
        first = self.stage()
        with self.assertRaises(driver.Hold): self.stage()
        self.assertEqual(sum(m == 'POST' for m, _ in self.requests), 1)
        self.files.clear()  # Simulate independent operator removal.
        second = self.stage()
        self.assertNotEqual(first['job_id'], second['job_id'])
        self.assertEqual(first['receipt']['job'], second['receipt']['job'])
        a, b = self.preflight(first), self.preflight(first)
        self.assertNotEqual(a['receipt_path'], b['receipt_path'])
        self.assertNotEqual(a['receipt']['confirmation_id'], b['receipt']['confirmation_id'])
        self.assertEqual(driver.load(a['receipt_path']), a['receipt'])

    def test_unknown_operations_and_bad_arguments_fail_before_network(self):
        for operation, kwargs in [('start', {}), ('approve', {}), ('__dict__', {}),
                                  ('stage_print', {}), ('stage_print', {'gcode': self.gcode, 'job_id': 'a' * 32}),
                                  ('preflight_print', {}), ('preflight_print', {'job_id': 'a' * 32, 'gcode': self.gcode}),
                                  ('get_printer_status', {'job_id': 'a' * 32}),
                                  ('get_materials', {'gcode': self.gcode})]:
            with self.subTest(operation=operation), self.assertRaises(driver.Hold):
                self.invoke(operation, **kwargs)
        self.assertEqual(self.requests, [])

    def test_job_ids_are_not_receipt_paths(self):
        for job_id in ['../stage.json', '/etc/passwd', 'A' * 32, 'a' * 31, 'a' * 32 + '\n', 'a' * 32, 123]:
            with self.subTest(job_id=job_id), self.assertRaises(driver.Hold):
                self.invoke('preflight_print', job_id=job_id)
        self.assertEqual(self.requests, [])

    def test_symlinked_job_or_stage_rejected(self):
        staged = self.stage()
        link_id = 'b' * 32
        (self.work / link_id).symlink_to(Path(staged['receipt_path']).parent, target_is_directory=True)
        with self.assertRaises(driver.Hold):
            self.invoke('preflight_print', job_id=link_id)
        stage_path = Path(staged['receipt_path'])
        saved = stage_path.with_suffix('.saved')
        stage_path.rename(saved)
        stage_path.symlink_to(saved)
        with self.assertRaises(driver.Hold):
            self.preflight(staged)

    def test_unreviewed_gcode_still_rejected(self):
        self.gcode.write_bytes(b'T0\nRUN_SHELL_COMMAND CMD=oops\n')
        with self.assertRaises(driver.Hold):
            self.stage()
        self.assertEqual(self.requests, [])

    def test_identity_pin_still_checked(self):
        self.hostname = 'wrong'
        for op in ['get_printer_status', 'get_materials', 'get_print_progress', 'stage_print']:
            with self.subTest(op=op), self.assertRaises(driver.Hold):
                self.invoke(op, **({'gcode': self.gcode} if op == 'stage_print' else {}))
        self.assertFalse(any(method == 'POST' for method, _ in self.requests))

    def test_corrupt_upload_does_not_create_receipt_or_retry(self):
        self.corrupt = True
        with self.assertRaises(driver.Hold):
            self.stage()
        self.assertEqual(list(self.work.glob('*/stage.json')), [])
        self.assertEqual(sum(method == 'POST' for method, _ in self.requests), 1)

    def test_changed_remote_bytes_fail_job_bound_preflight(self):
        staged = self.stage()
        self.files[staged['receipt']['job']] += b';changed'
        with self.assertRaises(driver.Hold):
            self.preflight(staged)
        self.assertEqual(list(self.work.glob('*/preflight-*.json')), [])

    def test_changed_configuration_fails_job_bound_preflight(self):
        staged = self.stage()
        config = driver.load(self.config)
        config['materials']['3'] = 'changed ABS'
        self.config.write_text(json.dumps(config))
        with self.assertRaises(driver.Hold):
            self.preflight(staged)

    def test_preflight_preserves_idle_bed_and_all_four_material_gates(self):
        staged = self.stage()
        mutations = [('heater_bed', 'target', 60), ('heater_bed', 'temperature', 50),
                     ('print_stats', 'state', 'printing'), ('virtual_sdcard', 'is_active', True),
                     ('webhooks', 'state', 'shutdown')]
        mutations += [(f'filament_motion_sensor e{i}_filament', 'filament_detected', False)
                      for i in range(4)]
        for obj, key, value in mutations:
            self.status = healthy()
            self.status[obj][key] = value
            with self.subTest(obj=obj, key=key), self.assertRaises(driver.Hold):
                self.preflight(staged)
        self.assertEqual(list(self.work.glob('*/preflight-*.json')), [])

    def test_missing_telemetry_does_not_create_preflight(self):
        staged = self.stage()
        del self.status['filament_feed right']
        with self.assertRaises(KeyError):
            self.preflight(staged)
        self.assertEqual(list(self.work.glob('*/preflight-*.json')), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
