"""Process-local simulator. No printer client, transport, config or serialized grants."""
from dataclasses import dataclass, replace
from threading import Lock
from time import monotonic_ns
from typing import Literal
from uuid import uuid4

from material_evidence import WINDOW_S
from print_observation import activity_issue

Action = Literal['pause', 'resume', 'cancel']
TARGET = {'pause': 'paused', 'resume': 'printing', 'cancel': 'cancelled'}
ALLOWED = {'pause': ('printing',), 'resume': ('paused',), 'cancel': ('printing', 'paused')}
WINDOW = WINDOW_S * 1_000_000_000


@dataclass(frozen=True)
class Reading:
    printer: str
    filename: str
    run_id: str
    version: int
    sampled: int
    state: str
    active: bool
    ready: bool
    attended: bool
    safe: bool
    feed_verified: bool
    cause_cleared: bool


@dataclass(frozen=True)
class _Grant:
    action: str
    reviewed: Reading
    issued: int
    expires: int


def _check(a: Reading, b: Reading, now: int, action: str, state: str):
    # Both simulator reads must still describe the same immutable generation.
    for r in (a, b):
        if (type(r) is not Reading or type(r.sampled) is not int or type(r.version) is not int
                or r.version < 1 or not 0 <= r.sampled <= now < r.sampled + WINDOW
                or type(r.state) is not str or r.state != state
                or r.ready is not True or r.attended is not True or r.safe is not True):
            raise ValueError('Unverified simulated state')
        if action == 'resume' and (r.feed_verified is not True or r.cause_cleared is not True):
            raise ValueError('Resume requires verified feed and cleared pause cause')
    if a != b or activity_issue(a.state, b.state, a.active, b.active):
        raise ValueError('Ambiguous simulated observation')


class SimulatedControl:
    """One host, one simulated run. Only the host owns this object and calls grant()."""

    def __init__(self, printer: str, filename: str, state: str = 'printing'):
        if any(type(x) is not str or not x.strip() or not x.isprintable() or len(x) > 512
               for x in (printer, filename)) or state not in ('printing', 'paused'):
            raise ValueError('Expected a simulated printer and active job')
        self._lock = Lock()
        self._current = Reading(printer, filename, uuid4().hex, 1, monotonic_ns(), state,
                                state == 'printing', False, False, False, False, False)
        self._pending: _Grant | None = None
        self._uncertain = False
        self._inspected: Reading | None = None

    def read(self) -> Reading:
        return self._current

    def inspect(self, *, ready: bool, attended: bool, safe: bool,
                feed_verified: bool = False, cause_cleared: bool = False) -> Reading:
        """Host-only simulated inspection. Even an identical refresh invalidates prior consent."""
        with self._lock:
            self._pending = None
            self._current = replace(self._current, version=self._current.version + 1,
                                    sampled=monotonic_ns(), ready=ready, attended=attended,
                                    safe=safe, feed_verified=feed_verified, cause_cleared=cause_cleared)
            self._inspected = self._current
            return self._current

    def grant(self, action: Action, reviewed: Reading, *, ttl_seconds: int = WINDOW_S):
        """Host calls once after independent authorization of this exact action and reading."""
        with self._lock:
            self._pending = None
            if (self._uncertain or type(action) is not str or action not in ALLOWED
                    or reviewed is not self._current or reviewed is not self._inspected
                    or reviewed.state not in ALLOWED[action]
                    or type(ttl_seconds) is not int or not 1 <= ttl_seconds <= WINDOW_S):
                raise ValueError('Invalid simulated grant')
            a, b = self.read(), self.read()
            now = monotonic_ns()
            _check(a, b, now, action, reviewed.state)
            if a is not reviewed:
                raise ValueError('Review changed')
            self._inspected = None  # a transition is not a fresh safety inspection
            self._pending = _Grant(action, reviewed, now, now + ttl_seconds * 1_000_000_000)

    def revoke(self):
        with self._lock:
            self._pending = None

    def _dispatch(self, target: str):
        r = self._current
        self._current = replace(r, state=target, active=target == 'printing', version=r.version + 1,
                                sampled=monotonic_ns(), cause_cleared=False if target == 'paused' else r.cause_cleared)

    def request(self, action: Action, printer: str, filename: str, run_id: str, version: int) -> dict:
        """Simulation only. Request one host-approved transition. Never repeat an unknown outcome."""
        if not self._lock.acquire(blocking=False):
            raise ValueError('Busy')
        try:
            grant, self._pending = self._pending, None  # burn before checks, including refusal
            if grant is None or self._uncertain:
                raise ValueError('No host grant')
            r = grant.reviewed
            if (any(type(x) is not str for x in (action, printer, filename, run_id))
                    or type(version) is not int or (action, printer, filename, run_id, version) != (
                        grant.action, r.printer, r.filename, r.run_id, r.version)):
                raise ValueError('Not the reviewed request')
            a, b = self.read(), self.read()
            _check(a, b, monotonic_ns(), action, r.state)
            target = TARGET[action]
            result: dict = dict(simulated=True, printer=printer, filename=filename, run_id=run_id,
                                action=action, before=r.state, state='unknown', verified=False, retry=False)
            now = monotonic_ns()
            if (a is not r or self._current is not r
                    or not grant.issued <= now < min(grant.expires, r.sampled + WINDOW)):
                raise ValueError('Changed or expired')
            self._uncertain = True
            try:
                self._dispatch(target)
            except Exception:
                pass  # lost acknowledgment: reconcile even if dispatch raised
            try:
                a, b = self.read(), self.read()
                _check(a, b, monotonic_ns(), action, target)
                if (a is self._current and (a.printer, a.filename, a.run_id) == (printer, filename, run_id)
                        and a.version == version + 1 and a.sampled >= now):
                    result.update(state=a.state, verified=True, version=a.version)
                    self._uncertain = False
            except Exception:
                pass  # quarantine this simulator; no automatic or re-granted retry
            return result
        finally:
            self._lock.release()
