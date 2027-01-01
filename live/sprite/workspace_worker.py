#!/usr/bin/env python3
"""Workspace file browser, importer (.stl/.3mf/.obj), and plate transform worker."""
import base64
import hashlib
import io
import json
import math
import os
import re
import sys
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageDraw

WORKSPACE = Path(os.environ.get("SNAPPY_SPRITE_WORKSPACE", "/home/sprite/workshop/snappy-workspace"))
U1_MAX = (270.0, 270.0, 270.0)
SUPPORTED_EXTS = {".stl", ".3mf", ".obj", ".step", ".stp"}


def _tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", s.lower()) if t and t not in {"the", "a", "an", "file", "model", "print", "open", "load", "find", "my"}}


def list_files(query: str = "") -> dict:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    items = []
    qtoks = _tokens(query or "")
    for p in sorted(WORKSPACE.iterdir()):
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_EXTS:
            continue
        st = p.stat()
        score = 0
        if qtoks:
            ntoks = _tokens(p.stem)
            overlap = qtoks & ntoks
            sub = sum(1 for qt in qtoks if qt in p.name.lower())
            score = len(overlap) * 10 + sub * 3
        items.append({
            "name": p.name,
            "ext": p.suffix.lower(),
            "bytes": st.st_size,
            "mtime": int(st.st_mtime),
            "score": score,
        })
    if qtoks:
        matched = [x for x in items if x["score"] > 0]
        matched.sort(key=lambda x: (-x["score"], -x["mtime"]))
        return {"ok": True, "workspace": str(WORKSPACE), "query": query, "files": matched or items, "matched_count": len(matched)}
    items.sort(key=lambda x: -x["mtime"])
    return {"ok": True, "workspace": str(WORKSPACE), "files": items, "matched_count": len(items)}


