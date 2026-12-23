#!/usr/bin/env python3
"""Prepare a portable native U1 slicing job; SSH runs ONLY with --execute."""
import argparse
import base64
import hashlib
import json
import math
from pathlib import Path, PureWindowsPath, PurePosixPath
import re
import struct
import subprocess
import uuid
import zipfile

ROLES = ('base', 'dark', 'accent', 'earrings')
DEFAULT_SLOTS = (3, 2, 1, 3)

def require(ok, message):
    if not ok:
        raise ValueError(message)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def slots_valid(slots):
    require(len(slots) == 4 and all(type(s) is int and 1 <= s <= 4 for s in slots),
            'Supply four one-based slots in 1..4 (base dark accent earrings)')
    return slots

def bounds(path):
    data = path.read_bytes()
    if len(data) >= 84 and len(data) == 84 + 50 * struct.unpack_from('<I', data, 80)[0]:
        points = [struct.unpack_from('<fff', data, 96 + 50*i + 12*j)
                  for i in range(struct.unpack_from('<I', data, 80)[0]) for j in range(3)]
    else:
        points = [tuple(map(float, xyz)) for xyz in re.findall(
            r'\bvertex\s+([-+\deE.]+)\s+([-+\deE.]+)\s+([-+\deE.]+)', data.decode('ascii'))]
    require(points and all(math.isfinite(v) for xyz in points for v in xyz), 'Empty/nonfinite STL')
    return [[min(p[i] for p in points) for i in range(3)],
            [max(p[i] for p in points) for i in range(3)]]

def psquote(value):
    require(isinstance(value, str) and not any(c in value for c in '\r\n\0'), 'Invalid config string')
    return "'" + value.replace("'", "''") + "'"

def config_read(path):
    c = json.loads(path.read_text())
    require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]*', c['ssh_target']) is not None, 'Invalid SSH alias/target')
    for key in ('install_dir', 'remote_root'):
        p = PureWindowsPath(c[key])
        require(p.is_absolute() and p.drive.endswith(':') and '..' not in p.parts,
                key + ' must be an absolute Windows drive path')
        require(not any(ch in c[key] for ch in '\r\n\0";'), 'Unsupported Windows path character')
    c.setdefault('machine', 'Snapmaker U1 (0.4 nozzle)')
    c.setdefault('process', '0.20mm Standard @Snapmaker U1 (0.4 nozzle)')
    c.setdefault('filament', 'Generic PLA @U1 0.4 nozzle')
    for key in ('machine', 'process', 'filament'):
        require(re.fullmatch(r'[^/\\:\r\n]+', c[key]) is not None and c[key] not in ('.', '..'), 'Invalid preset name')
    c.setdefault('slot_colors', ['#CC1521', '#111111', '#FFFEFA', '#008844'])
    require(len(c['slot_colors']) == 4 and all(re.fullmatch('#[0-9a-fA-F]{6}', v) for v in c['slot_colors']), 'Four slot colors required')
    return c

def prepare(paths, out, c, slots=DEFAULT_SLOTS):
    slots_valid(slots)
    paths = [p.resolve(strict=True) for p in paths]
    require(len(paths) == 4 and len(set(paths)) == 4, 'Four distinct aligned STL inputs required')
    bb = [bounds(p) for p in paths]
    lo = [min(b[0][i] for b in bb) for i in range(3)]
    hi = [max(b[1][i] for b in bb) for i in range(3)]
    require(all(0 < hi[i]-lo[i] <= lim for i, lim in enumerate((230, 230, 265))), 'Combined geometry exceeds conservative U1 envelope or is degenerate')
    shift = [135.5-(lo[0]+hi[0])/2, 136-(lo[1]+hi[1])/2, -lo[2]]
    remote = str(PureWindowsPath(c['remote_root']) / ('snappy-slice-' + uuid.uuid4().hex))
    objects = [dict(path=str(PureWindowsPath(remote)/(role+'.stl')), count=1,
                    filaments=[slot], assemble_index=[1], pos_x=[shift[0]], pos_y=[shift[1]], pos_z=[shift[2]])
               for role, slot in zip(ROLES, slots)]
    template = Path(__file__).with_name('native.ps1.in').read_text()
    values = {'SCRATCH': psquote(remote), 'INSTALL': psquote(c['install_dir']),
              'MACHINE': psquote(c['machine']), 'PROCESS': psquote(c['process']),
              'FILAMENT': psquote(c['filament']), 'COLORS': '@('+','.join(map(psquote, c['slot_colors']))+')'}
    script = re.sub(r'__(SCRATCH|INSTALL|MACHINE|PROCESS|FILAMENT|COLORS)__', lambda m: values[m[1]], template)
    out.mkdir(parents=True, exist_ok=False)
    (out/'run.ps1').write_text(script, encoding='utf-8')
    (out/'assemble.json').write_text(json.dumps({'plates': [dict(plate_name='U1 aligned Winter', need_arrange=True, objects=objects)]}, indent=2))
    info = dict(remote=remote, bounds=bb, common_translation_mm=shift,
                parts={r: dict(sha256=sha(p), filament_slot=s, gcode_tool=s-1) for r,p,s in zip(ROLES,paths,slots)})
    (out/'inputs.json').write_text(json.dumps(info, indent=2))
    return remote, paths

