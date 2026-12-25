"""Opt-in producer callbacks. Never expose provisioning, paths or polling to tools."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import time

import print_vision as vision
from print_vision import require
from print_history import Plan, Feedback, Outcome
import u1_camera


FRAME = re.compile(r'([0-9]{19})-L([0-9]{6})-([0-9a-f]{12})\.jpg')
TERMINAL = {'completed': 'complete', 'failed': 'failed', 'cancelled': 'cancelled'}


def lapse_key(job):
    """Exact legacy Python tuple encoding; this short tag is not authentication."""
    tag = vision.digest(str((job['job_id'], job['filename'])).encode())[:12]
    return 'print-%d-%s' % (job['start_time'], tag)


def provision(plan: Plan, gcode: bytes, *, printer, address, receipt_job, job,
              producer, capacity=24):
    """Trusted host pins its verified dispatch receipt and matching history attempt once."""
    plan = Plan.model_validate(plan.model_dump())
    require(producer in ('lapse', 'archive', 'stock'))
    require(printer == plan.key.printer and vision.digest(gcode) == plan.key.sha256)
    require(isinstance(address, str) and address and isinstance(receipt_job, str)
            and receipt_job and receipt_job == job['filename'])
    require(isinstance(job['job_id'], str) and job['job_id'])
    start = job['start_time']
    require(type(start) in (float, int) and 0 < start <= time.time())
    run = u1_camera.run_key(address, job)
    binding = dict(producer=producer, start=start, lapse=lapse_key(job),
                   key=plan.key.model_dump(), parts=plan.parts, machine='unknown', end=None)
    _observe(binding, job)
    vision.setup(run, gcode=gcode, capacity=capacity, recorder=binding)
    return run


def _observe(binding, job):
    status = job['status']
    if status in ('printing', 'in_progress', 'paused', 'unknown'):
        require(not job.get('end_time') and binding['machine'] == 'unknown')
        return
    machine = 'failed' if status == 'error' else status
    end = job.get('end_time')
    require(machine in TERMINAL and binding['machine'] in ('unknown', machine))
    require(type(end) in (int, float) and binding['start'] <= end <= time.time())
    require(binding['end'] in (None, end))
    binding.update(machine=machine, end=end)


def _record(run, address, job):
    require(run == u1_camera.run_key(address, job))
    d = vision.root()
    with vision.lock(d, True):
        meta = vision.index(d)
        require(run == meta['run'])
        binding = meta['recorder']
        _observe(binding, job)
        if binding['end']:
            require(all(f['captured'] <= binding['end'] for f in meta['frames']
                        if f['state'] not in TERMINAL.values()))
        vision.put(d, 'index.json', json.dumps(meta, allow_nan=False).encode())


def observe(run, *, address, job):
    """Optional machine history callback, independent of camera availability."""
    _record(run, address, job)
    return vision.get_review_bundle(run)


@dataclass(frozen=True)
class Sample:
    run: str
    data: bytes
    captured: float
    layer: int = 0
    state: str = 'unknown'
    view: dict | None = None


def _cursor(run, producer):
    with vision.session(run) as (_, meta):
        require(meta.get('recorder', {}).get('producer') == producer)
        return meta['recorder'], meta['frames'][-1] if meta['frames'] else None


def _append(run, producer, sample, binding):
    require(sample.run == run and sample.captured <= time.time())
    if sample.state in TERMINAL.values():
        # Generic archives need independent terminal telemetry and a contemporaneous shot.
        require(TERMINAL.get(binding['machine']) == sample.state and binding['end'] is not None
                and 0 <= sample.captured - binding['end'] <= 45)
    return vision.ingest(run, sample.data, captured=sample.captured, layer=sample.layer,
                         state=sample.state, source='archive', producer=producer, view=sample.view)


def archive_tick(run, samples):
    """Other recorders: chronological new samples; exact last-event replay is safe."""
    binding, last = _cursor(run, 'archive')
    for sample in samples:
        if last and sample.captured == last['captured']:
            require(sample.run == run and vision.digest(sample.data) == last['original_sha256']
                    and sample.layer == last['layer'] and sample.state == last['state'])
            continue
        _append(run, 'archive', sample, binding)
        last = None
    return vision.get_review_bundle(run)


def lapse_frames(directory: Path, after=0):
    """Read immutable legacy originals, never MP4, .part or file modification times."""
    require(directory.is_absolute() and directory.resolve(strict=True) == directory)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in sorted(os.listdir(fd)):
            if not name.endswith('.jpg'):
                continue
            match = FRAME.fullmatch(name)
            if not match:
                raise ValueError('Invalid recorder filename')
            ns, layer, tag = match.groups()
            captured = int(ns) / 1e9
            if captured <= after:
                continue
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb') as f:
                info = os.fstat(f.fileno())
                require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 4000000)
                data = f.read(4000001)
                require(len(data) == info.st_size and vision.digest(data).startswith(tag))
            yield captured, int(layer), data
    finally:
        os.close(fd)


def lapse_tick(run, root: Path):
    """One host poll of a trusted printer-specific read-only recorder root."""
    binding, last = _cursor(run, 'lapse')
    directory = root / binding['lapse']
    if directory.exists():
        for t, layer, data in lapse_frames(directory, last['captured'] if last else 0):
            _append(run, 'lapse', Sample(run, data, t, layer, 'printing'), binding)
    return vision.get_review_bundle(run)


def stock_tick(run, *, wake=False, view=None):
    """Explicit hardware entry point only. Retry discarded samples on a later host tick."""
    binding, last = _cursor(run, 'stock')
    if (not last or last['state'] not in TERMINAL.values()) and (
            binding['end'] is None or time.time() <= binding['end'] + 45):
        u1_camera.capture(expected=run, wake=wake, view=view)
    return vision.get_review_bundle(run)


def watch(run, *, address, read_job, poll, interval=8):
    """Host iterator. Bind telemetry first, then poll the selected producer until terminal.

    read_job returns the exact history row. poll is a trusted one-argument tick callback.
    Never schedule retries for changed identity or treat an exception as a failed print.
    """
    require(type(interval) in (float, int) and 1 <= interval <= 3600)
    while True:
        _record(run, address, read_job())
        try:
            result = poll(run)
        except InterruptedError:
            # Stock camera crossed a layer/state boundary; that shot was discarded.
            result = vision.get_review_bundle(run)
        require(result['run'] == run)
        yield result
        if result['status'] != 'rolling':
            return
        time.sleep(interval)


def bundle(d, meta):
    """Called under vision's read lock. Images stay separate from the history draft."""
    if 'recorder' not in meta:
        return vision.result(meta, status='not_bound')
    binding = meta['recorder']
    frames = meta['frames']
    machine = binding['machine']
    terminal = TERMINAL.get(machine)
    has_terminal = bool(frames and terminal and frames[-1]['state'] == terminal)
    visible = next((f for f in reversed(frames) if f['state'] in ('printing', 'paused')
                    and f.get('coverage') == 'visible'), None)
    chosen = frames
    if visible and len(frames) > 6:
        chosen = sorted([visible] + [f for f in frames if f != visible][-5:], key=lambda f: f['id'])
    result = vision.overview(d, meta, chosen) if frames else vision.result(meta, sampled=[], verdict='unreviewed')
    draft = Outcome.model_validate(dict(machine=machine, parts={p: Feedback() for p in binding['parts']}))
    result.update(status=('rolling' if not terminal else 'completion' if machine == 'completed' else 'failure'),
                  retained_in_window=len(frames), timeline=[f['id'] for f in frames],
                  terminal_frame=frames[-1]['id'] if has_terminal else None,
                  missing_terminal_frame=bool(terminal and not has_terminal),
                  last_visible_in_print=visible['id'] if visible else None,
                  field_of_view='A lowered bed may leave the frame. Check earlier visible regions; never infer removal or obstruction.',
                  key=binding['key'], outcome_draft=draft.model_dump(exclude_none=True))
    return result
