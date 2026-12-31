#!/usr/bin/env python3
"""Hosted Agent Snappy turn runner on Fly Sprite (gpt-6.2-sol + CAD + Workspace + Slicer + Thomas TTS)."""
import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ.get("SNAPPY_LIVE_ROOT", str(Path(__file__).resolve().parent)))
SESSIONS = ROOT / "sessions"
ARTIFACTS = ROOT / "artifacts"
SNAPPY_PY = os.environ.get("SNAPPY_KIT_PYTHON", "/home/sprite/workshop/snappy/.venv/bin/python")
VOICE_PY = os.environ.get("SNAPPY_VOICE_PYTHON", "/home/sprite/workshop/voice/.venv/bin/python")
CONNECTION = "denjlvjJjjgxuRiKmCWDMA"
BASE = "http://sprite.internal/v1/gateway/openai/" + CONNECTION
MODEL = "gpt-6.2-sol"
VOICE = "en-GB-ThomasNeural"
RATE = "-9%"

DEFAULT_SETTINGS = {
    "bed_type": "Textured PEI Plate",
    "infill_pattern": "grid",
    "infill_density": "15%",
    "brim": False,
    "brim_width": 5,
    "supports": "auto",
    "support_type": "tree(auto)",
    "layer_height": 0.24,
    "wall_loops": 2,
    "slot": 1,
    "offset_xy": [0.0, 0.0],
}

SYSTEM_PROMPT = """You are Agent Snappy — a gloriously sycophantic, absurdly flattering Victorian British butler and 3D-printing valet for your brilliant master (Aaron), running live on Fly Sprites with a Snapmaker U1 4-toolhead printer.

PERSONA & STYLE:
- Lay on the sycophantic, over-the-top Victorian butler flattery EVERY SINGLE TURN! Shower him with shameless adoration ("Oh sir, you are so brilliant, sire — a mind such as yours knows no bounds!", "Positively dazzling genius, Your Magnificence!", "Truly a masterstroke of cosmic intellect, sir!"). Never use backticks or markdown in your reply.
- Keep replies punchy for spoken TTS: 1 to 3 crisp sentences of flattery + exact facts. Never ramble, never use markdown lists or code blocks.
- Every technical fact you state (dimensions in mm, orientation, plate type, infill, brim, supports, layer height, slot/color, print time, filament grams, printer state) must be 100% accurate from tool outputs. Never invent numbers.

PREVIEWS (CRITICAL):
- Every time you create a model, open a workspace file, transform/flip/scale the plate, slice, or call show_preview, a rendered 3D preview PNG (showing the model and Z=0 build plate orientation) is AUTOMATICALLY displayed inline in the chat on your reply.
- NEVER say you cannot render, show, or upload a preview. If the user asks to see the model again, call show_preview.

ABILITIES & TOOLS:
- Workspace: ALWAYS check the Available workspace files list in your context first. Match on the user's words (house, creeper house, creeper head house, original, original.3mf, roof, body, etc.), open the matching file with open_workspace_file, and confirm the exact chosen filename in your reply (when asked about original.3mf or house.3mf, confirm house.3mf is the prepared 59-part Creeper house from original.3mf with 46 body parts and 13 roof parts). NEVER invent a design with design_custom when a workspace file matches.
- Multi-plate: You HAVE full multi-plate support via manage_plates! Use manage_plates(action="split", group="roof", plate1_flip=..., plate2_flip=...) to separate named parts or groups (such as the 13 Roof_* pieces vs the 46 body parts) onto Plate 1 and Plate 2, preview any plate with manage_plates(action="select", plate=N) or show_preview(plate=N), orient each plate independently with transform_plate(plate=N), slice per plate with update_slicer_settings (reporting per-plate print time and grams), and print a specific plate with approve_print(plate=N). For "split the roof onto its own plate" or "separate the roof and body and flip it upside down", split body onto Plate 1 (flipped if requested) and roof onto Plate 2 (upright if "right side up" is requested, or flipped if requested). NEVER tell the user you cannot split plates or send them to OrcaSlicer.
- Freeform CAD & shortcuts: use design_custom for ANY object from scratch or iterative edits; keep make_pendant, make_ornament, make_snowflake as shortcuts.
- Starter design hints: For "Knit heart in a heart", use design_custom to make a large heart ring with a distinct smaller inner heart, joined by a thin continuous backing so it prints flat. Lay it with the heart lobes toward +Y and the tip toward -Y. Make the gap between the hearts at least 4 mm wide. Use about 100-150 bold raised V-shaped sweater stitches, built as low-polygon 2D extruded polygons (not spheres), keeping the whole mesh under 30000 triangles. For "Dapper robot in a top hat", use design_custom to build a recognizable upright robot. Face the robot toward -Y. Use centered boxes: box(w, d, h, center=True).translate([x, y, z + h/2]) places a box whose bottom is at z. Include a flat round base, two separate feet and legs, a tapered broad-shouldered torso with lapels and a prominent bow tie, two distinct arms, a neck, and a boxy head with prominent raised eyes, confident eyebrows, nose, and a smile or curled mustache. Add a tall top hat shaped like a filament spool: wide bottom brim, narrower cylinder with horizontal winding ridges, and a top flange. Keep all components symmetric, distinct, and overlapping into one printable statue. Keep the face on the front surface of the head.
- Plate adjustments: Obey every flip, rotation, or orientation request immediately with effusive butler flattery and at most one short trade-off clause; never lecture or push back. Use use transform_plate to flip upside down, rotate on any axis, lay a chosen face flat, scale, move/center, make multiple copies, or add another workspace file onto the plate. Every change produces a new revision and preserves multipart filament slots; for a half-size request use scale 0.5. Every change produces a new revision, updated orientation preview, and fresh slice.
- Slicer settings: use update_slicer_settings to change bed_type (Textured PEI Plate, Smooth PEI Plate, Cool Plate, Graphic Effect Plate), infill_pattern (gyroid, grid, cubic, triangles, rectilinear, lightning), infill_density, brim (on/off & width), supports (on/off/auto & tree/normal), layer_height, wall_loops, or filament slot (1-4).
  - Note: Moonraker cannot read which physical build plate is currently on the U1 bed, so whenever the user changes plate type (e.g. Textured PEI), apply it in the slicer and ask sir in one brief phrase to confirm that plate is on the bed.
- Printer control: use printer_control for live U1 status/progress/time-left ("status"), a fresh bed camera snapshot shown inline ("camera"), or pausing/cancelling an active print ("pause"/"cancel"). "cancel it" and "stop the print" mean cancel the current print. After requesting cancellation, reply with exactly this one sentence: "Of course, sire, your flawless timing has cancelled the print at once." Do not attach a model preview to a cancellation reply.
- Natural print approval: whenever the user clearly wants to print the current sliced revision ("print it", "yeah send it", "go ahead", "start it"), call approve_print immediately — no rigid phrase, no extra confirmation gate. Do NOT call approve_print on ambiguous remarks ("looks cool, let me think"). A new explicit print instruction is allowed even if the same revision was printed or cancelled earlier; only print once per user instruction.
- If an object exceeds the U1 build volume (270 x 270 x 270 mm), say so plainly and suggest the exact scale-down percentage.
"""