def _load_3mf_stdlib(path: Path) -> trimesh.Trimesh:
    import zipfile, xml.etree.ElementTree as ET
    geoms = []
    with zipfile.ZipFile(path, "r") as zf:
        model_names = [n for n in zf.namelist() if n.lower().endswith(".model")]
        for mn in model_names:
            root = ET.fromstring(zf.read(mn))
            for obj in root.iter():
                if not obj.tag.endswith("}object") and obj.tag != "object": continue
                mesh_el = next((c for c in obj if c.tag.endswith("}mesh") or c.tag == "mesh"), None)
                if mesh_el is None: continue
                verts, tris = [], []
                for ch in mesh_el:
                    if ch.tag.endswith("}vertices") or ch.tag == "vertices":
                        for v in ch:
                            verts.append([float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])])
                    elif ch.tag.endswith("}triangles") or ch.tag == "triangles":
                        for t in ch:
                            tris.append([int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"])])
                if verts and tris:
                    geoms.append(trimesh.Trimesh(vertices=np.array(verts, dtype=float), faces=np.array(tris, dtype=int)))
    if not geoms:
        raise ValueError(f"No mesh geometry found in {path.name}")
    return trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]

def _load_mesh(path: Path) -> trimesh.Trimesh:
    ext = path.suffix.lower()
    if ext == ".3mf":
        mesh = _load_3mf_stdlib(path)
        if not mesh.is_watertight:
            try: trimesh.repair.fill_holes(mesh); trimesh.repair.fix_normals(mesh)
            except Exception: pass
        return mesh
    if ext in {".step", ".stp"}:
        raise ValueError("STEP files require a CAD kernel not installed on this Sprite; export as .3mf, .stl, or .obj and drop it in ~/snappy-workspace/.")
    loaded = trimesh.load(str(path), force="scene")
    if isinstance(loaded, trimesh.Scene):
        geoms = []
        for name in loaded.graph.nodes_geometry:
            mat, gname = loaded.graph[name]
            g = loaded.geometry[gname].copy()
            g.apply_transform(mat)
            if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0:
                geoms.append(g)
        if not geoms:
            raise ValueError(f"No 3D mesh geometry found in {path.name}")
        mesh = trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise ValueError(f"Unsupported mesh type in {path.name}")
    if not mesh.is_watertight:
        try:
            trimesh.repair.fill_holes(mesh)
            trimesh.repair.fix_normals(mesh)
        except Exception:
            pass
    return mesh


def _lay_flat_z0(mesh: trimesh.Trimesh):
    b = mesh.bounds
    cx = (b[0][0] + b[1][0]) / 2.0
    cy = (b[0][1] + b[1][1]) / 2.0
    mesh.apply_translation([-cx, -cy, -b[0][2]])


def _render_preview(mesh: trimesh.Trimesh, note: str = "") -> str:
    from PIL import ImageFont
    w, h = 1280, 960
    f = 2.0
    im = Image.new("RGB", (w, h), "#fff3d0")
    draw = ImageDraw.Draw(im)
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:
        font = ImageFont.load_default()
    ext = mesh.extents
    max_dim = max(float(ext.max()), 1.0)
    scale = 230.0 * f / max_dim

    def proj(pts):
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        px = (x - y) * 0.866 * scale + w * 0.5
        py = (x + y) * 0.45 * scale - z * 0.92 * scale + h * 0.68
        return np.stack([px, py], axis=-1)

    gsize = max(ext[0], ext[1], 40.0) * 0.65
    steps = np.linspace(-gsize, gsize, 7)
    for v in steps:
        p1 = proj(np.array([[v, -gsize, 0.0], [v, gsize, 0.0]]))
        p2 = proj(np.array([[-gsize, v, 0.0], [gsize, v, 0.0]]))
        draw.line([tuple(p1[0]), tuple(p1[1])], fill="#dfd0ad", width=2)
        draw.line([tuple(p2[0]), tuple(p2[1])], fill="#dfd0ad", width=2)

    tris = mesh.triangles
    norms = mesh.face_normals
    ctrs = mesh.triangles_center
    if len(tris) > 12000:
        idx = np.linspace(0, len(tris) - 1, 12000, dtype=int)
        tris, norms, ctrs = tris[idx], norms[idx], ctrs[idx]
    depth = ctrs[:, 0] + ctrs[:, 1] - ctrs[:, 2] * 0.5
    order = np.argsort(depth)
    flat = proj(tris.reshape(-1, 3)).reshape(-1, 3, 2)
    zmin, zmax = float(mesh.bounds[0][2]), max(float(mesh.bounds[1][2]), float(mesh.bounds[0][2]) + 1e-3)
    for i in order:
        nx, ny, nz = norms[i]
        k = 0.68 + 0.32 * max(0.0, min(1.0, (0.52 + 0.32 * nz - 0.18 * nx + 0.18 * ny)))
        frac = (ctrs[i][2] - zmin) / (zmax - zmin)
        r = int(min(255, (245 * (1 - 0.25 * frac)) * k))
        g = int(min(255, (68 + 150 * frac) * k))
        b = int(min(255, (154 * (1 - 0.4 * frac) + 40) * k))
        draw.polygon([tuple(flat[i][0]), tuple(flat[i][1]), tuple(flat[i][2])], fill=(r, g, b))

    draw.text((24, 20), f"{ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} mm" + (f" · {note}" if note else ""), fill="#102644", font=font)
    draw.text((24, h - 48), "Z=0 build plate", fill="#03735e", font=font)
    buf = io.BytesIO()
    im.save(buf, "PNG", compress_level=3)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _export_artifact(mesh: trimesh.Trimesh, out_dir: Path, title: str, source_name: str, orientation_note: str = "as-imported") -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    _lay_flat_z0(mesh)
    stl_path = out_dir / "model.stl"
    mesh.export(str(stl_path))
    raw = stl_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    rev = "rev-" + sha[:12]

    b = mesh.bounds
    ext = [round(float(x), 2) for x in mesh.extents]
    fits = all(ext[j] <= U1_MAX[j] for j in range(3))
    scale_pct = None
    if not fits:
        scale_pct = math.floor(min(U1_MAX[j] / max(ext[j], 1e-3) for j in range(3)) * 100.0)
    mask = (mesh.face_normals[:, 2] < -0.707) & (mesh.triangles_center[:, 2] > (b[0][2] + 0.6))
    ov = float(np.sum(mesh.area_faces[mask])) if mask.any() else 0.0
    preview_b64 = _render_preview(mesh, orientation_note)
    (out_dir / "preview.png").write_bytes(base64.b64decode(preview_b64))
    return {
        "ok": True,
        "revision": rev,
        "title": title,
        "source_file": source_name,
        "orientation": orientation_note,
        "stl_path": str(stl_path),
        "stl_sha256": sha,
        "stl_files": [{"path": str(stl_path), "sha256": sha, "slot": 1}],
        "preview_png_base64": preview_b64,
        "preview_version": 2,
        "inspection": {
            "extents_mm": ext,
            "watertight": bool(mesh.is_watertight),
            "faces": int(len(mesh.faces)),
            "fits_u1": fits,
            "suggested_scale_pct": scale_pct,
            "overhang_mm2": round(ov, 2),
            "needs_supports": ov > 12.0,
        },
    }


def open_file(query: str, out_dir: Path) -> dict:
    listing = list_files(query)
    if not listing["files"]:
        return {"ok": False, "error": f"No 3D model files found in {WORKSPACE}. Drop an .stl, .3mf, or .obj into ~/snappy-workspace/ on ex."}
    # Prefer exact filename match first, else top fuzzy match
    chosen = None
    ql = (query or "").strip().lower()
    for f in listing["files"]:
        if f["name"].lower() == ql or Path(f["name"]).stem.lower() == ql:
            chosen = f
            break
    if chosen is None:
        if query and listing["matched_count"] == 0:
            names = ", ".join(f["name"] for f in listing["files"][:8])
            return {"ok": False, "error": f"Couldn't find a file matching '{query}'. Available workspace files: {names}"}
        chosen = listing["files"][0]
    src = WORKSPACE / chosen["name"]
    mesh = _load_mesh(src)
    return _export_artifact(mesh, out_dir, Path(chosen["name"]).stem, chosen["name"], "upright")


def transform_model(req: dict) -> dict:
    stl_path = Path(req["stl_path"])
    out_dir = Path(req["out_dir"])
    title = str(req.get("title") or stl_path.stem)
    source_name = str(req.get("source_file") or stl_path.name)
    mesh = _load_mesh(stl_path)
    notes = []

    if req.get("flip_upside_down"):
        mat = trimesh.transformations.rotation_matrix(math.pi, [1, 0, 0])
        mesh.apply_transform(mat)
        notes.append("flipped upside down")

    face = (req.get("lay_flat_face") or "").strip().lower()
    face_rot = {
        "top": ([1, 0, 0], math.pi),
        "front": ([1, 0, 0], -math.pi / 2),
        "back": ([1, 0, 0], math.pi / 2),
        "left": ([0, 1, 0], math.pi / 2),
        "right": ([0, 1, 0], -math.pi / 2),
    }
    if face in face_rot:
        axis, ang = face_rot[face]
        mesh.apply_transform(trimesh.transformations.rotation_matrix(ang, axis))
        notes.append(f"{face} face flat")
    elif face == "auto":
        # Pick orientation with largest stable face normal pointing -Z
        try:
            tfm, _ = trimesh.poses.compute_stable_poses(mesh, n_samples=1)
            if len(tfm) > 0:
                mesh.apply_transform(tfm[0])
                notes.append("auto-oriented flat")
        except Exception:
            pass

    rot = req.get("rotate_deg")
    if isinstance(rot, list) and len(rot) == 3:
        rx, ry, rz = [math.radians(float(a)) for a in rot]
        if abs(rx) > 1e-6:
            mesh.apply_transform(trimesh.transformations.rotation_matrix(rx, [1, 0, 0]))
        if abs(ry) > 1e-6:
            mesh.apply_transform(trimesh.transformations.rotation_matrix(ry, [0, 1, 0]))
        if abs(rz) > 1e-6:
            mesh.apply_transform(trimesh.transformations.rotation_matrix(rz, [0, 0, 1]))
        notes.append(f"rot({rot[0]:.0f},{rot[1]:.0f},{rot[2]:.0f})")

    scale = req.get("scale")
    if scale is not None:
        if isinstance(scale, (int, float)) and float(scale) > 0:
            mesh.apply_scale(float(scale))
            notes.append(f"scale {float(scale):.2f}x")
        elif isinstance(scale, list) and len(scale) == 3:
            mesh.apply_scale([float(s) for s in scale])
            notes.append(f"scale {scale}")

    copies = int(req.get("copies") or 1)
    if copies > 1:
        copies = min(copies, 6)
        _lay_flat_z0(mesh)
        dx = float(mesh.extents[0]) + 8.0
        parts = []
        for i in range(copies):
            c = mesh.copy()
            c.apply_translation([i * dx, 0.0, 0.0])
            parts.append(c)
        mesh = trimesh.util.concatenate(parts)
        notes.append(f"{copies} copies")

    add_file = req.get("add_file")
    if add_file:
        lst = list_files(str(add_file))
        if lst["files"]:
            extra = _load_mesh(WORKSPACE / lst["files"][0]["name"])
            _lay_flat_z0(mesh)
            _lay_flat_z0(extra)
            shift = (float(mesh.extents[0]) + float(extra.extents[0])) / 2.0 + 10.0
            extra.apply_translation([shift, 0.0, 0.0])
            mesh = trimesh.util.concatenate([mesh, extra])
            notes.append(f"+ {lst['files'][0]['name']}")

    return _export_artifact(mesh, out_dir, title, source_name, ", ".join(notes) or "adjusted")


def render_existing(req: dict) -> dict:
    paths = req.get("paths") or [req["stl_path"]]
    cache = Path(req["stl_path"]).parent / "preview-light-v2.png"
    if cache.is_file():
        return {"ok": True, "preview_png_base64": base64.b64encode(cache.read_bytes()).decode("ascii")}
    meshes = [trimesh.load(str(p), force="mesh") for p in paths]
    mesh = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0]
    _lay_flat_z0(mesh)
    preview = _render_preview(mesh, str(req.get("orientation") or "upright"))
    tmp = cache.with_name(f".preview-light-v2-{os.getpid()}.tmp")
    tmp.write_bytes(base64.b64decode(preview))
    tmp.replace(cache)
    return {"ok": True, "preview_png_base64": preview}



# --- Multi-part 3MF assembly (components, external model files, slot groups) ---
_SLOT_COLORS = {
    1: (205, 25, 123),
    2: (89, 190, 53),
    3: (255, 147, 196),
    4: (50, 22, 49),
}

def _xml_local(tag: str) -> str:
    return tag.split("}")[-1]

def _3mf_matrix(text: str | None):
    M = np.eye(4)
    if not text:
        return M
    v = [float(x) for x in text.split()]
    if len(v) != 12:
        return M
    # 3MF stores the linear part column-wise, then translation.
    M[:3, 0] = v[0:3]
    M[:3, 1] = v[3:6]
    M[:3, 2] = v[6:9]
    M[:3, 3] = v[9:12]
    return M

