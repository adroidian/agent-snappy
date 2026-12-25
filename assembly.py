"""Resolve 3MF row-vector transforms against the build, not the CAD assemble view."""
from array import array
from collections import Counter
import re

import numpy as np

from project_3mf import MAIN, SETTINGS, SLICE, PROJECT, metadata, number, require, unique, xml

CORE = 'http://schemas.microsoft.com/3dmanufacturing/core/2015/02'
PROD = 'http://schemas.microsoft.com/3dmanufacturing/production/2015/06'
UNITS = dict(micron=.001, millimeter=1., centimeter=10., inch=25.4, foot=304.8, meter=1000.)
LIMIT = 700_000  # vertices + triangles, both before and after instancing


def check_member(name, raw):
    if name in (SETTINGS, SLICE, PROJECT) or (name.endswith('/') and not raw):
        return
    if name in ('_rels/.rels', '3d/_rels/3dmodel.model.rels', '[content_types].xml'):
        root, _, _, _ = xml(raw)
        for node in root:
            if name.endswith('.rels'):
                target = node.get('Target', '')
                require(node.tag == 'Relationship' and node.get('TargetMode', 'Internal') == 'Internal'
                        and re.fullmatch(r'/?(?:3[Dd]/[^:\\%]+\.model|Metadata/[\w.-]+\.png)', target)
                        and '..' not in target)
                if name == '_rels/.rels' and target.endswith('.model'):
                    require(target.lstrip('/').casefold() == MAIN)
            else:
                require(node.tag in ('Default', 'Override'))
        return
    require((name.startswith('3d/') and name.endswith('.model')) or
            (re.fullmatch(r'metadata/[\w.-]+\.png', name) and raw.startswith(b'\x89PNG\r\n\x1a\n')))


# Unknown properties cannot silently become plain, printable triangles.
MODEL = {
    'model': ('document', 'xmlns xmlns:p xmlns:BambuStudio xml:lang unit requiredextensions'),
    'resources': ('model', ''), 'metadata': ('model', 'name preserve'),
    'object': ('resources', 'id type name p:UUID partnumber'),
    'mesh': ('object', ''), 'vertices': ('mesh', ''), 'triangles': ('mesh', ''),
    'vertex': ('vertices', 'x y z'), 'triangle': ('triangles', 'v1 v2 v3'),
    'components': ('object', ''), 'component': ('components', 'objectid transform p:path p:UUID'),
    'build': ('model', 'p:UUID'), 'item': ('build', 'objectid transform printable auto_drop p:UUID'),
}
CONFIG = {
    'config': ('document', ''), 'object': ('config', 'id'), 'part': ('object', 'id subtype'),
    'plate': ('config', ''), 'model_instance': ('plate', ''),
    'metadata': ('object part plate model_instance', 'key value'),
    'mesh_stat': ('part', 'edges_fixed degenerate_facets facets_removed facets_reversed backwards_edges'),
    'assemble': ('config', ''), 'assemble_item': ('assemble', 'object_id instance_id transform offset'),
    'header': ('config', ''), 'header_item': ('header', 'key value'),
}
KEYS = dict(object='name extruder', part='name extruder matrix source_object_id source_volume_id',
            plate='plater_id plater_name locked', model_instance='object_id instance_id identify_id')


def scalar(s):
    require(s is not None and len(s) <= 48 and re.fullmatch(r'[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?', s))
    x = float(s)
    require(abs(x) <= 1e9)
    return x


def transform(node):
    mat = np.eye(4)
    if 'transform' in node.attrib:
        fields = node.get('transform').split()
        require(len(fields) == 12)
        mat[:, :3] = np.array(list(map(scalar, fields))).reshape(4, 3)
        require(abs(np.linalg.det(mat[:3, :3])) > 1e-14)
    return mat


class Geometry:
    def __init__(self, strict):
        self.strict = strict
        self.path = ''
        self.meshes = {}
        self.remaining = LIMIT

    def start(self, stack, tag, attrs):
        parent = stack[-1].tag
        if self.strict:
            config = self.path in (SETTINGS, SLICE)
            if self.path == SLICE:
                require(tag in ('config', 'header', 'header_item'))
            if self.path == SETTINGS:
                require(tag not in ('header', 'header_item'))
            parents, allowed = (CONFIG if config else MODEL).get(tag, ('', ''))
            require(parent in parents.split() and attrs.keys() <= set(allowed.split()))
            if tag == 'model':
                require(attrs.get('xmlns') == CORE and attrs.get('xmlns:p', PROD) == PROD
                        and attrs.get('requiredextensions', '') in ('', 'p')
                        and ('requiredextensions' not in attrs or 'xmlns:p' in attrs))
            if tag == 'metadata' and not config:
                require(attrs.get('name') in ('Application', 'OrcaSlicer', 'BambuStudio:3mfVersion',
                        'Copyright', 'CreationDate', 'Description', 'Designer', 'DesignerCover',
                        'DesignerUserId', 'License', 'LicenseTerms', 'ModificationDate', 'Origin',
                        'Thumbnail_Middle', 'Thumbnail_Small', 'Title'))
            if tag == 'metadata' and config:
                require(attrs.get('key') in KEYS[parent].split() and 'value' in attrs)
            if tag == 'header_item':
                require(attrs.get('key') in ('X-BBL-Client-Type', 'X-BBL-Client-Version', 'OrcaSlicer-Version'))
            require(attrs.get('type', 'model') == 'model' and attrs.get('subtype', 'normal_part') == 'normal_part'
                    and attrs.get('printable', '1') in ('1', 'true'))
        if tag == 'mesh':
            require(parent == 'object' and stack[-1] not in self.meshes)
            self.meshes[stack[-1]] = (array('d'), array('i'))
        if tag not in ('vertex', 'triangle'):
            return
        self.remaining -= 1
        require(self.remaining >= 0 and len(stack) >= 3 and stack[-3] in self.meshes)
        vertices, faces = self.meshes[stack[-3]]
        if tag == 'vertex':
            require(parent == 'vertices')
            vertices.extend(scalar(attrs.get(k)) for k in 'xyz')
        else:
            require(parent == 'triangles')
            for k in ('v1', 'v2', 'v3'):
                v = attrs.get(k, '')
                require(re.fullmatch('[0-9]{1,8}', v))
                faces.append(int(v))


