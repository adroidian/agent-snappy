"""Trusted host API. Never expose ingress, transport or printer access to the model."""
from dataclasses import asdict, dataclass
import re
import secrets
import sys
from typing import Iterable, Protocol

import snappy_u1 as u1
from snappy_u1 import require


@dataclass(frozen=True)
class Route:
    channel: str
    account: str
    conversation: str
    operator: str


@dataclass(frozen=True)
class Event:
    route: Route
    kind: str
    value: str
    event_id: str
    reply_to: str | None = None


class Transport(Protocol):
    def current(self) -> Route:
        """Authorized private conversation from trusted host state; raise if revoked."""
        ...

    def capabilities(self) -> set[str]: ...
    def send(self, text: str, actions: dict[str, str]) -> str: ...
    def batches(self) -> Iterable[list[Event]]: ...
    def acknowledge(self, event: Event) -> None: ...
    def close(self, outcome: str) -> None: ...


class TextTransport:
    """Bind a trusted host's existing private text sender and authenticated event inbox."""
    def __init__(self, current, send_text, read_batches):
        self._current = current
        self._route = current()
        self._send = send_text
        self.batches = read_batches

    def current(self):
        return self._current()

    def capabilities(self):
        return {'private', 'authenticated-human', 'text'}

    def send(self, text, actions):
        require(not actions, 'Text-only transport')
        require(self.current() == self._route, 'Text route changed')
        return self._send(self._route, text)

    def acknowledge(self, event):
        pass  # Text delivery has no button to acknowledge.

    def close(self, outcome):
        if self.current() == self._route:
            self._send(self._route, outcome)


def discover(transport: Transport, active: Route):
    require(isinstance(active, Route) and all(type(v) is str and v.strip() for v in asdict(active).values())
            and transport.current() == active, 'Not the authorized conversation')
    caps = transport.capabilities()
    require({'private', 'authenticated-human'} <= caps, 'No authenticated private approval path')
    return tuple(kind for kind in ('action', 'text') if kind in caps)


def attended(client, path, preflight, revision, sha256, active: Route, transport: Transport,
             *, prefer=None, pinned=None):
    """Only revision, digest and optional interface preference may come from the agent."""
    cfg = u1.load(path)
    require((pinned is None or cfg == pinned) and u1.config(path) == client.c, 'Config changed')
    choices = discover(transport, active)
    require(choices and (prefer is None or prefer in choices), 'No supported approval method')
    kind = prefer or choices[0]
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,47}', revision), 'Invalid revision')
    receipt, spent = u1.prepare_start(client, preflight)
    require(sha256 == receipt['sha256'], 'Reviewed slice differs')
    u1.require_empty_queue(client)
    host = client.c['expected_hostname']
    require(re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', host), 'Invalid printer name')
    tools = '\n'.join(f'T{i}: {receipt["materials"][str(i)]}' for i in u1.TOOLS)
    text = (f'{revision} · {host}\n{client.c["target"]}\n{tools}\nG-code SHA-256:\n{sha256}\n\n'
            'Start once confirms: I am at the printer and will stay, bed clear, all four materials '
            'correct, queue empty, slice and startup macros reviewed. If unsure, cancel. '
            'Expires 60 seconds from preflight, including rechecks.')
    if kind == 'action':
        nonce = secrets.token_hex(16)
        start, cancel = 'start:' + nonce, 'cancel:' + nonce
        actions = {'Cancel': cancel, 'I confirm — start once': start}
    else:
        code = secrets.token_hex(5).upper()
        start, cancel = 'PRINT ' + code, 'CANCEL ' + code
        text += f'\nReply exactly {start} or {cancel}.'
        actions = {}

    def validate():
        require(kind in discover(transport, active), 'Approval route changed')
        require(u1.load(path) == cfg and u1.load(preflight) == receipt, 'Plan changed')

    validate()
    u1.fresh(receipt)
    u1.reserve(spent, {'route': asdict(active), 'method': kind, 'revision': revision, 'sha256': sha256})
    validate()
    u1.fresh(receipt)
    mid = transport.send(text, actions)
    require(type(mid) is str and mid.strip(), 'Prompt not verified')
    outcome = 'Approval closed. Check machine before any further action.'
    try:
        for batch in transport.batches():
            u1.fresh(receipt)
            if not batch:
                continue
            require(len(batch) == 1, 'Conflicting or duplicate decisions')
            event = batch[0]
            require(type(event) is Event and event.route == active and event.kind == kind and
                    type(event.event_id) is str and event.event_id.strip() and
                    (event.reply_to == mid or (kind == 'text' and event.reply_to is None)),
                    'Unexpected approval source')
            if type(event.value) is not str or event.value != start:
                outcome = 'Cancelled. No start sent.'
                raise u1.Hold(outcome)
            transport.acknowledge(event)
            validate()
            outcome = 'Start not verified. Inspect printer directly; do not retry.'
            result = u1._finish_start(client, receipt, spent, preflight, validate_chat=validate)
            outcome = 'Printing verified. Stay with the printer.'
            return result
        raise u1.Hold('No matching approval')
    finally:
        try:
            transport.close(f'{revision} · {host}\n{outcome}')
        except Exception:
            print('Chat status update failed; check printer directly.', file=sys.stderr)