def powershell(c, script, payload=None, timeout=1000):
    encoded = base64.b64encode(script.encode('utf-16le')).decode()
    return subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', c['ssh_target'],
                           'powershell', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                          input=payload, capture_output=True, check=True, timeout=timeout).stdout

def unpack(archive, dest):
    with zipfile.ZipFile(archive) as z:
        total = 0
        seen = set()
        for i in z.infolist():
            p = PurePosixPath(i.filename.replace('\\', '/'))
            require(not p.is_absolute() and '..' not in p.parts and ':' not in str(p), 'Unsafe archive path')
            require(str(p).casefold() not in seen, 'Duplicate archive path')
            seen.add(str(p).casefold())
            total += i.file_size
            require(total <= 1024**3, 'Result archive exceeds 1 GiB')
            target = dest / str(p)
            if i.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as f:
                    f.write(z.read(i))

def execute(c, remote, paths, out):
    # Use OpenSSH SFTP-mode scp for binary input; Windows console stdin may hang on large STLs.
    powershell(c, "$ErrorActionPreference='Stop'; New-Item -ItemType Directory -Path " + psquote(remote) + ' | Out-Null')
    for name, path in [(r+'.stl', p) for r,p in zip(ROLES, paths)] + [('assemble.json', out/'assemble.json'), ('run.ps1', out/'run.ps1')]:
        dest = str(PureWindowsPath(remote)/name).replace(chr(92), '/')
        subprocess.run(['scp','-q','-o','BatchMode=yes',str(path.resolve()),c['ssh_target']+':'+dest],check=True,timeout=45)
    result = powershell(c, '& ' + psquote(str(PureWindowsPath(remote)/'run.ps1')))
    (out/'transport.log').write_bytes(result)
    data = powershell(c, '[Console]::Write([Convert]::ToBase64String([IO.File]::ReadAllBytes(' + psquote(str(PureWindowsPath(remote)/'results.zip')) + ')))')
    (out/'results.zip').write_bytes(base64.b64decode(data, validate=True))
    unpack(out/'results.zip', out/'remote')
    receipt = json.loads((out/'remote/receipt.json').read_text(encoding='utf-8-sig'))
    require(receipt['exit_code'] == 0 and any(p.stat().st_size > 100 for p in (out/'remote/out').glob('*.gcode')), 'Native slice failed; inspect receipt and logs')

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--config', required=True, type=Path)
    for role in ROLES:
        ap.add_argument('--'+role, required=True, type=Path)
    ap.add_argument('--slots', nargs=4, type=int, default=DEFAULT_SLOTS)
    ap.add_argument('--out', required=True, type=Path, help='New output folder')
    ap.add_argument('--execute', action='store_true', help='Explicitly authorize Windows SSH slicing, never print dispatch')
    a = ap.parse_args()
    c = config_read(a.config)
    remote, paths = prepare([getattr(a,r) for r in ROLES], a.out, c, a.slots)
    if a.execute:
        execute(c, remote, paths, a.out)
    print(json.dumps(dict(stage='native-sliced' if a.execute else 'prepared-offline', output=str(a.out), printer_contact=False)))

if __name__ == '__main__':
    main()
