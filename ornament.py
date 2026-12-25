"""Tree ornament revisions from the pinned First Snow branches and alphabet."""
import json
import re
import subprocess
import unicodedata

import numpy as np
from manifold3d import CrossSection as Section
from PIL import Image, ImageDraw
import trimesh

from plate import RECIPE, PIN, digest, require, solid


def preview(mesh, path):
    # Orthographic front view from reloaded triangles. Colors show a layer swap.
    image = Image.new('RGB', (1800, 1800), '#44645b')
    draw = ImageDraw.Draw(image)
    scale = 1640 / max(mesh.extents[:2])
    for z, color in ((2, '#ffefcf'), (2.6, '#bc3225')):
        for tri in mesh.triangles[np.isclose(mesh.triangles[:, :, 2], z).all(axis=1)]:
            points = (tri[:, :2] - mesh.bounds.mean(axis=0)[:2]) * [scale, -scale] + 900
            draw.polygon(list(map(tuple, points)), fill=color)
    image.resize((900, 900), Image.Resampling.LANCZOS).save(path)


def build(name, initial, bold, fresh):
    name = unicodedata.normalize('NFC', name.strip())
    require(re.fullmatch(r"[\w][\w '’-]{0,19}", name) and len(name.encode()) <= 40, 'Short seed required')
    if initial is not None:
        require(re.fullmatch('[a-zA-Z]', initial), 'One Latin initial required')
        initial = initial.upper()
    source = RECIPE / 'assets/FirstSnow.html'
    require(digest(source.read_bytes()) == PIN, 'Generator asset changed')
    data = json.loads(subprocess.run(['node', RECIPE / 'geometry.cjs', source, name,
                                      'ornament', initial or ''], capture_output=True,
                                     check=True, timeout=30).stdout)
    outline = Section(data['loops'])
    if bold:
        outline = outline.offset(0.4, quality=32)
    circle = lambda r: Section.circle(r, 128)
    eye = circle(data['hole']).translate((0, data['cy']))
    outline = outline - eye
    if initial:
        outline = outline + circle(13)
    model = outline.extrude(2)
    if initial:
        # Font outlines wind clockwise; reverse counters as well.
        glyph = Section([loop[::-1] for loop in data['glyph']])
        x, y, u, v = glyph.bounds()
        glyph = glyph.translate((-(x+u)/2, -(y+v)/2)).scale(14/max(u-x, v-y))
        require(glyph.area() > 0 and (glyph - circle(10.5)).is_empty(), 'Initial outside rim')
        ink = glyph + (circle(12) - circle(11))
        model = model + ink.extrude(0.8).translate((0, 0, 1.8))
    raw = model.to_mesh()
    mesh = trimesh.Trimesh(raw.vert_properties[:, :3], raw.tri_verts)
    solid(mesh)
    folder = fresh()
    path = folder / 'ornament.stl'
    mesh.export(path)
    check = trimesh.load_mesh(path)
    solid(check)
    preview(check, folder / 'front.png')
    return dict(name=name, initial=initial, bold=bold, pattern=data['id'], files=[str(path)],
                sha256=digest(path.read_bytes()), preview=str(folder / 'front.png'),
                dimensions_mm=check.extents.tolist(), relief_start_mm=2 if initial else None,
                printer_contact=False, print_authorized=False)
