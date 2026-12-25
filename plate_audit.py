"""Inspect native G-code, not slicer intent. No hardware access."""
import json
import math
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw
import trimesh

from fab_geometry import decode_mesh
from fabrication import u1
from layer_reference import _paths
from native_plate import FILAMENTS, MACHINE, PROCESSES
from plate import require


def settings(text, c, filaments):
    values = {}
    for key, value in re.findall(r'^; ([^=\n]+?) = (.*)$', text, re.M):
        values.setdefault(key, []).append(value.strip())

    def get(key):
        require(len(values.get(key, [])) == 1, 'Missing or ambiguous ' + key)
        return values[key][0]

    expected = {'printer_settings_id': MACHINE, 'print_settings_id': c['process'],
                'nozzle_diameter': '0.4,0.4,0.4,0.4', 'curr_bed_type': 'Textured PEI Plate',
                'filament_colour': ';'.join(c['slot_colors']),
                'filament_type': ';'.join(FILAMENTS[f] for f in filaments),
                'filament_settings_id': ';'.join(json.dumps(f) for f in filaments),
                'initial_layer_speed': '50', 'initial_layer_infill_speed': '60',
                'wall_generator': 'arachne', 'min_feature_size': '15%', 'prime_volume': '25',
                'sparse_infill_density': '10%', 'sparse_infill_pattern': 'gyroid',
                'enable_arc_fitting': '0', 'enable_support': '0'}
    for key, value in expected.items():
        require(get(key) == value, 'Unexpected ' + key)
    height = float(get('layer_height'))
    first = float(get('initial_layer_print_height'))
    layers = int(get('total layers count'))
    require(height == PROCESSES[c['process']] and 0 < first <= .32 and 0 < layers <= 4000
            and text.splitlines().count(';LAYER_CHANGE') == layers, 'Layer mismatch')
    startup = text.split(';LAYER_CHANGE', 1)[0]
    for command in ('SM_PRINT_AUTO_FEED', 'SM_PRINT_FLOW_CALIBRATE'):
        require(sorted(re.findall(r'^' + command + r' EXTRUDER=(\d+)\b', startup, re.M))
                == list('0123'), 'Missing startup feed/calibration')
    require(re.search(r'^BED_MESH_CALIBRATE\b', startup, re.M), 'Missing mesh calibration')
    grams = list(map(float, get('filament used [g]').split(',')))
    total = float(get('total filament used [g]'))
    time = get('estimated printing time (normal mode)')
    require(len(grams) == 4 and all(math.isfinite(v) and v >= 0 for v in grams)
            and total > 0 and abs(total - sum(grams)) <= .026
            and re.fullmatch(r'(?:\d+[dhms] *)+', time), 'Invalid estimates')
    return dict(layer_mm=height, first_layer_mm=first, layers=layers, grams_by_slot=grams,
                grams=total, estimated_time=time, slot_colors=c['slot_colors'],
                bed_initial_c_by_slot=get('textured_plate_temp_initial_layer'),
                startup_feed_and_flow_tools=list(range(4)), bed_mesh=True)