def plate_ids(settings, counts):
    plates, seen = {}, set()
    for plate in settings.findall('plate'):
        pid = number(metadata(plate).get('plater_id'))
        require(pid not in seen)
        seen.add(pid)
        for item in plate.findall('model_instance'):
            meta = metadata(item)
            oid = number(meta.get('object_id'))
            index = meta.get('instance_id', '0' if counts[oid] == 1 else '')
            require(re.fullmatch('[0-9]{1,6}', index) and int(index) < counts[oid])
            key = oid, int(index)
            require(key not in plates)
            plates[key] = pid
    require(not seen or len(plates) == sum(counts.values()))
    return plates


def filament(node, strict):
    value = metadata(node).get('extruder') if node is not None else None
    if not strict and value in ('', '0', '-1'):
        return None
    return number(value) if value is not None else None


def resolve(models, geometry, settings, assignments, parts):
    roots = dict((path, root) for path, root, _, _ in models)
    objects = {(path, number(o.get('id'))): o for path, root in roots.items()
               for o in root.findall('resources/object')}
    units = {p: UNITS.get(m.get('unit', 'millimeter')) for p, m in roots.items()}
    require(all(units.values()))
    for path, root in roots.items():
        require(len(root.findall('resources')) == 1 and len(root.findall('build')) <= 1)
        require(path == MAIN or not root.findall('build/item'))
    build = roots[MAIN].findall('build/item')
    counts = Counter(number(i.get('objectid')) for i in build)
    plates = plate_ids(settings, counts)
    if geometry.strict:
        require(assignments.keys() <= counts.keys())
    visits = 0
    budget = LIMIT
    seen = set()
    rows = []
    occurrences = Counter()

    def descend(key, mat, chain, leaves):
        nonlocal visits, budget
        visits += 1
        require(visits <= 4096 and len(chain) < 32 and key not in chain and key in objects)
        require(np.max(np.abs(mat)) <= 1e12)
        seen.add(key)
        path, oid = key
        obj = objects[key]
        require(len(obj.findall('mesh')) + len(obj.findall('components')) == 1)
        if obj in geometry.meshes:
            require(len(obj.findall('mesh/vertices')) == len(obj.findall('mesh/triangles')) == 1)
            v, f = geometry.meshes[obj]
            xyz = np.frombuffer(v, dtype=np.float64).reshape(-1, 3)
            faces = np.frombuffer(f, dtype=np.int32).reshape(-1, 3)
            budget -= len(xyz) + len(faces)
            require(budget >= 0 and len(faces) and faces.max() < len(xyz) and len(leaves) < 128)
            world = xyz @ mat[:3, :3] + mat[3, :3]
            require(np.max(np.abs(world)) <= 1e9)
            if np.linalg.det(mat[:3, :3]) < 0:
                faces = faces[:, ::-1]
            leaves.append((path, oid, world, faces))
            return
        children = obj.findall('components/component')
        require(children)
        for c in children:
            target = path
            if 'p:path' in c.attrib:
                require(roots[path].get('xmlns:p') == PROD and c.get('p:path').startswith('/'))
                target = c.get('p:path')[1:].casefold()
                require(target in roots and units[target] == units[path])
            require(not any(k.endswith(':path') and k != 'p:path' for k in c.attrib))
            descend((target, number(c.get('objectid'))), transform(c) @ mat, chain + (key,), leaves)

    for index, item in enumerate(build):
        oid = number(item.get('objectid'))
        instance = occurrences[oid]
        occurrences[oid] += 1
        plate = plates.get((oid, instance))
        leaves = []
        scale = units[MAIN]
        descend((MAIN, oid), transform(item) @ np.diag([scale, scale, scale, 1.]), (), leaves)
        cfg = assignments.get(oid)
        default = filament(cfg, geometry.strict)
        overrides = unique([(number(p.get('id')), p) for p in cfg.findall('part')]) if cfg is not None else {}
        ids = Counter(leaf[1] for leaf in leaves)
        require(all(ids[k] == 1 for k in overrides))
        bodies = []
        for resource, part, xyz, faces in leaves:
            source = filament(overrides.get(part), geometry.strict) or default
            if geometry.strict:
                require(source and source <= 64)
            if parts is not None:
                parts.append((plate, index, source, xyz, faces))
            bodies.append(dict(resource=resource, id=part, filament=source, triangles=len(faces),
                               bounds_mm=[xyz.min(0).tolist(), xyz.max(0).tolist()]))
        rows.append(dict(build_index=index, object_id=oid, instance_id=instance, plate_id=plate,
                         unit=roots[MAIN].get('unit', 'millimeter'), parts=bodies))
    if geometry.strict:
        require(seen == objects.keys())
    return rows
