"""Stateless GET-only observation. The trusted host serializes and retains cursors."""
from http.client import HTTPException
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

import kit
from material_evidence import describe, event, freshness, mapping
import snappy_u1 as driver


class Cursor(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    binding: str
    last: float | None = Field(ge=0, lt=1e12)
    duration: float | None = Field(ge=0, lt=1e12)
    lost: bool
    paused: bool
    missing: list[bool] = Field(min_length=4, max_length=4)
    closed: Literal['complete', 'error', 'cancelled', 'job_changed'] | None


TERMINAL = {'complete': 'completed', 'error': 'failed', 'cancelled': 'cancelled'}
ACTIONS = {
    'telemetry_lost': 'Check the printer and connection locally; job outcome unknown.',
    'telemetry_recovered': 'Review the fresh state; connectivity does not imply resumption.',
    'paused': 'Check the controller and print in person for the pause reason.',
    'resumed': 'Controller reports printing again; check the part.',
    'possible_runout': 'Both sensors report no filament. Inspect this slot and feed path.',
    'presence_restored': 'Both sensors detect filament again; verify feed in person.',
    'completed': 'Controller reports completion. Inspect the cooled print.',
    'failed': 'Controller reports a print error. Inspect locally before any new attempt.',
    'cancelled': 'Controller reports cancellation. Check the bed and job locally.',
    'job_changed': 'Stop tracking; reconcile job identity and prior outcome locally.',
}


def number(value, limit=1e12):
    return value if type(value) in (int, float) and 0 <= value <= limit else None


def activity_issue(state, other, first_active, second_active):
    """Require agreeing states and two explicit, consistent activity bits."""
    if state != other or state not in ('printing', 'paused', *TERMINAL):
        return 'uncertain_state'
    if any(bit is not (state == 'printing') for bit in (first_active, second_active)):
        return 'inconsistent_activity'
    return None


def observe(client, filename, cursor):
    if not filename.strip() or not filename.isprintable() or len(filename) > 512:
        raise ValueError('Expected exact remote filename')
    binding = driver.digest(('observe-v1:' + driver.binding(client.c) + ':' + filename).encode())
    c = (Cursor.model_validate(cursor) if cursor is not None else
         Cursor(binding=binding, last=None, duration=None, lost=False, paused=False,
                missing=[False]*4, closed=None))
    if c.binding != binding:
        raise ValueError('Cursor belongs to another job or configuration')
    transitions = []
    result: dict = dict(filename=filename, state='unknown', progress=None, slots=[],
                  transitions=transitions, start_authorized=False, physical_result=None)

    def emit(kind, **detail):
        transitions.append(dict(kind=kind, action=ACTIONS[kind], **detail))

    def finish(reason):
        return dict(result, evidence=reason, cursor=c.model_dump(), stop=c.closed is not None)

    def lost(reason):
        if not c.lost:
            emit('telemetry_lost')
        c.lost = True
        return finish(reason)

    def changed():
        c.closed = 'job_changed'
        emit('job_changed')
        return finish('job_changed')

    if c.closed:
        return finish('closed')
    start = time.monotonic()
    try:
        a = mapping(client.status_snapshot(include_job=True))
        b = mapping(kit.progress_snapshot(client, check_ready=True))
    except (driver.Hold, OSError, HTTPException, ValueError, RecursionError, AttributeError):
        return lost('unavailable_or_unverified')
    first, second = event(a), event(b)
    age = freshness(first, second, time.monotonic() - start)
    if age != 'recent' or first is None or second is None:
        return lost(age)
    if c.last is not None and first <= c.last:
        return lost('nonadvancing_clock')
    c.last = second
    left, right = mapping(a.get('status')), mapping(b.get('status'))
    if any(mapping(s.get('webhooks')).get('state') != 'ready' for s in (left, right)):
        return lost('not_ready')
    initial, stats = mapping(left.get('print_stats')), mapping(right.get('print_stats'))
    names = [s.get('filename') for s in (initial, stats)]
    if any(isinstance(n, str) and n.strip() and n != filename for n in names):
        return changed()
    if names != [filename, filename]:
        return lost('unidentified')
    state = stats.get('state')
    sd = mapping(right.get('virtual_sdcard'))
    issue = activity_issue(state, initial.get('state'), mapping(left.get('virtual_sdcard')).get('is_active'),
                           sd.get('is_active'))
    if issue:
        return lost(issue)
    duration = number(stats.get('total_duration'))
    if duration is not None and duration < 1e12:
        if c.duration is not None and duration < c.duration:
            return changed()
        c.duration = duration
    else:
        duration = None
    result['state'] = state
    result['progress'] = dict(sd_fraction=number(sd.get('progress'), 1),
                              display_fraction=number(mapping(right.get('display_status')).get('progress'), 1),
                              total_s=duration, printing_s=number(stats.get('print_duration')))
    if c.lost:
        emit('telemetry_recovered')
        c.lost = False
    if state in TERMINAL:
        c.closed = state
        emit(TERMINAL[state])
        return finish('recent')
    if c.paused != (state == 'paused'):
        c.paused = not c.paused
        emit('paused' if c.paused else 'resumed')
    for i, slot in enumerate(describe(client, left, age, first, second)['slots']):
        presence = slot['presence']
        result['slots'].append({k: slot[k] for k in ('tool', 'slot', 'presence')})
        if presence in ('detected', 'not_detected') and c.missing[i] != (presence == 'not_detected'):
            c.missing[i] = not c.missing[i]
            emit('possible_runout' if c.missing[i] else 'presence_restored', slot=i+1, tool=slot['tool'])
    return finish('recent')
