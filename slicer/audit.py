#!/usr/bin/env python3
"""Offline Winter slice audit. Never imports printer guard or initiates networking."""
import argparse
import json
import math
from pathlib import Path
import re
if __package__:
    from slicer.slice import DEFAULT_SLOTS, ROLES, require, sha, slots_valid
else:
    from slice import DEFAULT_SLOTS, ROLES, require, sha, slots_valid

NUMBER = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'

def extrusion_paths(text):
    paths = [[] for _ in range(4)]
    tools = set()
    x = y = z = None
    tool = None
    active = False
    relative_e = False
    absolute_xy = True
    last_e = 0.0
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith('; printing object '):
            active = True
        if line.startswith('; stop printing object '):
            active = False
        if line.startswith(';Z:'):
            z = float(line[3:])
        code = line.split(';', 1)[0].strip().upper()
        if not code:
            continue
        cmd = code.split()[0]
        require(not cmd.startswith('ACTIVATE_EXTRUDER'), 'Unsupported extruder macro')
        if re.match(r'T\d', cmd):
            require(re.fullmatch(r'T[0-3]', code) is not None, 'Unknown tool change at line '+str(n))
            tool = int(code[1:]); tools.add(tool)
            continue
        if cmd == 'M83': relative_e = True
        if cmd == 'M82': relative_e = False
        if cmd == 'G90': absolute_xy = True
        if cmd == 'G91': absolute_xy = False
        f = {k: float(v) for k,v in re.findall(r'([XYZE])('+NUMBER+')', code)}
        require(all(math.isfinite(v) for v in f.values()), 'Nonfinite G-code coordinate')
        if cmd == 'G92':
            x = f.get('X', x); y = f.get('Y', y); z = f.get('Z', z)
            last_e = f.get('E', last_e)
        if cmd not in ('G0','G1','G2','G3'):
            continue
        xx = f.get('X', x) if absolute_xy else ((x+f['X']) if 'X' in f and x is not None else x)
        yy = f.get('Y', y) if absolute_xy else ((y+f['Y']) if 'Y' in f and y is not None else y)
        zz = f.get('Z', z) if absolute_xy else ((z+f['Z']) if 'Z' in f and z is not None else z)
        de = f.get('E', 0) if relative_e else (f.get('E', last_e)-last_e)
        if 'E' in f: last_e = f['E'] if not relative_e else last_e+f['E']
        if active and de > 0 and (x,y) != (xx,yy):
            if tool is None or cmd != 'G1' or None in (x,y,xx,yy,zz):
                raise ValueError('Unsupported arc or unknown extrusion position/tool')
            require(absolute_xy, 'Relative object moves not supported')
            paths[tool].append((x,y,xx,yy,zz))
        x,y,z = xx,yy,zz
    require(tools, 'No tool changes')
    return tools, paths

def bbox(lines):
    require(lines, 'Missing part extrusion')
    return [min(min(v[0],v[2]) for v in lines), min(min(v[1],v[3]) for v in lines),
            max(max(v[0],v[2]) for v in lines), max(max(v[1],v[3]) for v in lines),
            min(v[4] for v in lines), max(v[4] for v in lines)]

def separate(paths, slots, split_y):
    # Winter card lies below split_y, earrings above it; no inference from color labels.
    groups = [[] for _ in ROLES]
    for tool, lines in enumerate(paths):
        for v in lines:
            region = 'card' if max(v[1],v[3]) < split_y else 'earrings' if min(v[1],v[3]) >= split_y else None
            require(region, 'Extrusion crosses Winter card/earrings split; configure --split-y')
            candidates = [i for i,s in enumerate(slots) if s-1 == tool and (i == 3) == (region == 'earrings')]
            require(len(candidates) == 1, 'Ambiguous part mapping: card roles must use distinct slots')
            groups[candidates[0]].append(v)
    return groups

