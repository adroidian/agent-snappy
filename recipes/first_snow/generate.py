#!/usr/bin/env python3
"""Offline First Snow fabrication recipe. No printer or network integration."""
from __future__ import annotations
import argparse, os
import base64
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import unicodedata
import urllib.parse

import numpy as np
from PIL import Image, ImageDraw
import trimesh
from card_geometry import make

HERE = Path(__file__).resolve().parent
SOURCE = HERE / 'assets' / 'FirstSnow.html'
SOURCE_SHA256 = '7c14dbf91bf80433ad513e8cb86adc2d0f3ef9a74cdb1cc115605a3561341a32'
STEMS = ('base', 'dark', 'accent', 'earrings')
COLORS = ('#fffefa', '#122236', '#bd5226', '#fffefa')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalize(name):
    name = unicodedata.normalize('NFC', name.strip())
    if not (0 < len(name) <= 20 and name.isprintable() and len(name.encode()) <= 40):
        raise ValueError('Name must be printable, 1..20 characters and at most 40 UTF-8 bytes.')
    return name


def render(parts, destination):
    """Top projection of the reloaded export triangles, in shared coordinates."""
    image = Image.new('RGB', (1350, 1560), '#dae4e6')
    draw = ImageDraw.Draw(image)
    faces = []
    for mesh, color in zip(parts, COLORS):
        x, y, z = mesh.vertices.T
        xy = np.column_stack((x*11+175, 1430-y*11)).round().astype(int)
        for face in mesh.faces:
            co = xy[face]
            a, b = co[1]-co[0], co[2]-co[0]
            if a[0]*b[1]-a[1]*b[0] < 0:
                faces.append((float(z[face].mean()), co.flatten().tolist(), color))
    for _, poly, color in sorted(faces, key=lambda f: f[0]):
        draw.polygon(poly, fill=color)
    image.save(destination)


def build(name, out):
    name = normalize(name)
    out = Path(out).resolve()
    if out.exists():
        raise ValueError('Output must be a NEW directory; nothing will be overwritten.')
    if sha(SOURCE) != SOURCE_SHA256:
        raise ValueError('Bundled generator integrity check failed.')
    if not shutil.which('node'):
        raise ValueError('Node.js 22+ is required on PATH; no browser is needed.')
    base_url = os.environ.get('SNAPPY_MELODY_URL', 'https://aaron.kasnet.us/snow')
    parsed = urllib.parse.urlsplit(base_url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or '?' in base_url or '#' in base_url or not base_url.isascii()
            or any(c.isspace() or ord(c)<32 or c==chr(92) for c in base_url)):
        raise ValueError('Expected plain HTTPS player URL without credentials, query or fragment')
    fragment = urllib.parse.urlencode(dict(n=name, m='pair', t='1.6'))
    song = base_url + '#' + fragment
    out.mkdir(parents=True, exist_ok=False)
    try:
        result = subprocess.run(
            ['node', str(HERE/'geometry.cjs'), str(SOURCE), name],
            capture_output=True, text=True, check=True, timeout=30)
        item = json.loads(result.stdout)
        encoded = item['stl']
        pair = trimesh.load(io.BytesIO(base64.b64decode(encoded)), file_type='stl')
        if not (pair.is_volume and pair.body_count == 2 and np.isclose(pair.extents[2], 1.6)):
            raise ValueError('Pair failed mesh validation.')
        # Exactly the parent's shared registration: card at origin, pair above.
        pair.apply_translation(-pair.bounds[0]+[45-pair.extents[0]/2, 69, 0])
        pair.export(out/'earrings.stl')
        geometry = make(song, out)
        parts = [trimesh.load_mesh(out/(stem+'.stl')) for stem in STEMS]
        for mesh in parts:
            if not (mesh.is_volume and mesh.is_winding_consistent and
                    mesh.bounds[0].min() >= -.001 and mesh.bounds[1,1] < 120):
                raise ValueError('Export failed topology/bounds validation.')
        if parts[-1].body_count != 2 or max(m.bounds[1,1] for m in parts[:3]) >= 64:
            raise ValueError('Export failed plate spacing validation.')
        render(parts, out/'Plate.png')
        shutil.copyfile(SOURCE, out/'Melody.html')
        (out/'Play-melody.html').write_text(
            '<!doctype html><meta charset="utf-8"><title>First Snow melody</title>'
            '<p><a href="Melody.html#'+fragment.replace('&', '&amp;')+'">Open your snowflake, then tap Play the melody</a></p>\n',
            encoding='utf-8')
        (out/'Melody.url').write_text('[InternetShortcut]\nURL='+song+'\n', encoding='utf-8')
        (out/'Melody-link.txt').write_text('Offline: Melody.html#'+fragment+'\nOnline (optional): '+song+'\n', encoding='utf-8')
        job = dict(schema='first-snow-offline/v1', name=name, design=item['id'],
                   geometry_seed=item['key'], finish='Snow', song=song,
                   offline_melody='Melody.html#'+fragment, eye_mm=2*item['hole'],
                   source=SOURCE_SHA256, units='mm',
                   registration='All STLs share one frame. Import together without auto-centering individual parts.',
                   materials=dict(zip(STEMS, ('white', 'dark navy or black', 'copper red', 'white'))),
                   sizes_mm=[p.extents.round(3).tolist() for p in parts],
                   bounds_mm={s:m.bounds.tolist() for s,m in zip(STEMS,parts)},
                   parts={s+'.stl':sha(out/(s+'.stl')) for s in STEMS},
                   validation=dict(watertight=True, consistent_winding=True, positive_volume=True,
                                   earring_bodies=2, qr_decoded_from_mesh=geometry['decoded_from_mesh'],
                                   offline_runtime="Node VM without network APIs; local files only",
                                   sliced=False, physically_printed=False))
        (out/'Job.json').write_text(json.dumps(job, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
        return job
    except Exception:
        # Leave evidence for diagnosis; never claim a partial directory is complete.
        (out/'FAILED.txt').write_text('Generation failed. Remove this directory or choose a new output before retrying.\n')
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', required=True)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    try:
        job = build(args.name, args.out)
    except (ValueError, OSError) as error:
        parser.exit(2, str(error)+'\n')
    print(json.dumps(dict(design=job['design'], parts=job['parts'], validation=job['validation']), indent=2))


if __name__ == '__main__':
    main()