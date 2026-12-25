"""Offline failure analysis. The host pins the reviewed case, not a caller's 'verified' flag."""
import hashlib
import os
from decimal import Decimal
from pathlib import Path
import re

from pydantic import BaseModel, ConfigDict, Field

from project_3mf import json_object


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', allow_inf_nan=False)


class Job(Record):
    printer: str = Field(pattern=r'^[a-zA-Z0-9_.-]{1,64}$')
    run_id: str = Field(pattern=r'^[a-zA-Z0-9_.-]{1,96}$')
    filename: str = Field(pattern=r'^[a-zA-Z0-9_.-]{1,128}\.gcode$')
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class Observation(Record):
    job: Job
    state: str
    # One-based highest attempted layer, NOT evidence of completed deposition.
    attempted_layer: int | None = Field(ge=1)


class Measurement(Record):
    job: Job
    flat_intact: bool
    height_um: int = Field(gt=0, le=1000000)
    uncertainty_um: int = Field(ge=0, le=1000000)


class Placement(Record):
    model_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    slice_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    # Reviewed single instance, mm; row-major affine transform, 3 x 4.
    matrix: list[float] = Field(min_length=12, max_length=12)
    bounds_mm: list[float] = Field(min_length=6, max_length=6)
    single_unmodified_mm: bool


class Case(Record):
    job: Job
    observation: Observation | None
    measurement: Measurement | None
    placement: Placement | None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(path, limit):
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError('Invalid evidence size')
    return data


def layers(data):
    """Only the paired layer-comment dialect. No inference from movement or time."""
    import io
    tops = []
    pending = False
    for raw in io.BytesIO(data):
        line = raw.strip()
        if line.startswith(b';LAYER_CHANGE'):
            if pending or line != b';LAYER_CHANGE':
                return []
            pending = True
        elif line.startswith(b';Z:'):
            if not pending or not re.fullmatch(rb';Z:\d{1,4}(?:\.\d{1,3})?', line):
                return []
            z = int(Decimal(line[3:].decode()) * 1000)
            if z <= (tops[-1] if tops else 0) or len(tops) >= 10000:
                return []
            tops.append(z)
            pending = False
        elif line.startswith((b'; CHANGE_LAYER', b'; Z_HEIGHT:')) or (pending and line):
            return []
    return [] if pending else tops


def prism(data):
    """Prove the two rings bound one outward convex extrusion before shortening it."""
    import io
    import numpy as np
    from scipy.spatial import ConvexHull
    import trimesh
    if len(data) < 84 or len(data) != 84 + 50 * int.from_bytes(data[80:84], 'little'):
        raise ValueError('Expected binary STL')
    raw = trimesh.load(io.BytesIO(data), file_type='stl', process=False, resolver={}, allow_remote=False)
    if not isinstance(raw, trimesh.Trimesh) or not len(raw.faces):
        raise ValueError('Expected one nonempty mesh')
    v, inverse = np.unique(raw.vertices, axis=0, return_inverse=True)
    mesh = trimesh.Trimesh(v, inverse[raw.faces], process=False)
    if (not np.isfinite(v).all() or np.abs(v).max() > 1000 or len(v) > 1024 or
            not mesh.is_volume or mesh.euler_number != 2 or mesh.body_count != 1 or
            mesh.area_faces.min() < 1e-8 or mesh.extents.min() < .001):
        raise ValueError('Not a closed solid')
    low, high = mesh.bounds[:, 2]
    ring = v[v[:, 2] == low, :2]
    if low != 0 or len(v) != 2 * len(ring) or not np.array_equal(ring, v[v[:, 2] == high, :2]):
        raise ValueError('Not a bed-aligned prism')
    hull = ConvexHull(ring)
    if len(hull.vertices) != len(ring):
        raise ValueError('Not a strictly convex footprint')
    # Every side triangle must use adjacent hull points. All caps must face out.
    edges = {frozenset(map(tuple, ring[pair])) for pair in hull.simplices}
    for tri, normal in zip(mesh.triangles, mesh.face_normals):
        if np.ptp(tri[:, 2]) == 0:
            if normal[2] * (1 if tri[0, 2] else -1) < .999999:
                raise ValueError('Bad cap')
        elif frozenset(map(tuple, tri[:, :2])) not in edges:
            raise ValueError('Non-prismatic side')
    if not np.isclose(mesh.volume, hull.volume * high, atol=1e-8, rtol=1e-8):
        raise ValueError('Volume mismatch')
    return mesh