def audit(gcode, out, expected, slots=DEFAULT_SLOTS, split_y=140, receipt=None):
    slots_valid(slots)
    require(math.isfinite(split_y), 'Invalid split Y')
    if receipt:
        require(json.loads(receipt.read_text(encoding='utf-8-sig'))['exit_code'] == 0, 'Native failure')
    text = gcode.read_text()
    require(re.search(r'^PRINT_END(?:\s|$)', text, re.M) and 'Textured PEI Plate' in text, 'Missing end/profile marker')
    tools, paths = extrusion_paths(text)
    require(tools == {s-1 for s in slots}, 'Startup/selected tools differ from mapping')
    groups = separate(paths, slots, split_y)
    bounds = [bbox(g) for g in groups]
    require(bounds[0][4] < bounds[0][5] and bounds[1][4] > bounds[0][5] and bounds[2][4] > bounds[0][5], 'Unexpected Winter layer relationship')
    require(bounds[3][4] == bounds[0][4], 'Earrings must begin on same layer as card')
    # Optional dependencies are imported only for raster/QR audit, never adapter preparation.
    try:
        from PIL import Image, ImageDraw
        import cv2
        import numpy as np
        import zxingcpp
    except ImportError as e:
        raise RuntimeError('QR audit requires existing Pillow, numpy, opencv-python-headless and zxing-cpp; no installs are attempted') from e
    x0 = min(b[0] for b in bounds); y1 = max(b[3] for b in bounds)
    scale = 11
    width = math.ceil((max(b[2] for b in bounds)-x0)*scale)+130
    height = math.ceil((y1-min(b[1] for b in bounds))*scale)+150
    require(width*height < 20_000_000, 'Raster too large')
    canvas = Image.new('RGB', (width,height), '#dae4e6'); draw = ImageDraw.Draw(canvas)
    qr = Image.new('L', (width,height), 255); qdraw = ImageDraw.Draw(qr)
    for i, lines in enumerate(groups):
        for x,y,u,v,z in lines:
            xy = [round(65+(x-x0)*scale), round(75+(y1-y)*scale), round(65+(u-x0)*scale), round(75+(y1-v)*scale)]
            draw.line(xy, ['#ffffff','#102238','#cc1521','#fffefa'][i], width=5)
            if i == 1 and abs(z-bounds[i][5]) < 1e-6:
                qdraw.line(xy, 0, width=5)
    decoded = {}
    for k in (1,3,5,7):
        results = zxingcpp.read_barcodes(cv2.GaussianBlur(np.asarray(qr), (k,k), 0))
        values = [r.text for r in results]
        require(all(v == expected for v in values), 'Sliced QR payload mismatch')
        decoded[str(k)] = values
    passed = [int(k) for k,v in decoded.items() if expected in v]
    require(len(passed) >= 3, 'QR did not decode expected payload at >=3 blur kernels')
    report = dict(stage='offline-slice-inspected', sha256=sha(gcode), selected_tools=sorted(tools),
                  part_slots=list(slots), part_tools=[s-1 for s in slots],
                  extruding_moves=[len(g) for g in groups], bounds=bounds,
                  gaussian_kernels_passed=passed, decoded=expected, qr_by_kernel=decoded,
                  native_receipt_checked=receipt is not None, printer_contact=False,
                  hold=True, physical_print_verified=False)
    for key, pattern in [('estimate', r'; estimated printing time .*? = (.*)'), ('grams', r'; total filament used \[g\] = (.*)')]:
        match = re.search(pattern, text)
        report[key] = match[1] if match else None
    out.mkdir(parents=True, exist_ok=False)
    qr.save(out/'Top-QR.png'); canvas.save(out/'Toolpaths.png')
    (out/'Slice.json').write_text(json.dumps(report, indent=2))
    return report

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--gcode', required=True, type=Path)
    ap.add_argument('--expected-qr', required=True)
    ap.add_argument('--out', required=True, type=Path, help='New output folder')
    ap.add_argument('--slots', type=int, nargs=4, default=DEFAULT_SLOTS)
    ap.add_argument('--split-y', type=float, default=140, help='Winter layout card/earrings separation in sliced coordinates')
    ap.add_argument('--receipt', type=Path, help='Optional native receipt; explicitly checked when supplied')
    a = ap.parse_args()
    print(json.dumps(audit(a.gcode, a.out, a.expected_qr, a.slots, a.split_y, a.receipt), indent=2))

if __name__ == '__main__':
    main()
