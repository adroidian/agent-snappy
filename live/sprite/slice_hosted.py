#!/usr/bin/env python3
"""General hosted U1 slicer on hosted Sprite (Plan A: bwrap --ro-bind /proc).

Slices any single or multi-part STL with the proven RoofHeart-449824 U1 presets.
Supports automatic overhang supports and loaded-slot selection.
Never contacts a printer; output is simulator-only unless dispatched separately.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(os.environ.get('SNAPPY_LIVE_ROOT', str(Path(__file__).resolve().parent)))
INSTALL = Path(os.environ.get('SNAPPY_ORCA_DIR', '/home/sprite/workshop/orca'))
BWRAP = Path(os.environ.get('SNAPPY_BWRAP', '/usr/bin/bwrap'))
PRESETS = ROOT / 'slice-presets-proven'
PRESET_SHA = {
    'machine.json': 'c8da3e50e2ceff6e9ff22fda38693dd72245e838eeaf0e545af8c8a40f2fefc7',
    'process.json': '3552df7419fd90795fc2a2864e8b81b92bc7ca4741418c1f61e0cd2d568a0e17',
    'filament1.json': 'a0cdb8ee0e89f5aa0cf540c7bb678e12b98aa9769a3bb3a83b72e10a13729ea2',
    'filament2.json': '00861778244d3a3064d0a5d3669149a4243a5f2ae2d8389963ce594147bc952a',
    'filament3.json': '96935e0f9370577e683070f88bda30ad08a84c747cc50e70c5315ed9a75bc32f',
    'filament4.json': '6c243928d22b168b590b92bb6226e1a5c60105f31876c9fe6799aee18f0f3b98',
}
ORCA_SHA = '5edc30849e061c185f51db44e68723da39a00f9c1c87565b4cc645ba57ae10de'

def _expected_orca_sha() -> str:
    env_sha = os.environ.get('SNAPPY_ORCA_SHA', '').strip()
    if env_sha:
        return env_sha
    sha_file = INSTALL / 'orca.sha256'
    if sha_file.is_file():
        return sha_file.read_text(encoding='utf-8').strip().split()[0]
    return ORCA_SHA
BED = 'Graphic Effect Plate'
U1_MAX_MM = (270.0, 270.0, 270.0)
TIMEOUT = 240


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def _stl_bounds_and_overhang(stl_path: Path) -> dict:
    py = os.environ.get("SNAPPY_KIT_PYTHON", "/home/sprite/workshop/snappy/.venv/bin/python")
    code = (
        "import json, sys, numpy as np, trimesh;"
        "m = trimesh.load(sys.argv[1], force='mesh');"
        "b = m.bounds; ext = (b[1] - b[0]).tolist();"
        "mask = (m.face_normals[:, 2] < -0.707) & (m.triangles_center[:, 2] > (b[0][2] + 0.6));"
        "ov = float(np.sum(m.area_faces[mask])) if mask.any() else 0.0;"
        "print(json.dumps({'bounds': b.tolist(), 'extents': ext, 'overhang_mm2': round(ov, 2), 'needs_supports': ov > 12.0}))"
    )
    proc = subprocess.run([py, "-c", code, str(stl_path)], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def slice_parts(parts, revision, enable_supports=None, timeout=TIMEOUT, settings=None):
    """parts: list of {'path': str, 'sha256': str, 'slot': int (1..4)}."""
    need(os.getuid() != 0, 'refusing to slice as root')
    need(isinstance(parts, list) and 1 <= len(parts) <= 8, '1..8 STL parts required')
    need(re.fullmatch(r'rev-[0-9a-f]{12}', revision or ''), 'bad revision')
    need(sha((INSTALL / 'squashfs-root/bin/snapmaker-orca').read_bytes()) == _expected_orca_sha(), 'Orca binary changed')
    for name, want in PRESET_SHA.items():
        need(sha((PRESETS / name).read_bytes()) == want, 'preset changed: ' + name)

    out = ROOT / 'slices' / (revision + '-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + os.urandom(3).hex())
    out.mkdir(parents=True, mode=0o700)
    for sub in ('out', 'home', 'config', 'tmp', 'presets'):
        (out / sub).mkdir(mode=0o700)

    for name in PRESET_SHA:
        shutil.copyfile(PRESETS / name, out / 'presets' / name)

    staged = []
    auto_supports = False
    all_min = [1e9, 1e9, 1e9]
    all_max = [-1e9, -1e9, -1e9]
    for i, part in enumerate(parts, 1):
        slot = int(part.get('slot', 1))
        need(1 <= slot <= 4, 'slot must be 1..4')
        p = Path(part['path']).resolve(strict=True)
        data = p.read_bytes()
        need(0 < len(data) <= 25_000_000, 'STL size rejected')
        expected = part.get('sha256')
        if expected:
            need(sha(data) == expected, f'STL bytes mismatch on part {i}')
        dst = out / f'part{i}.stl'
        dst.write_bytes(data)
        meta = _stl_bounds_and_overhang(dst)
        if meta.get('needs_supports'):
            auto_supports = True
        b0, b1 = meta['bounds']
        for j in range(3):
            all_min[j] = min(all_min[j], b0[j])
            all_max[j] = max(all_max[j], b1[j])
        staged.append({'name': f'part{i}.stl', 'slot': slot, 'sha256': sha(data), 'meta': meta})

    extents = [all_max[j] - all_min[j] for j in range(3)]
    need(all(extents[j] <= U1_MAX_MM[j] for j in range(3)),
         f'Object ({extents[0]:.1f}x{extents[1]:.1f}x{extents[2]:.1f} mm) exceeds U1 envelope ({U1_MAX_MM[0]}x{U1_MAX_MM[1]}x{U1_MAX_MM[2]} mm)')

    cfg = dict(settings or {})
    if "supports" in cfg and cfg["supports"] is not None and cfg["supports"] != "auto":
        supports_on = bool(cfg["supports"])
    elif enable_supports is not None:
        supports_on = bool(enable_supports)
    else:
        supports_on = auto_supports
    proc_cfg = json.loads((out / 'presets/process.json').read_text())
    proc_cfg['enable_support'] = '1' if supports_on else '0'
    sup_type = str(cfg.get('support_type') or 'tree(auto)')
    proc_cfg['support_type'] = sup_type
    bed_map = {
        "textured": "Textured PEI Plate", "textured pei": "Textured PEI Plate", "textured pei plate": "Textured PEI Plate", "pei": "Textured PEI Plate",
        "smooth": "Smooth PEI Plate", "smooth pei": "Smooth PEI Plate", "smooth pei plate": "Smooth PEI Plate",
        "cool": "Cool Plate", "cool plate": "Cool Plate",
        "graphic": "Graphic Effect Plate", "graphic effect": "Graphic Effect Plate", "graphic effect plate": "Graphic Effect Plate",
        "engineering": "Engineering Plate", "engineering plate": "Engineering Plate",
    }
    bed_raw = str(cfg.get('bed_type') or 'Textured PEI Plate').strip()
    bed_type = bed_map.get(bed_raw.lower(), bed_raw)
    proc_cfg['curr_bed_type'] = bed_type
    if cfg.get('infill_pattern'):
        proc_cfg['sparse_infill_pattern'] = str(cfg['infill_pattern']).strip().lower()
    if cfg.get('infill_density') is not None:
        dens = str(cfg['infill_density']).strip()
        proc_cfg['sparse_infill_density'] = dens if dens.endswith('%') else f"{dens}%"
    if 'brim' in cfg and cfg['brim'] is not None:
        bv = cfg['brim']
        if isinstance(bv, bool): proc_cfg['brim_type'] = 'outer_only' if bv else 'no_brim'
        else: proc_cfg['brim_type'] = str(bv)
    if cfg.get('brim_width') is not None:
        proc_cfg['brim_width'] = str(cfg['brim_width'])
    if cfg.get('layer_height') is not None:
        proc_cfg['layer_height'] = str(cfg['layer_height'])
    if cfg.get('wall_loops') is not None:
        proc_cfg['wall_loops'] = str(int(cfg['wall_loops']))
    slots_used = sorted({int(s['slot']) for s in staged})
    brim_extra = 0.0
    if str(proc_cfg.get('brim_type', 'no_brim')) not in ('no_brim', '0', ''):
        try:
            brim_extra = float(proc_cfg.get('brim_width') or 0) * 2.0
        except Exception:
            brim_extra = 0.0
    tower_w = float(proc_cfg.get('prime_tower_width') or 10)
    bed = 270.0
    room_x = bed - (extents[0] + brim_extra)
    room_y = bed - (extents[1] + brim_extra)
    prime_tower_disabled_for_fit = False
    mapped_slots = False
    mapping_meta = Path(parts[0]['path']).resolve().parent / 'model.parts.json'
    if mapping_meta.is_file():
        try:
            mapped_slots = bool(json.loads(mapping_meta.read_text()).get('mapped_preview'))
        except (OSError, ValueError):
            mapped_slots = False
    if mapped_slots:
        if len(slots_used) > 1 and str(proc_cfg.get('enable_prime_tower', '0')) in ('1', 'true', 'True'):
            proc_cfg['enable_prime_tower'] = '0'
            prime_tower_disabled_for_fit = True
            off_t = cfg.get('offset_xy') or [0.0, 0.0]
            half_brim = brim_extra / 2.0
            left = 135.0 + float(off_t[0]) - extents[0] / 2.0 - half_brim
            right = 135.0 + float(off_t[0]) + extents[0] / 2.0 + half_brim
            bottom = 135.0 + float(off_t[1]) - extents[1] / 2.0 - half_brim
            top = 135.0 + float(off_t[1]) + extents[1] / 2.0 + half_brim
            # Allow extra room for the tower's wider footprint.
            tw = tower_w + 10.0
            gap = 4.0
            candidates = [
                (3.5, 85.0),
                (3.5, 5.0),
                (bed - tw - 5.0, 5.0),
                (3.5, bed - tw - 5.0),
                (bed - tw - 5.0, bed - tw - 5.0),
            ]
            for wx, wy in candidates:
                separated = (wx + tw + gap <= left or wx >= right + gap or
                             wy + tw + gap <= bottom or wy >= top + gap)
                if separated:
                    proc_cfg['enable_prime_tower'] = '1'
                    proc_cfg['wipe_tower_x'] = [str(wx)]
                    proc_cfg['wipe_tower_y'] = [str(wy)]
                    prime_tower_disabled_for_fit = False
                    break
            if prime_tower_disabled_for_fit:
                # Pure stdlib 3MF vertex check: if the model is hollow in the center (e.g. house body without roof), place the prime tower inside the center void.
                try:
                    import zipfile, xml.etree.ElementTree as ET
                    cx_t, cy_t = 130.0, 115.0
                    pts = []
                    for st_item in staged:
                        st_p = out / st_item['name']
                        if st_p.suffix.lower() == '.3mf':
                            with zipfile.ZipFile(st_p) as zf:
                                for nm in zf.namelist():
                                    if nm.endswith('.model'):
                                        root = ET.fromstring(zf.read(nm))
                                        for v in root.iter():
                                            if v.tag.endswith('vertex'):
                                                pts.append((float(v.attrib['x']), float(v.attrib['y'])))
                    if pts:
                        xs = [q[0] for q in pts]
                        ys = [q[1] for q in pts]
                        mid_x = (min(xs) + max(xs)) / 2.0
                        mid_y = (min(ys) + max(ys)) / 2.0
                        hits = sum(1 for x, y in pts if abs((x - mid_x + 135.0) - cx_t) < 35.0 and abs((y - mid_y + 135.0) - cy_t) < 35.0)
                        if hits == 0:
                            proc_cfg['enable_prime_tower'] = '1'
                            proc_cfg['wipe_tower_x'] = [str(cx_t)]
                            proc_cfg['wipe_tower_y'] = [str(cy_t)]
                            prime_tower_disabled_for_fit = False
                except Exception:
                    pass
    else:
        if len(slots_used) > 1 and str(proc_cfg.get('enable_prime_tower', '0')) in ('1', 'true', 'True'):
            if (room_x / 2.0) < tower_w + 2.0 and (room_y / 2.0) < tower_w + 2.0:
                proc_cfg['enable_prime_tower'] = '0'
                prime_tower_disabled_for_fit = True
    (out / 'presets/process.json').write_text(json.dumps(proc_cfg, indent=2))
    active_settings = {
        'bed_type': bed_type,
        'infill_pattern': proc_cfg.get('sparse_infill_pattern', 'grid'),
        'infill_density': proc_cfg.get('sparse_infill_density', '8%'),
        'brim_type': proc_cfg.get('brim_type', 'no_brim'),
        'brim_width': proc_cfg.get('brim_width', '5'),
        'supports_enabled': supports_on,
        'support_type': sup_type,
        'layer_height': proc_cfg.get('layer_height', '0.24'),
        'wall_loops': proc_cfg.get('wall_loops', '2'),
    }

    # Center the combined assembly on the U1 bed (135, 135) with bottom at Z=0
    off = cfg.get('offset_xy') or [0.0, 0.0]
    tx = 135.0 + float(off[0]) - (all_min[0] + all_max[0]) / 2.0
    ty = 135.0 + float(off[1]) - (all_min[1] + all_max[1]) / 2.0
    tz = -all_min[2]
    objects = [{
        'path': str(out / s['name']),
        'count': 1,
        'filaments': [s['slot']],
        'assemble_index': [1],
        'pos_x': [round(tx, 3)],
        'pos_y': [round(ty, 3)],
        'pos_z': [round(tz, 3)],
    } for s in staged]
    (out / 'assemble.json').write_text(json.dumps({
        'plates': [{'plate_name': 'Snappy ' + revision, 'need_arrange': False, 'objects': objects}]
    }, indent=2))

    binary = INSTALL / 'squashfs-root/AppRun'
    args = [str(binary), '--datadir', str(out / 'config'), '--debug', '3', '--slice', '0',
            '--curr-bed-type', bed_type,
            '--load-settings', str(out / 'presets/machine.json') + ';' + str(out / 'presets/process.json'),
            '--load-filaments', ';'.join(str(out / 'presets' / ('filament%d.json' % i)) for i in range(1, 5)),
            '--load-assemble-list', str(out / 'assemble.json'), '--outputdir', str(out / 'out')]
    cmd = [str(BWRAP), '--ro-bind', '/', '/', '--bind', str(out), str(out),
           '--unshare-user', '--unshare-net', '--unshare-pid', '--die-with-parent',
           '--ro-bind', '/proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--chdir', str(out),
           '--clearenv', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', str(out / 'home'),
           '--setenv', 'TMPDIR', str(out / 'tmp'),
           '--setenv', 'LD_LIBRARY_PATH', str(INSTALL / 'deps/usr/lib/x86_64-linux-gnu') + ':/usr/lib/x86_64-linux-gnu'] + args
    (out / 'invocation.json').write_text(json.dumps(cmd, indent=2))
    bound = [s['name'] for s in staged] + ['assemble.json'] + ['presets/' + n for n in PRESET_SHA]
    before = {n: sha((out / n).read_bytes()) for n in bound}

    start = time.monotonic()
    code, error = None, None
    try:
        with (out / 'native.log').open('wb') as log:
            code = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout).returncode
        if code == 137:
            # One retry: exit 137 was seen when G-code export was killed mid-write.
            with (out / 'native.log').open('ab') as log:
                log.write(b'\nretry after native exit 137\n')
                code = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout).returncode
        need(code == 0, 'native exit %s; see native.log' % code)
        native = json.loads((out / 'out/result.json').read_text())
        need(native.get('return_code') == 0, 'native result failed')
        gcodes = sorted((out / 'out').glob('*.gcode'))
        need(len(gcodes) == 1 and gcodes[0].stat().st_size > 100, 'expected exactly one gcode')
        need(all(sha((out / n).read_bytes()) == h for n, h in before.items()), 'bound input changed during slice')
        need(sha((INSTALL / 'squashfs-root/bin/snapmaker-orca').read_bytes()) == _expected_orca_sha(), 'Orca binary changed')
    except Exception as exc:
        error = '%s: %s' % (type(exc).__name__, exc)
    elapsed = round(time.monotonic() - start, 2)

    info = {}
    gcode_sha = None
    gcode_path = None
    if error is None:
        g = gcodes[0]
        g.chmod(0o600)
        raw = g.read_bytes()
        gcode_sha, gcode_path = sha(raw), str(g)
        text = raw.decode('utf-8', 'replace')
        def field(pat):
            m = re.search(pat, text, re.M)
            return m.group(1).strip() if m else None
        layers = len(re.findall(r'^;LAYER_CHANGE', text, re.M)) or len(re.findall(r'^; CHANGE_LAYER', text, re.M))
        tools = sorted({int(t) for t in re.findall(r'^T([0-3])\s*$', text, re.M)})
        info = {
            'layers': layers,
            'estimated_time': field(r'^; estimated printing time \(normal mode\) = (.+)$'),
            'filament_used_g': field(r'^; filament used \[g\] = (.+)$'),
            'filament_used_mm': field(r'^; filament used \[mm\] = (.+)$'),
            'total_filament_g': field(r'^; total filament used \[g\] = (.+)$'),
            'tools_used_T': tools,
            'toolheads_used': [t + 1 for t in tools],
            'printer_model': field(r'^; printer_model = (.+)$'),
            'print_settings_id': field(r'^; print_settings_id = (.+)$'),
            'filament_settings_id': field(r'^; filament_settings_id = (.+)$'),
            'curr_bed_type': field(r'^; curr_bed_type = (.+)$'),
            'layer_height': field(r'^; layer_height = (.+)$'),
            'supports_enabled': supports_on,
            'active_settings': active_settings, 'generated_by': field(r'^; generated by (.+)$'),
            'max_z': field(r'^; max_z_height: (.+)$'),
            'bytes': len(raw),
        }
    receipt = {
        'schema': 'tati.hosted-slice.v2',
        'stage': 'native-sliced' if error is None else 'failed',
        'revision': revision,
        'stl_sha256': staged[0]['sha256'],
        'parts': [{'name': s['name'], 'slot': s['slot'], 'sha256': s['sha256']} for s in staged],
        'supports_enabled': supports_on,
        'gcode_path': gcode_path,
        'gcode_sha256': gcode_sha,
        'exit_code': code,
        'error': error,
        'elapsed_seconds': elapsed,
        'isolation': 'bwrap ro-bind /proc (private --proc denied on Sprite)',
        'network': 'bwrap unshare-net',
        'uid': os.getuid(),
        'profile': 'proven local route RoofHeart-449824 presets',
        'bed': BED,
        'gcode': info,
        'printer_contact': False,
        'print_authorized': False,
        'simulator_only': True,
        'finished_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'dir': str(out),
    }
    (out / 'receipt.json').write_text(json.dumps(receipt, indent=2))
    return receipt


def slice_stl(stl, expected_sha, revision, slot=1, enable_supports=None, timeout=TIMEOUT):
    return slice_parts([{'path': stl, 'sha256': expected_sha, 'slot': slot}], revision, enable_supports=enable_supports, timeout=timeout)
