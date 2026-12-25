"""Bounded inventory of 3MF resources, not a project importer or a slicer."""
import hashlib
import io
import json

import re
import stat
import struct
from xml.etree.ElementTree import Element, SubElement
from xml.parsers import expat
import zipfile
import zlib

MIB = 1024 ** 2
MAIN = '3d/3dmodel.model'
PROJECT = 'metadata/project_settings.config'
SETTINGS = 'metadata/model_settings.config'
SLICE = 'metadata/slice_info.config'


def require(ok):
    if not ok:
        raise ValueError('Invalid, unsupported or oversized 3MF')


def members(data, strict=False):
    # Bound the directory BEFORE ZipFile allocates one Python object per entry.
    end = data.rfind(b'PK\x05\x06', max(0, len(data) - 65557))
    require(end >= 0 and len(data) >= end + 22)
    disk, start, count, total, size, offset, comment = struct.unpack_from('<4H2IH', data, end+4)
    require(disk == start == 0 and 0 < count == total <= 512 and size <= 256*1024
            and offset + size == end and end + 22 + comment == len(data)
            and data[max(0, end-20):end-16] != b'PK\x06\x07')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        require(len(archive.infolist()) == total and archive.start_dir == offset)
        files = {}
        budget = 64*MIB
        for entry in archive.infolist():
            name = entry.orig_filename.casefold()
            kind = stat.S_IFMT(entry.external_attr >> 16)
            require(kind in (0, stat.S_IFREG, stat.S_IFDIR) and not entry.flag_bits & 1
                    and entry.compress_type in (0, 8) and len(name) <= 240 and name.isprintable()
                    and not any(c in name for c in '\\:%') and name not in files
                    and all(part not in ('', '.', '..') for part in name.removesuffix('/').split('/')))
            limit = 32*MIB if name.endswith('.model') else 8*MIB
            require(entry.file_size <= min(limit, budget, 250*entry.compress_size))
            budget -= entry.file_size
            files[name] = entry
        require(MAIN in files)
        for name, entry in files.items():
            # Validate local header, overlap, and CRC even for ignored attachments.
            with archive.open(entry) as stream:
                raw = stream.read(entry.file_size + 1)
            require(len(raw) == entry.file_size)
            if strict:
                from assembly import check_member
                check_member(name, raw)
            if name in (PROJECT, SETTINGS, SLICE):
                require(len(raw) <= MIB)
                yield name, raw
            elif name.startswith('3d/') and name.endswith('.model'):
                yield name, raw


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def json_object(raw):
    text = raw.decode('utf-8-sig')
    depth = 0
    quoted = escaped = False
    for c in text:
        if escaped:
            escaped = False
        elif quoted and c == '\\':
            escaped = True
        elif c == '"':
            quoted = not quoted
        elif not quoted and c in '[{':
            depth += 1
            require(depth <= 32)
        elif not quoted and c in ']}':
            depth -= 1
    config = json.loads(text, object_pairs_hook=unique, parse_constant=lambda _: require(False))
    require(isinstance(config, dict))
    return config


def palette(raw, strict=False):
    config = json_object(raw)
    if strict:
        require(config.keys() <= {'filament_colour', 'filament_type', 'printer_settings_id'})
        require(config.get('printer_settings_id', '') in ('', 'Snapmaker U1 (0.4 nozzle)'))
    colors = config.get('filament_colour', [])
    types = config.get('filament_type', [])
    require(all(isinstance(a, list) and len(a) <= 64 for a in (colors, types)))
    require(all(isinstance(c, str) and re.fullmatch('#[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?', c) for c in colors))
    require(all(isinstance(t, str) and t.isprintable() and len(t) <= 64 for t in types))
    return colors, types


def xml(raw, visitor=None):
    # Do not expand namespace URIs into every tag. Keep only structural nodes.
    parser = expat.ParserCreate('UTF-8')
    parser.StartDoctypeDeclHandler = lambda *_: require(False)
    parser.ProcessingInstructionHandler = lambda *_: require(False)
    skipped = Element('skipped')
    stack = [Element('document')]
    nodes = 0
    painted = False
    triangles = 0

    def start(tag, attrs):
        nonlocal nodes, painted, triangles
        require(len(stack) < 48 and len(attrs) <= 96 and len(tag) < 256)
        if visitor:
            visitor.start(stack, tag, attrs)
        tag = tag.split(':')[-1]
        if tag == 'triangle':
            triangles += 1
            painted |= bool(attrs.keys() - {'v1', 'v2', 'v3'})
        if tag in ('vertex', 'triangle'):
            stack.append(skipped)
            return
        nodes += 1
        require(nodes <= 12000 and stack[-1] is not skipped)
        stack.append(SubElement(stack[-1], tag, attrs))

    def characters(value):
        node = stack[-1]
        if visitor and visitor.strict and (node.tag != 'metadata' or 'key' in node.attrib):
            require(not value.strip())
        if node.tag == 'metadata' and len(node.text or '') < 256:
            node.text = (node.text or '') + value[:256]

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _: stack.pop()
    parser.CharacterDataHandler = characters
    parser.Parse(raw, True)
    return stack[0][0], painted, triangles, nodes


