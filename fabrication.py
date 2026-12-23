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
    return {'first_snow': {'input': 'name', 'output': 'four aligned STLs and plate preview'},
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


def inspect_model(file: str) -> dict:
    """Inspect a workspace STL in millimeters, including geometry checks. No printer."""
    import fab_geometry
    path = asset(file, '.stl')
    return dict(fab_geometry.inspect_model(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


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


def get_materials() -> dict:
    """Read the configured material plan and available evidence, not proof of actual color."""
    return _printer('get_materials')


def stage_print(file: str, sha256: str) -> dict:
    """Upload reviewed G-code with printing off. Only for a trusted private workspace."""
    path = asset(file, '.gcode')
    return _printer('stage_print', gcode=path, expected_sha256=sha256)


def preflight_print(job_id: str) -> dict:
    """Check the staged job immediately before attended approval. Never starts it."""
    return _printer('preflight_print', job_id=job_id)


def tools(host_start=None):
    """Return the operations granted by this host, not by arguments supplied to a tool."""
    ops = [list_recipes, design_first_snow, run_recipe, inspect_model, render_model,
           slice_model, inspect_slice, list_printers]
    if printer_config():
        ops.extend([get_printer_status, get_print_progress, get_materials])
        if os.getenv('SNAPPY_ENABLE_STAGE') == '1':
            ops.extend([stage_print, preflight_print])
            if host_start is not None:
                def start_print(job_id: str, revision: str, sha256: str) -> dict:
                    """Request one attended start. Only the host can authorize it. Never retry blindly."""
                    if not re.fullmatch('[a-f0-9]{64}', sha256) or not re.fullmatch('[A-Za-z0-9_.-]{1,48}', revision):
                        raise ValueError('Missing reviewed revision or digest')
                    return host_start(job_id, revision, sha256)
                ops.append(start_print)

    def get_capabilities() -> dict:
        """Local discovery, not proof of remote connectivity."""
        return {'discipline':'3d-printing','models':['stl'], 'recipes':list_recipes(),
                'tools':[op.__name__ for op in ops], 'workspace':str(workspace()),
                'node_on_path':bool(shutil.which('node')), 'printer_configured':bool(printer_config()),
                'native_slice_enabled':bool(os.getenv('SNAPPY_SLICER_CONFIG')) and os.getenv('SNAPPY_ENABLE_SLICE')=='1',
                'approval_owner':'host'}
    ops.append(get_capabilities)
    return {op.__name__:op for op in ops}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    registry = tools()
    parser.add_argument('operation', nargs='?', default='get_capabilities', choices=sorted(registry))
    parser.add_argument('arguments', nargs='?', default='{}', help='JSON keyword arguments')
    args = parser.parse_args()
    try:
        checked = validate_call(config=ConfigDict(strict=True))(registry[args.operation])
        result = checked(**json.loads(args.arguments))
        print(json.dumps(result, allow_nan=False))
    except Exception as exc:
        parser.exit(2, 'HOLD: ' + type(exc).__name__ + ' — check arguments, local configuration and job state before retrying.\n')


if __name__ == '__main__':
    main()
