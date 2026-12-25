"""Gated, offline-only Windows stock U1 plate slicing."""
import json
import os
from pathlib import Path, PureWindowsPath
from typing import Annotated
import uuid

from pydantic import Field, StrictBool
from fabrication import fresh, workspace
from plate import Digest, read_plate, require
from slicer import generic, slice as native

MACHINE = 'Snapmaker U1 (0.4 nozzle)'
PROCESSES = {f'0.{n:02}mm Standard @{MACHINE}': n / 100 for n in (8, 12, 16, 20, 24, 28)}
FILAMENTS = {name + ' @U1 0.4 nozzle': 'PETG' if 'PETG' in name else 'PLA'
             for name in ('Snapmaker PLA Basic', 'Snapmaker PLA Matte', 'Snapmaker PLA Silk',
                          'Snapmaker PETG', 'Generic PLA', 'Generic PETG')}
Slots = Annotated[list[str], Field(min_length=4, max_length=4)]


def config():
    require(os.getenv('SNAPPY_ENABLE_SLICE') == '1', 'Native slicing disabled')
    path = Path(os.environ['SNAPPY_SLICER_CONFIG']).expanduser().resolve(strict=True)
    require(not path.is_relative_to(workspace()), 'Private host config required')
    c = native.config_read(path)
    require(c['machine'] == MACHINE, 'Expected stock U1 0.4')
    return c


def inventory(c):
    # Only query known shipped presets. Never enumerate personal profiles.
    template = Path(native.__file__).with_name('native.ps1.in').read_text()
    resolver = template[template.index('function Resolve-Preset'):template.index('$machine=Resolve-Preset')]
    names = {'machine': [MACHINE], 'process': list(PROCESSES), 'filament': list(FILAMENTS)}
    script = ("$ErrorActionPreference='Stop'\n$resources=" + native.psquote(c['install_dir'])
              + "+'\\resources\\profiles\\Snapmaker'\n" + resolver
              + '$wanted=' + native.psquote(json.dumps(names)) + r''' | ConvertFrom-Json
    $rows=foreach($kind in 'machine','process','filament') {
      foreach($name in $wanted.$kind){
        if(Test-Path -LiteralPath (Join-Path (Join-Path $resources $kind) ($name+'.json'))){
          $p=Resolve-Preset $kind $name
          if($p.name -cne $name -or $p.type -ne $kind -or $p.instantiation -ne 'true'){throw 'Preset mismatch'}
          [PSCustomObject]@{name=$name; compatible=$p.compatible_printers; height=$p.layer_height;
            material=$p.filament_type; nozzle=$p.nozzle_diameter}
        }
      }
    }
    ConvertTo-Json -InputObject @($rows) -Compress -Depth 5''')
    rows = json.loads(native.powershell(c, script, timeout=45))
    installed = {r['name']: r for r in rows}
    require(len(rows) == len(installed) and installed[MACHINE]['nozzle'] == ['0.4'] * 4,
            'Machine or catalog mismatch')
    processes, filaments = {}, {}
    for name, row in installed.items():
        if name == MACHINE:
            continue
        require(isinstance(row['compatible'], list) and MACHINE in row['compatible'], 'Incompatible preset')
        if name in PROCESSES:
            require(float(row['height']) == PROCESSES[name], 'Layer mismatch')
            processes[name] = PROCESSES[name]
        else:
            require(row['material'] == [FILAMENTS[name]], 'Material mismatch')
            filaments[name] = FILAMENTS[name]
    require(processes and filaments, 'No compatible presets')
    return dict(machine=MACHINE, processes=processes, filaments=filaments,
                slot_colors=c['slot_colors'], printer_contact=False, physical_spools_verified=False)


def discover_presets() -> dict:
    """Query installed allowlisted stock U1 presets via host SSH, not loaded spools."""
    return inventory(config())


def stage(out, remote, entries):
    objects, files = [], []
    for body, raw in entries:
        name = f'part{body.assemble_index}.stl'
        (out / name).write_bytes(raw)
        files.append(name)
        objects.append(dict(path=str(PureWindowsPath(remote) / name), count=1,
                            filaments=[body.slot], assemble_index=[body.assemble_index],
                            pos_x=[0], pos_y=[0], pos_z=[0]))
    plate = dict(plate_name='U1 independent solids', need_arrange=False, objects=objects)
    (out / 'assemble.json').write_text(json.dumps({'plates': [plate]}))
    return files


def slice_plate(manifest: str, sha256: Digest, process: str, filaments: Slots,
                execute: StrictBool) -> dict:
    """Run isolated native slicer only. Supply four discovered names in slot order; manifest fixes slots."""
    require(execute is True and process in PROCESSES and len(filaments) == 4
            and all(f in FILAMENTS for f in filaments), 'Unsupported request')
    entries = read_plate(manifest, sha256)
    require(len({FILAMENTS[filaments[b.slot - 1]] for b, _ in entries}) == 1,
            'Do not mix active bed-temperature families')
    c = config()
    catalog = inventory(c)
    require(process in catalog['processes'] and all(f in catalog['filaments'] for f in filaments),
            'Requested preset not installed')
    c.update(process=process, filament=filaments[0])
    out = fresh()
    remote = str(PureWindowsPath(c['remote_root']) / ('snappy-plate-' + uuid.uuid4().hex))
    files = stage(out, remote, entries)
    (out / 'run.ps1').write_text(generic._script(c, remote, filaments), encoding='utf-8-sig')
    gcode = generic._execute(c, remote, out, files)
    from plate_audit import audit
    result = audit(gcode, out, entries, c, filaments)
    result.update(manifest_sha256=sha256, gcode=str(gcode), process=process, filaments=filaments,
                  printer_contact=False, print_authorized=False, physical_print_verified=False)
    (out / 'Slice.json').write_text(json.dumps(result, indent=2, allow_nan=False))
    return result
