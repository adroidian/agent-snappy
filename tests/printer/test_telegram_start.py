"""Real CLI and HTTPS request serialization; only in-process Telegram and loopback U1."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import io
import json
import sys
import unittest
from unittest.mock import patch
import telegram_start as tg
import test_snappy_u1 as fixture


class Phone(fixture.PrinterFixture):
    prompt: dict
    msg: dict
    queue: dict

    def run_phone(self, mode='ok'):
        if not self.pre_path.exists():
            cfg = tg.u1.load(self.cfg)
            cfg.update(telegram_user_id=42, telegram_bot_id=27)
            self.cfg.write_text(json.dumps(cfg))
            self.receipt = self.ready()
        bot = {'id': 27, 'is_bot': True}
        owner = {'id': 42, 'is_bot': False}
        calls = []
        self.api_calls = calls
        self.closed = ''
        self.clock = clock = [self.receipt['preflight_at'] + 1]

        def request(method, path, data, headers):
            name = path.split('/')[-1]
            calls.append(name)
            fields = json.loads(data)
            if name == 'getMe':
                value = bot if mode != 'bot' else dict(bot, id=29)
            elif name == 'sendMessage':
                self.prompt = fields
                self.msg = {'from': bot, 'chat': {'id': fields['chat_id'], 'type': 'private'},
                            'message_id': 15, 'text': fields['text']}
                value = self.msg
            elif name == 'getUpdates':
                if calls.count(name) > 1:
                    clock[0] += 70
                    value = []
                else:
                    keys = self.prompt['reply_markup']['inline_keyboard']
                    cb = {'id': 'cb', 'message': self.msg, 'from': owner,
                          'data': keys[1][0]['callback_data']}
                    if mode == 'cancel': cb['data'] = keys[0][0]['callback_data']
                    if mode == 'user': owner['id'] = 43
                    if mode == 'nonce': cb['data'] += 'x'
                    if mode == 'chat': self.msg['chat']['id'] = 43
                    if mode == 'message': self.msg['message_id'] = 16
                    if mode == 'edited': self.msg['edit_date'] = 1
                    if mode == 'expired': clock[0] += 61
                    if mode == 'queue': self.queue = {'queued_jobs': ['other'], 'queue_state': 'ready'}
                    if mode == 'hot': self.status['heater_bed']['temperature'] = 80
                    if mode == 'changed': self.files[self.receipt['job']] += b';edited'
                    if mode == 'config': self.cfg.write_text('{}')
                    value = [{'update_id': 7, 'callback_query': cb}]
                    if mode == 'text': value = [{'update_id': 7, 'message': {'text': 'start'}}]
                    if mode == 'duplicate': value *= 2
            elif name == 'answerCallbackQuery':
                value = mode != 'stale'
            elif name == 'editMessageText':
                self.closed = fields['text']
                value = True
            else:
                raise AssertionError(name)
            connection.return_value.getresponse.return_value.read.return_value = json.dumps(
                {'ok': True, 'result': value}).encode()

        argv = ['telegram_start.py', '--config', str(self.cfg), '--preflight', str(self.pre_path),
                '--revision', 'Winter-r2', '--sha256', '0'*64 if mode == 'hash' else self.receipt['sha256']]
        with patch.object(tg.http.client, 'HTTPSConnection') as connection, patch.object(sys, 'argv', argv), \
                patch.dict(tg.os.environ, {'SNAPPY_TELEGRAM_TOKEN': '27:' + 'x'*30}), \
                patch.object(tg.u1.time, 'time', side_effect=lambda: clock[0]), \
                patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
            conn = connection.return_value
            conn.request.side_effect = request
            conn.getresponse.return_value.status = 200
            return tg.main()

    def test_once(self):
        self.assertEqual(self.run_phone(), 0)
        self.assertIn('Printing verified', self.closed)
        self.assertIn(self.receipt['sha256'], self.prompt['text'])
        # Stage readback, before prompting, then after approval.
        self.assertEqual(self.calls.count(('GET', '/server/job_queue/status')), 3)
        self.status = fixture.healthy()
        self.assertEqual(self.run_phone(), 2)
        self.assertNotIn('sendMessage', self.api_calls)
        self.assertEqual(self.posts('/printer/print/start'), 1)

    def test_cancel_closes_both_routes(self):
        self.assertEqual(self.run_phone('cancel'), 2)
        self.assertIn('Cancelled', self.closed)
        with self.assertRaises(tg.u1.Hold): self.attended()
        self.assertEqual(self.run_phone(), 2)
        self.assertNotIn('sendMessage', self.api_calls)
        self.assertEqual(self.posts('/printer/print/start'), 0)

    def late_change(self, mode):
        save = tg.u1.save_new
        original = {}

        def after_sync(path, data):
            save(path, data)
            if data.get('state') != 'attempt-consumed-before-send':
                return
            original['marker'] = path
            if mode == 'expiry':
                self.clock[0] = self.receipt['expires_at'] + 5
            else:
                target = self.cfg if mode == 'config' else self.pre_path
                original['file'] = (target, target.read_bytes())
                target.write_text('{}')

        with patch.object(tg.u1, 'save_new', side_effect=after_sync):
            result = self.run_phone()
        self.assertTrue(original['marker'].is_file())
        self.assertEqual(self.posts('/printer/print/start'), 0)
        self.assertEqual(result, 2)
        if 'file' in original:
            target, data = original['file']
            target.write_bytes(data)
        self.assertEqual(self.run_phone(), 2)
        self.assertNotIn('sendMessage', self.api_calls)
        self.assertEqual(self.posts('/printer/print/start'), 0)

    def test_sync_expiry(self):
        self.late_change('expiry')

    def test_sync_config(self):
        self.late_change('config')

    def test_sync_preflight(self):
        self.late_change('preflight')

    def test_no_retry(self):
        self.start_failure = True
        self.assertEqual(self.run_phone(), 2)
        self.assertIn('not verified', self.closed)
        self.assertEqual(self.run_phone(), 2)
        self.assertEqual(self.posts('/printer/print/start'), 1)


def refusal(mode):
    def test(self):
        self.assertEqual(self.run_phone(mode), 2)
        self.assertIn('getMe', self.api_calls)
        if mode not in ('bot', 'hash'):
            self.assertIn('getUpdates', self.api_calls)
        self.assertEqual(self.posts('/printer/print/start'), 0)
    return test


for case in 'bot user nonce chat message edited expired queue hot changed config text duplicate stale hash'.split():
    setattr(Phone, 'test_reject_' + case, refusal(case))
