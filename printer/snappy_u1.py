#!/usr/bin/env python3
"""Agent Snappy: bounded, operator-attended Moonraker file workflow (stdlib)."""
import argparse
import hashlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 100 * 1024 * 1024
TTL = 60
TOOLS = [0, 1, 2, 3]  # Hidden firmware macros can use tools absent from explicit T commands.
COMMANDS = set('''BED_MESH_CALIBRATE DEFECT_DETECTION_DETECT DEFECT_DETECTION_DETECT_BED
DEFECT_DETECTION_START DEFECT_DETECT_NOODLE_FIRST DETECT_BED_PLATE EXCLUDE_OBJECT_DEFINE
EXCLUDE_OBJECT_END EXCLUDE_OBJECT_START FINELY_CLEAN_NOZZLE_STAGE_1 FINELY_CLEAN_NOZZLE_STAGE_2
G0 G1 G2 G3 G4 G17 G21 G28 G90 G91 G92 M104 M106 M107 M109 M140 M190 M204 M220 M400 M73 M82 M83
MOVE_TO_DISCARD_FILAMENT_POSITION MOVE_TO_XY_IDLE_POSITION_EXTRUDER PRINT_END PRINT_START
ROUGHLY_CLEAN_NOZZLE ROUGHLY_CLEAN_NOZZLE_WITH_DISCARD SET_PRINT_STATS_INFO SET_PURIFIER_MODE
SET_VELOCITY_LIMIT SM_PRINT_AUTO_FEED SM_PRINT_CHECK_SWITCH_EXTRUDER SM_PRINT_EXTRUDER_PREHEAT
SM_PRINT_FLOW_CALIBRATE SM_PRINT_PREEXTRUDE_FILAMENT T0 T1 T2 T3 TIMELAPSE_START TIMELAPSE_STOP
TIMELAPSE_TAKE_FRAME WAIT_CHAMBER_TEMP'''.split())

