"""Offline, one-based expected U1 centerlines; never printer observations."""
import io
import re
from itertools import combinations

from PIL import Image, ImageDraw


_MAX_BYTES = 64 * 1024 * 1024
_DEFAULT = ('#36C5FF', '#FF9854', '#95E279', '#DD89FF')
_WORD = re.compile(r'([XYZEFIJPR])([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))')
_IGNORE = set('''G4 M73 M104 M106 M107 M109 M140 M190 M204 M220 M400
SET_VELOCITY_LIMIT EXCLUDE_OBJECT_START EXCLUDE_OBJECT_END
TIMELAPSE_TAKE_FRAME DEFECT_DETECTION_DETECT TIMELAPSE_STOP PRINT_END'''.split())
_SETUP = set('''EXCLUDE_OBJECT_DEFINE PRINT_START DEFECT_DETECTION_START TIMELAPSE_START
SET_PURIFIER_MODE DEFECT_DETECT_NOODLE_FIRST DEFECT_DETECTION_DETECT_BED
SM_PRINT_CHECK_SWITCH_EXTRUDER SM_PRINT_EXTRUDER_PREHEAT SM_PRINT_AUTO_FEED
SM_PRINT_FLOW_CALIBRATE MOVE_TO_DISCARD_FILAMENT_POSITION ROUGHLY_CLEAN_NOZZLE_WITH_DISCARD
ROUGHLY_CLEAN_NOZZLE MOVE_TO_XY_IDLE_POSITION_EXTRUDER DETECT_BED_PLATE
FINELY_CLEAN_NOZZLE_STAGE_1 FINELY_CLEAN_NOZZLE_STAGE_2 WAIT_CHAMBER_TEMP BED_MESH_CALIBRATE G28'''.split())


def _palette(data):
    # Orca may put filament_colour after the last move. Bound even comment lines.
    stream = io.BytesIO(data)
    colors = None
    for n in range(2_000_001):
        raw = stream.readline(65537)
        if not raw:
            return colors or {}
        if n == 2_000_000 or len(raw) > 65536 or b'\0' in raw or b'\r' in raw.removesuffix(b'\r\n'):
            raise ValueError('Invalid or oversized G-code record')
        match = re.fullmatch(rb';\s*filament_colou?r\s*=\s*(.*)', raw.strip(), re.I)
        if match:
            values = match[1].split(b';', 4)
            if len(values) > 4:
                raise ValueError('Expected U1 palette')
            parsed = {i: v.strip().decode('ascii').upper() for i, v in enumerate(values)
                      if re.fullmatch(rb'#[0-9a-fA-F]{6}', v.strip())}
            if colors is not None and parsed != colors:
                raise ValueError('Conflicting palettes')
            colors = parsed


def _camera(matrix):
    if (type(matrix) not in (list, tuple) or len(matrix) != 12 or
            any(type(v) not in (int, float) or not abs(v) <= 1e100 for v in matrix)):
        raise ValueError('Expected twelve finite projection coefficients')
    norm = max(map(abs, matrix))
    if not norm:
        raise ValueError('Empty projection')
    m = [v / norm for v in matrix]
    # At least one nonsingular 3-column minor; affine cameras are valid too.
    if not any(abs(m[i]*(m[j+4]*m[k+8]-m[k+4]*m[j+8])
                   - m[j]*(m[i+4]*m[k+8]-m[k+4]*m[i+8])
                   + m[k]*(m[i+4]*m[j+8]-m[j+4]*m[i+8])) > 1e-18
               for i, j, k in combinations(range(4), 3)):
        raise ValueError('Degenerate projection')

    def pixel(point):
        x, y, z = point
        u, v, w = (m[i]*x + m[i+1]*y + m[i+2]*z + m[i+3] for i in (0, 4, 8))
        if w <= 1e-10 or max(abs(u), abs(v)) > 16384*w:
            raise ValueError('Unsafe camera depth or projection extent')
        return round(u/w), round(v/w)
    return pixel


def _params(words, allowed):
    params = {}
    for word in words:
        match = _WORD.fullmatch(word)
        if not match or match[1] not in allowed or match[1] in params or len(word) > 24:
            raise ValueError('Unsupported motion parameters')
        value = float(match[2])
        if abs(value) > 1e9:
            raise ValueError('Motion parameter out of range')
        params[match[1]] = value
    return params