def evaluate(report: Path, file: Path, model: Path):
    import numpy as np
    from scipy.spatial import QhullError
    evidence = snapshot(report, 32768)
    case = Case.model_validate(json_object(evidence))
    code = snapshot(file, 64 * 1024**2)
    source = snapshot(model, 128 * 1024)
    job, obs, measure, placement = case.job, case.observation, case.measurement, case.placement
    if (job.sha256 != digest(code) or job.filename != file.name or
            (obs and obs.job != job) or (measure and measure.job != job) or
            (placement and (placement.slice_sha256 != job.sha256 or placement.model_sha256 != digest(source)))):
        raise ValueError('Evidence identity mismatch')
    reasons = []
    pinned = digest(evidence) == os.getenv('SNAPPY_REPAIR_SHA256')
    if not pinned:
        reasons.append('host_review_required')
    if not obs or obs.state not in ('cancelled', 'error', 'failed'):
        reasons.append('terminal_failure_unconfirmed')
    tops = layers(code)
    if len(tops) < 2:
        reasons.append('unsupported_layer_map')
    attempted = obs.attempted_layer if obs else None
    if not attempted or attempted > len(tops):
        reasons.append('unknown_or_invalid_stop_layer')
    candidates = []
    if not measure or not measure.flat_intact:
        reasons.append('measure_flat_intact_base')
    else:
        candidates = [n for n, z in enumerate(tops, 1) if abs(z - measure.height_um) <= measure.uncertainty_um]
        if (len(candidates) != 1 or candidates[0] == len(tops) or
                measure.height_um <= measure.uncertainty_um or measure.height_um + measure.uncertainty_um >= tops[-1]):
            reasons.append('no_unique_interior_layer')
        elif attempted and candidates[0] > attempted:
            reasons.append('height_exceeds_attempted_layer')
    mesh = None
    try:
        mesh = prism(source)
    except (ValueError, QhullError, IndexError):
        reasons.append('unsupported_mesh')
    if (mesh is None or not placement or not placement.single_unmodified_mm or
            placement.matrix != [1,0,0,0, 0,1,0,0, 0,0,1,0] or
            not np.allclose(mesh.bounds.ravel(), placement.bounds_mm, atol=.0001, rtol=0) or
            not tops or abs(mesh.bounds[1, 2] - tops[-1]/1000) > .0001):
        reasons.append('alignment_unverified')
    return dict(job=job.model_dump(), report_sha256=digest(evidence), model_sha256=digest(source),
                observation=obs.model_dump(exclude={'job'}) if obs else None,
                measurement=measure.model_dump(exclude={'job'}) if measure else None,
                layer_count=len(tops), possible_layer_count=len(candidates), possible_layers=candidates[:16],
                status='hold' if reasons else 'separate_part_review', reasons=reasons,
                cut_mm=None if reasons else tops[candidates[0]-1]/1000,
                cause=None, start_authorized=False,
                guidance='Never resume on the partial. Check flatness and dry fit before gluing; review and slice separately.'), mesh


def export_upper(result, mesh, fresh):
    import numpy as np
    import fab_geometry
    if result['reasons'] or mesh is None:
        raise ValueError('No verified cut')
    cut = result['cut_mm']
    # Constant section: moving the original bottom cap to the seam, then
    # translating down, preserves every XY vertex and the exact triangulation.
    upper = mesh.copy()
    upper.vertices[:, 2] = np.maximum(0, mesh.vertices[:, 2] - cut)
    data = upper.export(file_type='stl')
    checked = prism(data)
    if (not np.allclose(checked.vertices, upper.vertices, atol=.0001, rtol=0) or
            not np.array_equal(checked.faces, upper.faces)):
        raise ValueError('Export changed registration')
    out = fresh()
    stl, png = out/'upper.stl', out/'upper.png'
    try:
        with stl.open('xb') as stream:
            stream.write(data)
        if stl.read_bytes() != data:
            raise ValueError('Export failed')
        # The shared projection's screen-up basis has negative Z. Roll the
        # camera for this review so the mating cap is at the bottom.
        from PIL import Image
        image = fab_geometry._rasterize(checked).transpose(Image.Transpose.ROTATE_180)
        with png.open('xb') as stream:
            image.save(stream, format='PNG')
    except Exception:
        stl.unlink(missing_ok=True)
        png.unlink(missing_ok=True)
        raise
    return dict(result, file=str(stl), sha256=digest(data), preview=str(png),
                bounds_mm=checked.bounds.tolist(), dimensions_mm=checked.extents.tolist(),
                volume_mm3=float(checked.volume), watertight=bool(checked.is_watertight))