def footprint(body, raw, lines, first):
    # Compare a mid-layer mesh section with actual extrusion centerlines at 50 microns/px.
    mesh = decode_mesh(raw, 'stl')
    lo, hi = mesh.bounds[:, :2]
    section = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, first / 2])
    require(len(section) and lines, 'Missing first layer')
    shape = tuple(np.ceil((hi - lo + 2) * 20).astype(int)[::-1])

    def raster(segments):
        image = np.zeros(shape, np.uint8)
        pixels = np.rint((np.asarray(segments)[:, :, :2] - lo + 1) * 20).astype(np.int32)
        cv2.polylines(image, list(pixels), False, 255, 1)
        return image

    outline, paths = raster(section), raster(lines)
    distance = cv2.distanceTransform(255 - paths, cv2.DIST_L2, 5)
    missing = float(distance[outline > 0].max()) / 20
    require(missing <= 1.0, 'Lost first-layer outline or feature: ' + body.id)
    # Free regions bounded by an extruded wall. Ignore raster specks and report
    # small decorative gaps separately from the mandatory upper hanging hole.
    _, free = cv2.connectedComponents((distance > 4).astype(np.uint8), connectivity=4)
    contours, tree = cv2.findContours(outline, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    holes = []
    for contour, (_, _, child, parent) in zip(contours, tree[0]):
        if (parent < 0 or tree[0, parent, 3] < 0 or child < 0
                or cv2.contourArea(contour) < 40):
            continue
        x, y, w, h = cv2.boundingRect(contour)
        mask = np.zeros((h + 2, w + 2), np.uint8)
        cv2.drawContours(mask, [contour - (x-1, y-1)], -1, 255, -1)
        _, _, _, (dx, dy) = cv2.minMaxLoc(cv2.distanceTransform(mask, cv2.DIST_L2, 5))
        px, py = x + dx - 1, y + dy - 1
        opened = free[py, px] not in (0, free[0, 0])
        holes.append((y + h, w, h, bool(opened), float(distance[py, px]) / 20))
    eye = None
    if body.snow:
        require(holes, 'Missing hanging hole')
        top, w, h, opened, eye = max(holes)
        require(top > shape[0] - 90 and 32 <= min(w, h) <= max(w, h) <= 55
                and opened and .85 <= eye <= 1.6, 'Hanging hole lost or obstructed')
    return dict(first_segments=len(lines), max_outline_error_mm=round(missing, 3),
                eyelet_centerline_clearance_mm=round(eye, 3) if eye else None,
                opening_candidates=len(holes), inspect_small_gaps=sum(not hole[3] for hole in holes))


def thermal_profiles(out, filaments, result):
    # Orca's scalar footer can describe slot one even when only slot four prints.
    profiles = []
    for slot, name in enumerate(filaments, 1):
        f = json.loads((out / 'remote' / f'filament{slot}.json').read_bytes())
        require(f['name'] == name and f['filament_type'] == [FILAMENTS[name]], 'Wrong resolved material')
        profiles.append({k: [int(v) for v in f[k]] for k in (
            'nozzle_temperature_initial_layer', 'nozzle_temperature',
            'textured_plate_temp_initial_layer', 'textured_plate_temp')})
    require([p['textured_plate_temp_initial_layer'][0] for p in profiles] ==
            list(map(int, result['bed_initial_c_by_slot'].split(','))), 'Bed profile mismatch')
    return profiles


def audit(gcode, out, entries, c, filaments):
    data = gcode.read_bytes()
    result = u1.inspect_bytes(data)
    result.update(settings(data.decode().replace('\r\n', '\n'), c, filaments))
    bodies = {b.assemble_index: b for b, _ in entries}
    tools = sorted({b.slot - 1 for b in bodies.values()})
    require(result['explicit_tools'] == tools, 'Tool mismatch')
    require(all(not g or i in tools for i, g in enumerate(result['grams_by_slot'])),
            'Unexpected material usage')
    profiles = thermal_profiles(out, filaments, result)
    temperatures = {}

    def heat(cmd, args, tool):
        params = {w[0]: int(w[1:]) for w in args if w.startswith(('T', 'S'))}
        target = 'bed' if cmd in ('M140', 'M190') else params.get('T', tool)
        temperatures[target] = params['S']
    names, groups = {}, {}
    active = None
    first = result['first_layer_mm']
    paths = {i: [] for i in bodies}
    last_z = {i: 0. for i in bodies}
    preview = Image.new('RGB', (2160, 2160), '#101823')
    draw = ImageDraw.Draw(preview)

    def event(cmd, args, layer):
        nonlocal active
        fields = dict(a.split('=', 1) for a in args)
        name = fields['NAME']
        if cmd == 'EXCLUDE_OBJECT_DEFINE':
            match = re.fullmatch(r'ASSEMBLE_(\d+)_ID_\d+_COPY_0', name)
            if not match or layer or name in names:
                raise ValueError('Unexpected exclusion group')
            idx = int(match[1])
            body = bodies[idx]
            center = np.array(list(map(float, fields['CENTER'].split(','))))
            bounds = np.array(body.bounds_mm)[:, :2]
            polygon = np.array(json.loads(fields['POLYGON']), dtype=float)
            require(idx not in groups and center.shape == (2,) and polygon.ndim == 2
                    and polygon.shape[1] == 2 and np.allclose(center, bounds.mean(0), atol=.12)
                    # Native polygons simplify rounded tips; centers are unsimplified.
                    and np.allclose([polygon.min(0), polygon.max(0)], bounds, atol=.4),
                    'Changed group placement')
            names[name] = idx
            groups[idx] = dict(id=body.id, slot=body.slot, tool=body.slot-1, stl_sha256=body.sha256,
                               assemble_index=idx, exclusion=name.lower(), center_mm=center.tolist())
        elif cmd == 'EXCLUDE_OBJECT_START':
            require(active is None and layer, 'Nested group')
            active = names[name]
        else:
            require(cmd == 'EXCLUDE_OBJECT_END' and active == names[name], 'Unpaired group')
            active = None

    outside = 0
    for layer, tool, start, end in _paths(data, result['layers'], on_object=event, on_heat=heat):
        if active is not None:
            b = bodies[active]
            lo, hi = b.bounds_mm
            suffix = '_initial_layer' if layer == 1 else ''
            require(temperatures.get(tool) in profiles[tool]['nozzle_temperature' + suffix]
                    and temperatures.get('bed') in profiles[tool]['textured_plate_temp' + suffix],
                    'Model deposition temperatures do not match preset')
            require(tool == b.slot - 1 and all(lo[i] - .25 <= p[i] <= hi[i] + .32
                    for p in (start, end) for i in range(3)), 'Wrong tool or misplaced path')
            last_z[active] = max(last_z[active], end[2])
            if layer == 1:
                groups[active].update(nozzle_initial_c=temperatures[tool], bed_initial_c=temperatures['bed'])
                require(abs(end[2]-first) < .001, 'First-layer Z mismatch')
                paths[active].append((start, end))
        else:
            outside += 1
            for b in bodies.values():
                lo, hi = b.bounds_mm
                require(any(max(start[i], end[i]) < lo[i] - .3 or min(start[i], end[i]) > hi[i] + .3
                            for i in (0, 1)), 'Unassigned deposition near object')
        if layer == 1:
            draw.line([(8*p[0], 8*(270-p[1])) for p in (start, end)],
                      fill=('#fe8181', '#e4acff', '#f8f7ef', '#62dbbc')[tool], width=2)
    require(active is None and groups.keys() == bodies.keys(), 'Incomplete object coverage')
    for b, raw in entries:
        i = b.assemble_index
        require(abs(last_z[i] - b.bounds_mm[1][2]) <= max(first, result['layer_mm']), 'Height mismatch')
        groups[i].update(footprint(b, raw, paths[i], first))
    preview_path = out / 'FirstLayer.png'
    box = preview.convert('L').point(lambda p: 255 if p > 50 else 0).getbbox()
    if not box:
        raise ValueError('Empty path preview')
    x, y, right, bottom = box
    preview.crop((x-20, y-20, right+20, bottom+20)).save(preview_path)
    result.update(objects=list(groups.values()), preview=str(preview_path), model_tools=tools,
                  ungrouped_segments=outside, stage='native-sliced', physical_spools_verified=False)
    return result