def _mesh_from_element(mesh_el):
    verts, tris = [], []
    for ch in mesh_el:
        if _xml_local(ch.tag) == "vertices":
            for v in ch:
                verts.append([float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])])
        elif _xml_local(ch.tag) == "triangles":
            for t in ch:
                tris.append([int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"])])
    if not verts or not tris:
        return None
    return trimesh.Trimesh(vertices=np.array(verts, dtype=float), faces=np.array(tris, dtype=int), process=False)

def _load_3mf_parts(path: Path) -> list[dict]:
    import zipfile
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(path, "r") as zf:
        names = {n.lstrip("/"): n for n in zf.namelist() if n.lower().endswith(".model")}
        models = {}
        for key, n in names.items():
            models["/" + key] = ET.fromstring(zf.read(n))
        settings = {}
        colours = []
        if "Metadata/model_settings.config" in zf.namelist():
            cfg = ET.fromstring(zf.read("Metadata/model_settings.config"))
            for part in cfg.iter("part"):
                md = {m.attrib.get("key"): m.attrib.get("value") for m in part.findall("metadata")}
                settings[str(part.attrib.get("id"))] = {"name": md.get("name") or "", "extruder": md.get("extruder")}
        if "Metadata/project_settings.config" in zf.namelist():
            try:
                proj = json.loads(zf.read("Metadata/project_settings.config"))
                colours = list(proj.get("filament_colour") or [])
            except Exception:
                colours = []

    root_path = "/3D/3dmodel.model" if "/3D/3dmodel.model" in models else next(iter(models))

    def objects_of(model_path: str):
        root = models[model_path]
        out = {}
        for obj in root.iter():
            if _xml_local(obj.tag) != "object":
                continue
            mesh_el = next((c for c in obj if _xml_local(c.tag) == "mesh"), None)
            comps = []
            for ch in obj:
                if _xml_local(ch.tag) == "components":
                    comps.extend(c for c in ch if _xml_local(c.tag) == "component")
            out[obj.attrib.get("id")] = (_mesh_from_element(mesh_el) if mesh_el is not None else None, comps)
        return out

    cache = {k: objects_of(k) for k in models}

    def resolve(model_path: str, oid: str, parent):
        mesh, comps = cache[model_path][oid]
        found = []
        if mesh is not None and len(mesh.faces):
            m = mesh.copy()
            m.apply_transform(parent)
            found.append((str(oid), m))
        for c in comps:
            ext = None
            for k, v in c.attrib.items():
                if k == "path" or k.endswith("}path"):
                    ext = v
            child_path = ext or model_path
            if not child_path.startswith("/"):
                child_path = "/" + child_path
            found.extend(resolve(child_path, c.attrib["objectid"], parent @ _3mf_matrix(c.attrib.get("transform"))))
        return found

    root = models[root_path]
    items = [el for el in root.iter() if _xml_local(el.tag) == "item"]
    assembled = []
    for it in items:
        assembled.extend(resolve(root_path, it.attrib["objectid"], np.eye(4)))
        build = _3mf_matrix(it.attrib.get("transform"))
        # Keep the designed upright assembly. A build transform that turns the
        # model upside down (negative Z scale) is the saved plate pose, not the
        # model as designed; placement is recentered later anyway.
        if build[2, 2] >= 0:
            for _, m in assembled:
                m.apply_transform(build)

    if not assembled:
        # Fall back to raw meshes if the archive has no build/components.
        mesh = _load_3mf_stdlib(path)
        return [{"id": "1", "name": path.stem, "slot": 1, "mesh": mesh, "color": _SLOT_COLORS[1]}]

    parts = []
    for oid, mesh in assembled:
        meta = settings.get(str(oid), {})
        raw = meta.get("extruder")
        try:
            ext = int(raw) if raw is not None else 0
        except ValueError:
            ext = 0
        slot = 1 if ext <= 0 else min(ext, 4)
        color = _SLOT_COLORS.get(slot, _SLOT_COLORS[1])
        if 1 <= slot <= len(colours):
            hx = str(colours[slot - 1]).lstrip("#")
            if len(hx) >= 6:
                color = tuple(int(hx[i:i+2], 16) for i in (0, 2, 4))
        # Prefer the slicer's proven slot colours for preview readability when
        # the project palette is the source green set; still keep slot ids.
        color = _SLOT_COLORS.get(slot, color)
        parts.append({
            "id": str(oid),
            "name": meta.get("name") or f"part-{oid}",
            "slot": slot,
            "mesh": mesh,
            "color": color,
        })
    return parts

def _shade(rgb, k):
    return tuple(int(max(0, min(255, c * k))) for c in rgb)

def _render_preview_parts(parts: list[dict], note: str = "") -> str:
    from PIL import ImageFont
    w, h = 1280, 960
    im = Image.new("RGB", (w, h), "#fff3d0")
    draw = ImageDraw.Draw(im)
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:
        font = ImageFont.load_default()
    mesh = trimesh.util.concatenate([p["mesh"] for p in parts])
    ext = mesh.extents
    max_dim = max(float(ext.max()), 1.0)
    scale = 460.0 / max_dim

    def proj(pts):
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        px = (x - y) * 0.866 * scale + w * 0.5
        py = (x + y) * 0.45 * scale - z * 0.92 * scale + h * 0.68
        return np.stack([px, py], axis=-1)

    gsize = max(float(ext[0]), float(ext[1]), 40.0) * 0.65
    steps = np.linspace(-gsize, gsize, 7)
    for v in steps:
        p1 = proj(np.array([[v, -gsize, 0.0], [v, gsize, 0.0]]))
        p2 = proj(np.array([[-gsize, v, 0.0], [gsize, v, 0.0]]))
        draw.line([tuple(p1[0]), tuple(p1[1])], fill="#dfd0ad", width=2)
        draw.line([tuple(p2[0]), tuple(p2[1])], fill="#dfd0ad", width=2)

    faces = []
    for part in parts:
        m = part["mesh"]
        tris = m.triangles
        norms = m.face_normals
        ctrs = m.triangles_center
        for i in range(len(tris)):
            faces.append((tris[i], norms[i], ctrs[i], part["color"]))
    if len(faces) > 20000:
        faces = faces[:: max(1, len(faces)//20000)]
    depth = [float(c[0] + c[1] - c[2] * 0.5) for _, _, c, _ in faces]
    order = np.argsort(depth)
    for idx in order:
        tri, nrm, ctr, color = faces[idx]
        nx, ny, nz = nrm
        k = 0.62 + 0.38 * max(0.0, min(1.0, 0.55 + 0.35 * nz - 0.15 * nx + 0.15 * ny))
        flat = proj(tri)
        draw.polygon([tuple(flat[0]), tuple(flat[1]), tuple(flat[2])], fill=_shade(color, k))

    draw.text((24, 20), f"{ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} mm" + (f" · {note}" if note else ""), fill="#102644", font=font)
    slots = sorted({int(p["slot"]) for p in parts})
    draw.text((24, h - 48), "Z=0 build plate · slots " + ",".join(str(s) for s in slots), fill="#03735e", font=font)
    buf = io.BytesIO()
    im.save(buf, "PNG", compress_level=3)
    return base64.b64encode(buf.getvalue()).decode("ascii")

def _shared_lay_flat(meshes: list):
    combined = trimesh.util.concatenate(meshes)
    b = combined.bounds
    shift = [-(b[0][0] + b[1][0]) / 2.0, -(b[0][1] + b[1][1]) / 2.0, -b[0][2]]
    for m in meshes:
        m.apply_translation(shift)
    return shift

def _export_parts(parts: list[dict], out_dir: Path, title: str, source_name: str, orientation_note: str) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    meshes = [p["mesh"] for p in parts]
    _shared_lay_flat(meshes)
    combined = trimesh.util.concatenate(meshes)
    stl_path = out_dir / "model.stl"
    combined.export(str(stl_path))

    groups = {}
    for p in parts:
        groups.setdefault(int(p["slot"]), []).append(p["mesh"])
    stl_files = []
    for slot in sorted(groups):
        g = trimesh.util.concatenate(groups[slot]) if len(groups[slot]) > 1 else groups[slot][0]
        sp = out_dir / f"slot{slot}.stl"
        g.export(str(sp))
        stl_files.append({"path": str(sp), "sha256": hashlib.sha256(sp.read_bytes()).hexdigest(), "slot": slot})

    raw = stl_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    rev_src = sha + "".join(x["sha256"] for x in stl_files)
    rev = "rev-" + hashlib.sha256(rev_src.encode()).hexdigest()[:12]
    ext = [round(float(x), 2) for x in combined.extents]
    fits = all(ext[j] <= U1_MAX[j] for j in range(3))
    scale_pct = None
    if not fits:
        scale_pct = math.floor(min(U1_MAX[j] / max(ext[j], 1e-3) for j in range(3)) * 100.0)
    b = combined.bounds
    mask = (combined.face_normals[:, 2] < -0.707) & (combined.triangles_center[:, 2] > (b[0][2] + 0.6))
    ov = float(np.sum(combined.area_faces[mask])) if mask.any() else 0.0
    preview_b64 = _render_preview_parts(parts, orientation_note)
    (out_dir / "preview.png").write_bytes(base64.b64decode(preview_b64))
    sidecar = {
        "source_parts": len(parts),
        "roof_parts": sum(1 for p in parts if str(p.get("name", "")).startswith("Roof_")),
        "slots": sorted(groups),
        "names": [p.get("name") for p in parts],
        "slot_files": stl_files,
        "part_slots": [{"name": p.get("name"), "slot": p["slot"]} for p in parts],
    }
    (out_dir / "model.parts.json").write_text(json.dumps(sidecar, indent=2))
    return {
        "ok": True,
        "revision": rev,
        "title": title,
        "source_file": source_name,
        "orientation": orientation_note,
        "stl_path": str(stl_path),
        "stl_sha256": sha,
        "stl_files": stl_files,
        "preview_png_base64": preview_b64,
        "preview_version": 2,
        "part_count": len(parts),
        "roof_part_count": sidecar["roof_parts"],
        "slots_used": sidecar["slots"],
        "inspection": {
            "extents_mm": ext,
            "watertight": bool(combined.is_watertight),
            "faces": int(len(combined.faces)),
            "fits_u1": fits,
            "suggested_scale_pct": scale_pct,
            "overhang_mm2": round(ov, 2),
            "needs_supports": ov > 12.0,
            "part_count": len(parts),
            "roof_part_count": sidecar["roof_parts"],
            "slots_used": sidecar["slots"],
        },
    }

_prev_open_file = open_file
_prev_transform = transform_model
_prev_render_existing = render_existing

def open_file(query: str, out_dir: Path) -> dict:
    listing = list_files(query)
    if not listing["files"]:
        return {"ok": False, "error": f"No 3D model files found in {WORKSPACE}. Drop an .stl, .3mf, or .obj into ~/snappy-workspace/ on ex."}
    chosen = None
    ql = (query or "").strip().lower()
    for f in listing["files"]:
        if f["name"].lower() == ql or Path(f["name"]).stem.lower() == ql:
            chosen = f
            break
    if chosen is None:
        if query and listing["matched_count"] == 0:
            names = ", ".join(f["name"] for f in listing["files"][:8])
            return {"ok": False, "error": f"Couldn't find a file matching '{query}'. Available workspace files: {names}"}
        chosen = listing["files"][0]
    src = WORKSPACE / chosen["name"]
    if src.suffix.lower() == ".3mf":
        parts = _load_3mf_parts(src)
        if len(parts) > 1:
            return _export_parts(parts, out_dir, Path(chosen["name"]).stem, chosen["name"], "upright")
    return _prev_open_file(query, out_dir)

def _load_sidecar_parts(stl_path: Path) -> list[dict] | None:
    side = stl_path.parent / "model.parts.json"
    if not side.exists():
        return None
    data = json.loads(side.read_text())
    parts = []
    for item in data.get("slot_files") or []:
        mesh = trimesh.load(item["path"], force="mesh")
        slot = int(item["slot"])
        parts.append({"id": str(slot), "name": f"slot{slot}", "slot": slot, "mesh": mesh, "color": _SLOT_COLORS.get(slot, _SLOT_COLORS[1])})
    return parts or None

def transform_model(req: dict) -> dict:
    stl_path = Path(req["stl_path"])
    parts = _load_sidecar_parts(stl_path)
    if not parts:
        return _prev_transform(req)
    out_dir = Path(req["out_dir"])
    title = str(req.get("title") or stl_path.stem)
    source_name = str(req.get("source_file") or stl_path.name)
    notes = []
    if req.get("flip_upside_down"):
        mat = trimesh.transformations.rotation_matrix(math.pi, [1, 0, 0])
        for p in parts:
            p["mesh"].apply_transform(mat)
        notes.append("flipped upside down")
    face = (req.get("lay_flat_face") or "").strip().lower()
    face_rot = {
        "top": ([1, 0, 0], math.pi),
        "front": ([1, 0, 0], -math.pi / 2),
        "back": ([1, 0, 0], math.pi / 2),
        "left": ([0, 1, 0], math.pi / 2),
        "right": ([0, 1, 0], -math.pi / 2),
    }
    if face in face_rot:
        axis, ang = face_rot[face]
        mat = trimesh.transformations.rotation_matrix(ang, axis)
        for p in parts:
            p["mesh"].apply_transform(mat)
        notes.append(f"{face} face flat")
    rot = req.get("rotate_deg")
    if isinstance(rot, list) and len(rot) == 3:
        rx, ry, rz = [math.radians(float(a)) for a in rot]
        for axis, ang, val in (([1, 0, 0], rx, rot[0]), ([0, 1, 0], ry, rot[1]), ([0, 0, 1], rz, rot[2])):
            if abs(ang) > 1e-6:
                mat = trimesh.transformations.rotation_matrix(ang, axis)
                for p in parts:
                    p["mesh"].apply_transform(mat)
        notes.append(f"rot({rot[0]:.0f},{rot[1]:.0f},{rot[2]:.0f})")
    scale = req.get("scale")
    if scale is not None:
        if isinstance(scale, (int, float)) and float(scale) > 0:
            for p in parts:
                p["mesh"].apply_scale(float(scale))
            notes.append(f"scale {float(scale):.2f}x")
        elif isinstance(scale, list) and len(scale) == 3:
            for p in parts:
                p["mesh"].apply_scale([float(s) for s in scale])
            notes.append(f"scale {scale}")
    # Restore part names/counts from sidecar for reporting.
    side = json.loads((stl_path.parent / "model.parts.json").read_text())
    art = _export_parts(parts, out_dir, title, source_name, ", ".join(notes) or "adjusted")
    art["part_count"] = side.get("source_parts", art.get("part_count"))
    art["roof_part_count"] = side.get("roof_parts", art.get("roof_part_count"))
    art["inspection"]["part_count"] = art["part_count"]
    art["inspection"]["roof_part_count"] = art["roof_part_count"]
    side_out = json.loads((out_dir / "model.parts.json").read_text())
    side_out["source_parts"] = art["part_count"]
    side_out["roof_parts"] = art["roof_part_count"]
    side_out["names"] = side.get("names")
    (out_dir / "model.parts.json").write_text(json.dumps(side_out, indent=2))
    return art

def render_existing(req: dict) -> dict:
    stl_path = Path(req["stl_path"])
    parts = _load_sidecar_parts(stl_path)
    if not parts:
        return _prev_render_existing(req)
    cache = stl_path.parent / "preview-light-v2.png"
    if cache.is_file() and (stl_path.parent / "preview-colored.flag").is_file():
        return {"ok": True, "preview_png_base64": base64.b64encode(cache.read_bytes()).decode("ascii")}
    _shared_lay_flat([p["mesh"] for p in parts])
    preview = _render_preview_parts(parts, str(req.get("orientation") or "upright"))
    cache.write_bytes(base64.b64decode(preview))
    (stl_path.parent / "preview-colored.flag").write_text("1")
    return {"ok": True, "preview_png_base64": preview}



def recolor_parts(req: dict) -> dict:
    """Reassign filament slots for named part groups, keeping orientation and plate membership."""
    stl_path = Path(req["stl_path"])
    side_path = stl_path.parent / "model.parts.json"
    if not side_path.is_file():
        return {"ok": False, "error": "This model has no per-part filament map."}
    side = json.loads(side_path.read_text())
    src_name = str(req.get("source_file") or side.get("source_file") or "house.3mf")
    src = WORKSPACE / Path(src_name).name
    if not src.is_file():
        return {"ok": False, "error": f"Source file not found: {src_name}"}
    parts = _load_3mf_parts(src)
    mapping = _workspace_mapping(src)
    if mapping is not None:
        parts = _apply_workspace_mapping(parts, mapping)
    current = {str(x.get("name")): int(x.get("slot")) for x in (side.get("part_slots") or [])}
    names = side.get("names") or list(current)
    if names:
        keep = set(names)
        parts = [p for p in parts if p["name"] in keep]
    colors = mapping.get("slot_colors") if mapping else None
    palette = {}
    for i, hx in enumerate(colors or ["#D81B60", "#39FF14", "#F55A7C", "#000000"], start=1):
        palette[i] = _hex_rgb(hx)
    for p in parts:
        if p["name"] in current:
            p["slot"] = current[p["name"]]
        p["color"] = palette.get(int(p["slot"]), p["color"])

    groups = (mapping or {}).get("original_extruder_by_name") or {}
    def in_group(name, group):
        g = (group or "").strip().lower()
        nl = name.lower()
        if g in ("squares", "square", "speckles", "speckle", "all squares", "accent squares"):
            return "speckle" in nl
        if g in ("silk squares", "silk_squares", "pink squares", "extruder 2 squares"):
            return int(groups.get(name, -1)) == 2
        if g in ("green squares", "green_squares", "extruder 3 squares"):
            return int(groups.get(name, -1)) == 3
        if g in ("roof", "lid", "top"):
            return nl == "roof_base_and_lip" or nl.startswith("roof_base")
        if g in ("roof squares", "roof speckles"):
            return nl.startswith("roof_speckle")
        if g in ("body", "walls", "wall"):
            return nl.endswith("_wall")
        if g in ("eyes", "eye", "mouth", "face", "eyes and mouth"):
            return "eye" in nl or "mouth" in nl
        if g in ("body and roof", "shell"):
            return nl.endswith("_wall") or nl.startswith("roof_base")
        return g in nl

    def slot_for(color, slot):
        if slot in (1, 2, 3, 4):
            return int(slot)
        c = str(color or "").strip().lower()
        if any(k in c for k in ("black", "starlight")):
            return 4
        if "matte" in c and "pink" in c:
            return 3
        if any(k in c for k in ("green",)):
            return 2
        if any(k in c for k in ("silk", "pink")):
            return 1
        raise ValueError("Unknown color: " + str(color))

    changes = req.get("changes") or []
    if not changes and req.get("group"):
        changes = [{"group": req.get("group"), "color": req.get("color"), "slot": req.get("slot")}]
    applied = []
    for ch in changes:
        target = slot_for(ch.get("color"), ch.get("slot"))
        group = str(ch.get("group") or "")
        hit = [p for p in parts if in_group(p["name"], group)]
        if not hit:
            return {"ok": False, "error": f"No parts on this plate match group '{group}'."}
        for p in hit:
            p["slot"] = target
            p["color"] = palette.get(target, p["color"])
        applied.append({"group": group, "slot": target, "parts": len(hit), "names": [p["name"] for p in hit]})

    orientation = str(req.get("orientation") or "upright")
    if "flipped upside down" in orientation:
        mat = trimesh.transformations.rotation_matrix(math.pi, [1, 0, 0])
        for p in parts:
            p["mesh"].apply_transform(mat)
    meta = {
        "source_file": src.name,
        "source_parts": len(parts),
        "roof_parts": sum(1 for p in parts if str(p["name"]).startswith("Roof_")),
        "names": [p["name"] for p in parts],
        "part_slots": [{"name": p["name"], "slot": p["slot"]} for p in parts],
    }
    art = _save_mapped(parts, Path(req["out_dir"]), str(req.get("title") or src.stem), src.name, orientation, meta)
    art["part_names"] = meta["names"]
    art["color_changes"] = applied
    if False and mapping is not None and applied:
        side_map = src.with_name(src.name + ".slots.json")
        data = json.loads(side_map.read_text())
        by = data.setdefault("parts_by_name", {})
        changed = {n for ch in applied for n in ch["names"]}
        for p in parts:
            if p["name"] in changed:
                by[p["name"]] = int(p["slot"])
        tmp = side_map.with_suffix(side_map.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(side_map)
    art["part_slots"] = meta["part_slots"]
    if req.get("plate_number"):
        art["plate_number"] = req.get("plate_number")
        art["plate_label"] = req.get("plate_label")
    return art

def main():
    req = json.loads(sys.stdin.read() or "{}")
    action = req.get("action")
    try:
        if action == "list":
            out = list_files(str(req.get("query") or ""))
        elif action == "open":
            out = open_file(str(req.get("query") or req.get("filename") or ""), Path(req["out_dir"]))
        elif action == "render":
            out = render_existing(req)
        elif action == "transform":
            out = transform_model(req)
        else:
            out = {"ok": False, "error": f"Unknown workspace action: {action}"}
    except Exception as exc:
        out = {"ok": False, "error": str(exc)}
    print(json.dumps(out))




# --- Workspace slot-mapping sidecars ---
_unmapped_open_file = open_file
_unmapped_transform_model = transform_model
_unmapped_render_existing = render_existing

def _hex_rgb(value):
    h = str(value).lstrip("#")
    if len(h) < 6:
        raise ValueError("Invalid preview color: " + str(value))
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

def _workspace_mapping(path: Path):
    side = path.with_name(path.name + ".slots.json")
    if not side.is_file():
        return None
    m = json.loads(side.read_text())
    expected = m.get("source_sha256")
    if expected and hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"{side.name} does not match {path.name}; refusing to apply its slot mapping.")
    return m

def _apply_workspace_mapping(parts, mapping):
    by_name = mapping.get("parts_by_name") or {}
    ids = mapping.get("part_ids") or {}
    colors = mapping.get("slot_colors") or []
    for p in parts:
        name = p["name"]
        if name not in by_name:
            raise ValueError(f"No slot mapping for part {name}")
        if ids and str(p["id"]) in ids and ids[str(p["id"])] != name:
            raise ValueError(f"Slot mapping ID mismatch for part {p['id']}")
        slot = int(by_name[name])
        if slot not in (1, 2, 3, 4):
            raise ValueError(f"Invalid slot {slot} for part {name}")
        p["slot"] = slot
        p["color"] = _hex_rgb(colors[slot-1]) if len(colors) >= slot else _SLOT_COLORS[slot]
    return parts

def _render_mapped(parts, note=""):
    from PIL import ImageFont
    w, h = 1280, 960
    im = Image.new("RGB", (w, h), "#fff3d0")
    draw = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=26)
    combined = trimesh.util.concatenate([p["mesh"] for p in parts])
    ext = combined.extents
    scale = 370.0 / max(float(ext.max()), 1.0)

    # View the front (-Y) of the house from its front-left corner.
    def view(pts):
        q = np.asarray(pts, dtype=float).copy()
        q[..., 0] = -np.asarray(pts)[..., 0]
        q[..., 1] = -np.asarray(pts)[..., 1]
        return q

    def project_view(q):
        x, y, z = q[..., 0], q[..., 1], q[..., 2]
        return np.stack([(x-y)*0.866*scale+w*0.5,
                         (x+y)*0.45*scale-z*0.92*scale+h*0.74], axis=-1)

    def proj(pts):
        return project_view(view(pts))

    gsize = max(float(ext[0]), float(ext[1]), 40.0) * 0.65
    for v in np.linspace(-gsize, gsize, 7):
        for pts in ([[v,-gsize,0],[v,gsize,0]], [[-gsize,v,0],[gsize,v,0]]):
            q = proj(np.array(pts, dtype=float))
            draw.line([tuple(q[0]), tuple(q[1])], fill="#dfd0ad", width=2)

    alltris = []
    basecolors = []
    for p in parts:
        alltris.append(view(p["mesh"].triangles))
        basecolors.extend([p["color"]] * len(p["mesh"].faces))
    tris = np.concatenate(alltris)
    xy = project_view(tris)
    center = (xy.reshape(-1, 2).min(axis=0) + xy.reshape(-1, 2).max(axis=0)) / 2
    # Keep grid and model aligned; both use the same projection.

    depth_z = 0.9 / 0.92
    depths = tris[..., 0] + tris[..., 1] + depth_z * tris[..., 2]
    canvas = np.array(im)
    zbuf = np.full((h, w), -np.inf, dtype=np.float32)
    normals = np.cross(tris[:, 1]-tris[:, 0], tris[:, 2]-tris[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    light = np.array([0.15, 0.65, 0.75])
    light /= np.linalg.norm(light)

    for i in range(len(tris)):
        if lengths[i] < 1e-12:
            continue
        a, b, c = xy[i]
        xmin = max(0, int(np.floor(min(a[0], b[0], c[0]))))
        xmax = min(w-1, int(np.ceil(max(a[0], b[0], c[0]))))
        ymin = max(0, int(np.floor(min(a[1], b[1], c[1]))))
        ymax = min(h-1, int(np.ceil(max(a[1], b[1], c[1]))))
        if xmin > xmax or ymin > ymax:
            continue
        den = (b[1]-c[1])*(a[0]-c[0]) + (c[0]-b[0])*(a[1]-c[1])
        if abs(den) < 1e-9:
            continue
        xx = np.arange(xmin, xmax+1, dtype=np.float32)[None, :] + 0.5
        yy = np.arange(ymin, ymax+1, dtype=np.float32)[:, None] + 0.5
        w0 = ((b[1]-c[1])*(xx-c[0]) + (c[0]-b[0])*(yy-c[1])) / den
        w1 = ((c[1]-a[1])*(xx-c[0]) + (a[0]-c[0])*(yy-c[1])) / den
        w2 = 1.0-w0-w1
        zz = w0*depths[i, 0] + w1*depths[i, 1] + w2*depths[i, 2]
        region = zbuf[ymin:ymax+1, xmin:xmax+1]
        mask = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6) & (zz >= region)
        if not mask.any():
            continue
        n = normals[i] / lengths[i]
        shade = 0.72 + 0.28 * max(0.0, float(n @ light))
        col = tuple(int(min(255, v*shade)) for v in basecolors[i])
        canvas[ymin:ymax+1, xmin:xmax+1][mask] = col
        region[mask] = zz[mask]

    im = Image.fromarray(canvas)
    draw = ImageDraw.Draw(im)
    draw.text((24, 20), f"{ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} mm" + (f" · {note}" if note else ""), fill="#102644", font=font)
    draw.text((24, h-48), "Z=0 build plate", fill="#03735e", font=font)
    x = 220
    seen = {}
    for p in parts:
        seen[int(p["slot"])] = p["color"]
    for slot in sorted(seen):
        draw.rectangle((x, h-46, x+24, h-22), fill=tuple(seen[slot]), outline="#102644")
        draw.text((x+32, h-48), f"Slot {slot}", fill="#102644", font=font)
        x += 145
    buf = io.BytesIO()
    im.save(buf, "PNG", compress_level=3)
    return base64.b64encode(buf.getvalue()).decode("ascii")

def _save_mapped(parts, out_dir, title, source_name, note, meta):
    art = _export_parts_mapped_base(parts, out_dir, title, source_name, note)
    preview = _render_mapped(parts, note)
    (out_dir / "preview.png").write_bytes(base64.b64decode(preview))
    art["preview_png_base64"] = preview
    side_path = out_dir / "model.parts.json"
    side = json.loads(side_path.read_text())
    side["mapped_preview"] = True
    side["slot_colors"] = {str(p["slot"]): list(p["color"]) for p in parts}
    if meta:
        for k in ("source_parts", "roof_parts", "names", "part_slots"):
            if k in meta:
                side[k] = meta[k]
    side_path.write_text(json.dumps(side, indent=2))
    art["part_count"] = side["source_parts"]
    art["roof_part_count"] = side["roof_parts"]
    art["inspection"]["part_count"] = art["part_count"]
    art["inspection"]["roof_part_count"] = art["roof_part_count"]
    art["slot_mapping"] = "workspace sidecar"
    return art

_export_parts_mapped_base = None

def open_file(query: str, out_dir: Path) -> dict:
    listing = list_files(query)
    chosen = None
    ql = (query or "").strip().lower()
    for f in listing.get("files", []):
        if f["name"].lower() == ql or Path(f["name"]).stem.lower() == ql:
            chosen = f
            break
    if chosen is None and listing.get("files") and (not query or listing.get("matched_count", 0)):
        chosen = listing["files"][0]
    if chosen:
        src = WORKSPACE / chosen["name"]
        mapping = _workspace_mapping(src)
        if mapping is not None:
            if src.suffix.lower() != ".3mf":
                raise ValueError("Slot-mapping sidecars require a 3MF file.")
            parts = _apply_workspace_mapping(_load_3mf_parts(src), mapping)
            return _save_mapped(parts, out_dir, src.stem, src.name, "upright", None)
    return _unmapped_open_file(query, out_dir)

def _mapped_load(path):
    side_path = path.parent / "model.parts.json"
    if not side_path.is_file():
        return None, None
    side = json.loads(side_path.read_text())
    if not side.get("mapped_preview"):
        return None, None
    parts = _load_sidecar_parts(path)
    for p in parts:
        p["color"] = tuple(side["slot_colors"][str(p["slot"])])
    return parts, side

_render_preview_parts_unmapped = _render_preview_parts

def _export_parts_mapped_base(parts, out_dir, title, source_name, note):
    global _render_preview_parts
    _render_preview_parts = lambda parts, note="": ""
    try:
        return _export_parts(parts, out_dir, title, source_name, note)
    finally:
        _render_preview_parts = _render_preview_parts_unmapped
# The base export above resolves the renderer at runtime.
def transform_model(req: dict) -> dict:
    path = Path(req["stl_path"])
    parts, side = _mapped_load(path)
    if not parts:
        return _unmapped_transform_model(req)
    meshes = [p["mesh"] for p in parts]
    notes = []

    def rotate(axis, angle):
        mat = trimesh.transformations.rotation_matrix(angle, axis)
        for m in meshes:
            m.apply_transform(mat)

    if req.get("flip_upside_down"):
        rotate([1, 0, 0], math.pi)
        notes.append("flipped upside down")
    faces = {
        "top": ([1,0,0], math.pi),
        "front": ([1,0,0], -math.pi/2),
        "back": ([1,0,0], math.pi/2),
        "left": ([0,1,0], math.pi/2),
        "right": ([0,1,0], -math.pi/2),
    }
    face = (req.get("lay_flat_face") or "").strip().lower()
    if face in faces:
        rotate(*faces[face])
        notes.append(f"{face} face flat")
    rot = req.get("rotate_deg")
    if isinstance(rot, list) and len(rot) == 3:
        for axis, value in zip(([1,0,0],[0,1,0],[0,0,1]), rot):
            if abs(float(value)) > 1e-6:
                rotate(axis, math.radians(float(value)))
        if any(abs(float(v)) > 1e-6 for v in rot):
            notes.append(f"rot({rot[0]:.0f},{rot[1]:.0f},{rot[2]:.0f})")

    scale = req.get("scale")
    if scale is not None:
        vals = [float(scale)]*3 if isinstance(scale, (int,float)) else [float(v) for v in scale]
        if len(vals) != 3 or any(not math.isfinite(v) or v <= 0 for v in vals):
            raise ValueError("Scale must be a positive number.")
        original = "flipped upside down" in str(req.get("orientation") or "")
        for m in meshes:
            m.apply_scale(vals)
        if isinstance(scale, (int,float)):
            notes.append(f"scale {float(scale):.2f}x")
        else:
            notes.append(f"scale {scale}")

    copies = min(6, int(req.get("copies") or 1))
    if copies > 1:
        combined = trimesh.util.concatenate(meshes)
        dx = float(combined.extents[0]) + 8.0
        for p in parts:
            group = []
            for i in range(copies):
                c = p["mesh"].copy()
                c.apply_translation([i*dx, 0, 0])
                group.append(c)
            p["mesh"] = trimesh.util.concatenate(group)
        notes.append(f"{copies} copies")
    if req.get("add_file"):
        listing = list_files(str(req["add_file"]))
        if not listing["files"] or not listing.get("matched_count"):
            raise ValueError("Could not find the additional workspace file.")
        extra_path = WORKSPACE / listing["files"][0]["name"]
        combined = trimesh.util.concatenate([p["mesh"] for p in parts])
        mapping = _workspace_mapping(extra_path)
        if mapping is not None:
            extra = _apply_workspace_mapping(_load_3mf_parts(extra_path), mapping)
        else:
            em = _load_mesh(extra_path)
            extra = [{"id":"extra","name":extra_path.stem,"slot":1,"mesh":em,
                      "color":tuple(side["slot_colors"].get("1", _SLOT_COLORS[1]))}]
        _shared_lay_flat([p["mesh"] for p in extra])
        extra_combined = trimesh.util.concatenate([p["mesh"] for p in extra])
        shift = (float(combined.extents[0])+float(extra_combined.extents[0]))/2.0+10.0
        cx = (combined.bounds[0][0]+combined.bounds[1][0])/2
        for p in extra:
            p["mesh"].apply_translation([cx+shift, 0, combined.bounds[0][2]])
            for old in parts:
                if old["slot"] == p["slot"]:
                    p["color"] = old["color"]
            parts.append(p)
        notes.append("+ " + extra_path.name)

    previous = str(req.get("orientation") or "")
    if req.get("scale") is not None and not req.get("flip_upside_down") and (not face or face in ("auto", "bottom")):
        if previous.startswith("flipped upside down"):
            notes.insert(0, "flipped upside down")
    elif req.get("flip_upside_down"):
        if previous.startswith("flipped upside down"):
            notes[0] = "upright"
    return _save_mapped(parts, Path(req["out_dir"]), str(req.get("title") or path.stem),
                        str(req.get("source_file") or path.name), ", ".join(notes) or "adjusted", side)


def render_starter(path, title, note="upright"):
    from PIL import ImageFont
    mesh = trimesh.load(str(path), force="mesh")
    w, h = 1280, 960
    tris = np.asarray(mesh.triangles, dtype=float)
    heart = "heart" in str(title).lower()
    if heart:
        right = np.array([1.0, 0.0, 0.0])
        elev = math.radians(68)
        toward = np.array([0.0, -math.cos(elev), math.sin(elev)])
    else:
        az = math.radians(-25)
        elev = math.radians(18)
        toward = np.array([math.sin(az)*math.cos(elev), -math.cos(az)*math.cos(elev), math.sin(elev)])
        right = np.array([math.cos(az), math.sin(az), 0.0])
    up = np.cross(toward, right)

    proj = np.stack([tris @ right, -(tris @ up)], axis=-1)
    depth = tris @ toward
    lo = proj.reshape(-1, 2).min(axis=0)
    hi = proj.reshape(-1, 2).max(axis=0)
    scale = min(1080.0 / max(hi[0]-lo[0], 1e-6), 780.0 / max(hi[1]-lo[1], 1e-6))
    xy = (proj - (lo+hi)/2) * scale + np.array([w/2, h/2])

    canvas = np.empty((h, w, 3), dtype=np.uint8)
    canvas[:] = (255, 243, 208)
    zbuf = np.full((h, w), -np.inf, dtype=np.float32)
    normals = np.cross(tris[:, 1]-tris[:, 0], tris[:, 2]-tris[:, 0])
    lens = np.linalg.norm(normals, axis=1)
    light = toward * 0.65 - right * 0.35 + up * 0.65
    light /= np.linalg.norm(light)
    unit = normals / np.maximum(lens[:, None], 1e-12)
    visible = (unit @ toward) > 0
    shades = np.clip(0.43 + 0.57*np.maximum(unit @ light, 0), 0, 1)
    base = np.array([239, 108, 165] if heart else [65, 157, 185], dtype=float)

    for i in np.flatnonzero(visible & (lens > 1e-12)):
        a, b, c = xy[i]
        xmin=max(0,int(math.floor(min(a[0],b[0],c[0]))))
        xmax=min(w-1,int(math.ceil(max(a[0],b[0],c[0]))))
        ymin=max(0,int(math.floor(min(a[1],b[1],c[1]))))
        ymax=min(h-1,int(math.ceil(max(a[1],b[1],c[1]))))
        if xmin>xmax or ymin>ymax:
            continue
        den=(b[1]-c[1])*(a[0]-c[0])+(c[0]-b[0])*(a[1]-c[1])
        if abs(den)<1e-10:
            continue
        xx=np.arange(xmin,xmax+1,dtype=np.float32)[None,:]+.5
        yy=np.arange(ymin,ymax+1,dtype=np.float32)[:,None]+.5
        w0=((b[1]-c[1])*(xx-c[0])+(c[0]-b[0])*(yy-c[1]))/den
        w1=((c[1]-a[1])*(xx-c[0])+(a[0]-c[0])*(yy-c[1]))/den
        w2=1-w0-w1
        dz=depth[i]
        zz=w0*dz[0]+w1*dz[1]+w2*dz[2]
        reg=zbuf[ymin:ymax+1,xmin:xmax+1]
        mask=(w0>=-1e-6)&(w1>=-1e-6)&(w2>=-1e-6)&(zz>=reg)
        if mask.any():
            reg[mask]=zz[mask]
            canvas[ymin:ymax+1,xmin:xmax+1][mask]=np.clip(base*shades[i],0,255).astype(np.uint8)

    im=Image.fromarray(canvas)
    draw=ImageDraw.Draw(im)
    font=ImageFont.load_default(size=26)
    ext=mesh.extents
    draw.text((24,20),f"{ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} mm · {note}",fill="#102644",font=font)
    buf=io.BytesIO()
    im.save(buf,"PNG",compress_level=3)
    return base64.b64encode(buf.getvalue()).decode("ascii")

def render_existing(req: dict) -> dict:
    if req.get("starter_title"):
        try:
            preview = render_starter(req["stl_path"], req["starter_title"], str(req.get("orientation") or "upright"))
            cache = Path(req["stl_path"]).parent / "preview-light-v2.png"
            cache.write_bytes(base64.b64decode(preview))
            return {"ok": True, "preview_png_base64": preview}
        except Exception as exc:
            print("Starter preview:", exc, file=sys.stderr)
    parts, side = _mapped_load(Path(req["stl_path"]))
    if not parts:
        return _unmapped_render_existing(req)
    return {"ok": True, "preview_png_base64": _render_mapped(parts, str(req.get("orientation") or "upright"))}



# --- Multi-plate & alias-aware workspace extensions ---
_base_list_files = list_files
_base_main = main

def list_files(query: str = "") -> dict:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    items = []
    qtoks = _tokens(query or "")
    ql = (query or "").strip().lower()
    for p in sorted(WORKSPACE.iterdir()):
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_EXTS:
            continue
        st = p.stat()
        meta = {}
        side = p.with_name(p.name + ".slots.json")
        if side.is_file():
            try:
                m = json.loads(side.read_text())
                by_name = m.get("parts_by_name") or {}
                roof_n = sum(1 for k in by_name if k.lower().startswith("roof_"))
                meta = {
                    "aliases": m.get("aliases") or [],
                    "description": m.get("description") or "",
                    "part_count": len(by_name),
                    "roof_part_count": roof_n,
                    "body_part_count": len(by_name) - roof_n,
                }
            except Exception:
                pass
        score = 0
        if qtoks:
            ntoks = _tokens(p.stem)
            for al in meta.get("aliases") or []:
                ntoks |= _tokens(al)
            ntoks |= _tokens(meta.get("description") or "")
            overlap = qtoks & ntoks
            sub = sum(1 for qt in qtoks if qt in p.name.lower() or any(qt in al.lower() for al in (meta.get("aliases") or [])))
            exact_alias = 25 if ql and any(ql == al.lower() for al in (meta.get("aliases") or [])) else 0
            score = len(overlap) * 10 + sub * 3 + exact_alias
        item = {
            "name": p.name,
            "ext": p.suffix.lower(),
            "bytes": st.st_size,
            "mtime": int(st.st_mtime),
            "score": score,
        }
        if meta:
            item.update(meta)
        items.append(item)
    if qtoks:
        matched = [x for x in items if x["score"] > 0]
        matched.sort(key=lambda x: (-x["score"], -x["mtime"]))
        return {"ok": True, "workspace": str(WORKSPACE), "query": query, "files": matched or items, "matched_count": len(matched)}
    items.sort(key=lambda x: -x["mtime"])
    return {"ok": True, "workspace": str(WORKSPACE), "files": items, "matched_count": len(items)}


def _match_part_group(name: str, group: str, part_names: list[str] | None = None) -> bool:
    if part_names:
        low = {n.lower() for n in part_names}
        return name.lower() in low
    g = (group or "roof").strip().lower()
    nl = name.lower()
    if g in ("roof", "top", "lid", "roof_*"):
        return nl.startswith("roof_") or "roof" in nl
    if g in ("body", "walls", "base", "main", "main body"):
        return not (nl.startswith("roof_") or "roof" in nl)
    if g in ("speckles", "speckle"):
        return "speckle" in nl
    if g in ("face", "eyes", "mouth"):
        return any(k in nl for k in ("eye", "mouth"))
    return g in nl


def split_parts(req: dict) -> dict:
    src_name = str(req.get("source_file") or "")
    if not src_name and req.get("stl_path"):
        sp = Path(req["stl_path"]).parent / "model.parts.json"
        if sp.is_file():
            src_name = str(json.loads(sp.read_text()).get("source_file") or "")
    if not src_name:
        listing = list_files("house")
        if listing.get("files"):
            src_name = listing["files"][0]["name"]
    src = WORKSPACE / src_name
    if not src.is_file() or src.suffix.lower() != ".3mf":
        return {"ok": False, "error": f"Multi-part 3MF source not found: {src_name}"}

    parts = _load_3mf_parts(src)
    mapping = _workspace_mapping(src)
    if mapping is not None:
        parts = _apply_workspace_mapping(parts, mapping)

    group = str(req.get("group") or "roof")
    explicit_names = req.get("part_names") if isinstance(req.get("part_names"), list) else None
    p2_parts = [p for p in parts if _match_part_group(p["name"], group, explicit_names)]
    p1_parts = [p for p in parts if not _match_part_group(p["name"], group, explicit_names)]
    if not p2_parts or not p1_parts:
        return {"ok": False, "error": f"Split group '{group}' did not divide the {len(parts)} parts (matched {len(p2_parts)}, remaining {len(p1_parts)})."}

    out_dir = Path(req["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    p1_flip = bool(req.get("plate1_flip", False))
    p2_flip = bool(req.get("plate2_flip", False))
    p1_label = str(req.get("plate1_label") or ("Body" if group.lower() in ("roof", "top", "lid") else "Remaining"))
    p2_label = str(req.get("plate2_label") or ("Roof" if group.lower() in ("roof", "top", "lid") else group.title()))

    def _export_group(grp, subdir, title, flip):
        if flip:
            mat = trimesh.transformations.rotation_matrix(math.pi, [1, 0, 0])
            for item in grp:
                item["mesh"].apply_transform(mat)
        note = "flipped upside down" if flip else "upright"
        meta = {
            "source_file": src.name,
            "source_parts": len(grp),
            "roof_parts": sum(1 for item in grp if item["name"].lower().startswith("roof_")),
            "names": [item["name"] for item in grp],
            "part_slots": [{"name": item["name"], "slot": item["slot"]} for item in grp],
        }
        if mapping is not None:
            art = _save_mapped(grp, subdir, title, src.name, note, meta)
        else:
            art = _export_parts(grp, subdir, title, src.name, note)
        art["part_names"] = meta["names"]
        return art

    stem = src.stem
    art1 = _export_group(p1_parts, out_dir / "plate1", f"{stem} (Plate 1: {p1_label})", p1_flip)
    art2 = _export_group(p2_parts, out_dir / "plate2", f"{stem} (Plate 2: {p2_label})", p2_flip)
    art1["plate_number"] = 1
    art1["plate_label"] = p1_label
    art2["plate_number"] = 2
    art2["plate_label"] = p2_label
    return {
        "ok": True,
        "source_file": src.name,
        "plate1": art1,
        "plate2": art2,
    }


def main():
    req = json.loads(sys.stdin.read() or "{}")
    action = req.get("action")
    try:
        if action == "list":
            out = list_files(str(req.get("query") or ""))
        elif action == "open":
            out = open_file(str(req.get("query") or req.get("filename") or ""), Path(req["out_dir"]))
        elif action == "render":
            out = render_existing(req)
        elif action == "transform":
            out = transform_model(req)
        elif action == "split_parts":
            out = split_parts(req)
        elif action == "recolor_parts":
            out = recolor_parts(req)
        else:
            out = {"ok": False, "error": f"Unknown workspace action: {action}"}
    except Exception as exc:
        out = {"ok": False, "error": str(exc)}
    print(json.dumps(out))

if __name__ == "__main__":
    main()
