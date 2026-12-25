"""Local, deterministic mesh inspection and CPU orthographic rendering.

No viewers, network resolvers, services or graphics context are used. Only STL,
PLY and OFF are accepted: these self-contained triangle mesh formats do not
require external textures/resources. Coordinates retain the source's units;
missing units are never assumed to be millimetres. Results are JSON-compatible
and failures return ``{'ok': False, 'error': {'code': ..., 'message': ...}}``.
Rendering uses opaque flat shading and a real per-pixel depth buffer (not a
bounding-box illustration). It is a geometric preview, not print certification.
"""
from __future__ import annotations

import io
import os
from pathlib import Path

import numpy as np
from PIL import Image
import trimesh

SUPPORTED_FORMATS = ("stl", "ply", "off")
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_FACES = 200_000
MAX_VERTICES = 600_000
IMAGE_SIZE = 640


class _Invalid(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _failure(exc: Exception) -> dict:
    if isinstance(exc, _Invalid):
        code, message = exc.code, str(exc)
    elif isinstance(exc, FileNotFoundError):
        code, message = "not_found", "Input file or output parent does not exist."
    elif isinstance(exc, FileExistsError):
        code, message = "output_exists", "Output already exists; refusing to overwrite."
    elif isinstance(exc, PermissionError):
        code, message = "permission_denied", "File access was denied."
    elif isinstance(exc, OSError):
        code, message = "io_error", "Unable to read input or write output."
    else:
        code, message = "invalid_model", "Cannot parse or evaluate this mesh."
    return {"ok": False, "error": {"code": code, "message": message}}


def _load(path: Path) -> trimesh.Trimesh:
    if not isinstance(path, Path):
        raise _Invalid("invalid_path", "Input must be a pathlib.Path.")
    kind = path.suffix.lower().lstrip(".")
    if kind not in SUPPORTED_FORMATS:
        raise _Invalid("unsupported_format", "Supported formats: STL, PLY, OFF.")
    if not path.is_file():
        if not path.exists():
            raise FileNotFoundError(path)
        raise _Invalid("invalid_path", "Input must be a regular file.")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise _Invalid("model_too_large", "Input exceeds the 64 MiB limit.")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    return decode_mesh(data, kind)


def decode_mesh(data: bytes, kind: str) -> trimesh.Trimesh:
    """Validate exactly the bytes bound to a receipt without reopening its path."""
    if not data:
        raise _Invalid("empty_model", "Input is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise _Invalid("model_too_large", "Input exceeds the 64 MiB limit.")
    mesh = trimesh.load(io.BytesIO(data), file_type=kind, process=False,
                        resolver={}, allow_remote=False)
    if not isinstance(mesh, trimesh.Trimesh):
        raise _Invalid("invalid_model", "Input must contain a triangle mesh, not a scene or points.")
    if len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        raise _Invalid("empty_model", "Mesh contains no triangles.")
    if len(mesh.faces) > MAX_FACES or len(mesh.vertices) > MAX_VERTICES:
        raise _Invalid("model_too_large", "Mesh exceeds triangle or vertex limits.")
    if not np.isfinite(mesh.vertices).all():
        raise _Invalid("nonfinite_geometry", "Mesh contains non-finite coordinates.")
    if (mesh.faces < 0).any() or (mesh.faces >= len(mesh.vertices)).any():
        raise _Invalid("invalid_model", "Mesh contains invalid vertex indices.")
    # STL stores separate vertices per triangle. Weld exact duplicates only;
    # do not silently repair holes, change winding or discard bad triangles.
    mesh.vertices = np.asarray(mesh.vertices, dtype=np.float64)
    vertices, inverse = np.unique(mesh.vertices, axis=0, return_inverse=True)
    mesh = trimesh.Trimesh(vertices=vertices, faces=inverse[mesh.faces], process=False,
                           metadata=dict(mesh.metadata))
    mesh.remove_unreferenced_vertices()
    with np.errstate(over="ignore", invalid="ignore"):
        bounds = mesh.bounds
        areas = mesh.area_faces
        extent = np.ptp(mesh.vertices, axis=0)
    if not np.isfinite(bounds).all() or not np.isfinite(areas).all() or not np.isfinite(extent).all():
        raise _Invalid("invalid_geometry", "Geometry exceeds numerical range.")
    if not np.any(areas > 0):
        raise _Invalid("degenerate_model", "Mesh has no nondegenerate triangles.")
    return mesh


def _summary(mesh: trimesh.Trimesh, path: Path) -> dict:
    watertight = bool(mesh.is_watertight)
    winding = bool(mesh.is_winding_consistent)
    volume = float(mesh.volume) if watertight and winding else None
    surface_area = float(mesh.area)
    if not np.isfinite(surface_area) or (volume is not None and not np.isfinite(volume)):
        raise _Invalid("invalid_geometry", "Area or volume exceeds numerical range.")
    warnings = []
    if not watertight:
        warnings.append("Mesh is not watertight; solid volume is unavailable.")
    if not winding:
        warnings.append("Face winding is inconsistent.")
    if volume is not None and volume <= 0:
        warnings.append("Signed volume is non-positive; outward solid orientation is not established.")
    degenerate = int(np.count_nonzero(mesh.area_faces == 0))
    if degenerate:
        warnings.append("Mesh contains zero-area triangles.")
    units = mesh.units
    if not units:
        warnings.append("Source units are unspecified; dimensions are in source coordinates.")
    return {"ok": True, "path": str(path), "format": path.suffix.lower()[1:],
            "vertices": int(len(mesh.vertices)), "faces": int(len(mesh.faces)),
            "components": int(mesh.body_count), "bounds": mesh.bounds.tolist(),
            "extents": mesh.extents.tolist(), "units": units,
            "surface_area": surface_area, "volume": volume,
            "watertight": watertight, "winding_consistent": winding,
            "degenerate_faces": degenerate, "warnings": warnings}


def inspect_model(path: Path) -> dict:
    """Inspect the actual mesh; report signed solid volume only when valid.

    Vertex counts reflect exact-coordinate welding, including for STL. Connected
    components share vertices. Open/partly degenerate meshes are inspectable;
    empty, wholly degenerate and non-finite geometry is rejected.
    """
    try:
        return _summary(_load(path), path)
    except Exception as exc:
        return _failure(exc)


def _rasterize(mesh: trimesh.Trimesh) -> Image.Image:
    # Fixed right-handed isometric basis, +Z up, orthographic camera.
    right = np.array([1., -1., 0.]) / np.sqrt(2.)
    towards = np.array([1., 1., 1.]) / np.sqrt(3.)
    up = np.cross(towards, right)
    vertices = np.asarray(mesh.vertices)
    # Normalize before projecting: stable for large offsets and small models.
    scale = float(np.max(mesh.extents))
    center = mesh.bounds[0] + mesh.extents / 2.
    normalized = (vertices - center) / scale
    projected = normalized @ np.stack([right, up, towards], axis=1)
    low, high = projected[:, :2].min(axis=0), projected[:, :2].max(axis=0)
    pixels_per_unit = (IMAGE_SIZE - 64) / float(np.max(high - low))
    xy = (projected[:, :2] - (low + high) / 2.) * pixels_per_unit
    xy[:, 0] += (IMAGE_SIZE - 1) / 2.
    xy[:, 1] = (IMAGE_SIZE - 1) / 2. - xy[:, 1]
    depth = np.full((IMAGE_SIZE, IMAGE_SIZE), -np.inf)
    canvas = np.full((IMAGE_SIZE, IMAGE_SIZE, 3), (243, 246, 250), dtype=np.uint8)
    light = np.array([-0.3, -0.4, 0.85])
    light /= np.linalg.norm(light)
    base = np.array([60., 153., 190.])
    for face in mesh.faces:
        triangle = xy[face]
        a, b, c = triangle
        denominator = (b[1]-c[1])*(a[0]-c[0]) + (c[0]-b[0])*(a[1]-c[1])
        if abs(denominator) < 1e-12:
            continue
        xmin, ymin = np.maximum(np.floor(triangle.min(axis=0)).astype(int), 0)
        xmax, ymax = np.minimum(np.ceil(triangle.max(axis=0)).astype(int), IMAGE_SIZE - 1)
        if xmin > xmax or ymin > ymax:
            continue
        yy, xx = np.mgrid[ymin:ymax+1, xmin:xmax+1]
        xx, yy = xx + .5, yy + .5
        w0 = ((b[1]-c[1])*(xx-c[0]) + (c[0]-b[0])*(yy-c[1])) / denominator
        w1 = ((c[1]-a[1])*(xx-c[0]) + (a[0]-c[0])*(yy-c[1])) / denominator
        w2 = 1. - w0 - w1
        z = w0*projected[face[0], 2] + w1*projected[face[1], 2] + w2*projected[face[2], 2]
        region = depth[ymin:ymax+1, xmin:xmax+1]
        visible = (w0 >= -1e-10) & (w1 >= -1e-10) & (w2 >= -1e-10) & (z > region)
        normal = np.cross(normalized[face[1]]-normalized[face[0]],
                          normalized[face[2]]-normalized[face[0]])
        length = np.linalg.norm(normal)
        shade = .35 + .65 * abs(float(normal @ light) / length) if length else .35
        canvas[ymin:ymax+1, xmin:xmax+1][visible] = np.clip(base * shade, 0, 255).astype(np.uint8)
        region[visible] = z[visible]
    return Image.fromarray(canvas)


def render_model(path: Path, output: Path) -> dict:
    """Write a new 640x640 PNG with deterministic, depth-tested mesh geometry.

    Parents must already exist. Existing outputs (including symlinks) are never
    overwritten. Camera, color and lighting are fixed; original materials are
    intentionally ignored. Byte determinism is within the installed dependency
    versions. All filesystem and validation failures return an error dictionary.
    """
    try:
        if not isinstance(output, Path) or output.suffix.lower() != ".png":
            raise _Invalid("invalid_output", "Output must be a pathlib.Path ending in .png.")
        if os.path.lexists(output):
            raise FileExistsError(output)
        mesh = _load(path)
        result = _summary(mesh, path)
        image = _rasterize(mesh)
        encoded = io.BytesIO()
        image.save(encoded, format="PNG", optimize=False, compress_level=9)
        # Exclusive creation also protects against a concurrent writer/symlink.
        stream = output.open("xb")
        try:
            with stream:
                stream.write(encoded.getvalue())
        except Exception:
            # Only remove the file we created, never a pre-existing output.
            try:
                output.unlink()
            except OSError:
                pass
            raise
        result.update({"output": str(output), "width": IMAGE_SIZE, "height": IMAGE_SIZE,
                       "projection": "orthographic", "view": "isometric", "renderer": "cpu_z_buffer"})
        return result
    except Exception as exc:
        return _failure(exc)