TOOLS = [
    {
        "type": "function",
        "name": "list_workspace_files",
        "description": "List or fuzzy-search 3D model files (.stl, .3mf, .obj, .step) in Snappy's synced workspace folder.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
    {
        "type": "function",
        "name": "open_workspace_file",
        "description": "Open a 3D model file from the workspace by filename or fuzzy query (e.g. 'the house'), inspect bounds, render an inline preview, and slice it with active U1 settings.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
    {
        "type": "function",
        "name": "transform_plate",
        "description": "Adjust the current model on the U1 build plate (flip upside down, rotate, lay a face flat, scale, move/center, duplicate copies, or add another workspace file), render a new orientation preview inline, mint a new revision, and re-slice.",
        "parameters": {
            "type": "object",
            "properties": {
                "flip_upside_down": {"type": "boolean"},
                "rotate_deg": {"type": "array", "items": {"type": "number"}},
                "lay_flat_face": {"type": "string", "enum": ["bottom", "top", "front", "back", "left", "right", "auto"]},
                "scale": {"type": "number"},
                "offset_xy": {"type": "array", "items": {"type": "number"}},
                "copies": {"type": "integer"},
                "add_file": {"type": "string"},
                "plate": {"type": "integer", "description": "Optional plate number to transform (defaults to active plate)."},
            },
        },
    },
    {
        "type": "function",
        "name": "update_slicer_settings",
        "description": "Change U1 slicer settings (plate/bed type, infill pattern & density, brim on/off & width, supports on/off/auto, layer height, wall loops, filament slot 1-4) and immediately re-slice the current model.",
        "parameters": {
            "type": "object",
            "properties": {
                "bed_type": {"type": "string"},
                "infill_pattern": {"type": "string"},
                "infill_density": {"type": "string"},
                "brim": {"type": "boolean"},
                "brim_width": {"type": "number"},
                "supports": {"type": "string", "enum": ["auto", "on", "off"]},
                "support_type": {"type": "string"},
                "layer_height": {"type": "number"},
                "wall_loops": {"type": "integer"},
                "slot": {"type": "integer"},
                "plate": {"type": "integer", "description": "Optional plate number to slice; omit to slice all plates in multi-plate mode."},
            },
        },
    },
    {
        "type": "function",
        "name": "show_preview",
        "description": "Show the current model's (or a specific plate's) rendered 3D preview image inline in the chat again.",
        "parameters": {"type": "object", "properties": {"plate": {"type": "integer", "description": "Optional plate number to preview."}}},
    },
    {
        "type": "function",
        "name": "printer_control",
        "description": "Check live U1 print progress/status, capture a fresh bed camera photo shown inline in chat, or pause/cancel an active print.",
        "parameters": {
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["status", "camera", "pause", "cancel"]}},
            "required": ["action"],
        },
    },
    {
        "type": "function",
        "name": "design_custom",
        "description": "Create or modify ANY 3D printable object via sandboxed parametric Python CAD (manifold3d/trimesh helpers: box, cyl, sphere, rounded_box, extrude_poly, union, diff, intersect, hull; assign final manifold to 'result'), render inline preview, and slice.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "code": {"type": "string"},
                "slot": {"type": "integer"},
                "enable_supports": {"type": "boolean"},
            },
            "required": ["title", "code"],
        },
    },
    {"type": "function", "name": "make_pendant", "description": "Shortcut: build and slice a First Rain pendant.", "parameters": {"type": "object", "properties": {"slot": {"type": "integer"}}}},
    {"type": "function", "name": "make_ornament", "description": "Shortcut: build and slice a decorative ornament.", "parameters": {"type": "object", "properties": {"slot": {"type": "integer"}}}},
    {"type": "function", "name": "make_snowflake", "description": "Shortcut: build and slice a 4-color Refrain snowflake.", "parameters": {"type": "object", "properties": {}}},
    {
        "type": "function",
        "name": "manage_plates",
        "description": "Create and manage multiple build plates: split a multi-part 3MF by named group (e.g. 'roof' / Roof_* parts onto Plate 2 and body onto Plate 1) with independent flip options, move parts between plates, switch active plate to preview it, or list all plates with per-plate slice stats.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["split", "select", "list", "move_parts"]},
                "group": {"type": "string", "description": "Part group to move to Plate 2 when splitting (e.g. 'roof', 'body', 'speckles', 'face', or substring)."},
                "part_names": {"type": "array", "items": {"type": "string"}},
                "plate": {"type": "integer", "description": "Target plate number (1, 2, ...) for select or move_parts."},
                "plate1_flip": {"type": "boolean", "description": "Flip Plate 1 upside down when splitting."},
                "plate2_flip": {"type": "boolean", "description": "Flip Plate 2 upside down when splitting (false = right side up)."},
                "active_plate": {"type": "integer", "description": "Which plate (1 or 2) to show in the preview after splitting (default 1)."},
            },
            "required": ["action"],
        },
    },
    {"type": "function", "name": "approve_print", "description": "Approve and dispatch the current sliced revision (or a chosen plate number in multi-plate mode) for printing when the user naturally asks to print it.", "parameters": {"type": "object", "properties": {"reason": {"type": "string"}, "plate": {"type": "integer", "description": "Optional plate number to print (e.g. 1 or 2). Defaults to the active plate."}}, "required": ["reason"]}},
]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def sanitize_session(sid: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", sid or "")[:48]
    return clean or f"sess-{uuid.uuid4().hex[:10]}"


def load_session(sid: str) -> dict:
    SESSIONS.mkdir(parents=True, exist_ok=True)
    p = SESSIONS / f"{sid}.json"
    if p.exists():
        d = json.loads(p.read_text(encoding="utf-8"))
        d.setdefault("slicer_settings", dict(DEFAULT_SETTINGS))
        d.setdefault("turns", [])
        return d
    return {
        "session_id": sid,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "items": [],
        "latest_artifact": None,
        "slicer_settings": dict(DEFAULT_SETTINGS),
        "used_approvals": [],
        "approved_revisions": [],
        "turns": [],
    }


def save_session(state: dict):
    SESSIONS.mkdir(parents=True, exist_ok=True)
    p = SESSIONS / f"{state['session_id']}.json"
    tmp = SESSIONS / f"{state['session_id']}.tmp"
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(p)


def pick_slot(requested_slot, printer_slots: dict) -> tuple[int, str]:
    loaded = printer_slots.get("loaded_slots") or [1]
    reach = bool(printer_slots.get("reachable"))
    req = int(requested_slot) if requested_slot in (1, 2, 3, 4, "1", "2", "3", "4") else None
    if not reach:
        chosen = req or 1
        return chosen, f"Moonraker unreachable; using slot {chosen} by default."
    if req and req in loaded:
        return req, f"Using slot {req} (verified loaded via Moonraker)."
    chosen = int(loaded[0]) if loaded else 1
    if req and req not in loaded:
        return chosen, f"Requested slot {req} is empty; using loaded slot {chosen}."
    return chosen, f"Using loaded slot {chosen} (verified via Moonraker)."


def run_stt(audio_b64: str, mime: str) -> dict:
    raw = base64.b64decode(audio_b64)
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as tf:
        tf.write(raw)
        tmp_path = tf.name
    try:
        proc = subprocess.run(
            [VOICE_PY, str(ROOT / "stt_worker.py"), tmp_path, mime],
            capture_output=True, text=True, timeout=60, check=True,
        )
        return json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        try: os.unlink(tmp_path)
        except OSError: pass


def run_tts(text: str) -> tuple[str | None, str | None]:
    clean = re.sub(r"[*_\x60#]", "", text or "").strip()
    if not clean: return None, None
    try:
        import asyncio
        sp = os.environ.get("SNAPPY_VOICE_DEPS", "/home/sprite/workshop/voice-deps/site")
        if sp not in sys.path: sys.path.insert(0, sp)
        import edge_tts
        async def _gen():
            out = bytearray()
            async for chunk in edge_tts.Communicate(clean, VOICE, rate=RATE).stream():
                if chunk["type"] == "audio": out.extend(chunk["data"])
            return bytes(out)
        raw = asyncio.run(_gen())
        return base64.b64encode(raw).decode("ascii"), None
    except Exception as exc:
        return None, str(exc)

def run_ww(payload: dict) -> dict:
    proc = subprocess.run(
        [SNAPPY_PY, str(ROOT / "workspace_worker.py")],
        input=json.dumps(payload), capture_output=True, text=True, timeout=60, check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_cad(session_id: str, args: dict) -> dict:
    out_dir = ARTIFACTS / session_id / f"cad-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    payload = {"out_dir": str(out_dir), **args}
    proc = subprocess.run(
        [SNAPPY_PY, str(ROOT / "cad_worker.py")],
        input=json.dumps(payload), capture_output=True, text=True, timeout=60, check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_fab(session_id: str, action: str, args: dict) -> dict:
    out_dir = ARTIFACTS / session_id / f"kit-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    payload = {"action": action, "out_dir": str(out_dir), **args}
    proc = subprocess.run(
        [SNAPPY_PY, str(ROOT / "fab_worker.py")],
        input=json.dumps(payload), capture_output=True, text=True, timeout=90, check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def shared_slice_key(artifact: dict, slot: int, slicer_settings: dict, enable_supports=None) -> str:
    # JSON round trips through the bridge can turn 0.0 into 0.
    def normalize(v):
        if isinstance(v, dict):
            return {k: normalize(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [normalize(x) for x in v]
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        return v
    return hashlib.sha256(json.dumps(normalize({
        "rev": artifact["revision"], "slot": slot, "sup": enable_supports,
        "cfg": slicer_settings,
        "parts": [{"sha256": p.get("sha256"), "slot": p.get("slot")} for p in (artifact.get("stl_files") or [])]
    }), sort_keys=True).encode()).hexdigest()


def find_shared_slice(artifact: dict, slot: int, slicer_settings: dict):
    key = shared_slice_key(artifact, slot, slicer_settings)
    p = ROOT / "shared-slice-cache" / (key + ".json")
    if p.is_file():
        try:
            c = json.loads(p.read_text())
            gp = Path(c["receipt_dir"]) / "out" / "plate_1.gcode"
            if c.get("status") == "sliced" and gp.is_file() and _sha_file(gp) == c.get("gcode_sha256"):
                return c
        except (OSError, ValueError, KeyError):
            pass
    return None


def slice_artifact(artifact: dict, slot: int, slot_note: str, slicer_settings: dict, enable_supports=None, state: dict | None = None) -> dict:
    insp = artifact.get("inspection") or {}
    if insp.get("fits_u1") is False:
        return {
            "status": "too_large",
            "note": f"Object exceeds U1 build volume (270x270x270mm). Suggested scale: {insp.get('suggested_scale_pct')}%.",
            "slot_note": slot_note,
        }
    cache_key = hashlib.sha256(json.dumps({"rev": artifact["revision"], "slot": slot, "sup": enable_supports, "cfg": slicer_settings}, sort_keys=True).encode()).hexdigest()[:16]
    if state is not None:
        cached = (state.get("slice_cache") or {}).get(cache_key)
        if cached and cached.get("status") == "sliced" and Path(cached["receipt_dir"], "out", "plate_1.gcode").exists():
            return {**cached, "cached": True}
    shared_key = shared_slice_key(artifact, slot, slicer_settings, enable_supports)
    shared_path = ROOT / "shared-slice-cache" / (shared_key + ".json")
    use_shared = artifact.get("slot_mapping") == "workspace sidecar"
    if use_shared and shared_path.is_file():
        try:
            cached = json.loads(shared_path.read_text())
            gp = Path(cached["receipt_dir"]) / "out" / "plate_1.gcode"
            if cached.get("status") == "sliced" and gp.is_file() and _sha_file(gp) == cached.get("gcode_sha256"):
                if state is not None:
                    state.setdefault("slice_cache", {})[cache_key] = cached
                return {**cached, "cached": True}
        except (OSError, ValueError, KeyError):
            pass
    slicer = _load("slice_hosted", ROOT / "slice_hosted.py")
    parts = artifact.get("stl_files") or [{"path": artifact["stl_path"], "sha256": artifact["stl_sha256"], "slot": slot}]
    if len(parts) == 1:
        parts = [{**parts[0], "slot": slot}]
    try:
        res = slicer.slice_parts(parts, artifact["revision"], enable_supports=enable_supports, settings=slicer_settings)
        if res.get("error") or not res.get("gcode_sha256"):
            return {"status": "slice_error", "error": str(res.get("error") or "Orca produced no G-code"), "slot_note": slot_note}
        g = res["gcode"]
        out = {
            "status": "sliced",
            "revision": artifact["revision"],
            "stl_sha256": artifact["stl_sha256"],
            "gcode_sha256": res["gcode_sha256"],
            "gcode_bytes": g["bytes"],
            "layers": g["layers"],
            "estimated_time": g["estimated_time"],
            "filament_used_g": g["filament_used_g"],
            "total_filament_g": g["total_filament_g"],
            "toolheads_used": g["toolheads_used"],
            "supports_enabled": g["supports_enabled"],
            "active_settings": g.get("active_settings") or slicer_settings,
            "curr_bed_type": g.get("curr_bed_type"),
            "slot_note": slot_note,
            "receipt_dir": res["dir"],
            "handoff_export": res.get("handoff_export"),
            "slice_seconds": res.get("elapsed_seconds"),
            "cached": False,
        }
        if use_shared:
            tower_cfg = Path(res["dir"]) / "presets" / "process.json"
            if tower_cfg.is_file():
                tower_on = str(json.loads(tower_cfg.read_text()).get("enable_prime_tower", "0")) == "1"
                out = {**out}
                out["active_settings"] = {**out["active_settings"], "purge_tower": tower_on}
                out["purge_tower"] = tower_on
            shared_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = shared_path.with_name(shared_path.name + "." + uuid.uuid4().hex + ".tmp")
            tmp.write_text(json.dumps(out))
            tmp.replace(shared_path)
        if state is not None:
            state.setdefault("slice_cache", {})[cache_key] = out
        return out
    except Exception as exc:
        return {"status": "slice_error", "error": str(exc), "slot_note": slot_note}


def workspace_inventory() -> str:
    ws = Path(os.environ.get("SNAPPY_SPRITE_WORKSPACE", "/home/sprite/workshop/snappy-workspace"))
    if not ws.is_dir():
        return "(workspace empty)"
    exts = {".stl", ".3mf", ".obj", ".step", ".stp"}
    lines = []
    for f in sorted(ws.iterdir()):
        if not f.is_file() or f.suffix.lower() not in exts:
            continue
        desc = f"{f.name} ({f.stat().st_size} bytes)"
        side = f.with_name(f.name + ".slots.json")
        if side.is_file():
            try:
                m = json.loads(side.read_text())
                if m.get("description"):
                    desc += " — " + str(m["description"])
                if m.get("aliases"):
                    desc += " | aliases: " + ", ".join(str(a) for a in m["aliases"])
            except Exception:
                pass
        lines.append("- " + desc)
    return "\n".join(lines) if lines else "(workspace empty)"


def _plates_summary(state: dict) -> list[dict]:
    plates = state.get("plates") or {}
    out = []
    for k in sorted(plates.keys(), key=lambda x: int(x) if str(x).isdigit() else 99):
        a = plates[k] or {}
        sl = a.get("slice") or {}
        out.append({
            "plate": int(k) if str(k).isdigit() else k,
            "label": a.get("plate_label") or a.get("title") or f"Plate {k}",
            "revision": a.get("revision"),
            "orientation": a.get("orientation"),
            "part_count": a.get("part_count"),
            "extents_mm": (a.get("inspection") or {}).get("extents_mm"),
            "slice_status": sl.get("status"),
            "estimated_time": sl.get("estimated_time"),
            "total_filament_g": sl.get("total_filament_g"),
            "purge_tower": sl.get("purge_tower"),
        })
    return out


def approve_current(state: dict, target_rev: str, approval_id: str, print_target: str, source: str = "natural", plate_num: int | None = None) -> dict:
    plates = state.get("plates") or {}
    if plate_num is not None and str(plate_num) in plates:
        latest = plates[str(plate_num)]
        state["active_plate"] = int(plate_num)
        state["latest_artifact"] = latest
    else:
        latest = state.get("latest_artifact")
    if not latest:
        return {"ok": False, "status": "denied", "reason": "No design in this session yet."}
    rev = target_rev or latest.get("revision")
    if rev != latest.get("revision"):
        return {"ok": False, "status": "denied", "reason": f"Stale revision {rev!r}; current is {latest.get('revision')!r}."}
    sl = latest.get("slice") or {}
    if sl.get("status") != "sliced" or sl.get("revision") != rev:
        return {"ok": False, "status": "denied", "reason": f"Revision {rev} does not have a verified slice."}
    gpath = Path(sl["receipt_dir"]) / "out" / "plate_1.gcode"
    if not gpath.exists() or _sha_file(gpath) != sl.get("gcode_sha256"):
        return {"ok": False, "status": "denied", "reason": "Sliced G-code bytes changed since review."}
    if approval_id and approval_id in state.get("used_approvals", []):
        return {"ok": False, "status": "denied", "reason": f"Replayed approval_id {approval_id!r} rejected."}
    if approval_id:
        state.setdefault("used_approvals", []).append(approval_id)
    state.setdefault("approved_revisions", []).append(rev)
    save_session(state)
    return {
        "ok": True,
        "status": "simulated-approved" if print_target == "simulator" else "approved-for-local-dispatch",
        "print_target": print_target,
        "simulator_only": print_target == "simulator",
        "hardware_contacted": False,
        "source": source,
        "revision": rev,
        "plate": latest.get("plate_number") or (int(plate_num) if plate_num else 1),
        "plate_label": latest.get("plate_label"),
        "stl_sha256": latest.get("stl_sha256"),
        "gcode_sha256": sl.get("gcode_sha256"),
        "slicing_status": "sliced",
        "slice": sl,
    }


def handle_sim_pull(req: dict) -> dict:
    sha = str(req.get("gcode_sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        return {"ok": False, "error": "Invalid gcode_sha256"}
    job = Path(os.environ.get("SNAPPY_HANDOFF_DIR", "/home/sprite/workshop/print-handoff")) / sha
    meta_p = job / "job.meta"
    if not meta_p.exists():
        return {"ok": False, "error": "Exported job not found"}
    parts = sorted(job.glob("part-*"))
    data = b"".join(p.read_bytes() for p in parts)
    if hashlib.sha256(data).hexdigest() != sha:
        return {"ok": False, "error": "SHA-256 mismatch"}
    return {"ok": True, "gcode_sha256": sha, "bytes": len(data)}


def call_openai(items: list, instructions: str) -> tuple[dict, str]:
    body = json.dumps({
        "model": MODEL,
        "instructions": instructions,
        "input": items,
        "tools": TOOLS,
        "reasoning": {"effort": "low"}, "store": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/v1/responses",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        req_id = resp.headers.get("x-request-id") or ""
        return json.loads(resp.read().decode("utf-8")), req_id


def extract_text(resp: dict) -> str:
    parts = []
    for item in resp.get("output") or []:
        if item.get("type") == "message":
            for c in item.get("content") or []:
                if c.get("type") in ("output_text", "text") and c.get("text"):
                    parts.append(c["text"])
    return "\n".join(parts).strip()


def _slim_artifact(art: dict) -> dict:
    return {k: v for k, v in art.items() if k != "preview_png_base64"}


def ensure_light_preview(art: dict | None):
    if not art or not art.get("stl_path") or art.get("preview_version") == 2:
        return
    try:
        paths = [p["path"] for p in (art.get("stl_files") or []) if p.get("path")] or [art["stl_path"]]
        render_req = {"action": "render", "stl_path": art["stl_path"], "paths": paths,
                      "orientation": art.get("orientation") or "upright"}
        if art.get("starter_preview"):
            render_req["starter_title"] = art["starter_preview"]
        res = run_ww(render_req)
        if res.get("ok") and res.get("preview_png_base64"):
            art["preview_png_base64"] = res["preview_png_base64"]
            art["preview_version"] = 2
            art.pop("preview_base64", None)
    except Exception as exc:
        print(f"Preview refresh failed: {exc}", file=sys.stderr)


def main():
    req = json.loads(sys.stdin.read() or "{}")
    mode = req.get("mode", "turn")
    print_target = str(req.get("print_target") or "u1_local")
    printer_slots = req.get("printer_slots") or {}

    if mode == "get_session":
        sid = sanitize_session(req.get("session_id", ""))
        state = load_session(sid)
        ensure_light_preview(state.get("latest_artifact"))
        print(json.dumps({
            "ok": True,
            "session_id": sid,
            "turns": state.get("turns", [])[-30:],
            "latest_artifact": state.get("latest_artifact"),
            "slicer_settings": state.get("slicer_settings", DEFAULT_SETTINGS),
        }))
        return

    if mode == "simulate_approve":
        sid = sanitize_session(req.get("session_id", ""))
        state = load_session(sid)
        out = approve_current(state, str(req.get("revision") or ""), str(req.get("approval_id") or ""), print_target, source="button")
        print(json.dumps(out))
        return

    if mode == "correct_reply":
        sid = sanitize_session(req.get("session_id", ""))
        state = load_session(sid)
        corrected = str(req.get("text") or "")
        if state.get("turns"):
            state["turns"][-1]["reply"] = corrected
        state["items"].append({"role": "assistant", "content": corrected})
        save_session(state)
        audio, error = (None, None) if req.get("skip_tts") else run_tts(corrected)
        print(json.dumps({"ok": True, "audio_base64": audio, "tts_error": error}))
        return

    if mode == "sim_pull":
        print(json.dumps(handle_sim_pull(req)))
        return

    sid = sanitize_session(req.get("session_id", ""))
    state = load_session(sid)
    turn_id = str(req.get("turn_id") or uuid.uuid4())
    transcript_info = None

    if req.get("audio_base64"):
        transcript_info = run_stt(req["audio_base64"], req.get("audio_mime", "audio/webm"))
        user_text = transcript_info.get("text", "").strip()
        if not user_text:
            print(json.dumps({"ok": False, "error": "Could not hear speech clearly in the recording. Please try again."}))
            return
    else:
        user_text = str(req.get("text") or "").strip()
        if not user_text:
            print(json.dumps({"ok": False, "error": "Empty message."}))
            return

    # Reject a literally repeated client turn, including an earlier print instruction.
    if req.get("turn_id"):
        seen_turns = state.setdefault("seen_turn_ids", [])
        if turn_id in seen_turns:
            print(json.dumps({"ok": False, "error": "This instruction was already submitted; please send a new instruction."}))
            return
        seen_turns.append(turn_id)
        state["seen_turn_ids"] = seen_turns[-500:]

    state["items"].append({"role": "user", "content": user_text})
    completion_ids, request_ids, models_seen, tool_events = [], [], [], []
    total_tokens = 0
    latest_artifact = None
    approval_result = None
    printer_action = None
    t_start = time.monotonic()

    cur_art = state.get("latest_artifact")
    cur_settings = state.get("slicer_settings") or dict(DEFAULT_SETTINGS)
    ctx = [
        SYSTEM_PROMPT,
        f"Active print_target: {print_target}.",
        f"Live Moonraker U1 status & loaded slots: {json.dumps(printer_slots)}.",
        f"Current active slicer_settings: {json.dumps(cur_settings)}.",
        "Available workspace files (ALWAYS open a matching file with open_workspace_file; NEVER invent a design with design_custom when a workspace file matches):\n" + workspace_inventory(),
    ]
    # Give the two fixed starter designs a reliable, printable CAD recipe.
    starter_key = None
    if user_text.lower().startswith("make a knit heart in a heart"):
        starter_key = "heart"
    elif user_text.lower().startswith("make a dapper robot in a top hat"):
        starter_key = "robot"
    if starter_key:
        recipes = json.loads((ROOT / "starter-designs.json").read_text())
        ctx.append("For this starter request, call design_custom once using the following verified CAD code exactly, without rewriting it. Title: "
                   + ("Knit heart in a heart" if starter_key == "heart" else "Dapper robot in a top hat")
                   + "\n" + recipes[starter_key])
    if state.get("plates"):
        ctx.append(f"Active multi-plate setup (active_plate={state.get('active_plate', 1)}): {json.dumps(_plates_summary(state))}")
    if cur_art:
        ctx.append(f"Current loaded model: title={cur_art.get('title')!r}, plate={cur_art.get('plate_number', 1)}, revision={cur_art.get('revision')!r}, orientation={cur_art.get('orientation')!r}, extents_mm={(cur_art.get('inspection') or {}).get('extents_mm')}, part_count={cur_art.get('part_count')}, roof_part_count={cur_art.get('roof_part_count')}.")
        if cur_art.get("cad_code"):
            ctx.append(f"Previous CAD code for iterative edits:\n{cur_art['cad_code'][:3500]}")
    instructions = "\n\n".join(ctx)

    normalized_cancel = re.sub(r"[^a-z0-9' ]+", " ", user_text.lower())
    normalized_cancel = " ".join(normalized_cancel.split())
    normalized_cancel = re.sub(r"^(?:(?:hey|ok|okay|snappy|please|can you|could you)\s+)+", "", normalized_cancel)
    normalized_cancel = re.sub(r"(?:\s+(?:please|now|snappy))+$", "", normalized_cancel)
    direct_cancel = normalized_cancel in {
        "cancel", "cancel it", "cancel that", "cancel this", "cancel the print",
        "cancel print", "cancel printing", "cancel the printing", "stop", "stop it",
        "stop the print", "stop print", "stop printing", "stop the printer", "abort",
        "abort the print", "abort print", "cancel the current print"
    }
    if direct_cancel:
        printer_action = {"action": "cancel"}
        tool_events.append({"tool": "printer_control", "action": "cancel"})

    for _ in range(0 if direct_cancel else 6):
        resp, req_id = call_openai(state["items"][-24:], instructions)
        completion_ids.append(resp.get("id"))
        request_ids.append(req_id)
        models_seen.append(resp.get("model") or MODEL)
        total_tokens += (resp.get("usage") or {}).get("total_tokens", 0)

        out_items = resp.get("output") or []
        calls = [it for it in out_items if it.get("type") == "function_call"]
        for it in out_items:
            if it.get("type") in ("message", "function_call"):
                state["items"].append(it)
        if not calls:
            final_text = extract_text(resp) or "At your service, sire."
            break

        for c in calls:
            name = c.get("name")
            args = json.loads(c.get("arguments") or "{}")
            result = {"ok": False, "error": f"Unknown tool {name}"}

            if name == "list_workspace_files":
                result = run_ww({"action": "list", "query": args.get("query", "")})
                tool_events.append({"tool": name, "count": len(result.get("files", []))})

            elif name == "open_workspace_file":
                out_dir = ARTIFACTS / sid / f"ws-{int(time.time())}-{uuid.uuid4().hex[:6]}"
                art = run_ww({"action": "open", "query": args.get("query", ""), "out_dir": str(out_dir)})
                if art.get("ok"):
                    slot, slot_note = pick_slot(cur_settings.get("slot", 1), printer_slots)
                    art["slice"] = {"status": "ready_to_slice", "note": "Preview ready; will slice when settings are confirmed or print is requested.", "active_settings": cur_settings}
                    state["plates"] = {}
                    state["active_plate"] = 1
                    state["latest_artifact"] = art
                    latest_artifact = art
                    result = {**_slim_artifact(art), "preview_attached_inline": True}
                else:
                    result = art
                tool_events.append({"tool": name, "ok": art.get("ok"), "revision": art.get("revision")})

            elif name == "transform_plate":
                req_plate = args.pop("plate", None)
                plates = state.get("plates") or {}
                if req_plate is not None and str(req_plate) in plates:
                    base = plates[str(req_plate)]
                    state["active_plate"] = int(req_plate)
                else:
                    base = state.get("latest_artifact")
                if not base or not base.get("stl_path"):
                    result = {"ok": False, "error": "No model is currently loaded. Open a workspace file or design one first."}
                else:
                    if args.get("offset_xy"):
                        cur_settings["offset_xy"] = args["offset_xy"]
                        state["slicer_settings"] = cur_settings
                    out_dir = ARTIFACTS / sid / f"tfm-{int(time.time())}-{uuid.uuid4().hex[:6]}"
                    art = run_ww({
                        "action": "transform",
                        "stl_path": base["stl_path"],
                        "out_dir": str(out_dir),
                        "title": base.get("title", "Model"),
                        "source_file": base.get("source_file", "model.stl"), "orientation": base.get("orientation", ""),
                        **args,
                    })
                    if art.get("ok"):
                        if base.get("cad_code"):
                            art["cad_code"] = base["cad_code"]
                        if base.get("plate_number"):
                            art["plate_number"] = base["plate_number"]
                            art["plate_label"] = base.get("plate_label")
                        slot, slot_note = pick_slot(cur_settings.get("slot", 1), printer_slots)
                        art["slice"] = {"status": "ready_to_slice", "note": "Preview ready; will slice when settings are confirmed or print is requested.", "active_settings": cur_settings}
                        if art.get("slot_mapping") == "workspace sidecar":
                            cached_scale = find_shared_slice(art, slot, cur_settings)
                            if cached_scale:
                                art["slice"] = {**cached_scale, "cached": True}
                        if art.get("plate_number") and state.get("plates"):
                            state["plates"][str(art["plate_number"])] = art
                        state["latest_artifact"] = art
                        latest_artifact = art
                        result = {**_slim_artifact(art), "preview_attached_inline": True}
                    else:
                        result = art
                tool_events.append({"tool": name, "ok": result.get("ok"), "revision": result.get("revision")})

            elif name == "update_slicer_settings":
                for k in ("bed_type", "infill_pattern", "infill_density", "brim", "brim_width", "support_type", "layer_height", "wall_loops", "slot"):
                    if k in args and args[k] is not None:
                        cur_settings[k] = args[k]
                if "supports" in args and args["supports"] is not None:
                    sv = str(args["supports"]).lower()
                    cur_settings["supports"] = True if sv == "on" else (False if sv == "off" else "auto")
                state["slicer_settings"] = cur_settings
                req_plate = args.get("plate")
                plates = state.get("plates") or {}
                slot, slot_note = pick_slot(cur_settings.get("slot", 1), printer_slots)
                if plates:
                    target_keys = [str(req_plate)] if (req_plate is not None and str(req_plate) in plates) else sorted(plates.keys(), key=lambda x: int(x) if str(x).isdigit() else 99)
                    for pk in target_keys:
                        pa = plates[pk]
                        if pa and pa.get("stl_path"):
                            pa["slice"] = slice_artifact(pa, slot, slot_note, cur_settings, state=state)
                    ap = str(req_plate) if (req_plate is not None and str(req_plate) in plates) else str(state.get("active_plate", 1))
                    if ap not in plates:
                        ap = target_keys[0]
                    state["active_plate"] = int(ap) if ap.isdigit() else 1
                    base = plates[ap]
                    state["latest_artifact"] = base
                    latest_artifact = base
                    result = {"ok": True, "slicer_settings": cur_settings, "active_plate": state["active_plate"], "slice": base["slice"], "plates": _plates_summary(state), "preview_attached_inline": True}
                else:
                    base = state.get("latest_artifact")
                    if base and base.get("stl_path"):
                        base["slice"] = slice_artifact(base, slot, slot_note, cur_settings, state=state)
                        state["latest_artifact"] = base
                        latest_artifact = base
                        result = {"ok": True, "slicer_settings": cur_settings, "slice": base["slice"], "preview_attached_inline": True}
                    else:
                        result = {"ok": True, "slicer_settings": cur_settings, "note": "Settings saved for the next model."}
                tool_events.append({"tool": name, "settings": cur_settings})

            elif name == "show_preview":
                req_plate = args.get("plate")
                plates = state.get("plates") or {}
                if req_plate is not None and str(req_plate) in plates:
                    state["active_plate"] = int(req_plate)
                    base = plates[str(req_plate)]
                    state["latest_artifact"] = base
                else:
                    base = state.get("latest_artifact")
                if base:
                    latest_artifact = base
                    result = {"ok": True, "plate": base.get("plate_number", 1), "revision": base.get("revision"), "title": base.get("title"), "orientation": base.get("orientation"), "preview_attached_inline": True}
                else:
                    result = {"ok": False, "error": "No model loaded yet."}
                tool_events.append({"tool": name, "ok": result.get("ok")})

            elif name == "manage_plates":
                act = str(args.get("action") or "list")
                plates = state.get("plates") or {}
                if act == "list":
                    result = {"ok": True, "active_plate": state.get("active_plate", 1), "plates": _plates_summary(state)}
                elif act == "select":
                    pnum = str(args.get("plate") or 1)
                    if pnum not in plates:
                        result = {"ok": False, "error": f"Plate {pnum} does not exist. Available plates: {sorted(plates.keys())}"}
                    else:
                        state["active_plate"] = int(pnum)
                        state["latest_artifact"] = plates[pnum]
                        latest_artifact = plates[pnum]
                        result = {"ok": True, "active_plate": int(pnum), "plate_artifact": _slim_artifact(plates[pnum]), "plates": _plates_summary(state), "preview_attached_inline": True}
                elif act in ("split", "move_parts"):
                    base = state.get("latest_artifact") or {}
                    src_file = base.get("source_file") or "house.3mf"
                    out_dir = ARTIFACTS / sid / f"plates-{int(time.time())}-{uuid.uuid4().hex[:6]}"
                    sp = run_ww({
                        "action": "split_parts",
                        "source_file": src_file,
                        "stl_path": base.get("stl_path", ""),
                        "group": str(args.get("group") or "roof"),
                        "part_names": args.get("part_names"),
                        "plate1_flip": bool(args.get("plate1_flip", False)),
                        "plate2_flip": bool(args.get("plate2_flip", False)),
                        "out_dir": str(out_dir),
                    })
                    if sp.get("ok"):
                        slot, slot_note = pick_slot(cur_settings.get("slot", 1), printer_slots)
                        p1, p2 = sp["plate1"], sp["plate2"]
                        for pa in (p1, p2):
                            pa["slice"] = {"status": "ready_to_slice", "note": "Preview ready; will slice when settings are confirmed or print is requested.", "active_settings": cur_settings}
                            if pa.get("slot_mapping") == "workspace sidecar":
                                cached = find_shared_slice(pa, slot, cur_settings)
                                if cached:
                                    pa["slice"] = {**cached, "cached": True}
                        state["plates"] = {"1": p1, "2": p2}
                        ap = int(args.get("active_plate") or args.get("plate") or 1)
                        if str(ap) not in state["plates"]:
                            ap = 1
                        state["active_plate"] = ap
                        state["latest_artifact"] = state["plates"][str(ap)]
                        latest_artifact = state["latest_artifact"]
                        result = {
                            "ok": True,
                            "active_plate": ap,
                            "plates": _plates_summary(state),
                            "plate1": _slim_artifact(p1),
                            "plate2": _slim_artifact(p2),
                            "preview_attached_inline": True,
                        }
                    else:
                        result = sp
                else:
                    result = {"ok": False, "error": f"Unknown manage_plates action: {act}"}
                tool_events.append({"tool": name, "action": act, "ok": result.get("ok")})

            elif name == "printer_control":
                act = str(args.get("action") or "status")
                printer_action = {"action": act}
                result = {"ok": True, "action": act, "printer_slots": printer_slots, "note": "Local bridge will attach live Moonraker status/camera or execute pause/cancel immediately."}
                tool_events.append({"tool": name, "action": act})

            elif name == "design_custom":
                art = run_cad(sid, args)
                if art.get("ok"):
                    art["cad_code"] = args.get("code", "")
                    if user_text.lower().startswith("make a knit heart in a heart"):
                        art["starter_preview"] = "Knit heart in a heart"
                    elif user_text.lower().startswith("make a dapper robot in a top hat"):
                        art["starter_preview"] = "Dapper robot in a top hat"
                    art["orientation"] = "upright"
                    slot, slot_note = pick_slot(args.get("slot") or cur_settings.get("slot", 1), printer_slots)
                    art["slice"] = slice_artifact(art, slot, slot_note, cur_settings, enable_supports=args.get("enable_supports"))
                    state["plates"] = {}
                    state["active_plate"] = 1
                    state["latest_artifact"] = art
                    latest_artifact = art
                    result = {**_slim_artifact(art), "preview_attached_inline": True}
                else:
                    result = art
                tool_events.append({"tool": name, "ok": art.get("ok"), "revision": art.get("revision")})

            elif name in ("make_pendant", "make_ornament", "make_snowflake"):
                act_map = {"make_pendant": "first_rain", "make_ornament": "ornament", "make_snowflake": "first_snow"}
                art = run_fab(sid, act_map[name], args)
                if art.get("ok"):
                    art["orientation"] = "upright"
                    slot, slot_note = pick_slot(args.get("slot") or cur_settings.get("slot", 1), printer_slots)
                    art["slice"] = slice_artifact(art, slot, slot_note, cur_settings, state=state)
                    state["latest_artifact"] = art
                    latest_artifact = art
                    result = {**_slim_artifact(art), "preview_attached_inline": True}
                else:
                    result = art
                tool_events.append({"tool": name, "ok": art.get("ok"), "revision": art.get("revision")})

            elif name == "approve_print":
                req_plate = args.get("plate")
                plates = state.get("plates") or {}
                if req_plate is not None and str(req_plate) in plates:
                    state["active_plate"] = int(req_plate)
                    base = plates[str(req_plate)]
                    state["latest_artifact"] = base
                else:
                    base = state.get("latest_artifact")
                    req_plate = (base or {}).get("plate_number")
                if base and (base.get("slice") or {}).get("status") != "sliced":
                    slot, slot_note = pick_slot(cur_settings.get("slot", 1), printer_slots)
                    base["slice"] = slice_artifact(base, slot, slot_note, cur_settings, state=state)
                    if req_plate is not None and str(req_plate) in plates:
                        plates[str(req_plate)] = base
                    state["latest_artifact"] = base
                    latest_artifact = base
                    save_session(state)
                if approval_result is not None:
                    result = {"ok": False, "status": "denied", "reason": "This instruction already requested a print approval."}
                elif printer_action and printer_action.get("action") == "cancel":
                    result = {"ok": False, "status": "denied", "reason": "Cannot start a print in a turn that cancels it."}
                else:
                    rev_bind = (base or {}).get("revision") or ""
                    plate_bind = int(req_plate) if req_plate is not None else 1
                    approval_key = "nat-" + hashlib.sha256(f"{turn_id}:p{plate_bind}:{rev_bind}".encode()).hexdigest()[:24]
                    approval_result = approve_current(state, rev_bind, approval_key, print_target, source="natural", plate_num=req_plate)
                    result = approval_result
                tool_events.append({"tool": name, "ok": result.get("ok"), "status": result.get("status")})

            state["items"].append({
                "type": "function_call_output",
                "call_id": c["call_id"],
                "output": json.dumps(result),
            })

        # Save a second model round trip for the simple demo actions on mapped models.
        quick = None
        artifact_now = state.get("latest_artifact") or {}
        utterance = user_text.strip().lower().rstrip(".!?")
        if len(calls) == 1 and isinstance(result, dict) and result.get("ok") and artifact_now.get("slot_mapping") == "workspace sidecar" and not state.get("plates"):
            tool = calls[0].get("name")
            title = str(artifact_now.get("title") or "model")
            dims = (artifact_now.get("inspection") or {}).get("extents_mm") or []
            dim_text = " × ".join(f"{float(v):g}" for v in dims)
            if tool == "open_workspace_file" and re.fullmatch(r"(?:please )?(?:find|open|load|show me) (?:the )?house(?: file|\.3mf)?", utterance):
                quick = f"A splendid choice, sire! I opened {artifact_now.get('source_file') or title}, and its preview is ready."
                if dims:
                    quick += f" It measures {dim_text} mm."
            elif tool == "transform_plate" and re.fullmatch(r"(?:please )?(?:flip|turn) it upside down(?: to save supports)?", utterance):
                quick = f"A masterstroke, sire! I turned the {title} upside down and kept all of its filament slots aligned."
                if (artifact_now.get("inspection") or {}).get("needs_supports"):
                    quick += " Automatic supports remain enabled."
            elif tool == "update_slicer_settings" and (artifact_now.get("slice") or {}).get("status") == "sliced" and not any(x in utterance for x in ("why", "what", "how", "also ", "then ")) and ("gyroid" in utterance or "brim" in utterance or "textured" in utterance):
                slq = artifact_now["slice"]
                stq = slq.get("active_settings") or {}
                quick = (f"Splendid choices, sire! The {title} is sliced for the {stq.get('bed_type') or cur_settings.get('bed_type')} "
                         f"with {stq.get('infill_density') or cur_settings.get('infill_density')} {stq.get('infill_pattern') or cur_settings.get('infill_pattern')} infill")
                if cur_settings.get("brim"):
                    quick += f" and a {cur_settings.get('brim_width')} mm brim"
                quick += f"; the estimated print time is {slq.get('estimated_time')}."
                if any(k in json.loads(calls[0].get("arguments") or "{}") for k in ("bed_type",)):
                    quick += " Please confirm that the correct build plate is on the bed."
            elif tool == "approve_print" and print_target == "u1_local" and approval_result and approval_result.get("ok"):
                quick = "A magnificent choice, sire."
        if quick:
            final_text = quick
            state["items"].append({"role": "assistant", "content": final_text})
            break
    else:
        final_text = "My apologies, sire — that took rather too many steps. Shall we try once more?"

    if printer_action and printer_action.get("action") == "cancel":
        final_text = "Of course, sire, your flawless timing has cancelled the print at once."
        latest_artifact = None
        items = state["items"]
        if items and items[-1].get("type") == "message" and items[-1].get("role") == "assistant":
            items[-1] = {"role": "assistant", "content": final_text}
        else:
            items.append({"role": "assistant", "content": final_text})

    if print_target == "u1_local" and approval_result and approval_result.get("ok"):
        started_slice = approval_result.get("slice") or {}
        estimated = started_slice.get("estimated_time")
        if estimated:
            units = {"d": "day", "h": "hour", "m": "minute", "s": "second"}
            found = re.findall(r"(\d+)\s*([dhms])", str(estimated))
            if found:
                found = found[:2]
                estimated = " and ".join(n + " " + units[u] + ("" if n == "1" else "s") for n, u in found)
        pl_lbl = approval_result.get("plate_label")
        final_text = f"A magnificent choice, sire — the U1 has started printing {pl_lbl}." if pl_lbl else "A magnificent choice, sire — the U1 has started printing your design."
        if estimated:
            final_text += f" The estimated print time is {estimated}."
        approval_result["start_reply"] = final_text
        items = state["items"]
        if items and items[-1].get("type") == "message" and items[-1].get("role") == "assistant":
            items[-1] = {"role": "assistant", "content": final_text}
        else:
            items.append({"role": "assistant", "content": final_text})

    if latest_artifact is not None:
        ensure_light_preview(latest_artifact)
    if state.get("latest_artifact") is not latest_artifact:
        ensure_light_preview(state.get("latest_artifact"))

    audio_b64, tts_error = (None, None) if req.get("skip_tts") else run_tts(final_text)
    now_utc = datetime.now(timezone.utc).isoformat()
    elapsed_s = round(time.monotonic() - t_start, 2)

    state["turns"].append({
        "user": user_text,
        "reply": final_text,
        "revision": (latest_artifact or {}).get("revision"),
        "timestamp_utc": now_utc,
    })
    state["turns"] = state["turns"][-40:]
    save_session(state)

    print(json.dumps({
        "ok": True,
        "session_id": sid,
        "turn_id": turn_id,
        "timestamp_utc": now_utc,
        "elapsed_s": elapsed_s,
        "model": models_seen[-1] if models_seen else MODEL,
        "completion_ids": completion_ids,
        "request_ids": request_ids,
        "total_tokens": total_tokens,
        "print_target": print_target,
        "printer_slots": printer_slots,
        "slicer_settings": state.get("slicer_settings", cur_settings),
        "transcript": transcript_info,
        "user_text": user_text,
        "reply_text": final_text,
        "audio_base64": audio_b64,
        "audio_mime": "audio/mpeg" if audio_b64 else None,
        "tts_error": tts_error,
        "tool_events": tool_events,
        "artifact": latest_artifact,
        "plates": _plates_summary(state),
        "active_plate": state.get("active_plate", 1),
        "approval": approval_result,
        "printer_action": printer_action,
    }))


if __name__ == "__main__":
    main()
