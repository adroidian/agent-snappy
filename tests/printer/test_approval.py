"""In-memory host; real preflight, shared approval, loopback U1 and readback."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
from dataclasses import replace
import re
from unittest.mock import patch

import snappy_approval as app
import test_snappy_u1 as fixture


class Host(fixture.PrinterFixture):
    def setUp(self):
        super().setUp()
        self.setup_transport(self.ready())

    def setup_transport(self, job):
        self.job = job
        self.active = app.Route('sms', 'workshop', 'private-line', 'maker')
        self.route = self.active
        self.sent = []
        self.mode = 'ok'
        self.transport = app.TextTransport(lambda: self.route, self.send, self.inbox)

    def send(self, route, text):
        self.assertEqual(route, self.active)
        self.sent.append(text)
        return 'outbound-id'

    def inbox(self):
        text = self.sent[0]
        self.assertIn(self.job['sha256'], text)
        self.assertIn('Winter-r7', text)
        code = re.findall(r'PRINT [A-F0-9]{10}', text)[0]
        event = app.Event(self.active, 'text', code, 'incoming-id')
        mode = self.mode
        if mode in ('channel', 'account', 'operator', 'conversation'):
            event = replace(event, route=replace(self.active, **{mode: 'other'}))
        if mode == 'cancel': event = replace(event, value=code.replace('PRINT', 'CANCEL'))
        if mode == 'wrong': event = replace(event, value=code + '!')
        if mode == 'plain': event = replace(event, value='yes')
        if mode == 'action': event = replace(event, kind='action')
        if mode == 'reply': event = replace(event, reply_to='other')
        if mode == 'bot': event = {'approved': True}
        if mode == 'revoke': self.route = replace(self.active, account='revoked')
        if mode == 'reslice': self.files[self.job['job']] += b'; changed'
        if mode == 'identity': self.hostname = 'another-printer'
        if mode == 'hot': self.status['heater_bed']['target'] = 60
        if mode == 'queue': self.queue = {'queued_jobs': ['other'], 'queue_state': 'ready'}
        if mode == 'expired':
            with patch.object(app.u1.time, 'time', return_value=self.job['expires_at'] + 1):
                yield [event]
            return
        yield [event, event] if mode == 'duplicate' else [event]

    def request(self, prefer=None):
        return app.attended(self.client, self.cfg, self.pre_path, 'Winter-r7', self.job['sha256'],
                            self.active, self.transport, prefer=prefer)

    def test_text_without_threading(self):
        self.assertEqual(app.discover(self.transport, self.active), ('text',))
        self.assertTrue(self.request()['started_verified'])
        self.assertIn('Printing verified', self.sent[-1])
        self.status = fixture.healthy()
        with self.assertRaises(app.u1.Hold): self.request()
        self.assertEqual(self.posts('/printer/print/start'), 1)
        self.assertEqual(len(self.sent), 2)

    def test_agent_can_choose_text_on_dual_host(self):
        self.route = self.active = replace(self.active, channel='webchat')
        self.transport = app.TextTransport(lambda: self.route, self.send, self.inbox)
        caps = self.transport.capabilities() | {'action'}
        with patch.object(self.transport, 'capabilities', return_value=caps):
            self.assertEqual(app.discover(self.transport, self.active), ('action', 'text'))
            self.assertTrue(self.request('text')['started_verified'])
        self.assertEqual(self.posts('/printer/print/start'), 1)

    def test_revoked_during_final_sync(self):
        save = app.u1.save_new

        def revoke(path, data):
            save(path, data)
            if data.get('state') == 'attempt-consumed-before-send':
                self.route = replace(self.active, operator='another')

        with patch.object(app.u1, 'save_new', side_effect=revoke):
            with self.assertRaises(app.u1.Hold): self.request()
        self.route = self.active
        with self.assertRaises(app.u1.Hold): self.request()
        self.assertEqual(self.posts('/printer/print/start'), 0)
        self.assertEqual(len(self.sent), 1)

    def test_no_downgrade(self):
        with self.assertRaises(app.u1.Hold): self.request('action')
        for caps in ({'text'}, {'private', 'text'}, {'authenticated-human', 'text'}, set()):
            with patch.object(self.transport, 'capabilities', return_value=caps):
                with self.assertRaises(app.u1.Hold): self.request()
        self.assertFalse(self.sent)
        self.assertEqual(self.posts('/printer/print/start'), 0)


def refusal(mode):
    def test(self):
        self.mode = mode
        with self.assertRaises(app.u1.Hold): self.request()
        self.assertTrue(self.sent)
        self.assertEqual(self.posts('/printer/print/start'), 0)
    return test


for case in ('channel account operator conversation cancel wrong plain action reply bot '
             'revoke reslice expired duplicate').split():
    setattr(Host, 'test_reject_' + case, refusal(case))