class Hold(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Hold(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def save_new(path, obj):
    # Never overwrite a receipt or a spent marker; receipt directory must be operator-private.
    with open(path, 'x', encoding='utf-8') as out:
        os.chmod(path, 0o600)
        json.dump(obj, out, indent=2, allow_nan=False)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())


def inspect_bytes(data):
    require(0 < len(data) <= MAX_BYTES, 'Empty or oversized G-code')
    text = data.decode('utf-8', errors='strict')
    explicit, referenced, commands = set(), set(), set()
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split(';', 1)[0].strip().upper()
        if not line:
            continue
        require(not any(c in line for c in '\x00\r{}'), f'Unsupported syntax at line {number}')
        command = line.split()[0]
        require(command in COMMANDS, f'Unreviewed command {command} at line {number}')
        commands.add(command)
        if re.fullmatch(r'T[0-3]', command):
            explicit.add(int(command[1:]))
        for match in re.finditer(r'\b(?:EXTRUDER|INDEX)\s*=\s*(\S+)', line):
            require(match[1] in ('0', '1', '2', '3'), f'Unknown macro tool at line {number}')
            referenced.add(int(match[1]))
        for match in re.finditer(r'\bT(\d+)\b', line):
            require(match[1] in ('0', '1', '2', '3'), f'Unknown heater tool at line {number}')
            referenced.add(int(match[1]))
    require(explicit, 'No explicit tool selections')
    return {'sha256': digest(data), 'bytes': len(data), 'explicit_tools': sorted(explicit),
            'referenced_tools': sorted(referenced), 'required_tools': TOOLS,
            'commands': sorted(commands)}


def config(path):
    c = load(path)
    u = urllib.parse.urlsplit(c['target'])
    require(u.scheme in ('http', 'https') and u.hostname and not u.username and not u.password
            and u.path in ('', '/') and not u.query and not u.fragment, 'Invalid base target URL')
    ip = ipaddress.ip_address(u.hostname)  # Literal addresses only: no DNS or rebinding.
    local = (ip.is_loopback or (ip.version == 4 and any(ip in ipaddress.ip_network(n)
             for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
             or (ip.version == 6 and ip in ipaddress.ip_network('fc00::/7')))
    require(local and not ip.is_unspecified, 'Target must be a local literal IP')
    if u.port is not None:
        require(1 <= u.port <= 65535, 'Invalid port')
    c['target'] = c['target'].rstrip('/')
    require(isinstance(c.get('expected_hostname'), str) and c['expected_hostname'].strip(), 'Pin expected_hostname')
    m = c.get('materials')
    require(isinstance(m, dict) and set(m) == {'0', '1', '2', '3'} and
            all(isinstance(v, str) and 0 < len(v) <= 100 and v.isprintable() for v in m.values()),
            'Declare physical material/color for all four tools')
    c = {k: c[k] for k in ('target', 'expected_hostname', 'materials')}
    c['_state_dir'] = str(Path(path).resolve().parent / '.snappy-u1-state')
    return c


def binding(c):
    return digest(json.dumps({k: v for k, v in c.items() if not k.startswith('_')}, sort_keys=True, separators=(',', ':')).encode())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise Hold('Redirect refused')


def moonraker_json(body):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), 'Duplicate response field')
        return result

    def invalid(_):
        raise Hold('Invalid JSON constant')

    try:
        text = body.decode('utf-8')
        depth = 0
        quoted = escaped = False
        for ch in text:
            if escaped:
                escaped = False
            elif quoted and ch == '\\':
                escaped = True
            elif ch == '"':
                quoted = not quoted
            elif not quoted and ch in '[{':
                depth += 1
                require(depth <= 100, 'Response nested too deeply')
            elif not quoted and ch in ']}':
                depth -= 1
        return json.loads(text, object_pairs_hook=unique, parse_constant=invalid)
    except (ValueError, RecursionError) as exc:
        raise Hold('Invalid Moonraker JSON') from exc


class Client:
    def __init__(self, c):
        self.c = c
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, method, path, data=None, content_type=None, raw=False):
        # Deliberately no retry loop; network ambiguity must be reconciled by a person.
        headers = {'Content-Type': content_type} if content_type else {}
        key = os.environ.get('SNAPPY_MOONRAKER_API_KEY')
        if key:
            headers['X-Api-Key'] = key
        req = urllib.request.Request(self.c['target'] + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=5) as response:
                body = response.read(MAX_BYTES + 1)
                require(len(body) <= MAX_BYTES and response.length in (None, 0), 'Oversized or truncated response')
                require(response.status in ((200, 201) if path == '/server/files/upload' else (200,)),
                        'Unexpected HTTP status')
        except urllib.error.HTTPError as exc:
            exc.close()
            raise Hold('HTTP request failed; no retry. Reconcile state before any new write.') from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise Hold('Request failed; no retry. Reconcile state before any new write.') from exc
        if raw:
            return body
        value = moonraker_json(body)
        if method == 'POST' and path == '/server/files/upload':
            require(isinstance(value, dict) and 'error' not in value, 'Invalid upload response')
            if 'result' not in value:
                return value
            require(set(value) == {'result'}, 'Ambiguous upload envelope')
        require(isinstance(value, dict) and 'result' in value and 'error' not in value, 'Invalid Moonraker response')
        return value['result']

    def identity(self):
        info = self.request('GET', '/printer/info')
        require(info.get('hostname') == self.c['expected_hostname'] and info.get('state') == 'ready',
                'Printer identity mismatch or controller not ready')
        return info['hostname']

    def status(self):
        return self.status_snapshot()['status']

    def status_snapshot(self, *, include_job=False):
        self.identity()
        objects = {'webhooks': 'state', 'virtual_sdcard': 'is_active', 'print_stats': 'state',
                   'heater_bed': 'temperature,target', 'filament_feed left': '', 'filament_feed right': ''}
        if include_job:
            objects['print_stats'] = 'state,filename'
        objects.update({f'filament_motion_sensor e{i}_filament': 'filament_detected' for i in TOOLS})
        query = '&'.join(urllib.parse.quote(k, safe='') + ('=' + v if v else '') for k, v in objects.items())
        return self.request('GET', '/printer/objects/query?' + query)

    def download(self, job):
        require(re.fullmatch(r'snappy-[0-9a-f]{64}\.gcode', job) is not None, 'Invalid staged job name')
        return self.request('GET', '/server/files/gcodes/' + job, raw=True)


