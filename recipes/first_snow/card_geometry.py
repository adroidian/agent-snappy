"""Parametric, millimetre-unit, aligned three-material QR card.
Run: uv run --with-requirements requirements.txt card.py URL --out .
STL has no material metadata: base=white, dark=black, accent=brand colour.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw
import qrcode
import trimesh

FONT = {
    'C': ['01111','10000','10000','10000','10000','10000','01111'],
    'M': ['10001','11011','10101','10101','10001','10001','10001'],
    'K': ['10001','10010','10100','11000','10100','10010','10001'],
    'A': ['01110','10001','10001','11111','10001','10001','10001'],
    'S': ['01111','10000','10000','01110','00001','00001','11110'],
    'N': ['10001','11001','11001','10101','10011','10011','10001'],
    'E': ['11111','10000','10000','11110','10000','10000','11111'],
    'T': ['11111','00100','00100','00100','00100','00100','00100'],
    'B': ['11110','10001','10001','11110','10001','10001','11110'],
    'R': ['11110','10001','10001','11110','10100','10010','10001'],
    'O': ['01110','10001','10001','10001','10001','10001','01110'],
}


def box(x, y, z, w, h, d):
    mesh = trimesh.creation.box(extents=(w, h, d))
    mesh.apply_translation((x+w/2, y+h/2, z+d/2))
    return mesh


def runs(bits):
    start = None
    for i, value in enumerate([*bits, False]):
        if value and start is None:
            start = i
        elif not value and start is not None:
            yield start, i-start
            start = None


def render_meshes(meshes, width, height, destination, scale=16):
    """Orthographic top rasterization of RELOADED STL triangles, not QR data."""
    margin = 32
    image = Image.new('RGB', (round(width*scale)+2*margin,
                              round(height*scale)+2*margin), '#dddddd')
    draw = ImageDraw.Draw(image)
    for name, colour in [('base', '#ffffff'), ('dark', '#000000'),
                         ('accent', '#105b90')]:
        mesh = meshes[name]
        # Only upward-facing facets are visible in the orthographic top view.
        for triangle in mesh.triangles[mesh.face_normals[:, 2] > 0.5]:
            points = [(margin+float(v[0])*scale,
                       margin+(height-float(v[1]))*scale) for v in triangle]
            draw.polygon(points, fill=colour)
    image.save(destination)
    return image


def make(url, out, *, width=88.0, height=56.0,
         base_thickness=1.2, relief=0.6):
    """Write aligned STLs, mesh-render.png and verified geometry.json.

    QR uses error correction M and a four-module blank quiet zone. Dense
    payloads are refused below 0.65 mm/module. Print face-up, no rescaling.
    Dimensions may vary within 80..90 x 52..60 mm; thicknesses are explicit.
    Returns the verification report. URL is encoded verbatim (no network use).
    """
    out = Path(out)
    if not isinstance(url, str) or not url or not url.startswith(('https://', 'http://')):
        raise ValueError('Supply a nonempty http(s) URL; it is encoded verbatim.')
    values = (width, height, base_thickness, relief)
    if not all(np.isfinite(v) for v in values):
        raise ValueError('Dimensions must be finite.')
    if not (80 <= width <= 90 and 52 <= height <= 60):
        raise ValueError('Card must be 80..90 by 52..60 mm.')
    if not (0.8 <= base_thickness <= 3 and 0.4 <= relief <= 1.2):
        raise ValueError('Base thickness 0.8..3; relief 0.4..1.2 mm.')
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M,
                       box_size=1, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    side = min(height-8, width*0.52)
    pitch = side/size
    if pitch < 0.65:
        raise ValueError(f'Payload too dense: {pitch:.4f} mm/module < 0.65 mm.')
    x0, y0 = 3.0, (height-side)/2
    dark = []
    for row, bits in enumerate(matrix):
        for col, length in runs(bits):
            # 0.04 mm seams prevent diagonal/edge-only nonmanifold joins.
            # All islands are fully supported by the common white substrate.
            dark.append(box(x0+col*pitch+0.02, y0+(size-row-1)*pitch+0.02,
                            base_thickness, length*pitch-0.04, pitch-0.04, relief))
    accent = []
    text_pitch = 0.75
    text_x = width*0.58
    for text, bottom in [('SCAN', height*0.56), ('ME', height*0.35)]:
        for letter_index, letter in enumerate(text):
            for row, bits in enumerate(FONT[letter]):
                for col, length in runs([b == '1' for b in bits]):
                    accent.append(box(text_x+(letter_index*6+col)*text_pitch+0.02,
                                      bottom+(6-row)*text_pitch+0.02, base_thickness,
                                      length*text_pitch-0.04, text_pitch-0.04, relief))
    # An underline gives the scan prompt its own clean, printable visual anchor.
    accent.append(box(text_x, height*0.27, base_thickness, 17.25, 0.9, relief))
    source = {'base': box(0, 0, 0, width, height, base_thickness),
              'dark': trimesh.util.concatenate(dark),
              'accent': trimesh.util.concatenate(accent)}
    out.mkdir(parents=True, exist_ok=True)
    meshes, report = {}, {}
    for name, mesh in source.items():
        path = out / f'{name}.stl'
        mesh.export(path)
        loaded = trimesh.load_mesh(path, process=True)
        assert isinstance(loaded, trimesh.Trimesh)
        assert loaded.is_watertight and loaded.is_winding_consistent
        assert loaded.volume > 0
        assert np.all(loaded.bounds[0] >= -1e-5)
        assert np.all(loaded.bounds[1] <= [width+1e-5, height+1e-5,
                                           base_thickness+relief+1e-5])
        assert np.allclose(loaded.bounds, mesh.bounds, atol=1e-5, rtol=0)
        meshes[name] = loaded
        report[name] = {'bounds_mm': loaded.bounds.tolist(),
                        'volume_mm3': float(loaded.volume),
                        'watertight': bool(loaded.is_watertight),
                        'winding_consistent': bool(loaded.is_winding_consistent)}
    image = render_meshes(meshes, width, height, out/'mesh-render.png')
    raster = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    decoded, points, _ = cv2.QRCodeDetector().detectAndDecode(raster)
    if decoded != url:
        raise RuntimeError(f'Actual mesh render failed QR decode: {decoded!r}')
    report.update({'units': 'mm', 'encoded_url': url, 'decoded_from_mesh': decoded,
                   'qr_modules_including_quiet_zone': size,
                   'qr_module_pitch_mm': pitch, 'quiet_zone_modules': 4,
                   'assembly_bounds_mm': [[0, 0, 0],
                                          [width, height, base_thickness+relief]],
                   'materials': {'base': 'white', 'dark': 'black',
                                 'accent': 'Scan prompt colour'},
                   'validation': 'Reloaded STL topology/bounds and orthographic mesh QR decode; not sliced or physically printed.'})
    (out/'geometry.json').write_text(json.dumps(report, indent=2)+'\n')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url')
    parser.add_argument('--out', type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    print(json.dumps(make(args.url, args.out), indent=2))