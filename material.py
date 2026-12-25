"""Read-only Snapmaker Orca U1 accounting. G-code is data, never executed."""
import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class Spool(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', allow_inf_nan=False)
    price: float = Field(ge=0, le=1e7)
    net_g: float = Field(ge=1, le=1e6)


class Slice(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    file: str
    units_on_plate: int = Field(default=1, ge=1, le=100000)
    repeats: int = Field(default=1, ge=1, le=100000)
    spools: dict[Annotated[str, Field(pattern='^T[0-3]$')], Spool] = Field(default_factory=dict)


MODEL = {'outer wall', 'inner wall', 'overhang wall', 'sparse infill', 'internal solid infill',
         'top surface', 'bottom surface', 'bridge', 'internal bridge', 'gap infill', 'ironing',
         'external perimeter', 'perimeter', 'solid infill', 'infill'}
SUPPORT = {'support', 'support interface', 'support material', 'support material interface', 'support transition'}
PURGE = {'prime tower', 'wipe tower', 'purge', 'flush'}
META = re.compile(r';\s*(filament_density|filament_diameter|(?:total )?filament used \[(?:mm|g|cm3)\])\s*[:=]\s*(.*)', re.I)
E = re.compile(r'E([+-]?(?:\d+(?:\.\d*)?|\.\d+))$')


def category(name):
    if name in MODEL:
        return 'model'
    if name in SUPPORT:
        return 'supports'
    if name in PURGE:
        return 'purge'
    return 'unclassified'


def rounded(value):
    return None if value is None else round(value, 8)


def complete_sum(values):
    return None if not values or None in values else math.fsum(values)


@dataclass
class Head:
    debt: float = 0
    recovered: float = 0
    mm: dict = field(default_factory=dict)
    macros: dict = field(default_factory=dict)

    def move(self, delta, role):
        if delta < 0:
            self.debt -= delta
            return
        recovered = min(delta, self.debt)
        self.debt -= recovered
        self.recovered += recovered
        if delta - recovered > 1e-9:
            self.mm[role] = self.mm.get(role, 0) + delta - recovered


class Audit:
    def __init__(self):
        self.heads = {}
        self.meta = {}
        self.flags = set()
        self.tool = None
        self.relative = None
        self.position = None
        self.role = 'unclassified'
        self.purge = set()
        self.changes = 0
        self.skipped = 0

    def comment(self, text):
        if text.startswith((';TYPE:', '; FEATURE:', '; TYPE:')):
            self.role = category(text.split(':', 1)[1].strip().lower())
        elif text in ('; WIPE_TOWER_START', '; FLUSH_START'):
            self.purge.add(text.split('_START')[0])
        elif text in ('; WIPE_TOWER_END', '; FLUSH_END'):
            self.purge.discard(text.split('_END')[0])
            self.role = 'unclassified'
        elif text in (';LAYER_CHANGE', '; CHANGE_LAYER'):
            self.role = 'unclassified'
        elif match := META.fullmatch(text):
            key, data = match.groups()
            key = key.lower()
            values = [float(v) for v in data.split(',', 4)]
            if len(values) > (1 if key.startswith('total') else 4) or not all(0 <= v <= 1e9 for v in values):
                raise ValueError('Invalid U1 metadata')
            if key in self.meta and self.meta[key] != values:
                raise ValueError('Conflicting metadata')
            self.meta[key] = values

    def line(self, text):
        if text.startswith(';'):
            self.comment(text)
            return
        words = text.partition(';')[0].upper().split()
        if not words:
            return
        cmd = words[0]
        if cmd.startswith('T') and cmd[1:2].isdigit():
            if not re.fullmatch('T[0-3]', cmd):
                raise ValueError('Expected U1 tool')
            self.changes += int(self.tool is not None and self.tool != cmd)
            self.tool = cmd
            self.heads.setdefault(cmd, Head())
        elif cmd.startswith('SM_PRINT_'):
            match = re.search(r'\b(?:INDEX|EXTRUDER)=([0-3])\b', text)
            if match and cmd in ('SM_PRINT_AUTO_FEED', 'SM_PRINT_PREEXTRUDE_FILAMENT', 'SM_PRINT_FLOW_CALIBRATE'):
                head = self.heads.setdefault('T' + match[1], Head())
                head.macros[cmd] = head.macros.get(cmd, 0) + 1
            self.flags.add('firmware_macro_quantity_unknown')
        elif cmd in ('M82', 'M83'):
            self.relative = cmd == 'M83'
        elif cmd in ('G20', 'G10', 'G11', 'M200', 'M221', 'G60', 'G61', 'RESTORE_GCODE_STATE'):
            raise ValueError('Unsupported extrusion state')
        elif cmd in ('G0', 'G1', 'G2', 'G3', 'G92'):
            params = [w for w in words[1:] if w.startswith('E')]
            if not params:
                if any('E' in w for w in words[1:]) or words == ['G92']:
                    raise ValueError('Unsupported axis format')
                return
            if len(params) != 1 or not E.fullmatch(params[0]):
                raise ValueError('Invalid E word')
            value = float(params[0][1:])
            if not abs(value) <= 1e9:
                raise ValueError('Invalid E coordinate')
            if cmd == 'G92':
                self.position = value
                return
            before = self.position
            self.position = (None if before is None else before + value) if self.relative else value
            if self.relative is None or self.tool is None or (not self.relative and before is None):
                if self.relative is None:
                    self.position = None
                self.skipped += 1
                self.flags.add('partial_motion_missing_mode_origin_or_tool')
                return
            if self.relative:
                delta = value
            else:
                assert before is not None
                delta = value - before
            self.heads[self.tool].move(delta, 'purge' if self.purge else self.role)
        elif re.match(r'G\d', cmd) and 'E' in text.upper().partition(';')[0]:
            raise ValueError('Unsupported motion')

    def row(self, tool, head, spool):
        index = int(tool[1])

        def get(key):
            values = self.meta.get(key, [])
            return values[index] if index < len(values) else None

        density, diameter = get('filament_density'), get('filament_diameter')
        factor = math.pi * diameter**2 * density / 4000 if density and diameter else None
        mm, grams = get('filament used [mm]'), get('filament used [g]')
        observed = sum(head.mm.values()) if head.mm else None
        delta = observed - mm if observed is not None and mm is not None else None
        if delta is not None and abs(delta) > .005001:
            self.flags.add('explicit_length_differs_from_footer')
        if factor and mm is not None and grams is not None and abs(mm * factor - grams) > .005001 * (1 + factor):
            self.flags.add('footer_mass_differs_from_geometry')
        explicit_g = observed * factor if observed is not None and factor else None
        mass_delta = explicit_g - grams if explicit_g is not None and grams is not None else None
        if mass_delta is not None and abs(mass_delta) > .005001:
            self.flags.add('explicit_mass_differs_from_footer')
        if grams is not None:
            basis = 'footer_g'
        elif factor and mm is not None:
            grams, basis = mm * factor, 'footer_mm_geometry'
        elif factor and observed is not None and not self.skipped:
            grams, basis = observed * factor, 'explicit_motion_only'
        else:
            basis = 'unknown'
        cost = grams * spool.price / spool.net_g if spool and grams is not None else None
        if grams == 0 and not observed and not mm:
            cost = 0.0
        if grams == 0 and (observed or mm):
            self.flags.add('positive_motion_with_zero_footer_mass')
            cost = None
        roles = {}
        for name in ('model', 'supports', 'purge', 'unclassified'):
            length = head.mm.get(name)
            roles[name] = {'mm': rounded(length), 'g': rounded(length * factor if length and factor else None)}
        return dict(tool=tool, slot=index+1, footer_mm=mm, footer_g=get('filament used [g]'),
                    density_g_cm3=density, diameter_mm=diameter, explicit_mm=rounded(observed),
                    explicit_minus_footer_mm=rounded(delta), explicit_g=rounded(explicit_g),
                    explicit_minus_footer_g=rounded(mass_delta), recovered_mm=rounded(head.recovered),
                    pending_retraction_mm=rounded(head.debt), explicit_by_role=roles, macro_calls=head.macros,
                    basis=basis, g=rounded(grams), cost=rounded(cost), spool=spool.model_dump() if spool else None)

    def report(self, spec):
        if self.purge:
            raise ValueError('Unterminated purge section')
        for key, values in self.meta.items():
            if key.startswith('filament used'):
                for index in range(len(values)):
                    self.heads.setdefault(f'T{index}', Head())
        if not self.heads:
            self.flags.add('no_tool_evidence')
        rows = [self.row(k, h, spec.spools.get(k)) for k, h in sorted(self.heads.items())]
        for row in rows:
            row['batch'] = {k: rounded(row[k] * spec.repeats) if row[k] is not None else None
                            for k in ('g', 'cost')}
        total = self.meta.get('total filament used [g]', [None])[0]
        subtotal = complete_sum([row['footer_g'] for row in rows])
        gap = total - subtotal if total is not None and subtotal is not None else None
        tolerance = .005 * (1 + len(rows))
        status = 'unknown' if gap is None else ('within_rounding' if abs(gap) <= tolerance + 1e-9 else 'mismatch')
        grams = total if total is not None else complete_sum([row['g'] for row in rows])
        cost = complete_sum([row['cost'] for row in rows])
        if status == 'mismatch' or (total is not None and subtotal is None):
            self.flags.add('unreconciled_total')
            cost = None
        if status == 'mismatch':
            grams = None
        if cost is None:
            self.flags.add('cost_unknown')
        def scale(n):
            return {k: rounded(v*n if v is not None else None) for k, v in [('g', grams), ('cost', cost)]}
        return dict(heads=rows, tool_changes=self.changes, skipped_e_moves=self.skipped,
                    footer=dict(total_g=total, head_sum_g=rounded(subtotal), difference_g=rounded(gap),
                                tolerance_g=rounded(tolerance), status=status), flags=sorted(self.flags),
                    plate=dict(kind='actual_batch_slice' if spec.units_on_plate > 1 else 'single_slice',
                               declared_units=spec.units_on_plate, **scale(1)), per_unit=scale(1/spec.units_on_plate),
                    batch=dict(kind='linear_repeat_estimate' if spec.repeats > 1 else 'as_sliced',
                               repeats=spec.repeats, units=spec.units_on_plate*spec.repeats, **scale(spec.repeats)))


def analyze(path, spec, limit):
    audit = Audit()
    digest = hashlib.sha256()
    with path.open('rb') as source:
        while raw := source.readline(65537):
            limit -= len(raw)
            if len(raw) > 65536 or limit < 0 or b'\0' in raw:
                raise ValueError('Invalid or oversized slice')
            digest.update(raw)
            audit.line(raw.decode('utf8').strip())
    return dict(sha256=digest.hexdigest(), **audit.report(spec))