def check_status(s):
    require(s['webhooks']['state'] == 'ready', 'Controller not ready')
    require(s['print_stats']['state'] in ('standby', 'complete', 'cancelled') and
            s['virtual_sdcard']['is_active'] is False, 'Printer not idle')
    bed = s['heater_bed']
    require(all(type(bed[k]) in (float, int) and math.isfinite(bed[k]) for k in ('temperature', 'target'))
            and bed['target'] == 0 and 0 < bed['temperature'] < 45, 'Bed hot, heating, or unknown')
    for i in TOOLS:
        feed = s['filament_feed ' + ('left' if i < 2 else 'right')]['extruder' + str(i)]
        require(s[f'filament_motion_sensor e{i}_filament']['filament_detected'] is True
                and feed.get('filament_detected') is True and feed.get('module_exist') is True
                and feed.get('channel_error') == 'ok' and feed.get('channel_state') == 'load_finish',
                f'T{i}: feeder/material presence not confirmed')
    return s


def verify_stage(client, receipt):
    require(receipt.get('version') == 1 and receipt.get('binding') == binding(client.c), 'Receipt target/config mismatch')
    info = inspect_bytes(client.download(receipt['job']))
    require(info['sha256'] == receipt['sha256'] and receipt['job'] == 'snappy-' + info['sha256'] + '.gcode',
            'Staged bytes changed')
    require(info == receipt['inspection'], 'Inspection differs from stage receipt')
    return info


def matching_files(client, job):
    files = client.request('GET', '/server/files/list?root=gcodes')
    require(isinstance(files, list), 'Missing file inventory')
    matches = []
    for row in files:
        require(isinstance(row, dict) and isinstance(row.get('path'), str) and
                not set(row['path'].split('/')).intersection({'', '.', '..'}) and
                '\\' not in row['path'] and row.get('root', 'gcodes') == 'gcodes',
                'Invalid file inventory')
        if row['path'].casefold() == job:
            matches.append(row)
    return matches


