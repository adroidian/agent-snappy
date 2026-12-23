"""One attended U1 start via Telegram. Dedicated polling bot or trusted host callback router."""
import argparse
import http.client
import json
import os
import re
import snappy_approval as approval
import sys

import snappy_u1 as u1
from snappy_u1 import require


class Telegram:
    def __init__(self):
        self.token = os.environ.get('SNAPPY_TELEGRAM_TOKEN', '')
        require(re.fullmatch(r'[1-9][0-9]*:[A-Za-z0-9_-]{20,}', self.token), 'Missing or invalid bot secret')

    def __call__(self, method, **fields):
        conn = http.client.HTTPSConnection('api.telegram.org', timeout=7)
        try:
            conn.request('POST', '/bot' + self.token + '/' + method, json.dumps(fields).encode(),
                         {'Content-Type': 'application/json'})
            response = conn.getresponse()
            require(response.status == 200, 'Telegram request failed')
            body = response.read(1048577)
            require(len(body) <= 1048576, 'Telegram response too large')
            obj = json.loads(body)
            require(obj['ok'] is True, 'Telegram refused request')
            return obj['result']
        except Exception:
            raise u1.Hold('Telegram request failed; check bot setup and current state') from None
        finally:
            conn.close()


def poll(api):
    offset = 0
    while True:
        batch = api('getUpdates', offset=offset, timeout=2, allowed_updates=['callback_query'])
        for update in batch:
            offset = update['update_id'] + 1
        yield [update['callback_query'] for update in batch if 'callback_query' in update]


class TelegramTransport:
    def __init__(self, owner, bot, api, stream):
        self.owner, self.bot, self.api, self.stream = owner, bot, api, stream

    def current(self):
        return approval.Route('telegram', str(self.bot), str(self.owner), str(self.owner))

    def capabilities(self):
        return {'private', 'authenticated-human', 'action'}

    def send(self, text, actions):
        keys = {'inline_keyboard': [[{'text': label, 'callback_data': value}]
                                    for label, value in actions.items()]}
        sent = self.api('sendMessage', chat_id=self.owner, text=text, protect_content=True,
                        link_preview_options={'is_disabled': True}, reply_markup=keys)
        self.mid = sent['message_id']
        self.text = text
        require(type(self.mid) is int and self.mid > 0 and sent['chat']['id'] == self.owner and
                sent['chat']['type'] == 'private' and sent['text'] == text, 'Prompt not verified')
        return str(self.mid)

    def batches(self):
        for batch in self.stream:
            matches = []
            for q in batch:
                m = q.get('message') or {}
                if m.get('message_id') != self.mid or m.get('chat', {}).get('id') != self.owner:
                    continue
                require(m['chat']['type'] == 'private' and m['from']['id'] == self.bot and
                        m.get('text') == self.text and 'edit_date' not in m and 'forward_origin' not in m and
                        q['from']['id'] == self.owner and q['from']['is_bot'] is False, 'Untrusted callback')
                matches.append(approval.Event(self.current(), 'action', q['data'], q['id'], str(self.mid)))
            yield matches

    def acknowledge(self, event):
        require(self.api('answerCallbackQuery', callback_query_id=event.event_id,
                         text='Approval received. Rechecking printer.') is True, 'Callback expired')

    def close(self, outcome):
        self.api('editMessageText', chat_id=self.owner, message_id=self.mid,
                 text=outcome, reply_markup={'inline_keyboard': []})


def attended(client, path, preflight, revision, sha256, api, batches):
    """batches must be a trusted Telegram event stream, never a model/tool argument."""
    cfg = u1.load(path)
    owner = cfg['telegram_user_id']
    require(type(owner) is int and owner > 0, 'Pin a private Telegram user ID')
    require(u1.config(path) == client.c, 'Config changed')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,47}', revision), 'Invalid revision')
    bot = api('getMe')
    require(bot['is_bot'] is True and type(cfg['telegram_bot_id']) is int and
            bot['id'] == cfg['telegram_bot_id'], 'Wrong bot')
    transport = TelegramTransport(owner, bot['id'], api, batches)
    return approval.attended(client, path, preflight, revision, sha256,
                             transport.current(), transport, pinned=cfg)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('config', 'preflight', 'revision', 'sha256'):
        parser.add_argument('--' + flag, required=True)
    args = parser.parse_args()
    try:
        api = Telegram()
        client = u1.Client(u1.config(args.config))
        import fcntl  # Standalone polling requires a POSIX host and one owner per bot.
        with open(args.config, 'rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = attended(client, args.config, args.preflight, args.revision, args.sha256, api, poll(api))
        print(json.dumps(result))
        return 0
    except Exception as exc:
        print('HOLD:', str(exc) if isinstance(exc, u1.Hold) else 'Check configuration and state directly', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
