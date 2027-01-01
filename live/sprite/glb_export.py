
import json, struct, sys, hashlib, os
from pathlib import Path
import numpy as np
import trimesh

ROOT = Path(os.environ.get("SNAPPY_LIVE_ROOT", str(Path(__file__).resolve().parent)))
CACHE = ROOT / "model-glb"
DEFAULT_COLORS = {1: "#EF86B6", 2: "#43A047", 3: "#111111", 4: "#F5F5F5"}

def find_artifact(rev):
    best = None
    def scan(o):
        nonlocal best
        if isinstance(o, dict):
            if o.get("revision") == rev and o.get("stl_path"):
                best = o
                return
            for v in o.values():
                if best is None:
                    scan(v)
        elif isinstance(o, list):
            for v in o:
                if best is None:
                    scan(v)
    files = sorted((ROOT / "sessions").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files:
        try:
            scan(json.loads(p.read_text()))
        except Exception:
            pass
        if best is not None:
            return best
    return None

def hex_of(c):
    if isinstance(c, str):
        return c if c.startswith("#") else "#" + c
    if isinstance(c, (list, tuple)) and len(c) >= 3:
        return "#%02X%02X%02X" % tuple(int(x) for x in c[:3])
    return None

def export(rev):
    if not rev.startswith("rev-") or len(rev) != 16 or any(ch not in "0123456789abcdef" for ch in rev[4:]):
        return {"ok": False, "error": "bad revision"}
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / (rev + ".glb")
    meta_p = CACHE / (rev + ".json")
    if out.is_file() and meta_p.is_file():
        m = json.loads(meta_p.read_text())
        m["cached"] = True
        m["path"] = str(out)
        return m
    art = find_artifact(rev)
    if not art:
        return {"ok": False, "error": "revision not found"}
    stl = Path(art["stl_path"])
    groups = []
    side = stl.parent / "model.parts.json"
    colors = {}
    if side.is_file():
        sd = json.loads(side.read_text())
        for k, v in (sd.get("slot_colors") or {}).items():
            h = hex_of(v)
            if h:
                colors[int(k)] = h
        for item in sd.get("slot_files") or []:
            p = Path(item["path"])
            if not p.is_file():
                p = stl.parent / ("slot%d.stl" % int(item["slot"]))
            if p.is_file():
                groups.append((int(item["slot"]), trimesh.load(p, force="mesh")))
    if not groups:
        groups.append((1, trimesh.load(stl, force="mesh")))
    # Printer coordinates are Z-up; glTF is Y-up. Rotate -90 deg about X: (x, y, z) -> (x, z, -y).
    rot = trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0])
    scene = trimesh.Scene()
    slots = []
    tris = 0
    allb = []
    for slot, mesh in groups:
        if mesh is None or len(mesh.faces) == 0:
            continue
        mesh = mesh.copy()
        mesh.apply_transform(rot)
        col = colors.get(slot) or DEFAULT_COLORS.get(slot, "#EF86B6")
        rgb = [int(col.lstrip("#")[i:i+2], 16) for i in (0, 2, 4)]
        mesh.visual = trimesh.visual.ColorVisuals(mesh, face_colors=rgb + [255])
        name = "slot%d" % slot
        scene.add_geometry(mesh, node_name=name, geom_name=name)
        slots.append({"slot": slot, "color": col, "triangles": int(len(mesh.faces))})
        tris += int(len(mesh.faces))
        allb.append(mesh.bounds)
    if not allb:
        return {"ok": False, "error": "empty mesh"}
    data = scene.export(file_type="glb")
    decimated = False
    if len(data) > 5_000_000:
        scene2 = trimesh.Scene()
        for slot, mesh in groups:
            try:
                m2 = mesh.simplify_quadric_decimation(face_count=max(2000, len(mesh.faces) // 4))
            except Exception:
                m2 = mesh
            m2 = m2.copy()
            m2.apply_transform(rot)
            col = colors.get(slot) or DEFAULT_COLORS.get(slot, "#EF86B6")
            rgb = [int(col.lstrip("#")[i:i+2], 16) for i in (0, 2, 4)]
            m2.visual = trimesh.visual.ColorVisuals(m2, face_colors=rgb + [255])
            scene2.add_geometry(m2, node_name="slot%d" % slot, geom_name="slot%d" % slot)
        data = scene2.export(file_type="glb")
        decimated = True
    tmp = out.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(out)
    b = np.vstack(allb)
    meta = {
        "ok": True, "revision": rev, "title": art.get("title"), "plate": art.get("plate_number"),
        "plate_label": art.get("plate_label"), "orientation": art.get("orientation"),
        "bytes": len(data), "triangles": tris, "slots": slots, "decimated": decimated,
        "bounds_y_up": [b.min(axis=0).tolist(), b.max(axis=0).tolist()],
        "sha256": hashlib.sha256(data).hexdigest(), "cached": False, "path": str(out),
    }
    meta_p.write_text(json.dumps(meta))
    return meta

if __name__ == "__main__":
    print(json.dumps(export(sys.argv[1] if len(sys.argv) > 1 else "")))
