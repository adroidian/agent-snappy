#!/usr/bin/env python3
"""General hosted U1 slicer on hosted Sprite (Plan A: bwrap --ro-bind /proc).

Slices any single or multi-part STL with the proven RoofHeart-449824 U1 presets.
Supports automatic overhang supports and loaded-slot selection.
Never contacts a printer; output is simulator-only unless dispatched separately.
"""
import fcntl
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


MESH_CODE = r"""
import json, sys
import numpy as np, trimesh
out = {'ok': False}
try:
    m = trimesh.load(sys.argv[1], force='mesh')
except Exception as exc:
    out['reason'] = 'mesh could not be read: %s' % exc
    print(json.dumps(out)); sys.exit(0)
if not isinstance(m, trimesh.Trimesh) or len(getattr(m, 'faces', [])) == 0:
    out['reason'] = 'mesh has no triangles'
    print(json.dumps(out)); sys.exit(0)
finite = bool(np.isfinite(m.vertices).all())
repaired = []
orig_ext = (m.bounds[1] - m.bounds[0]).copy() if len(getattr(m, 'faces', [])) else None
orig_faces = len(getattr(m, 'faces', []))
if finite and (not m.is_watertight or not m.is_winding_consistent):
    try:
        before = (bool(m.is_watertight), len(m.faces))
        m.merge_vertices()
        m.update_faces(m.unique_faces() & m.nondegenerate_faces())
        m.remove_unreferenced_vertices()
        trimesh.repair.fix_normals(m)
        trimesh.repair.fix_winding(m)
        if not m.is_watertight:
            trimesh.repair.fill_holes(m)
        if (bool(m.is_watertight), len(m.faces)) != before:
            ext0 = b0 = None
            repaired.append('merged duplicate vertices, dropped duplicate/degenerate faces, fixed winding')
    except Exception as exc:
        repaired.append('repair skipped: %s' % exc)
    if repaired and not repaired[-1].startswith('repair skipped') and m.is_watertight:
        new_ext = m.bounds[1] - m.bounds[0]
        same_size = orig_ext is not None and bool(np.all(np.abs(new_ext - orig_ext) <= 0.05 * np.maximum(orig_ext, 1e-6) + 0.05))
        same_faces = orig_faces > 0 and abs(len(m.faces) - orig_faces) <= 0.05 * orig_faces + 2
        if same_size and same_faces:
            m.export(sys.argv[2])
            out['repaired_path'] = sys.argv[2]
        else:
            repaired.append('repair rejected: it would change the model size or triangle count too much')
b = m.bounds
ext = (b[1] - b[0]).tolist()
down = (m.face_normals[:, 2] < -0.707) & (m.triangles_center[:, 2] > (b[0][2] + 0.6))
ov = float(np.sum(m.area_faces[down])) if down.any() else 0.0
high = down & (m.triangles_center[:, 2] > (b[0][2] + 0.5 * (b[1][2] - b[0][2])))
hi = float(np.sum(m.area_faces[high])) if high.any() else 0.0
out.update({'ok': True, 'finite': finite, 'faces': int(len(m.faces)), 'watertight': bool(m.is_watertight),
            'bounds': b.tolist(), 'extents': ext, 'overhang_mm2': round(ov, 2), 'needs_supports': ov > 12.0,
            'high_down_mm2': round(hi, 2), 'repaired': repaired})
print(json.dumps(out))
"""

# A large downward-facing surface in the upper half of a tall model (a full-size house
# standing on its roof) makes organic tree supports take 3+ minutes and then run the
# Sprite out of memory while exporting G-code. Normal supports slice it in under a minute.
CEILING_MIN_HEIGHT_MM = 50.0
CEILING_MIN_AREA_MM2 = 20000.0


class SliceInputError(RuntimeError):
    """The input mesh cannot be sliced; retrying will not help."""