def metadata(node):
    return unique([(m.get('key'), m.get('value', '')) for m in node.findall('metadata') if m.get('key')])


def label(s):
    return ''.join(c for c in s[:128] if c.isprintable()) or None


def number(value):
    require(isinstance(value, str) and re.fullmatch('[1-9][0-9]{0,9}', value))
    return int(value)


def inventory(data, *, strict=False, parts=None):
    from assembly import Geometry, resolve
    geometry = Geometry(strict)
    colors, types = [], []
    settings = slices = Element('config')
    models = []
    remaining = 30000
    for name, raw in members(data, strict):
        if name == PROJECT:
            colors, types = palette(raw, strict)
            continue
        geometry.path = name
        root, paint, faces, nodes = xml(raw, geometry)
        remaining -= nodes
        require(remaining >= 0)
        if name in (SETTINGS, SLICE):
            require(root.tag == 'config')
            if name == SETTINGS:
                settings = root
            else:
                slices = root
        else:
            require(root.tag == 'model' and len(models) < 64)
            models.append((name, root, paint, faces))

    assignments = unique([(number(o.get('id')), o) for o in settings.findall('object')])
    used = set()

    def describe(node, fallback=''):
        meta = metadata(node)
        fid = meta.get('extruder')
        filament = None if fid in (None, '', '0', '-1') else number(fid)
        if filament:
            require(filament <= 64)
            used.add(filament)
        return dict(name=label(meta.get('name') or fallback), filament=filament)

    objects, build, licenses, swatches = [], [], [], []
    for path, model, paint, faces in models:
        ids = set()
        if path == MAIN:
            build = [number(i.get('objectid')) for i in model.findall('build/item')]
            licenses = [label(m.text or '') for m in model.findall('metadata')
                        if m.get('name', '').lower() in ('license', 'licenseterms')]
            require(build and len(build) <= 512 and len(licenses) <= 8)
        for item in model.iter():
            if item.tag in ('base', 'color'):
                require(len(swatches) < 256)
                swatches.append(label(item.get('displaycolor') or item.get('color', '')))
        for obj in model.findall('resources/object'):
            oid = number(obj.get('id'))
            require(oid not in ids and len(objects) < 256)
            ids.add(oid)
            cfg = assignments.get(oid, Element('object')) if path == MAIN else Element('object')
            descriptions = [dict(id=number(part.get('id')), **describe(part)) for part in cfg.findall('part')]
            components = [number(c.get('objectid')) for c in obj.findall('components/component')]
            require(len(descriptions) <= 128 and len(components) <= 256)
            objects.append(dict(resource=path, id=oid, parts=descriptions, component_ids=components,
                                **describe(cfg, obj.get('name', ''))))
        if path == MAIN:
            require(set(build) <= ids and assignments.keys() <= ids)
    require(objects and sum(m[3] for m in models) > 0)
    if strict:
        require(all(not values or max(used, default=0) <= len(values) for values in (colors, types)))
        require(not colors or not types or len(colors) == len(types))
    plates = []
    for plate in settings.findall('plate'):
        meta = metadata(plate)
        instances = [number(metadata(i).get('object_id')) for i in plate.findall('model_instance')]
        require(len(plates) < 64 and len(instances) <= 512)
        plates.append(dict(id=number(meta.get('plater_id')), name=label(meta.get('plater_name', '')),
                           object_ids=instances))
    times = [label(m.get('value', '')) for m in slices.findall('plate/metadata') if m.get('key') == 'prediction']
    require(len(times) <= 64)
    # Never merge colors or claim a spool is loaded. Preserve designer order.
    sources = sorted(used.union(range(1, max(len(colors), len(types))+1)))
    proposal = [dict(filament=i, color=colors[i-1] if i <= len(colors) else None,
                     material=types[i-1] if i <= len(types) else None,
                     slot=i if i <= 4 else None, gcode_tool=i-1 if i <= 4 else None) for i in sources]
    result = dict(sha256=hashlib.sha256(data).hexdigest(), stage='inspection_only',
                  printer_contact=False, print_authorized=False, requires_review=True,
                  objects=objects, build_object_ids=build, plates=plates, license_claims=licenses,
                  source_predictions=times, resource_colors=swatches, triangles=sum(m[3] for m in models),
                  paint_or_face_properties=any(m[2] for m in models), mapping_proposal=proposal,
                  scope='Untrusted metadata. Index suggestions only; verify colors, materials, parts and paint manually. No geometry or license clearance.')
    result['instances'] = resolve(models, geometry, settings, assignments, parts)
    require(len(json.dumps(result)) <= 128*1024)
    return result


def inspect(path, *, strict=False, parts=None):
    with path.open('rb') as stream:
        data = stream.read(50_000_001)
    require(len(data) <= 50_000_000)
    try:
        return inventory(data, strict=strict, parts=parts)
    except (zipfile.BadZipFile, expat.ExpatError, zlib.error, EOFError, RuntimeError,
            ValueError, LookupError, struct.error, RecursionError) as exc:
        raise ValueError('Invalid, unsupported or oversized 3MF') from exc
