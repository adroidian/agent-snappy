"""Rebuild one plate from numeric geometry and reviewed filament IDs only."""
import hashlib
from io import BytesIO
from itertools import groupby
import json
import re
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import numpy as np

from assembly import CORE
from project_3mf import inspect, inventory, require

TYPES = '''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
<Default Extension="config" ContentType="application/octet-stream"/></Types>'''
RELS = '''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="r1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" Target="/3D/3dmodel.model"/></Relationships>'''


def meta(parent, key, value):
    SubElement(parent, 'metadata', key=key, value=str(value))


def package(parts, mapping):
    # Numeric vertices are already in build space. Group the volumes of each
    # instance under one parent so raised parts never get dropped individually.
    model = BytesIO()
    write = model.write
    write(f'<model xmlns="{CORE}" unit="millimeter" xml:lang="en-US"><resources>'.encode())
    build = Element('build')
    settings = Element('config')
    plate = Element('plate')
    meta(plate, 'plater_id', 1)
    ident = 0
    for _, group in groupby(parts, key=lambda p: p[1]):
        components = Element('components')
        obj = SubElement(settings, 'object')
        for _, _, source, vertices, faces in group:
            require(vertices.min() >= -1e-5 and vertices.max() <= 270.00001)
            ident += 1
            pid = str(ident)
            SubElement(components, 'component', objectid=pid)
            slot = mapping[source]['slot']
            if not len(obj):
                meta(obj, 'extruder', slot)
            part = SubElement(obj, 'part', id=pid, subtype='normal_part')
            meta(part, 'extruder', slot)
            write(f'<object id="{pid}" type="model"><mesh><vertices>'.encode())
            for x, y, z in vertices.tolist():
                write(f'<vertex x="{x}" y="{y}" z="{z}"/>'.encode())
            write(b'</vertices><triangles>')
            for a, b, c in faces.tolist():
                write(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>'.encode())
            write(b'</triangles></mesh></object>')
        ident += 1
        oid = str(ident)
        obj.set('id', oid)
        write(f'<object id="{oid}" type="model">'.encode())
        write(tostring(components))
        write(b'</object>')
        SubElement(build, 'item', objectid=oid, printable='1', auto_drop='0')
        instance = SubElement(plate, 'model_instance')
        meta(instance, 'object_id', oid)
        meta(instance, 'instance_id', 0)
    settings.append(plate)
    write(b'</resources>')
    write(tostring(build))
    write(b'</model>')
    project = dict(printer_settings_id='Snapmaker U1 (0.4 nozzle)',
                   filament_colour=[m['color'] for m in mapping.values()],
                   filament_type=[m['material'] for m in mapping.values()])
    buf = BytesIO()
    with ZipFile(buf, 'w') as z:
        for name, data in [('[Content_Types].xml', TYPES), ('_rels/.rels', RELS),
                           ('3D/3dmodel.model', model.getvalue()),
                           ('Metadata/model_settings.config', tostring(settings)),
                           ('Metadata/project_settings.config', json.dumps(project))]:
            z.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return buf.getvalue()


def placement_review(instances):
    # Screen whole groups, not registered volumes within the same group.
    boxes = []
    flags = set()
    for item in instances:
        bounds = np.array([part['bounds_mm'] for part in item['parts']])
        lo, hi = bounds[:, 0].min(0), bounds[:, 1].max(0)
        if lo[0] < 0.5 or lo[1] < 1:
            flags.add('outside_stock_u1_xy')
        if lo[2] > 1e-5:
            flags.add('floating_instance')
        for left, right in boxes:
            if np.all(lo[:2] <= right) and np.all(hi[:2] >= left):
                flags.add('instance_xy_boxes_touch_or_overlap')
                break
        boxes.append((lo[:2], hi[:2]))
    return sorted(flags)


def convert(path, fresh, slots, plate):
    parts = []
    original = inspect(path, strict=True, parts=parts)
    plates = {p[0] for p in parts}
    if plate is None:
        require(len(plates) == 1)
        plate = next(iter(plates))
    require(plate in plates)
    selected = [p for p in parts if p[0] == plate]
    require(1 <= len(slots) <= 4)
    palette = {m['filament']: m for m in original['mapping_proposal']}
    mapping = {}
    for slot, entry in enumerate(slots, 1):
        source = entry.source
        require(source in palette and source not in mapping)
        row = palette[source]
        color = row['color'] or entry.color
        material = row['material'] or entry.material
        require(color and re.fullmatch('#[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?', color)
                and material in ('PLA', 'PETG', 'ABS', 'ASA', 'TPU', 'PA', 'PC', 'PVA')
                and entry.color in (None, color) and entry.material in (None, material))
        mapping[source] = dict(source=source, slot=slot, gcode_tool=slot-1, color=color, material=material)
    require(mapping.keys() == {p[2] for p in selected})
    data = package(selected, mapping)
    reload_parts = []
    check = inventory(data, strict=True, parts=reload_parts)
    require(len(check['mapping_proposal']) == len(mapping))
    for actual, expected in zip(check['mapping_proposal'], mapping.values(), strict=True):
        require(actual['color'] == expected['color'] and actual['material'] == expected['material']
                and actual['filament'] == expected['slot'])
    indices = list(dict.fromkeys(p[1] for p in selected))
    for before, after in zip(selected, reload_parts, strict=True):
        require(after[:3] == (1, indices.index(before[1]), mapping[before[2]]['slot'])
                and np.array_equal(before[3], after[3]) and np.array_equal(before[4], after[4]))
    dest = fresh() / 'U1.3mf'
    with dest.open('xb') as stream:
        stream.write(data)
    require(dest.read_bytes() == data)
    return dict(stage='converted_offline', output=str(dest), sha256=hashlib.sha256(data).hexdigest(),
                source_sha256=original['sha256'], source_plate=plate, source_build_indices=indices,
                slots=list(mapping.values()), instances=check['instances'], triangles=check['triangles'],
                printer_contact=False, print_authorized=False, requires_review=True,
                placement_flags=placement_review(check['instances']),
                scope='Assembly only. Resolve placement flags before slicing. Native auto-arrange can move or '
                      'rotate groups. Verify emitted paths, tower clearance, trusted presets and actual spools.')
