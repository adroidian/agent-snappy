#!/usr/bin/env python3
"""General parametric CAD worker on the hosted Sprite (manifold3d + trimesh, sandboxed via bwrap)."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

BWRAP = Path(os.environ.get("SNAPPY_BWRAP", "/usr/bin/bwrap"))
SNAPPY_PY = os.environ.get("SNAPPY_KIT_PYTHON", "/home/sprite/workshop/snappy/.venv/bin/python")
U1_MAX_MM = (270.0, 270.0, 270.0)  # conservative U1 envelope (physical 270x270x270)
TIMEOUT = 35

SANDBOX_RUNNER = r'''
import json, math, sys
from pathlib import Path
import numpy as np
import trimesh
import manifold3d as m3d
from manifold3d import Manifold, CrossSection

def box(x, y, z, center=False):
    return Manifold.cube([float(x), float(y), float(z)], bool(center))

def cyl(r, h, r_top=None, segs=64, center=False):
    rt = float(r) if r_top is None else float(r_top)
    return Manifold.cylinder(float(h), float(r), rt, int(segs), bool(center))

def sphere(r, segs=48):
    return Manifold.sphere(float(r), int(segs))

def rounded_box(x, y, z, r=2.0, segs=24, center=False):
    x, y, z, r = float(x), float(y), float(z), float(r)
    r = max(0.0, min(r, x * 0.49, y * 0.49))
    if r <= 1e-4:
        return box(x, y, z, center=center)
    pts = []
    hx, hy = x / 2.0 - r, y / 2.0 - r
    for cx, cy, a0 in [(hx, hy, 0), (-hx, hy, math.pi / 2), (-hx, -hy, math.pi), (hx, -hy, 1.5 * math.pi)]:
        for i in range(segs // 4 + 1):
            a = a0 + (math.pi / 2) * (i / (segs // 4))
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    m = CrossSection([pts]).extrude(z)
    if center:
        m = m.translate([0.0, 0.0, -z / 2.0])
    else:
        m = m.translate([x / 2.0, y / 2.0, 0.0])
    return m

def extrude_poly(points_2d, height):
    return CrossSection([[(float(p[0]), float(p[1])) for p in points_2d]]).extrude(float(height))

def union(*parts):
    flat = []
    for p in parts:
        if isinstance(p, (list, tuple)):
            flat.extend(p)
        elif p is not None:
            flat.append(p)
    if not flat:
        raise ValueError("union() received no parts")
    return Manifold.batch_boolean(flat, m3d.OpType.Add) if len(flat) > 1 else flat[0]

def diff(a, *bs):
    out = a
    for b in bs:
        if isinstance(b, (list, tuple)):
            for x in b:
                if x is not None:
                    out = out - x
        elif b is not None:
            out = out - b
    return out

def intersect(*parts):
    flat = [p for p in parts if p is not None]
    return Manifold.batch_boolean(flat, m3d.OpType.Intersect) if len(flat) > 1 else flat[0]

def hull(*parts):
    flat = [p for p in parts if p is not None]
    return Manifold.batch_hull(flat)

def to_trimesh(obj):
    if isinstance(obj, Manifold):
        mesh = obj.to_mesh()
        verts = np.asarray(mesh.vert_properties)[:, :3]
        faces = np.asarray(mesh.tri_verts)
        return trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    if isinstance(obj, trimesh.Trimesh):
        return obj
    if isinstance(obj, (list, tuple)):
        meshes = [to_trimesh(x) for x in obj if x is not None]
        return trimesh.util.concatenate(meshes)
    raise TypeError(f"result must be Manifold, Trimesh, or list, got {type(obj).__name__}")

job_dir = Path(sys.argv[1])
code = (job_dir / "user_code.py").read_text(encoding="utf-8")
ns = {
    "__builtins__": __builtins__,
    "math": math, "np": np, "numpy": np, "trimesh": trimesh,
    "m3d": m3d, "Manifold": Manifold, "CrossSection": CrossSection,
    "box": box, "cyl": cyl, "sphere": sphere, "rounded_box": rounded_box,
    "extrude_poly": extrude_poly, "union": union, "diff": diff,
    "intersect": intersect, "hull": hull,
}
exec(compile(code, "cad_script.py", "exec"), ns, ns)
if "result" not in ns or ns["result"] is None:
    raise ValueError("CAD script must assign the final 3D object to a variable named 'result'.")
tm = to_trimesh(ns["result"])
if len(tm.faces) == 0:
    raise ValueError("Generated 3D mesh has zero faces.")
tm.export(str(job_dir / "raw.stl"))
print("CAD_OK", len(tm.vertices), len(tm.faces))
'''

def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()

def detect_overhangs(mesh) -> dict:
    import numpy as np
    normals = mesh.face_normals
    areas = mesh.area_faces
    centers = mesh.triangles_center
    # Downward-facing faces > 45 deg overhang and > 0.6mm above build plate
    mask = (normals[:, 2] < -0.707) & (centers[:, 2] > 0.6)
    overhang_mm2 = float(np.sum(areas[mask])) if mask.any() else 0.0
    return {
        "overhang_area_mm2": round(overhang_mm2, 2),
        "needs_supports": overhang_mm2 > 12.0,
    }

def render_fallback_png(mesh, out_png: Path):
    import numpy as np
    from PIL import Image, ImageDraw
    w, h = 640, 480
    img = Image.new("RGB", (w, h), (18, 22, 30))
    draw = ImageDraw.Draw(img)
    verts = mesh.vertices.copy()
    center = (mesh.bounds[0] + mesh.bounds[1]) / 2.0
    verts -= center
    # Isometric-ish rotation
    az, el = np.radians(38), np.radians(28)
    rz = np.array([[np.cos(az), -np.sin(az), 0], [np.sin(az), np.cos(az), 0], [0, 0, 1]])
    rx = np.array([[1, 0, 0], [0, np.cos(el), -np.sin(el)], [0, np.sin(el), np.cos(el)]])
    pts = (verts @ rz.T) @ rx.T
    span = max(float(np.ptp(pts[:, 0])), float(np.ptp(pts[:, 1])), 1e-3)
    scale = min(w, h) * 0.72 / span
    px = pts[:, 0] * scale + w / 2.0
    py = -pts[:, 2] * scale + h / 2.0
    # Painter's algorithm by depth (pts[:, 1])
    faces = mesh.faces
    if len(faces) > 25000:
        step = max(1, len(faces) // 25000)
        faces = faces[::step]
    depths = pts[faces, 1].mean(axis=1)
    order = np.argsort(depths)
    light = np.array([0.45, -0.55, 0.70])
    light /= np.linalg.norm(light)
    for fi in order:
        tri = faces[fi]
        v0, v1, v2 = pts[tri[0]], pts[tri[1]], pts[tri[2]]
        n = np.cross(v1 - v0, v2 - v0)
        nl = np.linalg.norm(n)
        if nl < 1e-9:
            continue
        n /= nl
        shade = max(0.22, min(1.0, 0.35 + 0.65 * abs(float(np.dot(n, light)))))
        col = (int(229 * shade), int(184 * shade), int(91 * shade))
        poly = [(float(px[tri[0]]), float(py[tri[0]])), (float(px[tri[1]]), float(py[tri[1]])), (float(px[tri[2]]), float(py[tri[2]]))]
        draw.polygon(poly, fill=col)
    img.save(out_png)

def main():
    req = json.loads(sys.stdin.read())
    title = str(req.get("title") or "custom-part")[:60]
    code = str(req.get("code") or "")
    out_dir = Path(req["out_dir"])
    auto_orient = bool(req.get("auto_orient", False))
    if not code.strip():
        raise ValueError("Empty CAD code.")

    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir.chmod(0o700)
    (out_dir / "runner.py").write_text(SANDBOX_RUNNER, encoding="utf-8")
    (out_dir / "user_code.py").write_text(code, encoding="utf-8")

    cmd = [
        str(BWRAP), "--ro-bind", "/", "/", "--bind", str(out_dir), str(out_dir),
        "--unshare-user", "--unshare-net", "--unshare-pid", "--die-with-parent",
        "--ro-bind", "/proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--chdir", str(out_dir), "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "HOME", str(out_dir),
        SNAPPY_PY, str(out_dir / "runner.py"), str(out_dir),
    ]
    t0 = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "sandbox error").strip()[-800:]
        raise RuntimeError(f"CAD sandbox failed (exit {proc.returncode}): {err}")

    import numpy as np
    import trimesh
    raw_stl = out_dir / "raw.stl"
    mesh = trimesh.load(str(raw_stl), force="mesh")
    if isinstance(mesh, trimesh.Scene):
        mesh = trimesh.util.concatenate(list(mesh.geometry.values()))

    repaired = False
    if not mesh.is_watertight:
        mesh.merge_vertices()
        trimesh.repair.fix_winding(mesh)
        trimesh.repair.fix_normals(mesh)
        trimesh.repair.fill_holes(mesh)
        repaired = True

    if auto_orient:
        try:
            transforms, probs = trimesh.poses.compute_stable_poses(mesh, n_samples=1)
            if len(transforms) > 0:
                mesh.apply_transform(transforms[0])
        except Exception:
            pass

    # Lay flat on Z=0 and center XY at origin
    bmin, bmax = mesh.bounds
    cx = (bmin[0] + bmax[0]) / 2.0
    cy = (bmin[1] + bmax[1]) / 2.0
    mesh.apply_translation([-cx, -cy, -bmin[2]])

    extents = [round(float(x), 2) for x in mesh.extents]
    fits_u1 = all(extents[i] <= U1_MAX_MM[i] for i in range(3)) and all(extents[i] > 0.1 for i in range(3))
    scale_suggestion = None
    if not fits_u1 and max(extents) > 0:
        ratio = min(U1_MAX_MM[i] / max(extents[i], 1e-3) for i in range(3))
        scale_suggestion = round(ratio * 100.0, 1)

    overhang = detect_overhangs(mesh)
    final_stl = out_dir / "model.stl"
    mesh.export(str(final_stl))
    stl_sha = sha256_file(final_stl)
    rev = f"rev-{stl_sha[:12]}"

    # Render PNG preview
    preview_path = out_dir / "preview.png"
    try:
        sys.path.insert(0, os.environ.get("SNAPPY_KIT_DIR", "/home/sprite/workshop/snappy"))
        import fabrication
        os.environ["SNAPPY_WORKSPACE"] = str(out_dir)
        rend = fabrication.render_model(str(final_stl))
        found = None
        for k in ("image", "file", "preview", "path"):
            v = rend.get(k)
            if isinstance(v, str) and v.lower().endswith(".png") and Path(v).exists():
                found = Path(v)
                break
        if found:
            preview_path.write_bytes(found.read_bytes())
        else:
            render_fallback_png(mesh, preview_path)
    except Exception:
        render_fallback_png(mesh, preview_path)

    preview_b64 = base64.b64encode(preview_path.read_bytes()).decode("ascii") if preview_path.exists() else None
    print(json.dumps({
        "ok": True,
        "recipe": "custom_cad",
        "title": title,
        "params": {"title": title, "auto_orient": auto_orient},
        "revision": rev,
        "stl_path": str(final_stl),
        "stl_sha256": stl_sha,
        "inspection": {
            "ok": True,
            "bounds": [[round(float(v), 3) for v in mesh.bounds[0]], [round(float(v), 3) for v in mesh.bounds[1]]],
            "extents_mm": extents,
            "vertices": int(len(mesh.vertices)),
            "faces": int(len(mesh.faces)),
            "watertight": bool(mesh.is_watertight),
            "repaired": repaired,
            "volume_mm3": round(float(mesh.volume), 2) if mesh.is_watertight else None,
            "fits_u1": fits_u1,
            "u1_envelope_mm": list(U1_MAX_MM),
            "suggested_scale_pct": scale_suggestion,
            **overhang,
        },
        "preview_base64": preview_b64,
        "preview_mime": "image/png" if preview_b64 else None,
        "cad_seconds": round(time.monotonic() - t0, 2),
    }))

if __name__ == "__main__":
    main()