def _stl_bounds_and_overhang(stl_path: Path) -> dict:
    py = os.environ.get("SNAPPY_KIT_PYTHON", "/home/sprite/workshop/snappy/.venv/bin/python")
    repaired_path = stl_path.with_name(stl_path.stem + '.repaired.stl')
    proc = subprocess.run([py, "-c", MESH_CODE, str(stl_path), str(repaired_path)], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise SliceInputError('mesh check failed for %s: %s' % (stl_path.name, (proc.stderr.strip().splitlines() or ['unknown error'])[-1][:200]))
    meta = json.loads(proc.stdout.strip().splitlines()[-1])
    if not meta.get('ok'):
        raise SliceInputError('%s: %s' % (stl_path.name, meta.get('reason') or 'mesh rejected'))
    if not meta.get('finite', True):
        raise SliceInputError('%s: mesh has non-finite vertex coordinates' % stl_path.name)
    # Apply a repair only when it made the mesh watertight and kept its size and
    # triangle count within 5%, so a repair can never quietly reshape a model.
    if meta.get('repaired_path') and meta.get('watertight') and Path(meta['repaired_path']).is_file():
        stl_path.write_bytes(Path(meta['repaired_path']).read_bytes())
        meta['repaired_applied'] = True
    try:
        Path(meta.get('repaired_path') or repaired_path).unlink()
    except OSError:
        pass
    return meta


def _ceiling_overhang(metas) -> bool:
    """True when the combined model is tall and has a large downward surface in its upper half."""
    if not metas:
        return False
    z0 = min(m['bounds'][0][2] for m in metas)
    z1 = max(m['bounds'][1][2] for m in metas)
    if (z1 - z0) <= CEILING_MIN_HEIGHT_MM:
        return False
    return sum(float(m.get('high_down_mm2') or 0.0) for m in metas) > CEILING_MIN_AREA_MM2


def _slice_once(parts, revision, enable_supports=None, timeout=TIMEOUT, settings=None, force_support_type=None, disable_prime_tower=False, notes=None):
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
    if force_support_type:
        sup_type = str(force_support_type)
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
            # Turn the tower off when its footprint overlaps the model (plus brim) and no
            # corner of the bed has room for it. Overlap here made Orca fail with exit 155.
            spot = prime_tower_fits(
                _tower_xy(proc_cfg.get('wipe_tower_x'), 3.5),
                _tower_xy(proc_cfg.get('wipe_tower_y'), 85.0),
                extents, cfg.get('offset_xy'), brim_extra, tower_w, bed)
            if spot is None:
                proc_cfg['enable_prime_tower'] = '0'
                prime_tower_disabled_for_fit = True
            else:
                proc_cfg['wipe_tower_x'] = [str(spot[0])]
                proc_cfg['wipe_tower_y'] = [str(spot[1])]
    if disable_prime_tower:
        proc_cfg['enable_prime_tower'] = '0'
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
        if code in (137, -9):
            # Exit 137 is SIGKILL. On the Sprite this was the kernel OOM killer during G-code export.
            raise RuntimeError('native exit 137: the slicer was killed (out of memory) while exporting G-code')
        if code != 0:
            detail = _native_failure_detail(out)
            raise RuntimeError('native exit %s%s; see native.log' % (code, (': ' + detail) if detail else ''))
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
    if notes:
        receipt.update(notes)
    receipt['support_type'] = sup_type
    receipt['prime_tower'] = str(proc_cfg.get('enable_prime_tower', '0')) == '1'
    receipt['prime_tower_disabled_for_fit'] = bool(prime_tower_disabled_for_fit)
    repaired_parts = [s['name'] for s in staged if (s.get('meta') or {}).get('repaired_applied')]
    if repaired_parts:
        receipt['mesh_repaired'] = repaired_parts
    (out / 'receipt.json').write_text(json.dumps(receipt, indent=2))
    return receipt


def slice_stl(stl, expected_sha, revision, slot=1, enable_supports=None, timeout=TIMEOUT):
    return slice_parts([{'path': stl, 'sha256': expected_sha, 'slot': slot}], revision, enable_supports=enable_supports, timeout=timeout)


def _native_failure_detail(out: Path) -> str:
    """Short human reason from Orca's result.json or log."""
    try:
        native = json.loads((out / 'out/result.json').read_text())
        msg = str(native.get('error_string') or '').strip()
        if msg and msg.lower() != 'success.':
            return msg[:200]
    except Exception:
        pass
    try:
        log = (out / 'native.log').read_text(errors='replace')
        errs = [l.split('[error]')[-1].strip() for l in log.splitlines() if '[error]' in l and 'exclude triangles' not in l]
        if errs:
            return errs[0][:200]
    except Exception:
        pass
    return ''


def _wipe_tower_conflict(receipt: dict) -> bool:
    if receipt.get('stage') == 'native-sliced':
        return False
    text = str(receipt.get('error') or '')
    d = receipt.get('dir')
    if d:
        try:
            text += ' ' + (Path(d) / 'native.log').read_text(errors='replace')
        except Exception:
            pass
        text += ' ' + _native_failure_detail(Path(d))
    return 'WipeTower' in text or 'wipe tower' in text.lower() or 'conflicts detected' in text.lower()


def _killed_or_timed_out(receipt: dict) -> bool:
    if receipt.get('stage') == 'native-sliced':
        return False
    err = str(receipt.get('error') or '')
    return err.startswith('TimeoutExpired') or 'exit 137' in err or 'exit -9' in err or receipt.get('exit_code') in (137, -9)



def prime_tower_fits(wx, wy, extents, offset_xy=None, brim_extra=0.0, tower_w=10.0, bed=270.0):
    """Return (x, y) for a prime tower that does not overlap the centered model, or None.

    Tries the configured position first, then the bed corners. None means the tower
    should be turned off because it does not fit anywhere.
    """
    off = offset_xy or [0.0, 0.0]
    half_brim = float(brim_extra) / 2.0
    left = 135.0 + float(off[0]) - extents[0] / 2.0 - half_brim
    right = 135.0 + float(off[0]) + extents[0] / 2.0 + half_brim
    bottom = 135.0 + float(off[1]) - extents[1] / 2.0 - half_brim
    top = 135.0 + float(off[1]) + extents[1] / 2.0 + half_brim
    tw = float(tower_w) + 10.0
    gap = 4.0

    def separated(x, y):
        return (x + tw + gap <= left or x >= right + gap or
                y + tw + gap <= bottom or y >= top + gap)

    if separated(wx, wy):
        return (wx, wy)
    for cx, cy in [(3.5, 85.0), (3.5, 5.0), (bed - tw - 5.0, 5.0),
                   (3.5, bed - tw - 5.0), (bed - tw - 5.0, bed - tw - 5.0)]:
        if separated(cx, cy):
            return (cx, cy)
    return None


def _tower_xy(value, default):
    try:
        return float(value[0] if isinstance(value, list) else value)
    except Exception:
        return default

def slice_input_key(parts, revision, enable_supports=None, settings=None) -> str:
    """Hash of everything that decides the G-code: part bytes, slots, supports and settings."""
    items = []
    for p in parts:
        data = Path(p['path']).resolve(strict=True).read_bytes()
        side = Path(p['path']).resolve().parent / 'model.parts.json'
        items.append({'sha256': sha(data), 'slot': int(p.get('slot', 1)),
                      'sidecar': sha(side.read_bytes()) if side.is_file() else None})
    presets = {n: sha((PRESETS / n).read_bytes()) for n in PRESET_SHA if (PRESETS / n).is_file()}
    return sha(json.dumps({'parts': items, 'sup': enable_supports, 'settings': settings or {}, 'presets': presets},
                          sort_keys=True, default=str).encode())


def _cache_dir() -> Path:
    d = ROOT / 'slice-result-cache'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_lookup(key: str):
    p = _cache_dir() / (key + '.json')
    if not p.is_file():
        return None
    try:
        c = json.loads(p.read_text())
        gp = Path(c['dir']) / 'out' / 'plate_1.gcode'
        if c.get('stage') == 'native-sliced' and gp.is_file() and sha(gp.read_bytes()) == c.get('gcode_sha256'):
            return c
    except (OSError, ValueError, KeyError):
        pass
    return None


def _cache_store(key: str, receipt: dict) -> None:
    if receipt.get('stage') != 'native-sliced':
        return
    p = _cache_dir() / (key + '.json')
    tmp = p.with_name(p.name + '.%d.tmp' % os.getpid())
    tmp.write_text(json.dumps(receipt))
    tmp.replace(p)


def _cached_copy(c: dict) -> dict:
    out = dict(c)
    out['cached'] = True
    out['elapsed_seconds'] = 0.0
    return out


def slice_parts(parts, revision, enable_supports=None, timeout=TIMEOUT, settings=None, use_cache=True):
    """Slice with input validation, a content-hash cache, no duplicate concurrent slices,
    and one automatic retry on safer settings.

    - Identical inputs (same part bytes, slots, supports and settings) reuse the cached G-code.
    - A second request for inputs that are already slicing waits for the first instead of starting another.
    - A tall model with a large downward surface in its upper half starts with normal(auto) supports,
      because tree supports there take minutes and then run out of memory exporting G-code.
    - If tree supports still time out or get killed, retry once with normal(auto) supports.
    - If the prime/wipe tower collides with the model, retry once with the prime tower off.
    """
    if not (isinstance(parts, list) and parts):
        return _slice_once(parts, revision, enable_supports, timeout, settings)
    try:
        key = slice_input_key(parts, revision, enable_supports, settings)
    except Exception:
        return _slice_once(parts, revision, enable_supports, timeout, settings)
    if use_cache:
        hit = _cache_lookup(key)
        if hit:
            return _cached_copy(hit)
    lock_path = _cache_dir() / (key + '.lock')
    with open(lock_path, 'a+') as lock:
        waited = False
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            waited = True
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if use_cache:
                hit = _cache_lookup(key)
                if hit:
                    out = _cached_copy(hit)
                    out['waited_for_duplicate'] = waited
                    return out
            # One slicer at a time on the Sprite: concurrent Orca runs share 1 CPU and 2 GiB,
            # which slowed slices down and made out-of-memory kills more likely.
            with open(_cache_dir() / 'slicer.lock', 'a+') as gate:
                try:
                    fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    waited = True
                    fcntl.flock(gate, fcntl.LOCK_EX)
                try:
                    if use_cache:
                        hit = _cache_lookup(key)
                        if hit:
                            out = _cached_copy(hit)
                            out['waited_for_duplicate'] = waited
                            return out
                    receipt = _slice_with_retries(parts, revision, enable_supports, timeout, settings)
                finally:
                    fcntl.flock(gate, fcntl.LOCK_UN)
            if waited:
                receipt['waited_for_duplicate'] = True
            if use_cache:
                _cache_store(key, receipt)
            return receipt
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _slice_with_retries(parts, revision, enable_supports, timeout, settings):
    started = time.monotonic()
    notes = {'attempts': []}
    cfg = dict(settings or {})
    requested_type = str(cfg.get('support_type') or 'tree(auto)')
    force_type = None
    # Pre-check the meshes once so a known-bad tree-support case starts on safer settings.
    try:
        metas = []
        py_ok = True
        for i, part in enumerate(parts, 1):
            p = Path(part['path']).resolve(strict=True)
            metas.append(_inspect_only(p))
        supports_wanted = cfg.get('supports') not in (False, 'off', 0, '0') and enable_supports is not False
        if supports_wanted and requested_type.startswith('tree') and _ceiling_overhang([m for m in metas if m]):
            force_type = 'normal(auto)'
            notes['support_fallback'] = ('large downward-facing surface in the upper half of a tall model; '
                                         'using normal(auto) supports instead of tree supports, which run out of memory here')
    except SliceInputError as exc:
        return _input_error_receipt(revision, str(exc), started)
    except Exception:
        pass
    first = _slice_once(parts, revision, enable_supports, timeout, settings, force_support_type=force_type)
    notes['attempts'].append({'support_type': first.get('support_type'), 'prime_tower': first.get('prime_tower'),
                              'stage': first.get('stage'), 'exit_code': first.get('exit_code'),
                              'elapsed_seconds': first.get('elapsed_seconds'), 'error': first.get('error'), 'dir': first.get('dir')})
    result = first
    if first.get('stage') != 'native-sliced':
        if _wipe_tower_conflict(first) and first.get('prime_tower'):
            result = _slice_once(parts, revision, enable_supports, timeout, settings, force_support_type=force_type, disable_prime_tower=True)
            notes['retry'] = 'prime tower off after wipe tower conflict'
        elif _killed_or_timed_out(first) and first.get('supports_enabled') and str(first.get('support_type') or '').startswith('tree'):
            result = _slice_once(parts, revision, enable_supports, timeout, settings, force_support_type='normal(auto)')
            notes['retry'] = 'normal(auto) supports after tree supports timed out or were killed'
        if result is not first:
            notes['attempts'].append({'support_type': result.get('support_type'), 'prime_tower': result.get('prime_tower'),
                                      'stage': result.get('stage'), 'exit_code': result.get('exit_code'),
                                      'elapsed_seconds': result.get('elapsed_seconds'), 'error': result.get('error'), 'dir': result.get('dir')})
    result = dict(result)
    if notes.get('support_fallback'):
        result['support_fallback'] = notes['support_fallback']
    if notes.get('retry'):
        result['retry'] = notes['retry']
    result['attempts'] = notes['attempts']
    result['total_elapsed_seconds'] = round(time.monotonic() - started, 2)
    if result.get('stage') != 'native-sliced':
        result['reason'] = _failure_reason(result)
    try:
        Path(result['dir'], 'receipt.json').write_text(json.dumps(result, indent=2))
    except Exception:
        pass
    return result


def _inspect_only(p: Path):
    py = os.environ.get("SNAPPY_KIT_PYTHON", "/home/sprite/workshop/snappy/.venv/bin/python")
    import tempfile
    with tempfile.TemporaryDirectory(prefix='snappy-mesh-') as td:
        proc = subprocess.run([py, "-c", MESH_CODE, str(p), str(Path(td) / 'repaired.stl')], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise SliceInputError('mesh check failed for %s: %s' % (p.name, (proc.stderr.strip().splitlines() or ['unknown error'])[-1][:200]))
    meta = json.loads(proc.stdout.strip().splitlines()[-1])
    if not meta.get('ok'):
        raise SliceInputError('%s: %s' % (p.name, meta.get('reason') or 'mesh rejected'))
    if not meta.get('finite', True):
        raise SliceInputError('%s: mesh has non-finite vertex coordinates' % p.name)
    return meta


def _input_error_receipt(revision, reason, started):
    return {
        'schema': 'tati.hosted-slice.v2', 'stage': 'failed', 'revision': revision,
        'error': 'SliceInputError: ' + reason, 'reason': reason, 'exit_code': None,
        'elapsed_seconds': round(time.monotonic() - started, 2), 'gcode_sha256': None, 'gcode': {},
        'attempts': [], 'printer_contact': False, 'print_authorized': False, 'simulator_only': True,
        'finished_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'dir': None,
    }


def _failure_reason(receipt: dict) -> str:
    err = str(receipt.get('error') or '')
    if err.startswith('TimeoutExpired'):
        return 'Slicing took longer than the time limit and was stopped.'
    if 'exit 137' in err:
        return 'The slicer ran out of memory and was stopped.'
    if _wipe_tower_conflict(receipt):
        return 'The prime tower overlapped the model.'
    return err[:200] or 'The slicer produced no G-code.'
