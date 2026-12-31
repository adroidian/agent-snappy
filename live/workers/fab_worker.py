#!/usr/bin/env python3
"""Snappy 3D kit shortcut worker on the hosted Sprite (pendant, ornament, snowflake)."""
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.environ.get("SNAPPY_KIT_DIR", f"/home/sprite/workshop/snappy"))
import fabrication

def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()

def extract_stls(result: dict, out_dir: Path) -> list[Path]:
    found = []
    for f in (result.get("files") or []):
        if str(f).lower().endswith(".stl"):
            p = Path(f)
            found.append(p if p.is_absolute() else (out_dir / p).resolve())
    if not found and result.get("file") and str(result["file"]).lower().endswith(".stl"):
        p = Path(result["file"])
        found.append(p if p.is_absolute() else (out_dir / p).resolve())
    if not found:
        raise ValueError(f"No STL file in recipe output: {result}")
    return found

def main():
    req = json.loads(sys.stdin.read())
    action = req["action"]
    out_dir = Path(req["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    os.environ["SNAPPY_WORKSPACE"] = str(out_dir)
    os.chdir(out_dir)

    if action == "make_pendant":
        name = str(req.get("name") or "workshop-pendant")[:40]
        diameter = float(req.get("diameter_mm", 34.0))
        if not (20.0 <= diameter <= 60.0):
            raise ValueError(f"diameter_mm must be between 20 and 60, got {diameter}")
        res = fabrication.run_recipe("first_rain", name=name, diameter=diameter)
        params = {"name": name, "diameter_mm": diameter}
        recipe = "first_rain"
    elif action == "make_ornament":
        name = str(req.get("name") or "workshop-ornament")[:40]
        initial = req.get("initial") or None
        bold = bool(req.get("bold", False))
        res = fabrication.design_ornament(name=name, initial=initial, bold=bold)
        params = {"name": name, "initial": initial, "bold": bold}
        recipe = "ornament"
    elif action == "make_snowflake":
        name = str(req.get("name") or "workshop-snowflake")[:40]
        res = fabrication.run_recipe("first_snow", name=name)
        params = {"name": name}
        recipe = "first_snow"
    else:
        raise ValueError(f"Unknown fabrication action: {action}")

    stls = extract_stls(res, out_dir)
    stl_path = stls[0]
    insp = fabrication.inspect_model(str(stl_path))
    rend = fabrication.render_model(str(stl_path))

    preview_path = None
    for k in ("image", "file", "preview", "path"):
        v = rend.get(k)
        if isinstance(v, str) and v.lower().endswith(".png"):
            preview_path = Path(v)
            break
    if not preview_path:
        for f in (rend.get("files") or []) + (res.get("files") or []):
            if str(f).lower().endswith(".png"):
                preview_path = Path(f)
                break
    if preview_path and not preview_path.is_absolute():
        preview_path = (out_dir / preview_path).resolve()

    stl_files = [{"path": str(p), "sha256": sha256_file(p), "slot": min(i + 1, 4)} for i, p in enumerate(stls)]
    combined_sha = hashlib.sha256("".join(x["sha256"] for x in stl_files).encode()).hexdigest() if len(stl_files) > 1 else stl_files[0]["sha256"]
    rev = f"rev-{combined_sha[:12]}"
    preview_b64 = base64.b64encode(preview_path.read_bytes()).decode("ascii") if (preview_path and preview_path.exists()) else None

    print(json.dumps({
        "ok": True,
        "recipe": recipe,
        "params": params,
        "revision": rev,
        "stl_path": str(stl_path),
        "stl_sha256": combined_sha,
        "stl_files": stl_files,
        "inspection": insp,
        "preview_base64": preview_b64,
        "preview_mime": "image/png" if preview_b64 else None,
    }))

if __name__ == "__main__":
    main()
