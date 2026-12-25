"""Offline, independent, bed-coordinate solids. No slicer or printer access."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import unicodedata
from typing import Annotated, Literal
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

RECIPE = Path(__file__).resolve().parent / 'recipes/first_snow'
PIN = '7c14dbf91bf80433ad513e8cb86adc2d0f3ef9a74cdb1cc115605a3561341a32'
LOW = (20.5, 21., 0.)
HIGH = (250.5, 251., 265.)
GAP = 3.
Id = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,23}$')]
Slot = Annotated[int, Field(ge=1, le=4)]
Digest = Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
Seed = Annotated[str, Field(min_length=1, max_length=20)]
XY = Annotated[list[float], Field(min_length=2, max_length=2)]


def require(ok, message):
    if not ok:
        raise ValueError(message)


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Part(Strict):
    id: Id
    slot: Slot
    center_mm: XY | None = None


class Model(Part):
    file: str


class Pair(Part):
    seed: Seed
    confirmed_seed: Seed
    right_slot: Slot | None = None

    @model_validator(mode='after')
    def exact(self):
        require(self.seed == self.confirmed_seed == unicodedata.normalize('NFC', self.seed.strip())
                and self.seed[0].isalnum() and all(c.isalnum() or c in " '’-" for c in self.seed)
                and len(self.seed.encode()) <= 40, 'Confirm exact NFC spelling')
        return self


class Snow(Strict):
    pair_id: Id
    side: Literal['left', 'right']
    seed: Seed
    confirmed_seed: Seed
    design_id: str
    song: str


class Body(Strict):
    id: Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,29}$')]
    slot: Slot
    assemble_index: Annotated[int, Field(ge=1, le=32)]
    file: str
    sha256: Digest
    bounds_mm: list[list[float]]
    source_sha256: Digest
    snow: Snow | None


class Plate(Strict):
    schema_id: Literal['snappy-plate-v1'] = 'snappy-plate-v1'
    bodies: Annotated[list[Body], Field(min_length=1, max_length=32)]
    parent_sha256: Digest | None = None


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def song(seed, base):
    url = urlsplit(base)
    require(url.scheme == 'https' and url.hostname and url.username is None and base.isascii()
            and len(base) <= 512 and all(32 < ord(c) < 127 and c not in '?#\\' for c in base),
            'Expected plain HTTPS player URL')
    return base + '#' + urlencode(dict(n=seed, m='pair', t='1.6'))


def solid(mesh):
    import numpy as np
    require(mesh.is_volume and np.isfinite(mesh.volume) and mesh.body_count == 1
            and (mesh.area_faces > 0).all() and mesh.unique_faces().all()
            and len(mesh.split(only_watertight=False, repair=False)) == 1,
            'Expected one closed, consistently wound, positive-volume solid')


def earrings(pair):
    from fab_geometry import decode_mesh
    source = RECIPE / 'assets/FirstSnow.html'
    require(digest(source.read_bytes()) == PIN, 'Generator asset changed')
    result = subprocess.run(['node', RECIPE / 'geometry.cjs', source, pair.seed],
                            capture_output=True, check=True, timeout=30)
    item = json.loads(result.stdout)
    require(item['key'] == pair.seed, 'Generator substituted a different seed')
    raw = base64.b64decode(item['stl'], validate=True)
    mesh = decode_mesh(raw, 'stl')
    halves = sorted(mesh.split(only_watertight=False, repair=False), key=lambda m: m.bounds[0, 0])
    require(len(halves) == 2 and all(abs(m.extents[2] - 1.6) < .0001 for m in halves), 'Invalid pair')
    link = song(pair.seed, os.getenv('SNAPPY_MELODY_URL', 'https://aaron.kasnet.us/snow'))
    for side, m in zip(('left', 'right'), halves):
        info = Snow(pair_id=pair.id, side=side, seed=pair.seed, confirmed_seed=pair.confirmed_seed,
                    design_id=item['id'], song=link)
        slot = pair.slot if side == 'left' else pair.right_slot or pair.slot
        yield pair.id + '-' + side, slot, digest(raw), info, m


def layout(groups, manual):
    """Center shelves of variable-width groups; never rearrange within a pair."""
    import numpy as np
    rows = [[]]
    width = 0
    for part, pieces in groups:
        bounds = np.array([p[-1].bounds for p in pieces])
        lo, hi = bounds[:, 0].min(axis=0), bounds[:, 1].max(axis=0)
        w, h, _ = hi - lo
        if not manual and width + w > HIGH[0] - LOW[0] and rows[-1]:
            rows.append([])
            width = 0
        rows[-1].append((part, pieces, lo, w, h))
        width += w + GAP
    heights = [max(entry[-1] for entry in row) for row in rows]
    y = 136 + (sum(heights) + GAP * (len(rows)-1)) / 2
    for row, height in zip(rows, heights):
        x = 135.5 - (sum(entry[-2] for entry in row) + GAP * (len(row)-1)) / 2
        for part, pieces, lo, w, h in row:
            cx, cy = part.center_mm or (x+w/2, y-height/2)
            for piece in pieces:
                piece[-1].apply_translation([cx-w/2, cy-h/2, 0] - lo)
                yield piece
            x += w + GAP
        y -= height + GAP


def validate(body, mesh, previous):
    import numpy as np
    solid(mesh)
    lo, hi = mesh.bounds
    require(body.bounds_mm == mesh.bounds.tolist() and lo[2] == 0 and (lo >= LOW).all()
            and (hi <= HIGH).all(), 'Invalid bed bounds')
    for other, old in previous:
        require(body.id != other.id and body.assemble_index != other.assemble_index, 'Duplicate instance')
        separation = np.maximum(lo - old.bounds[1], old.bounds[0] - hi)
        require(max(separation[:2]) >= GAP - .0001, 'Overlapping or too-close bounds')
    if body.snow:
        s = body.snow
        Pair(id=s.pair_id, seed=s.seed, confirmed_seed=s.confirmed_seed, slot=body.slot)
        require(body.id == s.pair_id + '-' + s.side and abs(hi[2]-1.6) < .0001
                and s.song == song(s.seed, s.song.partition('#')[0]), 'Bad pair metadata')


def render(entries, path):
    from PIL import Image, ImageDraw, ImageFont
    colors = ['#a7ddff', '#ffbd91', '#a0ebc9', '#dac0ff']
    image = Image.new('RGB', (1640, max(980, 100+64*len(entries))), '#101c30')
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=20)
    small = ImageFont.load_default(size=16)
    draw.rectangle((30, 30, 950, 950), outline='#54677e', width=2)
    draw.text((980, 30), 'TOP VIEW    /    BED COORDINATES (mm)', font=font, fill='white')
    for i, (body, mesh) in enumerate(entries):
        color = colors[body.slot-1]
        xy = ((mesh.vertices[:, :2] - LOW[:2]) * [4, -4] + [30, 950]).round().astype(int)
        for tri in xy[mesh.faces[mesh.face_normals[:, 2] > 0]]:
            draw.polygon(tri.flatten().tolist(), fill=color)
        x, y = (xy.min(axis=0) + xy.max(axis=0)) / 2
        draw.text((x, y), str(body.assemble_index), anchor='mm', fill='white', font=small,
                  stroke_width=2, stroke_fill='#101c30')
        top = 78 + i*64
        draw.text((980, top), f'{body.assemble_index}   {body.id}   /   slot {body.slot}', font=font, fill=color)
        cx, cy = mesh.bounds.mean(axis=0)[:2]
        label = f'X {cx:.2f}   Y {cy:.2f}'
        if body.snow:
            seed = body.snow.seed
            label += '     ' + seed
            # Portable fallback for characters not present in Pillow's bundled font.
            if not seed.isascii():
                draw.text((980, top+43), ascii(seed), font=ImageFont.load_default(size=10), fill=color)
        draw.text((980, top+23), label, font=small, fill='white')
    image.save(path)


def finish(folder, entries, parent=None):
    plate = Plate(bodies=[b for b, _ in entries], parent_sha256=parent)
    preview = folder / 'Plate.png'
    render(entries, preview)
    manifest = folder / 'Plate.json'
    raw = plate.model_dump_json(indent=2).encode()
    manifest.write_bytes(raw)
    return dict(manifest=str(manifest), sha256=digest(raw), preview=str(preview),
                plate=plate.model_dump(), printer_contact=False, print_authorized=False)


def compose_plate(items: Annotated[list[Model | Pair], Field(min_length=1, max_length=32)]) -> dict:
    """Place workspace STL items or First Snow pairs (seed and exact confirmed_seed). No printing."""
    from fabrication import asset, fresh
    from fab_geometry import decode_mesh
    manual = items[0].center_mm is not None
    require(all((item.center_mm is not None) == manual for item in items), 'Specify all centers or none')
    require(len({item.id for item in items}) == len(items) and len(items)+sum(isinstance(i, Pair) for i in items) <= 32,
            'Duplicate IDs or too many bodies')
    groups = []
    faces = 0
    for item in items:
        if isinstance(item, Model):
            path = asset(item.file, '.stl')
            raw = path.read_bytes()
            pieces = [(item.id, item.slot, digest(raw), None, decode_mesh(raw, 'stl'))]
        else:
            pieces = list(earrings(item))
        for *_, mesh in pieces:
            faces += len(mesh.faces)
            require(faces <= 500000, 'Too many triangles')
            solid(mesh)
        groups.append((item, pieces))
    entries = []
    files = {}
    for index, (key, slot, source, snow, mesh) in enumerate(layout(groups, manual), 1):
        filename = 'body-' + key + '.stl'
        raw = mesh.export(file_type='stl')
        placed = decode_mesh(raw, 'stl')
        body = Body(id=key, slot=slot, assemble_index=index, file=filename, source_sha256=source,
                    sha256=digest(raw), bounds_mm=placed.bounds.tolist(), snow=snow)
        validate(body, placed, entries)
        entries.append((body, placed))
        files[filename] = raw
    folder = fresh()
    for filename, raw in files.items():
        target = folder / filename
        target.write_bytes(raw)
        require(target.read_bytes() == raw, 'Export changed')
    return finish(folder, entries)


def read_plate(manifest, sha256):
    """Validate a host-pinned receipt and return (Body, exact STL bytes) per instance."""
    from fabrication import asset
    from fab_geometry import decode_mesh
    from project_3mf import json_object
    path = asset(manifest, '.json')
    require(path.stat().st_size <= 131072, 'Oversized manifest')
    raw = path.read_bytes()
    require(digest(raw) == sha256, 'Manifest changed')
    data = json_object(raw)
    require(data.get('schema_id') == 'snappy-plate-v1', 'Unknown schema')
    entries, result = [], []
    total = 0
    for body in Plate.model_validate(data).bodies:
        require(body.file == 'body-' + body.id + '.stl', 'Unexpected filename')
        source = path.parent / body.file
        require(asset(source, '.stl') == source, 'Indirect mesh path')
        raw = source.read_bytes()
        total += len(raw)
        require(total <= 25003000 and digest(raw) == body.sha256, 'Invalid STL bytes')
        mesh = decode_mesh(raw, 'stl')
        validate(body, mesh, entries)
        entries.append((body, mesh))
        result.append((body, raw))
    return result


def reprint_piece(manifest: str, sha256: Digest, body_id: str, slot: Slot | None = None) -> dict:
    """Copy one verified body unchanged into a new plate, optionally changing its slot. Never prints."""
    from fabrication import fresh
    from fab_geometry import _load
    for body, raw in read_plate(manifest, sha256):
        if body.id == body_id:
            folder = fresh()
            target = folder / body.file
            target.write_bytes(raw)
            require(target.read_bytes() == raw, 'Replacement changed')
            if slot is not None:
                body.slot = slot
            return finish(folder, [(body, _load(target))], sha256)
    raise ValueError('Unknown body ID')