def upload_readback(client, job, data):
    # Independent GETs after identity verification; never follow a returned path.
    def observe(check):
        try:
            return check()
        except (Hold, OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
            return None

    def exact_entry():
        rows = matching_files(client, job)
        return (len(rows) == 1 and rows[0]['path'] == job and
                type(rows[0].get('size')) is int and rows[0]['size'] == len(data))

    def idle():
        s = client.status()
        return (s['webhooks']['state'] == 'ready' and
                s['print_stats']['state'] in ('standby', 'complete', 'cancelled') and
                s['virtual_sdcard']['is_active'] is False)

    if not observe(client.identity):
        return {'identity_verified': False}
    return {'path_size': observe(exact_entry), 'bytes': observe(lambda: client.download(job) == data),
            'idle': observe(idle), 'queue_empty': observe(lambda: empty_queue(client))}


def valid_upload(response, job, size):
    if not isinstance(response, dict) or 'error' in response or 'result' in response:
        return False
    item = response.get('item')
    return (response.get('action') == 'create_file' and response.get('print_started') is False
            and response.get('print_queued') is False and isinstance(item, dict)
            and item.get('root') == 'gcodes' and item.get('path') == job
            and type(item.get('size')) is int and item['size'] == size)


def stage(client, path, receipt_path, *, expected_sha256=None):
    require(not Path(receipt_path).exists(), 'Receipt already exists')
    data = Path(path).read_bytes()
    info = inspect_bytes(data)
    if expected_sha256 is not None:
        require(info['sha256'] == expected_sha256, 'Reviewed bytes changed before upload')
    client.identity()
    job = 'snappy-' + info['sha256'] + '.gcode'
    boundary = 'snappy-' + os.urandom(16).hex()
    parts = []
    for name, value in (('root', 'gcodes'), ('print', 'false'), ('checksum', info['sha256'])):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{job}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + data + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    state = Path(client.c['_state_dir'])
    state.mkdir(mode=0o700, exist_ok=True)
    pending = state / (job + '.upload')
    try:
        save_new(pending, {'job': job, 'binding': binding(client.c), 'at': time.time()})
    except FileExistsError:
        raise Hold('Upload in progress or unresolved; do not retry') from None
    try:
        require(not matching_files(client, job), 'Remote file exists; refusing overwrite')
    except Exception:
        pending.unlink()  # No write attempted yet.
        raise
    try:
        response = client.request('POST', '/server/files/upload', b''.join(parts), 'multipart/form-data; boundary=' + boundary)
        accepted = valid_upload(response, job, len(data))
    except (Hold, OSError, ValueError, http.client.HTTPException):
        accepted = False
    observed = upload_readback(client, job, data)
    if not accepted or not all(observed.values()):
        # MCP sanitizes errors; preserve safe evidence for the private host.
        save_new(str(pending) + '.checks', {'job': job, 'receipt_valid': accepted,
                 'observed': observed, 'at': time.time(), 'start_authorized': False})
        raise Hold(f'Upload unresolved for {job}; receipt_valid={accepted}; GET checks={observed}; '
                   'no stage receipt. Inspect printer and queue; do not retry or start.')
    receipt = {'version': 1, 'binding': binding(client.c), 'job': job, 'sha256': info['sha256'],
               'inspection': info, 'staged_at': time.time()}
    save_new(receipt_path, receipt)
    pending.unlink()
    return receipt


def preflight(client, stage_path, receipt_path):
    require(not Path(receipt_path).exists(), 'Preflight receipt already exists')
    receipt = load(stage_path)
    verify_stage(client, receipt)
    started = time.time()
    check_status(client.status())
    receipt.update({'preflight_at': started, 'expires_at': started + TTL,
                    'confirmation_id': os.urandom(16).hex(), 'materials': client.c['materials']})
    save_new(receipt_path, receipt)
    return receipt


def fresh(receipt):
    now = time.time()
    at, expires = receipt['preflight_at'], receipt['expires_at']
    require(type(at) in (int, float) and type(expires) in (int, float) and
            0 <= now - at <= TTL and expires == at + TTL and now <= expires, 'Preflight expired or invalid')
    require(re.fullmatch('[0-9a-f]{32}', receipt['confirmation_id']) is not None, 'Invalid confirmation ID')


def confirmation(c, r):
    materials = ' '.join(f'T{i}={c["materials"][str(i)]}' for i in TOOLS)
    return (f'START {c["expected_hostname"]} {c["target"]} {r["job"]} SHA256={r["sha256"]} '
            f'ONCE={r["confirmation_id"]} BED CLEAR MATERIALS {materials} SLICE REVIEWED ATTENDING')


def start(client, receipt_path):
    require(sys.stdin.isatty() and sys.stdout.isatty(), 'Start requires a real interactive terminal, not piped approval')
    r, spent = prepare_start(client, receipt_path)
    require(not spent.with_suffix('.claim').exists(), 'Confirmation already reserved')
    phrase = confirmation(client.c, r)
    print('In person: verify empty/clear bed, correct physical materials in ALL four tools,\n'
          'reviewed slice and startup macros, safe machine, and remain attending.\n'
          'Type this exact single-run confirmation (no yes flag):\n' + phrase, flush=True)
    require(input('> ') == phrase, 'Confirmation rejected')
    reserve(spent, {'route': 'terminal'})
    return _finish_start(client, r, spent, receipt_path)


def reserve(spent, data):
    try:
        save_new(spent.with_suffix('.claim'), data)
    except FileExistsError:
        raise Hold('Confirmation already reserved; use a new preflight') from None


def empty_queue(client):
    queue = client.request('GET', '/server/job_queue/status')
    return queue.get('queued_jobs') == [] and queue.get('queue_state') in ('ready', 'paused')


def require_empty_queue(client):
    require(empty_queue(client), 'Printer queue not confirmed empty and stationary')


def prepare_start(client, receipt_path):
    r = load(receipt_path)
    fresh(r)
    require(r.get('materials') == client.c['materials'], 'Material plan changed')
    state_dir = Path(client.c['_state_dir'])
    state_dir.mkdir(mode=0o700, exist_ok=True)
    spent = state_dir / ('spent-' + r['confirmation_id'] + '.json')
    require(not spent.exists(), 'Confirmation already consumed; no repeat start')
    verify_stage(client, r)
    check_status(client.status())
    return r, spent


def _finish_start(client, r, spent, receipt_path, *, validate_chat=None):
    fresh(r)
    # Re-read after the person confirms; expiry includes these final reads.
    verify_stage(client, r)
    check_status(client.status())
    if validate_chat is not None:
        require_empty_queue(client)
    fresh(r)
    save_new(spent, {'state': 'attempt-consumed-before-send', 'job': r['job'], 'sha256': r['sha256'],
                     'binding': r['binding'], 'at': time.time()})
    # Receipt persistence may block. Never restore a spent grant on a late refusal.
    payload = json.dumps({'filename': r['job']}).encode()
    require(load(receipt_path) == r, 'Preflight changed before dispatch')
    if validate_chat is not None:
        validate_chat()
    fresh(r)
    client.request('POST', '/printer/print/start', payload, 'application/json')
    # One readback, no polling and no retry of the physical action.
    observed = client.request('GET', '/printer/objects/query?print_stats=state,filename')['status']['print_stats']
    require(observed.get('filename') == r['job'] and observed.get('state') == 'printing',
            'Start sent but not verified; confirmation spent. Inspect printer manually, do not retry.')
    return {'started_verified': True, 'job': r['job'], 'sha256': r['sha256'], 'spent': str(spent)}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', help='Local JSON config; required for network commands')
    sub = p.add_subparsers(dest='command')
    local = sub.add_parser('inspect', help='Offline G-code inspection (no network)')
    local.add_argument('gcode')
    sub.add_parser('status', help='Read-only telemetry; no preflight receipt')
    upload = sub.add_parser('stage', help='Explicit upload only; never starts')
    upload.add_argument('gcode'); upload.add_argument('--receipt', required=True)
    upload.add_argument('--allow-upload', action='store_true', required=True)
    pre = sub.add_parser('preflight', help='Read-only fresh checks and local receipt')
    pre.add_argument('--stage', required=True); pre.add_argument('--receipt', required=True)
    run = sub.add_parser('start', help='Single, explicit attended terminal confirmation')
    run.add_argument('--preflight', required=True)
    args = p.parse_args(argv)
    try:
        if args.command is None:
            p.print_help(); return 0
        if args.command == 'inspect':
            result = inspect_bytes(Path(args.gcode).read_bytes())
        else:
            require(args.config, '--config required; no default printer target')
            client = Client(config(args.config))
            if args.command == 'status':
                result = {'status': check_status(client.status()), 'required_tools': TOOLS, 'start_authorized': False}
            elif args.command == 'stage':
                result = stage(client, args.gcode, args.receipt)
            elif args.command == 'preflight':
                result = preflight(client, args.stage, args.receipt)
            else:
                result = start(client, args.preflight)
        print(json.dumps(result, indent=2, allow_nan=False)); return 0
    except (Hold, OSError, ValueError, KeyError, TypeError, EOFError) as exc:
        print('HOLD: ' + str(exc), file=sys.stderr); return 2


if __name__ == '__main__':
    raise SystemExit(main())
