"""Local tools shared by the Snappy CLI and MCP. No conversation or account logic."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, validate_call

HERE = Path(__file__).resolve().parent
for folder in ('printer', 'slicer'):
    sys.path.insert(0, str(HERE / folder))
import snappy_u1 as u1
from material import Slice, analyze, rounded


class Design(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str


def workspace():
    return Path(os.environ.get('SNAPPY_OUTPUT', Path.home() / 'SnappyDesigns')).expanduser().resolve()


def fresh():
    root = workspace()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix='build-', dir=root))


def asset(file, suffix):
    root = workspace()
    source = (root / file).resolve(strict=True)
    if not source.is_relative_to(root) or not source.is_file() or source.suffix.lower() != suffix:
        raise ValueError('Expected a workspace ' + suffix + ' file')
    if source.stat().st_size > (u1.MAX_BYTES if suffix == '.gcode' else 50000000):
        raise ValueError('File too large')
    return source


def list_recipes() -> dict:
    """List the built-in recipes. A custom model needs no recipe."""
    return {'ornament': {'tool': 'design_ornament', 'input': 'name, optional initial and bold', 'output': 'single STL and front view'},
            'first_snow': {'input': 'name', 'output': 'four aligned STLs and plate preview'},
            'first_rain': {'input': 'name as pattern seed, diameter in mm', 'output': 'single-color pendant STL and preview'}}


def design_first_snow(design: Design) -> dict:
    """Generate a plate preview and four STLs. The QR contains the name. Never prints."""
    name = unicodedata.normalize('NFC', design.name.strip())
    if not re.fullmatch(r"[\w][\w '’-]{0,19}", name) or len(name.encode()) > 40:
        raise ValueError('Use a short name without path characters')
    job = fresh() / 'job'
    result = subprocess.run([sys.executable, str(HERE/'snappy.py'), '--name', name, '--out', str(job)],
                            cwd=HERE, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError('Design failed. Check dependencies and Node locally.')
    receipt = json.loads((job/'Result.json').read_text())
    folder = job/'design'
    parts = [folder/(s+'.stl') for s in ('base','accent','dark','earrings')]
    if receipt['stage'] != 'designed' or receipt['printer_contact'] is not False or receipt['print_authorized'] is not False or not all(p.stat().st_size > 84 for p in parts):
        raise RuntimeError('Incomplete design')
    return dict(receipt, files=list(map(str,parts)), preview=str(folder/'Plate.png'))


def design_ornament(name: str, initial: str | None = None, bold: StrictBool = False) -> dict:
    """First Snow tree ornament. Keep name unchanged for revisions. Optional raised A-Z and thicker branches."""
    from ornament import build
    return build(name, initial, bold, fresh)


def inspect_model(file: str) -> dict:
    """Inspect a workspace STL in millimeters, including geometry checks. No printer."""
    import fab_geometry
    path = asset(file, '.stl')
    return dict(fab_geometry.inspect_model(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def inspect_3mf(file: str) -> dict:
    """Read workspace 3MF inventory and tentative U1 slots. Metadata is untrusted; no conversion or printer."""
    import project_3mf
    return project_3mf.inspect(asset(file, '.3mf'))


class Filament(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    source: StrictInt
    color: str | None = None
    material: str | None = None


def convert_3mf(file: str, slots: list[Filament], plate: StrictInt | None = None) -> dict:
    """Rebuild an assigned 3MF plate offline. Give source filament IDs in U1 slot order, filling missing colors/types. No slicing or printing."""
    from convert_3mf import convert
    return convert(asset(file, '.3mf'), fresh, slots, plate)


def render_model(file: str) -> dict:
    """Render the actual workspace STL into a new PNG, leaving the original alone."""
    import fab_geometry
    path = asset(file, '.stl')
    png = fresh() / 'preview.png'
    return dict(fab_geometry.render_model(path, png), preview=str(png), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def run_recipe(recipe: Literal['first_snow','first_rain'], name: str, diameter: float | None = None) -> dict:
    """Create new files. Snow: a name. Rain: a pattern seed and optional diameter in mm."""
    if recipe == 'first_snow':
        if diameter is not None:
            raise ValueError('Diameter is for First Rain only')
        return design_first_snow(Design(name=name))
    if not re.fullmatch(r'[\w -]{1,40}', name) or not name.strip():
        raise ValueError('Use a short pattern seed')
    from recipes.first_rain.generate import build
    folder = fresh() / 'design'
    with contextlib.redirect_stdout(sys.stderr):
        build(folder, name, 34 if diameter is None else diameter)
    path = str(folder / 'pendant.stl')
    return {'files':[path], 'inspection':inspect_model(path), 'preview':render_model(path)['preview'],
            'stage':'designed','printer_contact':False,'print_authorized':False}


def inspect_slice(file: str) -> dict:
    """Inventory U1 G-code commands and tools. Not collision detection or general print clearance."""
    data = asset(file, '.gcode').read_bytes()
    inventory = u1.inspect_bytes(data)
    hints = [l[:180] for l in data.decode().splitlines() if l.startswith(';') and
             re.search(r'estimated printing time|filament used \[g\]|total filament used|total estimated time', l, re.I)]
    return dict(inventory, slicer_comments=hints[:8], scope='command and tool inventory only')


def estimate_material(slices: list[Slice], currency: str | None = None) -> dict:
    """Compare 1–4 trusted U1 .gcode plates. Declare units_on_plate, repeats and T0–T3 spools (price/net_g); supply one currency for all prices. No printer."""
    if not 1 <= len(slices) <= 4 or (currency is not None and not re.fullmatch('[A-Z]{3}', currency)):
        raise ValueError('Expected 1–4 slices and optional currency code')
    if any(spec.spools for spec in slices) and not currency:
        raise ValueError('Currency required for spool prices')
    reports = [analyze(asset(spec.file, '.gcode'), spec, u1.MAX_BYTES) for spec in slices]
    baseline = reports[0]['per_unit']
    for report in reports[1:]:
        report['per_unit_minus_first'] = {
            k: rounded(v - baseline[k]) if v is not None and baseline[k] is not None else None
            for k, v in report['per_unit'].items()}
    return dict(slices=reports, currency=currency, printer_contact=False, print_authorized=False,
                scope='Offline estimates only. Null means unknown. Roles cover explicit moves only; firmware use and physical waste unknown. Verify equivalent units and price mappings before comparing.')


def slice_model(file: str, slot: StrictInt = 1, execute: StrictBool = False) -> dict:
    """Prepare one STL for U1. Only execute=true runs the configured Windows slicer. No print."""
    import generic
    if execute and os.getenv('SNAPPY_ENABLE_SLICE') != '1':
        raise ValueError('Host has not enabled native slicing')
    config = Path(os.environ.get('SNAPPY_SLICER_CONFIG', HERE/'slicer/config.example.json'))
    if execute and not os.getenv('SNAPPY_SLICER_CONFIG'):
        raise ValueError('Host slicer config required')
    if execute and config.resolve(strict=True).is_relative_to(workspace()):
        raise ValueError('Keep slicer configuration outside the model workspace')
    path = asset(file, '.stl')
    out = fresh() / 'slice'
    with contextlib.redirect_stdout(sys.stderr):
        result = generic.slice_model(path, out, config, slot, execute)
    return dict(result, output=str(out), printer_contact=False, print_authorized=False)


def printer_config():
    cfg = os.getenv('SNAPPY_PRINTER_CONFIG')
    if not cfg:
        return None
    path = Path(cfg).expanduser().resolve(strict=True)
    if path.is_relative_to(workspace()):
        raise ValueError('Store private configuration outside the model workspace')
    parsed = u1.config(path)
    if any(x.startswith('REPLACE') for x in [parsed['expected_hostname'], *parsed['materials'].values()]):
        raise ValueError('Do not use placeholder printer config')
    return path


def list_printers() -> dict:
    """List the pinned adapter without network scanning or probing hardware."""
    return {'printers': ['u1'] if printer_config() else []}


def _printer(op, **kwargs):
    import kit
    config = printer_config()
    if not config:
        raise ValueError('No printer configured')
    return kit.call(op, config, config.parent / '.snappy-kit', **kwargs)


def get_printer_status() -> dict:
    """Read U1 status without moving it."""
    return _printer('get_printer_status')


def get_print_progress() -> dict:
    """Read current job telemetry. This is not physical inspection."""
    return _printer('get_print_progress')


def observe_print(filename: str, cursor: dict | None = None) -> dict:
    """Poll one exact print_stats filename. Pass back the last cursor unchanged; host owns alerts and scheduling. No controls."""
    from print_observation import observe
    config = printer_config()
    if not config:
        raise ValueError('No printer configured')
    return observe(u1.Client(u1.config(config)), filename, cursor)


def get_materials(file: str | None = None) -> dict:
    """Compare declared U1 loads with presence sensors and optional workspace .gcode needs. Never verifies spools or readiness."""
    job = estimate_material([Slice(file=file)])['slices'][0] if file is not None else None
    report = _printer('get_materials')
    if job is not None:
        report['job'] = {k: job[k] for k in ('sha256', 'footer', 'flags', 'skipped_e_moves')}
        heads = {head['tool']: head for head in job['heads']}
        for slot in report['slots']:
            head = heads.get(slot['tool'], {})
            slot['estimated_need'] = {k: head.get(k) for k in (
                'g', 'basis', 'footer_mm', 'footer_g', 'explicit_mm', 'explicit_g', 'macro_calls')}
            if head.get('basis') is None:
                slot['estimated_need']['basis'] = 'unknown'
            if slot['presence'] != 'detected':
                if head.get('g') or head.get('explicit_mm') or head.get('footer_mm'):
                    slot['issues'].append('job_demand_without_confirmed_presence')
                if head.get('macro_calls'):
                    slot['issues'].append('macro_without_confirmed_presence')
    return report


def stage_print(file: str, sha256: str) -> dict:
    """Upload reviewed G-code with printing off. Only for a trusted private workspace."""
    path = asset(file, '.gcode')
    return _printer('stage_print', gcode=path, expected_sha256=sha256)


def preflight_print(job_id: str) -> dict:
    """Check the staged job immediately before attended approval. Never starts it."""
    return _printer('preflight_print', job_id=job_id)


def _failure(report, file, model):
    import repair
    return repair.evaluate(asset(report, '.json'), asset(file, '.gcode'), asset(model, '.stl'))


def diagnose_stopped_print(report: str, file: str, model: str) -> dict:
    """Compare offline case JSON, exact G-code and STL. A hold means no definite cut."""
    return _failure(report, file, model)[0]


def make_repair_part(report: str, file: str, model: str) -> dict:
    """Recheck a host-reviewed stopped job. Export only a separate capped prism upper and preview."""
    import repair
    return repair.export_upper(*_failure(report, file, model), fresh)


def tools(host_start=None, *, simulation=None):
    """Return the operations granted by this host, not by arguments supplied to a tool."""
    from plate import compose_plate, reprint_piece
    ops = [list_recipes, design_ornament, design_first_snow, run_recipe, inspect_model, render_model,
           compose_plate, reprint_piece,
           inspect_3mf, convert_3mf, slice_model, inspect_slice, estimate_material, list_printers,
           diagnose_stopped_print]
    if os.getenv('SNAPPY_ENABLE_SLICE') == '1' and os.getenv('SNAPPY_SLICER_CONFIG'):
        from native_plate import discover_presets, slice_plate
        ops.extend([discover_presets, slice_plate])
    if re.fullmatch('[a-f0-9]{64}', os.getenv('SNAPPY_REPAIR_SHA256', '')):
        ops.append(make_repair_part)
    if os.getenv('SNAPPY_VISION_DIR'):
        import print_vision
        if print_vision.available():
            ops.extend(print_vision.OPERATIONS)
    if os.getenv('SNAPPY_HISTORY_DIR'):
        import print_history
        try:
            print_history.private_dir()
        except (OSError, ValueError, RuntimeError):
            pass  # fail closed without disabling unrelated tools
        else:
            ops.extend(print_history.OPERATIONS)
    if printer_config():
        ops.extend([get_printer_status, get_print_progress, get_materials, observe_print])
        if os.getenv('SNAPPY_ENABLE_STAGE') == '1':
            ops.extend([stage_print, preflight_print])
            if host_start is not None:
                def start_print(job_id: str, revision: str, sha256: str) -> dict:
                    """Request one attended start. Only the host can authorize it. Never retry blindly."""
                    if not re.fullmatch('[a-f0-9]{64}', sha256) or not re.fullmatch('[A-Za-z0-9_.-]{1,48}', revision):
                        raise ValueError('Missing reviewed revision or digest')
                    return host_start(job_id, revision, sha256)
                ops.append(start_print)

    if simulation is not None:
        from print_control import SimulatedControl
        if type(simulation) is not SimulatedControl:
            raise ValueError('Only the in-memory simulator is supported')

        def simulate_print_control(action: Literal['pause', 'resume', 'cancel'], printer: str,
                                   filename: str, run_id: str, version: StrictInt) -> dict:
            """Simulation only. Request one host-approved action on an exact run. Never retry."""
            return simulation.request(action, printer, filename, run_id, version)
        ops.append(simulate_print_control)

    def get_capabilities() -> dict:
        """Local discovery, not proof of remote connectivity."""
        return {'discipline':'3d-printing','models':['stl','3mf'], 'offline_conversion':['3mf'], 'recipes':list_recipes(),
                'tools':[op.__name__ for op in ops], 'workspace':str(workspace()),
                'node_on_path':bool(shutil.which('node')), 'printer_configured':bool(printer_config()),
                'native_slice_enabled':bool(os.getenv('SNAPPY_SLICER_CONFIG')) and os.getenv('SNAPPY_ENABLE_SLICE')=='1',
                'approval_owner':'host'}
    ops.append(get_capabilities)
    return {op.__name__:op for op in ops}


def main(*, simulation=None):
    parser = argparse.ArgumentParser(description=__doc__)
    registry = tools(simulation=simulation)
    parser.add_argument('operation', nargs='?', default='get_capabilities', choices=sorted(registry))
    parser.add_argument('arguments', nargs='?', default='{}', help='JSON keyword arguments')
    args = parser.parse_args()
    try:
        checked = validate_call(config=ConfigDict(strict=True))(registry[args.operation])
        from project_3mf import json_object
        raw = sys.stdin.buffer.read(131073) if args.arguments == '-' else args.arguments.encode()
        if len(raw) > 131072:
            raise ValueError('Arguments too large')
        result = checked(**json_object(raw))
        print(json.dumps(result, allow_nan=False))
    except Exception as exc:
        parser.exit(2, 'HOLD: ' + type(exc).__name__ + ' — check arguments, local configuration and job state before retrying.\n')


if __name__ == '__main__':
    main()