def _paths(data, target, *, on_object=None, on_heat=None):
    pos: tuple[float | None, ...] = (None, None, None)
    relative = False  # Klipper default for XYZ; E needs an explicit mode.
    relative_e = origin = None
    debt = [0.0] * 4
    tool = current = 0
    style = None
    base = 0
    for line in io.BytesIO(data):
        code, _, comment = line.partition(b';')
        if not code.strip():
            tag = comment.strip().upper()
            number = re.fullmatch(rb'LAYER:\s*([0-9]{1,6})', tag)
            if tag in (b'LAYER_CHANGE', b'CHANGE_LAYER') or number:
                if style is None:
                    style = tag if not number else b'numbered'
                    base = int(number[1]) if number else 0
                if (base > 1 or style != (b'numbered' if number else tag)
                        or (number and int(number[1]) != current + base)):
                    raise ValueError('Ambiguous layer sequence')
                if current == target:
                    break
                current += 1
            elif re.match(rb'(?:LAYER:|LAYER_CHANGE\b|CHANGE_LAYER\b)', tag):
                raise ValueError('Malformed layer marker')
            continue
        if not code.isascii() or len(code.strip()) > 8192:
            raise ValueError('Invalid command')
        cmd, *args = code.decode('ascii').upper().split()
        if on_object and cmd.startswith('EXCLUDE_OBJECT_'):
            on_object(cmd, args, current)
        if on_heat and cmd in ('M104', 'M109', 'M140', 'M190'):
            on_heat(cmd, args, tool)
        if cmd == 'SET_PRINT_STATS_INFO':
            for arg in args:
                if arg.startswith('CURRENT_LAYER') and arg != f'CURRENT_LAYER={current}':
                    raise ValueError('Conflicting layer counter')
            continue
        if cmd in _IGNORE:
            continue
        if not current and cmd in _SETUP:
            pos = (None, None, None)
            continue
        if cmd == 'SM_PRINT_PREEXTRUDE_FILAMENT' and args == [f'INDEX={tool}']:
            if current and relative_e is not True:
                raise ValueError('Uncertain extrusion state after purge')
            debt[tool] = 0.0
            origin = None
            pos = (None, None, None)
            continue
        if not args and cmd in ('G90', 'G91', 'M82', 'M83', 'G21', 'G17'):
            if cmd.startswith('M'):
                relative_e = cmd == 'M83'
            elif cmd in ('G90', 'G91'):
                relative = cmd == 'G91'
            continue
        if not args and cmd in ('T0', 'T1', 'T2', 'T3'):
            tool = int(cmd[1])
            continue
        if cmd == 'G92' and len(args) == 1:
            origin = _params(args, 'E')['E']
            continue
        if cmd not in ('G0', 'G1', 'G2', 'G3'):
            raise ValueError('Unsupported G-code state or command')
        # Non-extruding XY-plane hops only: the endpoint is enough for the next line.
        params = _params(args, 'XYZFIJPR' if cmd in ('G2', 'G3') else 'XYZEF')
        before = pos
        xyz = list(pos)
        for i, key in enumerate('XYZ'):
            if key in params:
                if not relative:
                    xyz[i] = params[key]
                elif (previous := xyz[i]) is not None:
                    xyz[i] = previous + params[key]
        pos = tuple(xyz)
        if 'E' not in params:
            continue
        e = params['E']
        if relative_e is None:
            if not current and e < 0 and not params.keys() & set('XYZ'):
                # Stock startup retract precedes M83; subsequent priming is outside layer 1.
                origin = None
                debt[tool] -= e
                continue
            raise ValueError('Missing extrusion mode')
        if relative_e:
            delta = e
            if origin is not None:
                origin += e
        else:
            if origin is None:
                raise ValueError('Missing absolute E origin')
            delta, origin = e - origin, e
        owed = debt[tool]
        debt[tool] = max(0.0, owed - delta)
        if not current or delta <= owed + 1e-9 or not ('X' in params or 'Y' in params):
            continue
        if any(v is None or not 0 <= v <= 270 for v in before + pos):
            raise ValueError('Missing or out-of-bed deposition coordinates')
        if before[:2] == pos[:2]:
            continue
        start = tuple(a + (b-a)*(owed/delta) for a, b in zip(before, pos)
                      if a is not None and b is not None)
        yield current, tool, start, pos
    if current != target:
        raise ValueError('Requested layer not found')


def render_reference(data: bytes, layer: int, projection=None, size=(960, 540)) -> tuple[Image.Image, dict]:
    """Return RGB expected paths and JSON metadata, or raise ValueError. See LAYER_REFERENCE.md."""
    if type(data) is not bytes or not 0 < len(data) <= _MAX_BYTES:
        raise ValueError('Expected bounded G-code bytes')
    if type(layer) is not int or not 1 <= layer <= 999999:
        raise ValueError('Expected a positive layer number')
    if (type(size) not in (tuple, list) or len(size) != 2 or
            any(type(d) is not int or not 16 <= d <= 4096 for d in size) or size[0]*size[1] > 8388608):
        raise ValueError('Invalid reference dimensions')
    w, h = size
    schematic = projection is None
    if schematic:
        scale = (min(w, h)-2)/270

        def pixel(point):
            x, y, _ = point
            return round((w-1)/2 + (x-135)*scale), round((h-1)/2 - (y-135)*scale)
    else:
        pixel = _camera(projection)
    palette = _palette(data)
    palette = {i: color for i, color in palette.items() if color != '#171D28'}
    image = Image.new('RGB', (w, h), '#171D28')
    draw = ImageDraw.Draw(image)
    counts = {}
    colors = {}
    total = latest = work = 0
    z_min, z_max = 270, 0
    for n, tool, start, end in _paths(data, layer):
        a, b = pixel(start), pixel(end)
        total += 1
        latest += int(n == layer)
        work += max(abs(a[0]-b[0]), abs(a[1]-b[1])) + 1
        if total > 1000000 or work > 64000000:
            raise ValueError('Reference draw budget exceeded')
        key = f'T{tool}'
        colors[key] = palette.get(tool, _DEFAULT[tool])
        counts[key] = counts.get(key, 0) + 1
        z_min, z_max = min(z_min, start[2], end[2]), max(z_max, start[2], end[2])
        draw.line((a, b), fill=colors[key], width=1)
    if not latest:
        raise ValueError('No expected deposition on requested layer')
    if not schematic and len(image.getcolors(1) or []) == 1:
        raise ValueError('No visible projection contrast')
    if schematic and w >= 360 and h >= 160 and w-h >= 160:
        draw.text((5, 5), 'SCHEMATIC\nTOP DOWN', fill='#BBC7D6')
    return image, dict(layer=layer, mode='schematic_top_down' if schematic else 'projected',
                       schematic=schematic, size=[w, h], segments=total, layer_segments=latest,
                       tool_segments=counts, tool_colors=colors, z_range_mm=[z_min, z_max],
                       fallback_colors=[key for key in colors if int(key[1]) not in palette],
                       evidence='Expected explicit paths only; not observed deposition or verified calibration.')
