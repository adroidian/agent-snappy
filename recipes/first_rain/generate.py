"""First Rain: original single-material pendant, millimetres, no booleans or hardware.

The two surfaces share a polar annulus topology around the jewelry hole. Relief
is a continuous height field, so intersecting motifs are fused, not overlapping
shells. Only dependencies already pinned by First Snow are used.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np
import trimesh

ANGULAR = 512
RADIAL = 96
BASE = 1.8
RELIEF = 0.8
HOLE_RADIUS = 1.6


def _drops(seed: str, scale: float) -> list[np.ndarray]:
    """Three closed cubic-Bezier drops; their raised outlines intersect."""
    digest = hashlib.sha256(seed.encode('utf-8')).digest()
    curves = []
    t = np.linspace(0.0, 1.0, 100)[:, None]
    for i, (cx, cy, angle, width, height) in enumerate((
        (-3.2, -1.9, -25, 7.0, 8.8),
        (3.2, -1.9, 25, 7.0, 8.8),
        (0.0, 1.1, 0, 6.8, 9.2),
    )):
        # Bounded deterministic variation, not a personal-data payload.
        angle += (digest[i] / 255.0 - 0.5) * 7.0
        half = ((1-t)**3 * [0, height]
                + 3*(1-t)**2*t * [0.12*width, 0.5*height]
                + 3*(1-t)*t**2 * [1.65*width, -height]
                + t**3 * [0, -height])
        curve = np.vstack((half, half[-2:0:-1] * [-1, 1], half[:1]))
        a = math.radians(angle)
        rotation = np.array([[math.cos(a), -math.sin(a)],
                             [math.sin(a), math.cos(a)]])
        curves.append((curve @ rotation.T + [cx, cy]) * scale)
    return curves


def _height(xy: np.ndarray, seed: str, radius: float,
            hole_center: np.ndarray) -> np.ndarray:
    distance2 = np.full(len(xy), np.inf)
    for curve in _drops(seed, radius / 17.0):
        for a, b in zip(curve[:-1], curve[1:]):
            edge = b-a
            delta = xy-a
            along = np.clip((delta[:, 0]*edge[0] + delta[:, 1]*edge[1]) / (edge @ edge), 0, 1)
            delta = xy - (a + along[:, None]*edge)
            distance2 = np.minimum(distance2, np.einsum('ij,ij->i', delta, delta))
    # 1.6 mm wide ring strokes, with a broad 1.1 mm flat crown and sloped sides.
    rings = np.clip((0.8 - np.sqrt(distance2)) / 0.25, 0, 1) * RELIEF
    # A quiet circular frame echoes ripples without interrupting the back face.
    rim_distance = np.abs(np.linalg.norm(xy, axis=1) - (radius-1.1))
    frame = np.clip((0.5-rim_distance) / 0.2, 0, 1) * 0.4
    # Keep the hole's mouth and structural web free of ornament.
    clearance = np.clip((np.linalg.norm(xy-hole_center, axis=1)-2.5)/0.6, 0, 1)
    return BASE + np.maximum(rings, frame) * clearance


def _mesh(seed: str, diameter: float) -> trimesh.Trimesh:
    radius = diameter / 2.0
    center = np.array([0.0, radius-4.5])
    angles = np.arange(ANGULAR) * (2*math.pi/ANGULAR)
    # Include rays to the circle's X extrema: exported width is exactly diameter.
    for x in (-radius, radius):
        angle = math.atan2(-center[1], x) % (2*math.pi)
        angles[np.argmin(np.abs(angles-angle))] = angle
    angles.sort()
    directions = np.column_stack((np.cos(angles), np.sin(angles)))
    projection = directions @ center
    outer = -projection + np.sqrt(projection**2 + radius**2-center@center)
    u = np.linspace(0, 1, RADIAL+1)
    distances = HOLE_RADIUS + u[:, None]*(outer-HOLE_RADIUS)
    xy = (center + distances[:, :, None]*directions).reshape(-1, 2)
    n = len(xy)
    vertices = np.vstack((np.column_stack((xy, np.zeros(n))),
                          np.column_stack((xy, _height(xy, seed, radius, center)))))
    row = np.arange(RADIAL)[:, None]*ANGULAR
    col = np.arange(ANGULAR)[None, :]
    a = (row+col).ravel()
    b = (row+(col+1) % ANGULAR).ravel()
    c, d = a+ANGULAR, b+ANGULAR
    # Parameter order (radius, angle) has positive XY orientation.
    top = np.vstack((np.column_stack((a, c, d)), np.column_stack((a, d, b))))
    faces = [top+n, top[:, ::-1]]
    for offset, reverse in ((0, True), (RADIAL*ANGULAR, False)):
        v = offset+np.arange(ANGULAR)
        w = offset+(np.arange(ANGULAR)+1) % ANGULAR
        side = np.vstack((np.column_stack((v, w, w+n)),
                          np.column_stack((v, w+n, v+n))))
        faces.append(side[:, ::-1] if reverse else side)
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.vstack(faces), process=False)
    # Fix only the global winding; topology must already be closed and connected.
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def build(out: Path, seed: str = 'Rain', diameter: float = 34) -> dict:
    """Create a NEW directory and pendant.stl; return a JSON-serializable manifest.

    Diameter range: 24..60 mm. Jewelry bore: 3.2 mm, independent of diameter.
    Print with the continuous flat back on the plate (Z=0), relief facing up.
    Never connects to hardware, slices, renders, or overwrites existing output.
    """
    if not isinstance(seed, str) or not 1 <= len(seed) <= 128 or not seed.isprintable():
        raise ValueError('seed must be 1..128 printable characters')
    if isinstance(diameter, (bool, str, bytes)):
        raise ValueError('diameter must be a finite number in 24..60 mm')
    try:
        diameter = float(diameter)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError('diameter must be a finite number in 24..60 mm') from error
    if not math.isfinite(diameter) or not 24 <= diameter <= 60:
        raise ValueError('diameter must be a finite number in 24..60 mm')
    out = Path(out)
    if out.exists():
        raise ValueError('Output must be a NEW directory; nothing will be overwritten')
    mesh = _mesh(seed, diameter)
    if not (mesh.is_watertight and mesh.is_winding_consistent and mesh.is_volume
            and mesh.body_count == 1 and mesh.euler_number == 0):
        raise ValueError('Generated geometry failed closed single-solid validation')
    out.mkdir(parents=True, exist_ok=False)
    path = out/'pendant.stl'
    mesh.export(path)
    exported = trimesh.load_mesh(path, process=True)
    if not (exported.is_watertight and exported.is_winding_consistent
            and exported.is_volume and exported.body_count == 1
            and len(exported.split()) == 1 and exported.euler_number == 0):
        raise ValueError('Reloaded STL failed validation; output is incomplete')
    return dict(schema='first-rain/v1', units='mm', recipe='First Rain',
                seed_id=hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16],
                diameter_mm=diameter, base_thickness_mm=BASE, relief_mm=RELIEF,
                hole_diameter_mm=2*HOLE_RADIUS, minimum_hole_web_mm=2.9,
                bounds_mm=exported.bounds.tolist(), volume_mm3=float(exported.volume),
                parts={'pendant.stl': hashlib.sha256(path.read_bytes()).hexdigest()},
                orientation='Flat continuous back at Z=0 on the plate; relief up',
                validation=dict(watertight=True, consistent_winding=True,
                                positive_volume=True, bodies=1, through_holes=1,
                                sliced=False, physically_printed=False,
                                holographic_transfer_verified=False))
