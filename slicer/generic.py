"""Single millimeter-scale STL -> native Snapmaker U1 slice, offline by default.

Import with slicer/ on sys.path (``import generic``). Configuration uses the
existing slice.py schema and trusted installed resource presets, not GUI/user
state. Execution authorizes Windows SSH slicing only, never printer dispatch.
A new output directory is required. Invalid input/transport/native results raise;
failed jobs and remote scratch are retained for diagnosis. This adapter checks
bounds, not manifoldness, supports, printability, or physical tool/spool identity.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
from typing import TYPE_CHECKING
import uuid

if TYPE_CHECKING:
    from slicer import slice as _native
elif __package__:
    from . import slice as _native
else:
    import slice as _native


def _script(c: dict, remote: str, presets=None) -> str:
    """Use the established isolated native host, without Winter role logic."""
    template = Path(_native.__file__).with_name('native.ps1.in').read_text()
    values = {
        'SCRATCH': _native.psquote(remote),
        'INSTALL': _native.psquote(c['install_dir']),
        'MACHINE': _native.psquote(c['machine']),
        'PROCESS': _native.psquote(c['process']),
        'FILAMENT': _native.psquote(c['filament']),
        'COLORS': '@(' + ','.join(map(_native.psquote, c['slot_colors'])) + ')',
    }
    script = re.sub(r'__(SCRATCH|INSTALL|MACHINE|PROCESS|FILAMENT|COLORS)__',
                    lambda m: values[m[1]], template)
    if presets is not None:
        return '$platePresets=@(' + ','.join(map(_native.psquote, presets)) + ')\n' + script
    # Flattened vendor presets must be marked user for the native CLI. Keep
    # four entries so one-based assembly slots still match physical U1 heads.
    anchor = "  $filament['filament_colour']=@($colors[$i])"
    _native.require(script.count(anchor) == 1, 'Unsupported native template version')
    return script.replace(anchor, "  $filament['from']='user'\n"
                          "  $filament['name']='Snappy Generic Slot '+($i+1)\n"
                          "  $filament['filament_settings_id']=@($filament['name'])\n" + anchor)


def _execute(c: dict, remote: str, output: Path, models=('model.stl',)) -> Path:
    _native.powershell(c, "$ErrorActionPreference='Stop'; New-Item -ItemType Directory -Path "
                       + _native.psquote(remote) + ' | Out-Null')
    for name in (*models, 'assemble.json', 'run.ps1'):
        destination = str(PureWindowsPath(remote) / name).replace('\\', '/')
        subprocess.run(['scp', '-q', '-o', 'BatchMode=yes',
                        str(output / name), c['ssh_target'] + ':' + destination],
                       check=True, timeout=45)
    log = _native.powershell(c, '& ' + _native.psquote(str(PureWindowsPath(remote) / 'run.ps1')))
    (output / 'transport.log').write_bytes(log)
    data = _native.powershell(
        c, '[Console]::Write([Convert]::ToBase64String([IO.File]::ReadAllBytes('
        + _native.psquote(str(PureWindowsPath(remote) / 'results.zip')) + ')))')
    archive = output / 'results.zip'
    archive.write_bytes(base64.b64decode(data, validate=True))
    _native.unpack(archive, output / 'remote')
    receipt = json.loads((output / 'remote/receipt.json').read_text(encoding='utf-8-sig'))
    _native.require(type(receipt.get('exit_code')) is int and receipt['exit_code'] == 0,
                    'Native slice failed; inspect receipt and logs')
    candidates = sorted((output / 'remote/out').glob('*.gcode'))
    _native.require(len(candidates) == 1 and candidates[0].is_file()
                    and candidates[0].stat().st_size > 100,
                    'Expected exactly one nonempty native G-code file; inspect receipt and logs')
    return candidates[0].resolve(strict=True)


def slice_model(path: Path, output: Path, config: Path, slot: int = 1,
                execute: bool = False) -> dict:
    """Prepare locally; only execute=True invokes SSH/SCP to Windows Orca.

    Returns JSON-serializable metadata; ``gcode`` is None while prepared and
    an absolute local path after successful execution. Sources are read-only;
    a staged copy binds execution to the recorded input digest. All STLs are
    interpreted in millimeters and translated only (no scaling/rotation).
    """
    _native.require(type(slot) is int and 1 <= slot <= 4, 'slot must be a one-based integer in 1..4')
    _native.require(type(execute) is bool, 'execute must be a boolean')
    path = Path(path).expanduser().resolve(strict=True)
    _native.require(path.is_file() and path.suffix.lower() == '.stl', 'Input must be a single STL file')
    c = _native.config_read(Path(config).expanduser().resolve(strict=True))
    output = Path(output).expanduser().resolve()
    # Inspect geometry before creating any job artifacts.
    bb = _native.bounds(path)
    lo, hi = bb
    _native.require(all(0 < hi[i] - lo[i] <= limit
                        for i, limit in enumerate((230, 230, 265))),
                    'Geometry exceeds conservative U1 envelope or is degenerate')
    shift = [135.5 - (lo[0] + hi[0]) / 2, 136 - (lo[1] + hi[1]) / 2, -lo[2]]
    remote = str(PureWindowsPath(c['remote_root']) / ('snappy-generic-' + uuid.uuid4().hex))
    script = _script(c, remote)
    output.mkdir(parents=True, exist_ok=False)
    staged = output / 'model.stl'
    shutil.copyfile(path, staged)
    _native.require(_native.bounds(staged) == bb and _native.sha(staged) == _native.sha(path),
                    'Input changed during preparation; discard this job and retry')
    assembly = {'plates': [{'plate_name': 'U1 single model', 'need_arrange': True,
                           'objects': [{'path': str(PureWindowsPath(remote) / 'model.stl'),
                                        'count': 1, 'filaments': [slot], 'assemble_index': [1],
                                        'pos_x': [shift[0]], 'pos_y': [shift[1]], 'pos_z': [shift[2]]}]}]}
    (output / 'assemble.json').write_text(json.dumps(assembly, indent=2), encoding='utf-8')
    (output / 'run.ps1').write_text(script, encoding='utf-8')
    info = {'input': str(path), 'sha256': _native.sha(staged), 'bounds_mm': bb,
            'translation_mm': shift, 'filament_slot': slot, 'gcode_tool': slot - 1,
            'remote': remote}
    (output / 'inputs.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
    gcode = _execute(c, remote, output) if execute else None
    return {'stage': 'native-sliced' if execute else 'prepared-offline',
            'output': str(output), 'gcode': str(gcode) if gcode else None,
            'filament_slot': slot, 'gcode_tool': slot - 1, 'input_sha256': info['sha256'],
            'printer_contact': False, 'slice_inspected': False,
            'physical_print_verified': False}
