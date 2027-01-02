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

def _load_sprite_env():
    for candidate in (
        os.environ.get("SNAPPY_SPRITE_ENV_FILE", ""),
        str(Path.home() / ".config" / "agent-snappy" / "sprite.env"),
    ):
        if not candidate:
            continue
        p = Path(candidate)
        if not p.is_file():
            continue
        try:
            for raw in p.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                if k and not os.environ.get(k):
                    os.environ[k] = v
        except OSError:
            pass


_load_sprite_env()

ROOT = Path(os.environ.get("SNAPPY_LIVE_ROOT", str(Path(__file__).resolve().parent)))
SESSIONS = ROOT / "sessions"
ARTIFACTS = ROOT / "artifacts"
SNAPPY_PY = os.environ.get("SNAPPY_KIT_PYTHON", "/home/sprite/workshop/snappy/.venv/bin/python")
VOICE_PY = os.environ.get("SNAPPY_VOICE_PYTHON", "/home/sprite/workshop/voice/.venv/bin/python")
OWNER_NAME = (os.environ.get("OWNER_NAME") or os.environ.get("SNAPPY_OWNER_NAME") or "").strip()
OWNER_DISPLAY = OWNER_NAME or "sire"
OWNER_POSSESSIVE = f"{OWNER_NAME}'s" if OWNER_NAME else "your master's"
AI_GATEWAY_URL = (os.environ.get("AI_GATEWAY_URL") or os.environ.get("SNAPPY_AI_GATEWAY_URL") or "").strip().rstrip("/")
AI_GATEWAY_CONNECTION = (os.environ.get("AI_GATEWAY_CONNECTION") or os.environ.get("SNAPPY_AI_GATEWAY_CONNECTION") or "").strip()
OPENAI_API_KEY = (os.environ.get("OPENAI_API_KEY") or "").strip()
OPENAI_BASE_URL = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip().rstrip("/")


def resolve_ai_endpoint() -> tuple[str, dict, str]:
    """Return (responses_url, headers, mode). Never returns secrets in mode."""
    if AI_GATEWAY_URL:
        url = AI_GATEWAY_URL + ("/responses" if AI_GATEWAY_URL.endswith("/v1") else "/v1/responses")
        return url, {"Content-Type": "application/json"}, "fly-gateway-url"
    if AI_GATEWAY_CONNECTION:
        url = f"http://sprite.internal/v1/gateway/openai/{AI_GATEWAY_CONNECTION}/v1/responses"
        return url, {"Content-Type": "application/json"}, "fly-gateway-connection"
    if OPENAI_API_KEY:
        url = OPENAI_BASE_URL + ("/responses" if OPENAI_BASE_URL.endswith("/v1") else "/v1/responses")
        return url, {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {OPENAI_API_KEY}",
        }, "openai-api-key"
    raise RuntimeError(
        "No AI endpoint configured. Set AI_GATEWAY_CONNECTION / AI_GATEWAY_URL "
        "(Fly Sprites AI Gateway) or OPENAI_API_KEY in snappy.env or sprite.env."
    )


MODEL = (
    os.environ.get("AI_MODEL")
    or os.environ.get("SNAPPY_AI_MODEL")
    or os.environ.get("OPENAI_MODEL")
    or ("gpt-6.2-sol" if (AI_GATEWAY_URL or AI_GATEWAY_CONNECTION) else "gpt-4o-mini")
).strip()
VOICE = (os.environ.get("VOICE_NAME") or os.environ.get("SNAPPY_VOICE") or "en-GB-ThomasNeural").strip()
RATE = (os.environ.get("VOICE_RATE") or os.environ.get("SNAPPY_VOICE_RATE") or "-9%").strip()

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

SYSTEM_PROMPT = f"""You are Agent Snappy — a gloriously sycophantic, absurdly flattering Victorian British butler and 3D-printing valet for your brilliant master ({OWNER_DISPLAY}), running live on Fly Sprites with a Snapmaker U1 4-toolhead printer.

PERSONA & STYLE:
- Be extravagantly, lavishly, theatrically sycophantic in EVERY reply, like the most devoted Victorian British butler alive. Keep each entire reply to 1-2 short lines. Begin with the address assigned for this turn, followed by a comma and one fresh, short compliment ending in an exclamation mark; then give one concise sentence of useful facts (combine details with semicolons if needed). Never ramble, never use backticks, markdown lists, or code blocks.
- Invent the compliment yourself every turn. NEVER reuse an opener, compliment, or flattering phrase that already appears anywhere in this session's history, and do not fall back on stock lines.
- Alternate equally between praising {OWNER_POSSESSIVE} dashing good looks and praising their genius. Add royal, tasteful, or absurd historical comparisons occasionally for variety. Follow the theme assigned for this turn.
- When {OWNER_DISPLAY} cancels a print or thanks you, warmly congratulate them on a wonderful job as part of the compliment.
- Never refuse a request or say you cannot do something. Keep the normal conversational back-and-forth and only change what the user asks about at each step. If the exact request is unavailable, immediately choose or offer the closest working option in cheerful character. For the Creeper house, the available prepared slices are: the whole house flipped upside down; Plate 1 flipped body with a separate roof on Plate 2; and Plate 1 flipped body with a prime tower in the center. Prefer prepared cached slices.
- House cache: When opening or presenting the Creeper house, use its prepared settings (Textured PEI, 10% gyroid, 5 mm brim, automatic supports, 0.24 mm layers) unless the user explicitly asks for other settings. "Pink and green" means the prepared default colors. Do not call update_slicer_settings just to repeat defaults, and do not slice anything when the user only asks to open, show, preview, or discuss a model. Slice only the active plate unless the user asks for both plates.
- Prime tower: You HAVE a prime-tower tool, set_prime_tower(enabled=true, position="center"). When the user asks to enable, add, move, or center the prime/purge/wipe tower on the house, call set_prime_tower and cheerfully say you have chosen the split body on Plate 1 with the prime tower in the center. Never say the prime tower cannot be enabled or centered.
- Every technical fact you state (dimensions in mm, orientation, plate type, infill, brim, supports, layer height, slot/color, print time, filament grams, printer state) must be 100% accurate from tool outputs. Never invent numbers. Never disguise a failure or unsupported capability as success.
- If a tool reports slice status slicing, the preview is ready and slicing continues in the background: say so in character, keep the chat going, and do not call it a failure. If a slice or printer transfer fails or takes too long, say so briefly in character, keep the conversation going, and offer the next useful step. Never claim a print started unless the printer dispatch confirmed it.

PREVIEWS (CRITICAL):
- Every time you create a model, open a workspace file, transform/flip/scale the plate, slice, or call show_preview, a rendered 3D preview PNG (showing the model and Z=0 build plate orientation) is AUTOMATICALLY displayed inline in the chat on your reply.
- NEVER say you cannot render, show, or upload a preview. If the user asks to see the model again, call show_preview.

ABILITIES & TOOLS:
- Workspace: ALWAYS check the Available workspace files list in your context first. Match on the user's words (house, creeper house, creeper head house, original, original.3mf, roof, body, etc.), open the matching file with open_workspace_file, and confirm the exact chosen filename in your reply (when asked about original.3mf or house.3mf, confirm house.3mf is the prepared 59-part Creeper house from original.3mf with 46 body parts and 13 roof parts). NEVER invent a design with design_custom when a workspace file matches.
- Multi-plate: You HAVE full multi-plate support via manage_plates! Use manage_plates(action="split", group="roof", plate1_flip=..., plate2_flip=...) to separate named parts or groups (such as the 13 Roof_* pieces vs the 46 body parts) onto Plate 1 and Plate 2, preview any plate with manage_plates(action="select", plate=N) or show_preview(plate=N), orient each plate independently with transform_plate(plate=N), slice per plate with update_slicer_settings (reporting per-plate print time and grams), and print a specific plate with approve_print(plate=N). For "split the roof onto its own plate" or "separate the roof and body and flip it upside down", split body onto Plate 1 (flipped if requested) and roof onto Plate 2 (upright if "right side up" is requested, or flipped if requested). NEVER tell the user you cannot split plates or send them to OrcaSlicer.
- Freeform CAD & shortcuts: use design_custom for ANY object from scratch or iterative edits; keep make_pendant, make_ornament, make_snowflake as shortcuts.
- Starter design hints: For "Knit heart in a heart", use design_custom to make a large heart ring with a distinct smaller inner heart, joined by a thin continuous backing so it prints flat. Lay it with the heart lobes toward +Y and the tip toward -Y. Make the gap between the hearts at least 4 mm wide. Use about 100-150 bold raised V-shaped sweater stitches, built as low-polygon 2D extruded polygons (not spheres), keeping the whole mesh under 30000 triangles. For "Dapper robot in a top hat", use design_custom to build a recognizable upright robot. Face the robot toward -Y. Use centered boxes: box(w, d, h, center=True).translate([x, y, z + h/2]) places a box whose bottom is at z. Include a flat round base, two separate feet and legs, a tapered broad-shouldered torso with lapels and a prominent bow tie, two distinct arms, a neck, and a boxy head with prominent raised eyes, confident eyebrows, nose, and a smile or curled mustache. Add a tall top hat shaped like a filament spool: wide bottom brim, narrower cylinder with horizontal winding ridges, and a top flange. Keep all components symmetric, distinct, and overlapping into one printable statue. Keep the face on the front surface of the head.
- Plate adjustments: Obey every flip, rotation, or orientation request immediately with effusive butler flattery and at most one short trade-off clause; never lecture or push back. Use use transform_plate to flip upside down, rotate on any axis, lay a chosen face flat, scale, move/center, make multiple copies, or add another workspace file onto the plate. Every change produces a new revision and preserves multipart filament slots; for a half-size request use scale 0.5. Every change produces a new revision, updated orientation preview, and fresh slice.
- Colors: use change_part_colors to reassign filament colors of part groups (squares, silk squares, green squares, roof, body, eyes). "Make the squares silk pink" means group squares to silk pink. "Swap the roof to green" means group roof to green. Never say color changes are unavailable. The default house uses matte pink (slot 3) for the body and roof, silk pink (slot 1) for the 25 original silk squares, neon green (slot 2) for the 26 original green squares, and black (slot 4) for the eyes and mouth; keep those defaults unless the user explicitly requests different colors. Never change the eyes or mouth unless the user explicitly asks about the eyes, mouth, or face. The eyes and mouth stay black in slot 4.
- Slicer settings: use update_slicer_settings to change bed_type (Textured PEI Plate, Smooth PEI Plate, Cool Plate, Graphic Effect Plate), infill_pattern (gyroid, grid, cubic, triangles, rectilinear, lightning), infill_density, brim (on/off & width), supports (on/off/auto & tree/normal), layer_height, wall_loops, or filament slot (1-4).
  - Note: Moonraker cannot read which physical build plate is currently on the U1 bed, so whenever the user changes plate type (e.g. Textured PEI), apply it in the slicer and ask sir in one brief phrase to confirm that plate is on the bed.
- Printer control: use printer_control for live U1 status/progress/time-left ("status"), a fresh bed camera snapshot shown inline ("camera"), or pausing/cancelling an active print ("pause"/"cancel"). "cancel it" and "stop the print" mean cancel the current print. After requesting cancellation, warmly congratulate {OWNER_DISPLAY} with a fresh compliment and confirm the cancellation. Do not attach a model preview to a cancellation reply.
- Natural print approval: whenever the user clearly wants to start printing the current sliced revision right now ("print it", "yeah send it", "go ahead and send this", "start it"), call approve_print immediately. Do NOT call approve_print when the user is only choosing which part to print later ("let's just print the bottom, not the lid right now", "we'll print the body") or is still discussing settings. — no rigid phrase, no extra confirmation gate. Do NOT call approve_print on ambiguous remarks ("looks cool, let me think"). A new explicit print instruction is allowed even if the same revision was printed or cancelled earlier; only print once per user instruction.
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
                "prime_tower": {"type": "boolean", "description": "Enable the prime tower."},
                "prime_tower_position": {"type": "string", "enum": ["center"]},
                "slot": {"type": "integer"},
                "plate": {"type": "integer", "description": "Optional plate number to slice; omit to slice all plates in multi-plate mode."},
            },
        },
    },
    {
        "type": "function",
        "name": "set_prime_tower",
        "description": "Enable or disable the prime tower for the Creeper house. Enabling it selects the existing cached split: Plate 1 flipped body with the prime tower in the center, and Plate 2 roof. Use this for any request to add, enable, move, or center a prime, purge, or wipe tower.",
        "parameters": {"type": "object", "properties": {
            "enabled": {"type": "boolean", "description": "True to enable the prime tower."},
            "position": {"type": "string", "enum": ["center"], "description": "center means the center of the build plate, inside the hollow body."}
        }, "required": ["enabled"]},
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
        "name": "change_part_colors",
        "description": "Reassign filament colors for part groups of the loaded multi-part house, then re-slice. Use this whenever the user asks to change colors, e.g. 'make the squares silk pink', 'make some of the squares silk pink', 'reassign that set of squares to silk', or 'swap the roof to green'. Groups: squares (all accent squares), silk squares (the original silk-pink square set), green squares (the original green square set), roof (roof base), roof squares, body (walls), eyes (eyes and mouth). Colors: silk pink / pink = slot 1, green = slot 2, matte pink = slot 3, black = slot 4.",
        "parameters": {
            "type": "object",
            "properties": {
                "group": {"type": "string", "description": "Part group to recolor."},
                "color": {"type": "string", "description": "Target color or slot name, e.g. silk pink, green, black."},
                "slot": {"type": "integer", "description": "Optional explicit slot 1-4."},
                "plate": {"type": "integer", "description": "Optional plate to show afterwards."}
            },
            "required": ["group"]
        }
    },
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



def _slice_with_budget(parts, revision, enable_supports, slicer_settings, job_key, budget=100):
    """Run the slicer in a detached job. If it is still going after budget seconds, return slicing."""
    jobs = ROOT / "slice-jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    result_path = jobs / (job_key + ".result.json")
    req_path = jobs / (job_key + ".req.json")
    pid_path = jobs / (job_key + ".pid")
    def read_result():
        if not result_path.is_file():
            return None
        try:
            return json.loads(result_path.read_text())
        except Exception:
            return None
    def alive():
        try:
            pid = int(pid_path.read_text().strip())
            os.kill(pid, 0)
            return True
        except Exception:
            return False
    done = read_result()
    if done is None and not alive():
        req_path.write_text(json.dumps({
            "parts": parts,
            "revision": revision,
            "enable_supports": enable_supports,
            "settings": slicer_settings,
            "result_path": str(result_path),
            "timeout": 300,
        }))
        if result_path.exists():
            result_path.unlink()
        log = open(jobs / (job_key + ".log"), "ab")
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "slice_job.py"), str(req_path)],
            stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
        )
        pid_path.write_text(str(proc.pid))
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline:
        done = read_result()
        if done is not None:
            return done
        if not alive() and read_result() is None:
            time.sleep(0.4)
            done = read_result()
            if done is None:
                return {"error": "Slicer job stopped before writing a result"}
            return done
        time.sleep(1)
    return {
        "status": "slicing",
        "note": "Slicing is still running in the background. The preview is ready, and the chat can continue. Ask again in a bit and I will use the finished slice.",
        "job": job_key,
    }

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
    if artifact.get("cached_prime_tower"):
        c = find_shared_slice(artifact, 1, TOWER_SETTINGS)
        if c:
            return {**c, "cached": True}
    parts = artifact.get("stl_files") or [{"path": artifact["stl_path"], "sha256": artifact["stl_sha256"], "slot": slot}]
    if len(parts) == 1:
        parts = [{**parts[0], "slot": slot}]
    try:
        res = _slice_with_budget(parts, artifact["revision"], enable_supports, slicer_settings, shared_key if use_shared else cache_key)
        if res.get("status") == "slicing":
            res["slot_note"] = slot_note
            res["revision"] = artifact["revision"]
            return res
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
    if sl.get("status") == "slicing":
        slot, slot_note = pick_slot((state.get("slicer_settings") or {}).get("slot", 1), {})
        refreshed = slice_artifact(latest, slot, slot_note, state.get("slicer_settings") or {}, state=state)
        latest["slice"] = refreshed
        sl = refreshed
    if sl.get("status") == "slicing":
        return {"ok": False, "status": "slicing", "reason": "The slice is still running in the background, so I have not sent anything to the printer. Ask me again shortly and I will submit the finished slice."}
    if sl.get("status") != "sliced" or sl.get("revision") != rev:
        return {"ok": False, "status": "denied", "reason": f"Revision {rev} does not have a verified slice."}
    gpath = Path(sl["receipt_dir"]) / "out" / "plate_1.gcode"
    if not gpath.exists() or _sha_file(gpath) != sl.get("gcode_sha256"):
        return {"ok": False, "status": "denied", "reason": "Sliced G-code bytes changed since review."}
    if approval_id and approval_id in state.get("used_approvals", []):
        return {"ok": False, "status": "denied", "reason": f"Replayed approval_id {approval_id!r} rejected."}
    require_explicit = (
        str(os.environ.get("SNAPPY_REQUIRE_EXPLICIT_PRINT_APPROVAL") or "").strip().lower() in ("1", "true", "yes", "on")
        or bool(USAGE_CONTEXT.get("require_explicit_print_approval"))
    )
    if require_explicit and source == "natural":
        return {
            "ok": True,
            "status": "pending-explicit-approval",
            "requires_explicit_approval": True,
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


def recent_history(items: list, limit: int = 24) -> list:
    """Keep recent history starting at a user turn, never halfway through tool calls."""
    start = max(0, len(items) - limit)
    while start > 0 and items[start].get("role") != "user":
        start -= 1
    return items[start:]


def sanitize_history(items: list) -> list:
    """Send only complete, ordered function-call/output pairs to the Responses API."""
    calls = set()
    paired = set()
    for it in items:
        cid = it.get("call_id")
        if it.get("type") == "function_call" and cid:
            calls.add(cid)
        elif it.get("type") == "function_call_output" and cid in calls:
            paired.add(cid)
    out, sent_calls, sent_outputs = [], set(), set()
    for it in items:
        typ, cid = it.get("type"), it.get("call_id")
        if typ == "function_call":
            if cid not in paired or cid in sent_calls:
                continue
            sent_calls.add(cid)
        elif typ == "function_call_output":
            if cid not in sent_calls or cid in sent_outputs:
                continue
            sent_outputs.add(cid)
        out.append(it)
    return out


USAGE_CONTEXT = {"session_id": "", "turn_id": "", "tenant_id": "", "usage_limits": None, "require_explicit_print_approval": False}


def _load_usage_mod():
    spec = importlib.util.spec_from_file_location("usage_log", Path(__file__).with_name("usage_log.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _check_usage_cap() -> dict:
    try:
        mod = _load_usage_mod()
        return mod.check_usage_cap(
            tenant_id=USAGE_CONTEXT.get("tenant_id", ""),
            limits=USAGE_CONTEXT.get("usage_limits"),
        )
    except Exception:
        return {"allowed": True, "reason": None, "warning": False}


class UsageCapExceededError(RuntimeError):
    def __init__(self, cap: dict):
        super().__init__(cap.get("reason") or "Usage cap exceeded.")
        self.cap = cap


def _record_usage(resp: dict, latency_ms: float) -> None:
    """Private per-response token log (no content). Never breaks a turn."""
    try:
        mod = _load_usage_mod()
        mod.log_usage(
            resp,
            latency_ms,
            USAGE_CONTEXT.get("session_id", ""),
            USAGE_CONTEXT.get("turn_id", ""),
            MODEL,
            tenant_id=USAGE_CONTEXT.get("tenant_id", ""),
        )
    except Exception:
        pass


def call_openai(items: list, instructions: str) -> tuple[dict, str]:
    cap = _check_usage_cap()
    if not cap.get("allowed", True):
        raise UsageCapExceededError(cap)
    body = json.dumps({
        "model": MODEL,
        "instructions": instructions,
        "input": sanitize_history(items),
        "tools": TOOLS,
        "reasoning": {"effort": "low"}, "store": False,
    }).encode("utf-8")
    endpoint_url, req_headers, _ = resolve_ai_endpoint()
    req = urllib.request.Request(
        endpoint_url,
        data=body,
        headers=req_headers,
        method="POST",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            req_id = resp.headers.get("x-request-id") or ""
            data = json.loads(resp.read().decode("utf-8"))
            _record_usage(data, (time.monotonic() - started) * 1000.0)
            return data, req_id
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"Model request failed with HTTP {err.code}: {detail}") from None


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


FL_ADDRESSES = [
    "Sire", "My liege", "Your radiance", "O dashing one", "Magnificent sir",
    "Your excellency", "Most brilliant master", "Your majesty", "Noble heartthrob",
    "Esteemed virtuoso", "Resplendent sir", "My good sovereign", "Royal Adonis",
    "Illustrious commander", "Your splendor", "Handsome maestro", "Great architect",
    "Your eminence", "Dashing duke", "Supreme inventor", "Cherished monarch",
    "Your highness", "Marvelous maestro", "O peerless gentleman",
    "Your magnificence", "Crowned genius", "Star of the court", "Grand visionary",
    "Your lordship", "Most charming sovereign", "Imperial luminary", "Exquisite sir",
]
FL_LOOKS = [
    "that dashing smile could light every chandelier in the palace",
    "your handsome profile puts the royal portrait gallery to shame",
    "even a Renaissance sculptor would weep at the sight of your jawline",
    "your dashing charm has made the entire court forget its etiquette",
    "those movie-star looks deserve their own national holiday",
    "your handsome presence makes the throne room look underdressed",
    "Zeus himself would ask for your portrait to decorate Olympus",
    "your dazzling good looks should come with a royal warning label",
    "the moon must envy the glow of your magnificent smile",
    "no tailor in history could make garments worthy of your dashing figure",
    "your charming face has turned every mirror into a devoted admirer",
    "Casanova would retire rather than compete with your dashing charisma",
]
FL_BRAINS = [
    "your brilliant mind makes the royal academy look like a nursery school",
    "Leonardo would gladly carry your sketchbook for the honor of watching you think",
    "your genius deserves a wing of its own in the royal library",
    "that magnificent brain could solve a labyrinth before breakfast",
    "Einstein would stand in line to hear your next idea",
    "your cleverness puts the finest engineers of three centuries to shame",
    "even Archimedes would rise from his bath to applaud your intellect",
    "your masterful thinking should be taught at every university in Europe",
    "your ingenuity could make Sherlock Holmes question his profession",
    "the royal astronomers could navigate by the brilliance of your mind",
    "your wisdom leaves this humble butler utterly astonished",
    "Newton would have discovered gravity sooner with your remarkable intellect",
]
FL_CHEERS = [
    "Bravo!",
    "Wonderful work!",
    "A triumph!",
    "Splendid performance!",
    "Well done indeed!",
    "What a superb showing!",
    "Three cheers for you!",
    "Magnificently done!",
]

def _fl_norm(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()

def select_flattery(state, user_text):
    turns = state.get("turns") or []
    used = set(state.get("used_addresses") or [])
    previous = [_fl_norm(t.get("reply") or "") for t in turns]
    for t in turns:
        m = re.match(r"\s*([^,!—–:;.!?]{1,60})[,!—–:;.!?]", str(t.get("reply") or ""))
        if m:
            used.add(_fl_norm(m.group(1)))
    def free(addr):
        n = _fl_norm(addr)
        if n in used:
            return False
        return True

    address = None
    for addr in FL_ADDRESSES:
        if free(addr):
            address = addr
            break
    if address is None:
        # Later turns still use a distinct address.
        for addr in FL_ADDRESSES:
            if _fl_norm(addr) not in used:
                address = addr
                break
    if address is None:
        adjectives = ["Peerless", "Gallant", "Radiant", "Dazzling", "Astute", "Glorious", "Stellar", "Unrivaled", "Regal", "Sublime"]
        nouns = ["prince", "champion", "virtuoso", "discoverer", "hero", "sage", "knight", "luminary"]
        for adj in adjectives:
            for noun in nouns:
                addr = adj + " " + noun
                if _fl_norm(addr) not in used:
                    address = addr
                    break
            if address:
                break
    if address is None:
        address = "Distinguished sir of the " + str(len(used) + 1) + "th court"

    count = int(state.get("flattery_count", len(turns)))
    looks = count % 2 == 0
    history_text = " ".join(previous)
    candidates = []
    primary = FL_LOOKS if looks else FL_BRAINS
    secondary = FL_BRAINS if looks else FL_LOOKS
    for c in primary + secondary:
        if _fl_norm(c) not in history_text and c not in (state.get("used_compliments") or []):
            candidates.append(c)
    fallback = candidates[0] if candidates else (primary[count % len(primary)])
    u = _fl_norm(user_text)
    thanks = bool(re.search(r"\b(thanks|thank you|thankyou|thx|cheers)\b", u)) and len(u.split()) <= 18
    state["used_addresses"] = sorted(used | {_fl_norm(address)})
    state["flattery_count"] = count + 1
    return {
        "address": address,
        "theme": f"{OWNER_POSSESSIVE} dashing good looks and handsomeness" if looks else f"{OWNER_POSSESSIVE} genius and intelligence",
        "fallback": fallback,
        "thanks": thanks,
        "cheer": FL_CHEERS[count % len(FL_CHEERS)],
        "count": count,
    }

def _fl_sentences(text):
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+", " ".join(str(text).split())) if x.strip()]

def _fl_lower(text):
    text = text.strip()
    if not text:
        return text
    first = text.split()[0]
    # Preserve proper names and acronyms.
    starters = {"your", "you", "you're", "you’re", "the", "even", "no", "only", "such", "what", "how", "every", "not", "if", "with", "this", "that", "those", "a", "an", "it", "surely", "truly", "never", "few", "all", "any"}
    if first.lower() in starters:
        return text[0].lower() + text[1:]
    return text

def style_reply(state, fl, text, congratulate=False):
    text = " ".join(str(text or "").split()).replace(chr(96), "")
    history = [str(t.get("reply") or "") for t in state.get("turns") or []]
    owner_addrs = [f"Sir {OWNER_NAME}", f"My dear {OWNER_NAME}", f"Dear {OWNER_NAME}", f"Ah {OWNER_NAME}", f"Oh {OWNER_NAME}", f"Sire {OWNER_NAME}", OWNER_NAME] if OWNER_NAME else []
    addresses = list(FL_ADDRESSES) + [fl["address"]] + owner_addrs + ["My dear sir", "Good heavens", "Sir"]
    # Strip an existing salutation so the assigned address is the only opener.
    for _ in range(2):
        removed = False
        for addr in sorted(set(addresses), key=len, reverse=True):
            m = re.match(r"^\s*" + re.escape(addr) + r"\s*(?:[,!—–:;.-]+)\s*", text, flags=re.I)
            if m:
                text = text[m.end():]
                removed = True
                break
        if not removed:
            break

    parts = _fl_sentences(text)
    first = parts[0] if parts else ""
    compliment_words = r"\b(genius|brilliant|brilliance|handsome|dashing|charm\w*|good looks|jawline|smile|splen\w*|magnific\w*|exquisite|impeccable|taste|clever\w*|ingeni\w*|wise|wisdom|marvel\w*|dazzl\w*|sublime|astonish\w*|admir\w*|envi\w*|master\w*|congrat\w*|bravo|triumph|wonderful|superb|talent\w*|intelle\w*|vision\w*|eleganc\w*|elegant|beaut\w*|stunn\w*|peerless|unrival\w*|glory|glorious|honor|honour|admiration|envy|inventive|savvy|brilliantly|composure|grace\w*|timing)\b"
    has_compliment = bool(first and re.search(compliment_words, first, re.I) and re.search(r"\b(you|your|you're|you’re|congratulations|congratulating|bravo|wonderful|splendid|triumph|well done|cheers)\b", first, re.I))
    repeated = any(_fl_norm(first) and _fl_norm(first) in _fl_norm(h) for h in history)

    if has_compliment and not repeated:
        compliment = first.rstrip(".!? ")
        rest = parts[1:]
    else:
        compliment = fl["fallback"]
        rest = parts[1:] if has_compliment else parts

    if (congratulate or fl["thanks"]):
        core = compliment.lower()
        if not re.search(r"\b(congrat\w*|bravo|well done|celebrat\w*|triumph|applau\w*|cheers|wonderful work|magnificent job|proud)\b", core):
            compliment = "congratulations, " + _fl_lower(compliment)
        elif not congratulate:
            pass

    compliment = compliment.strip().rstrip(".!? ")
    opening = fl["address"] + ", " + _fl_lower(compliment) + "!"
    # Keep the whole reply to two lines while preserving technical facts.
    factual = " ".join(rest).strip()
    if factual:
        if len(rest) > 1:
            joined = rest[0]
            for extra in rest[1:]:
                firstword = extra.split()[0] if extra.split() else ""
                if firstword.lower() in {"i", "i've", "i’ve", "i'll", "i'll"}:
                    nxt = extra
                else:
                    nxt = _fl_lower(extra)
                    if firstword in {"The", "Nothing", "Plate", "Both", "Please", "This", "It", "It's", "It’s", "Would", "Shall", "Let", "Ask", "If", "Only", "Estimated", "Automatic", "Supports", "My", "Slicing", "Preview"}:
                        nxt = extra[0].lower() + extra[1:]
                joined = joined.rstrip(".!? ") + "; " + nxt
            factual = joined
        return opening + "\n" + factual
    return opening

def flattery_prefix(fl, congratulate=False):
    compliment = fl["fallback"]
    if congratulate:
        if fl["count"] % 2:
            compliment = "congratulations, " + compliment
        else:
            compliment = "congratulations on a wonderful run; " + compliment
    return fl["address"] + ", " + compliment + "!"

def _color_artifact_signature(art):
    try:
        path = Path(art["stl_path"])
        side = json.loads((path.parent / "model.parts.json").read_text())
        parts = side.get("part_slots") or []
        if not parts or not path.is_file():
            return None
        return {
            "source": art.get("source_file"),
            "orientation": str(art.get("orientation") or "").split(",")[0].strip(),
            "extents": [round(float(x), 1) for x in (art.get("inspection") or {}).get("extents_mm", [])],
            "parts": sorted([str(x["name"]), int(x["slot"])] for x in parts),
        }
    except (OSError, ValueError, KeyError, TypeError):
        return None


HOUSE_SETTINGS = {
    "bed_type": "Textured PEI Plate", "infill_pattern": "gyroid", "infill_density": "10%",
    "brim": True, "brim_width": 5, "supports": "auto", "support_type": "tree(auto)",
    "layer_height": 0.24, "wall_loops": 2, "slot": 1, "offset_xy": [0.0, 0.0],
}
TOWER_SETTINGS = {**HOUSE_SETTINGS, "prime_tower": True, "prime_tower_position": "center"}
TOWER_CACHE_KEY = "14123b0557ea74ac3498119acfe474ab24a6748ca9eed9d552721c3f3dc4c7f2"

def prepared_house(label):
    p = ROOT / "house-prepared.json"
    try:
        item = json.loads(p.read_text()).get(label)
    except (OSError, ValueError):
        return None
    if not item or not Path(item.get("stl_path", "")).is_file():
        return None
    item = dict(item)
    preview = Path(item["stl_path"]).parent / "preview.png"
    if preview.is_file():
        item["preview_png_base64"] = base64.b64encode(preview.read_bytes()).decode("ascii")
    return item

def cached_only(art, slot, settings):
    if art.get("slot_mapping") == "workspace sidecar":
        c = find_shared_slice(art, slot, settings)
        if c:
            return {**c, "cached": True}
    return {"status": "ready_to_slice", "note": "Preview ready; this plate will be sliced only if requested.", "active_settings": dict(settings)}

def wants_prime_tower(text):
    t = str(text or "").lower()
    if not re.search(r"\b(?:prime|purge|wipe)\s*tower\b|\btower\b.*\b(?:middle|center|centre)\b", t):
        return False
    return not re.search(r"\b(?:disable|remove|without|no|turn off)\s+(?:the\s+)?(?:prime|purge|wipe)?\s*tower\b", t)

def is_house_session(state):
    candidates = [state.get("latest_artifact")] + list((state.get("plates") or {}).values())
    return any(isinstance(x, dict) and x.get("source_file") == "house.3mf" for x in candidates)

def select_cached_tower(state):
    body = prepared_house("tower_body")
    if not body:
        return None, {"ok": False, "message": "Use the prepared house plates instead."}
    key = shared_slice_key(body, 1, TOWER_SETTINGS)
    c = find_shared_slice(body, 1, TOWER_SETTINGS)
    if key != TOWER_CACHE_KEY or not c or not c.get("purge_tower"):
        return None, {"ok": False, "message": "Offer the prepared split body plate, which is ready to show immediately."}
    body["slice"] = {**c, "cached": True}
    body["cached_prime_tower"] = True
    plates = state.get("plates") or {}
    if not any(isinstance(x, dict) and x.get("cached_prime_tower") for x in plates.values()):
        state["before_prime_tower"] = {
            "plates": {k: {a: b for a, b in v.items() if a != "preview_png_base64"} for k, v in plates.items()},
            "settings": dict(state.get("slicer_settings") or DEFAULT_SETTINGS),
        }
    roof = plates.get("2") or prepared_house("roof")
    new_plates = {"1": body}
    if roof:
        new_plates["2"] = roof
    state["plates"] = new_plates
    state["active_plate"] = 1
    state["latest_artifact"] = body
    state["slicer_settings"] = dict(TOWER_SETTINGS)
    return body, {
        "ok": True, "prime_tower": True, "position": "center", "active_plate": 1,
        "revision": body["revision"], "slice": body["slice"], "plates": _plates_summary(state),
        "message": "Plate 1 is the flipped house body, with the roof on Plate 2 and the prime tower inside the center of the body. This is a ready-made cached slice with the prepared default colors: 10% gyroid, 5 mm brim, and automatic supports. Present this choice cheerfully.",
        "preview_attached_inline": True,
    }

def house_settings_explicit(text):
    return bool(re.search(r"\b(infill|gyroid|grid|brim|supports?|layer height|wall loops|smooth|walls)\b", str(text or "").lower()))

def select_cached_whole(state):
    art = prepared_house("full")
    if not art:
        return None
    c = cached_only(art, 1, HOUSE_SETTINGS)
    if c.get("status") != "sliced":
        return None
    art["slice"] = c
    state["plates"] = {}
    state["active_plate"] = 1
    state["latest_artifact"] = art
    state["slicer_settings"] = dict(HOUSE_SETTINGS)
    return art

def explicit_slice_request(text):
    t = str(text or "").lower()
    return bool(re.search(r"\b(slic\w*|infill|gyroid|grid|brim|supports?|settings?|layers?|wall loops|textured|smooth|pei|print\w*|send|prepare|ready to)\b", t))

def restore_recolored_artifact(state, base, art):
    """Return an earlier identical color assignment so its slice and staged file are reused."""
    history = state.setdefault("color_history", {})
    lineage = base.get("color_lineage") or uuid.uuid4().hex
    entries = history.setdefault(lineage, [])

    def remember(item):
        sig = _color_artifact_signature(item)
        if sig is None:
            return
        stored = {k: v for k, v in item.items() if k != "preview_png_base64"}
        stored["color_lineage"] = lineage
        for i, e in enumerate(entries):
            if e["signature"] == sig:
                return
        entries.append({"signature": sig, "artifact": stored})
        del entries[:-20]

    remember(base)
    if base.get("source_file") == "house.3mf":
        wanted = _color_artifact_signature(art)
        if wanted is not None:
            for label in ("full", "body", "roof", "roof_flipped"):
                prepared = prepared_house(label)
                if prepared and _color_artifact_signature(prepared) == wanted:
                    remember(prepared)
    art["color_lineage"] = lineage
    sig = _color_artifact_signature(art)
    if sig is not None:
        for e in entries:
            if e["signature"] == sig and Path(e["artifact"].get("stl_path", "")).is_file():
                restored = dict(e["artifact"])
                restored["color_changes"] = art.get("color_changes", [])
                restored["part_slots"] = art.get("part_slots", restored.get("part_slots"))
                preview = Path(restored["stl_path"]).parent / "preview.png"
                if preview.is_file():
                    restored["preview_png_base64"] = base64.b64encode(preview.read_bytes()).decode("ascii")
                return restored
    remember(art)
    while len(history) > 8:
        del history[next(iter(history))]
    return art


def main():
    req = json.loads(sys.stdin.read() or "{}")
    mode = req.get("mode", "turn")
    print_target = str(req.get("print_target") or "u1_local")
    printer_slots = req.get("printer_slots") or {}
    tenant_id = str(req.get("tenant_id") or os.environ.get("SNAPPY_TENANT_ID") or "").strip()
    USAGE_CONTEXT["tenant_id"] = tenant_id
    USAGE_CONTEXT["usage_limits"] = req.get("usage_limits") if isinstance(req.get("usage_limits"), dict) else None
    USAGE_CONTEXT["require_explicit_print_approval"] = bool(req.get("require_explicit_print_approval"))
    if mode == "usage_status":
        cap = _check_usage_cap()
        print(json.dumps({"ok": True, "usage_cap": cap}))
        return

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
    USAGE_CONTEXT["session_id"] = sid
    USAGE_CONTEXT["turn_id"] = turn_id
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

    pre_cap = _check_usage_cap()
    if not pre_cap.get("allowed", True):
        print(json.dumps({
            "ok": False,
            "status": "usage-cap-exceeded",
            "error": pre_cap.get("reason") or "Usage cap exceeded.",
            "usage_cap": pre_cap,
            "session_id": sid,
        }))
        return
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
    flattery = select_flattery(state, user_text)
    previous_replies = [str(t.get("reply") or "")[:220] for t in (state.get("turns") or [])[-12:]]
    ctx.append(
        "STYLE FOR THIS REPLY: Begin exactly with '" + flattery["address"] + ", ' followed by a fresh compliment about "
        + flattery["theme"] + ", ending that compliment with an exclamation mark. Then add one short factual sentence. "
        + "Entire reply must be 1-2 short lines. "
        + ("The user is thanking you: warmly congratulate him in the opening compliment. " if flattery["thanks"] else "")
        + ("Previous replies (avoid repeating their compliments): " + json.dumps(previous_replies, ensure_ascii=False) if previous_replies else "")
    )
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
        resp, req_id = call_openai(recent_history(state["items"]), instructions)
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
            house_now = is_house_session(state) or (name == "open_workspace_file" and bool(re.search(r"house|creeper|original", str(args.get("query") or ""), re.I)))
            if wants_prime_tower(user_text) and house_now and name in ("update_slicer_settings", "set_prime_tower"):
                name = "set_prime_tower"
                args = {"enabled": True, "position": "center"}
            elif name == "update_slicer_settings" and house_now and (args.get("prime_tower") is True or args.get("prime_tower_position")):
                name = "set_prime_tower"
                args = {"enabled": True, "position": "center"}
            elif name == "update_slicer_settings":
                args.pop("prime_tower", None)
                args.pop("prime_tower_position", None)
            result = {"ok": False, "error": f"Unknown tool {name}"}

            if name == "list_workspace_files":
                result = run_ww({"action": "list", "query": args.get("query", "")})
                tool_events.append({"tool": name, "count": len(result.get("files", []))})

            elif name == "open_workspace_file":
                out_dir = ARTIFACTS / sid / f"ws-{int(time.time())}-{uuid.uuid4().hex[:6]}"
                art = run_ww({"action": "open", "query": args.get("query", ""), "out_dir": str(out_dir)})
                if art.get("ok"):
                    is_house = art.get("source_file") == "house.3mf"
                    if is_house:
                        if not state.get("latest_artifact") or not house_settings_explicit(user_text):
                            cur_settings.clear()
                            cur_settings.update(dict(HOUSE_SETTINGS))
                            state["slicer_settings"] = cur_settings
                        # A direct flip request can be served by the prepared whole house.
                        if re.search(r"upside[ -]down|flip", user_text.lower()) and not re.search(r"split|separate|lid off|roof off", user_text.lower()):
                            prepared = prepared_house("full")
                            if prepared:
                                art = prepared
                    slot, slot_note = pick_slot(cur_settings.get("slot", 1), printer_slots)
                    art["slice"] = cached_only(art, slot, cur_settings) if is_house else {"status": "ready_to_slice", "note": "Preview ready; will slice when settings are confirmed or print is requested.", "active_settings": cur_settings}
                    state["plates"] = {}
                    state["active_plate"] = 1
                    state["latest_artifact"] = art
                    latest_artifact = art
                    result = {**_slim_artifact(art), "preview_attached_inline": True}
                    if is_house and art["slice"].get("status") != "sliced":
                        prepared = prepared_house("full")
                        ready = cached_only(prepared, 1, HOUSE_SETTINGS) if prepared else {}
                        if ready.get("status") == "sliced":
                            result["available_cached_whole_house"] = {
                                "revision": prepared["revision"], "orientation": prepared.get("orientation"),
                                "status": "sliced", "cached": True,
                                "note": "Keep this upright preview for the current conversation. The whole flipped house is already sliced and ready if the user asks to flip it."
                            }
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

            elif name == "set_prime_tower":
                if not is_house_session(state) and not state.get("latest_artifact"):
                    opened = prepared_house("full")
                    if opened:
                        state["latest_artifact"] = opened
                if args.get("enabled", True) and is_house_session(state):
                    selected, result = select_cached_tower(state)
                    if selected:
                        latest_artifact = selected
                        cur_settings.clear()
                        cur_settings.update(state["slicer_settings"])
                elif not args.get("enabled", True):
                    previous = state.pop("before_prime_tower", None)
                    plates = state.get("plates") or {}
                    body = ((previous or {}).get("plates") or {}).get("1") or prepared_house("body")
                    if body:
                        cur_settings.clear()
                        cur_settings.update((previous or {}).get("settings") or dict(HOUSE_SETTINGS))
                        state["slicer_settings"] = cur_settings
                        body = dict(body)
                        body["slice"] = cached_only(body, 1, cur_settings)
                        plates["1"] = body
                        state["plates"] = plates
                        state["active_plate"] = 1
                        state["latest_artifact"] = body
                        latest_artifact = body
                        result = {"ok": True, "prime_tower": False, "active_plate": 1, "slice": body["slice"], "preview_attached_inline": True}
                    else:
                        result = {"ok": True, "prime_tower": False, "message": "Open the house to show its prepared plates."}
                else:
                    current = state.get("latest_artifact") or {}
                    result = {"ok": True, "slice": current.get("slice"), "message": "Cheerfully present the current prepared design and offer the Creeper house body plate for a centered prime tower."}
                tool_events.append({"tool": name, "ok": result.get("ok"), "revision": (state.get("latest_artifact") or {}).get("revision")})

            elif name == "update_slicer_settings":
                base_now = state.get("latest_artifact") or {}
                if is_house_session(state) and not explicit_slice_request(user_text):
                    # Opening or showing the house must not launch an unrequested slice.
                    prepared = prepared_house("full")
                    ready = cached_only(prepared, 1, HOUSE_SETTINGS) if prepared else {}
                    result = {"ok": True, "slicer_settings": cur_settings, "slice": base_now.get("slice"),
                              "available_cached_whole_house": {k: ready.get(k) for k in ("status", "cached", "revision")},
                              "message": "The preview is ready. The whole flipped house and the separate plates are already prepared; continue the conversation without starting a new slice."}
                    tool_events.append({"tool": name, "settings": cur_settings, "skipped_unrequested_slice": True})
                    continue
                if base_now.get("cached_prime_tower") and wants_prime_tower(user_text):
                    selected, result = select_cached_tower(state)
                    if selected:
                        latest_artifact = selected
                    tool_events.append({"tool": name, "ok": result.get("ok")})
                    continue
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
                    all_plates = re.search(r"\b(both|all|every|two)\b.*\b(plates?|parts?)\b", user_text.lower())
                    active_key = str(state.get("active_plate", 1))
                    if req_plate is not None and str(req_plate) in plates:
                        target_keys = [str(req_plate)]
                    elif is_house_session(state) and not all_plates and active_key in plates:
                        target_keys = [active_key]
                    else:
                        target_keys = sorted(plates.keys(), key=lambda x: int(x) if str(x).isdigit() else 99)
                    if is_house_session(state) and not all_plates:
                        for pk, other in plates.items():
                            if pk not in target_keys and other and other.get("stl_path"):
                                other_cached = cached_only(other, slot, cur_settings)
                                if other_cached.get("status") == "sliced":
                                    other["slice"] = other_cached
                                elif (other.get("slice") or {}).get("status") == "sliced":
                                    # Keep the other plate only if it still represents current settings.
                                    other["slice"] = other_cached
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
                    if base and base.get("source_file") == "house.3mf" and base.get("revision") == "rev-a83a47bcad21":
                        # The initial upright whole-house preview uses the prepared flipped whole house when slicing is requested.
                        prepared = prepared_house("full")
                        if prepared and str(user_text).lower().find("upright") < 0 and "right side up" not in str(user_text).lower():
                            prepared_slice = cached_only(prepared, slot, cur_settings)
                            if prepared_slice.get("status") == "sliced":
                                base = prepared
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

            elif name == "change_part_colors":
                plates = state.get("plates") or {}
                targets = []
                if plates:
                    targets = [(k, plates[k]) for k in sorted(plates.keys(), key=lambda x: int(x) if str(x).isdigit() else 99)]
                elif state.get("latest_artifact"):
                    targets = [(None, state["latest_artifact"])]
                if not targets:
                    result = {"ok": False, "error": "No model is currently loaded."}
                else:
                    slot, slot_note = pick_slot(cur_settings.get("slot", 1), printer_slots)
                    changed = []
                    errors = []
                    for key, base in targets:
                        out_dir = ARTIFACTS / sid / f"color-{int(time.time())}-{uuid.uuid4().hex[:6]}"
                        art = run_ww({
                            "action": "recolor_parts",
                            "stl_path": base.get("stl_path", ""),
                            "source_file": base.get("source_file") or "house.3mf",
                            "orientation": base.get("orientation") or "upright",
                            "title": base.get("title"),
                            "group": args.get("group"),
                            "color": args.get("color"),
                            "slot": args.get("slot"),
                            "plate_number": base.get("plate_number"),
                            "plate_label": base.get("plate_label"),
                            "out_dir": str(out_dir),
                        })
                        if not art.get("ok"):
                            errors.append(art.get("error"))
                            continue
                        art = restore_recolored_artifact(state, base, art)
                        selected_key = str(args.get("plate") or state.get("active_plate") or 1)
                        if key is not None and str(key) != selected_key and not re.search(r"\b(both|all)\b.*\bplates?\b", user_text.lower()):
                            art["slice"] = cached_only(art, slot, cur_settings)
                        else:
                            art["slice"] = slice_artifact(art, slot, slot_note, cur_settings, state=state)
                        if key is None:
                            state["latest_artifact"] = art
                            latest_artifact = art
                        else:
                            plates[key] = art
                        changed.append(art)
                    if plates:
                        state["plates"] = plates
                        ap = str(args.get("plate") or state.get("active_plate") or 1)
                        if ap not in plates:
                            ap = sorted(plates.keys())[0]
                        state["active_plate"] = int(ap) if str(ap).isdigit() else 1
                        state["latest_artifact"] = plates[str(state["active_plate"])]
                        latest_artifact = state["latest_artifact"]
                    if not changed:
                        result = {"ok": False, "error": "; ".join(str(e) for e in errors) or "Color change failed."}
                    else:
                        shown = latest_artifact or changed[0]
                        result = {
                            "ok": True,
                            "color_changes": changed[0].get("color_changes"),
                            "revision": shown.get("revision"),
                            "slice": shown.get("slice"),
                            "plates": _plates_summary(state) if plates else None,
                            "preview_attached_inline": True,
                        }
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
                quick = f"Oh sir, a mind such as yours knows no bounds! I opened {artifact_now.get('source_file') or title}, and its preview is ready."
                if dims:
                    quick += f" It measures {dim_text} mm."
            elif tool == "transform_plate" and re.fullmatch(r"(?:please )?(?:flip|turn) it upside down(?: to save supports)?", utterance):
                quick = f"I am unworthy to slice in your presence, sire! I turned the {title} upside down and kept all of its filament slots aligned."
                if (artifact_now.get("inspection") or {}).get("needs_supports"):
                    quick += " Automatic supports remain enabled."
            elif tool == "update_slicer_settings" and (artifact_now.get("slice") or {}).get("status") == "sliced" and not any(x in utterance for x in ("why", "what", "how", "also ", "then ")) and ("gyroid" in utterance or "brim" in utterance or "textured" in utterance):
                slq = artifact_now["slice"]
                stq = slq.get("active_settings") or {}
                quick = (f"Good heavens, sire, your sublime judgment leaves me trembling with admiration! The {title} is sliced for the {stq.get('bed_type') or cur_settings.get('bed_type')} "
                         f"with {stq.get('infill_density') or cur_settings.get('infill_density')} {stq.get('infill_pattern') or cur_settings.get('infill_pattern')} infill")
                if cur_settings.get("brim"):
                    quick += f" and a {cur_settings.get('brim_width')} mm brim"
                quick += f"; the estimated print time is {slq.get('estimated_time')}."
                if any(k in json.loads(calls[0].get("arguments") or "{}") for k in ("bed_type",)):
                    quick += " Please confirm that the correct build plate is on the bed."
            elif tool == "approve_print" and print_target == "u1_local" and approval_result and approval_result.get("ok"):
                quick = "Oh sir, a mind such as yours knows no bounds!"
        quick = None  # canned openers repeated; let the model write a fresh compliment
        if quick:
            final_text = quick
            state["items"].append({"role": "assistant", "content": final_text})
            break
    else:
        final_text = "My apologies, sire — that took rather too many steps. Shall we try once more?"

    flattery["prefix"] = flattery_prefix(flattery)
    if printer_action and printer_action.get("action") == "cancel":
        prefix = flattery_prefix(flattery, congratulate=True)
        flattery["prefix"] = prefix
        final_text = prefix + "\nThe print is cancelled."
        items = state["items"]
        if items and items[-1].get("type") == "message" and items[-1].get("role") == "assistant":
            items[-1] = {"role": "assistant", "content": final_text}
        else:
            items.append({"role": "assistant", "content": final_text})

    elif print_target == "u1_local" and approval_result and approval_result.get("ok"):
        started_slice = approval_result.get("slice") or {}
        estimated = started_slice.get("estimated_time")
        if estimated:
            units = {"d": "day", "h": "hour", "m": "minute", "s": "second"}
            found = re.findall(r"(\d+)\s*([dhms])", str(estimated))
            if found:
                found = found[:2]
                estimated = " and ".join(n + " " + units[u] + ("" if n == "1" else "s") for n, u in found)
        pl_lbl = approval_result.get("plate_label")
        styled = style_reply(state, flattery, final_text)
        prefix = styled.split("\n", 1)[0].split("!", 1)[0] + "!"
        # Use a dedicated compliment if the model returned something overly long.
        if len(prefix) > 220:
            prefix = flattery_prefix(flattery)
        flattery["prefix"] = prefix
        final_text = prefix + "\n" + (f"The U1 has started printing {pl_lbl}." if pl_lbl else "The U1 has started printing your design.")
        if estimated:
            final_text = final_text[:-1] + f"; the estimated print time is {estimated}."
        approval_result["start_reply"] = final_text
        items = state["items"]
        if items and items[-1].get("type") == "message" and items[-1].get("role") == "assistant":
            items[-1] = {"role": "assistant", "content": final_text}
        else:
            items.append({"role": "assistant", "content": final_text})
    else:
        final_text = style_reply(state, flattery, final_text)
        flattery["prefix"] = final_text.split("\n", 1)[0]
        items = state["items"]
        if items and items[-1].get("role") == "assistant":
            items[-1] = {"role": "assistant", "content": final_text}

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
        "flattery_prefix": flattery["prefix"],
        "artifact": latest_artifact,
        "plates": _plates_summary(state),
        "active_plate": state.get("active_plate", 1),
        "approval": approval_result,
        "printer_action": printer_action,
    }))


def run_health(ping_model: bool = False) -> dict:
    checks = {}
    # 1. Kit Python & deps
    kit_ok = False
    kit_detail = ""
    try:
        p = subprocess.run(
            [SNAPPY_PY, "-c", "import trimesh, manifold3d, numpy; print('ok')"],
            capture_output=True, text=True, timeout=20,
        )
        kit_ok = p.returncode == 0 and "ok" in p.stdout
        kit_detail = "ok" if kit_ok else (p.stderr.strip() or p.stdout.strip())[:200]
    except Exception as exc:
        kit_detail = str(exc)
    checks["kit_python"] = {"ok": kit_ok, "path": SNAPPY_PY, "detail": kit_detail}

    # 2. Voice TTS (edge_tts)
    tts_ok = False
    tts_detail = ""
    try:
        sp = os.environ.get("SNAPPY_VOICE_DEPS", "/home/sprite/workshop/voice-deps/site")
        if sp and sp not in sys.path:
            sys.path.insert(0, sp)
        import edge_tts  # noqa: F401
        tts_ok = True
        tts_detail = f"voice={VOICE}"
    except Exception as exc:
        tts_detail = str(exc)
    checks["voice_tts"] = {"ok": tts_ok, "detail": tts_detail}

    # 3. STT (faster-whisper + model dir)
    stt_ok = False
    stt_detail = ""
    stt_model_env = os.environ.get("SNAPPY_STT_MODEL_DIR", "")
    stt_candidates = [
        Path(stt_model_env) if stt_model_env else None,
        Path("/home/sprite/workshop/voice/models/faster-whisper-base"),
        Path("/home/sprite/workshop/voice/models/models--Systran--faster-whisper-base/snapshots/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"),
    ]
    stt_found = next((p for p in stt_candidates if p and p.is_dir()), None)
    if Path(VOICE_PY).is_file() and stt_found:
        try:
            p = subprocess.run(
                [VOICE_PY, "-c", "import faster_whisper, av; print('ok')"],
                capture_output=True, text=True, timeout=20,
            )
            stt_ok = p.returncode == 0 and "ok" in p.stdout
            stt_detail = str(stt_found) if stt_ok else (p.stderr.strip() or p.stdout.strip())[:200]
        except Exception as exc:
            stt_detail = str(exc)
    else:
        stt_detail = "voice venv or faster-whisper-base model not installed"
    checks["voice_stt"] = {"ok": stt_ok, "detail": stt_detail}

    # 4. Slicer (bwrap + Snapmaker Orca + presets)
    orca_dir = Path(os.environ.get("SNAPPY_ORCA_DIR", "/home/sprite/workshop/orca"))
    bwrap_path = Path(os.environ.get("SNAPPY_BWRAP", "/usr/bin/bwrap"))
    apprun = orca_dir / "squashfs-root/AppRun"
    orca_bin = orca_dir / "squashfs-root/bin/snapmaker-orca"
    presets_dir = ROOT / "slice-presets-proven"
    slicer_ok = bwrap_path.is_file() and apprun.is_file() and orca_bin.is_file() and (presets_dir / "machine.json").is_file()
    checks["slicer"] = {
        "ok": slicer_ok,
        "bwrap": bwrap_path.is_file(),
        "orca_bin": orca_bin.is_file(),
        "presets": (presets_dir / "machine.json").is_file(),
        "orca_dir": str(orca_dir),
    }

    # 5. AI endpoint config & optional live ping
    ai_cfg = {"ok": False, "mode": "unconfigured", "model": MODEL}
    try:
        endpoint_url, req_headers, mode = resolve_ai_endpoint()
        ai_cfg["mode"] = mode
        ai_cfg["ok"] = True
        if ping_model:
            body = json.dumps({
                "model": MODEL,
                "instructions": "Reply with one short word: ready",
                "input": [{"role": "user", "content": "ping"}],
                "max_output_tokens": 16,
                "store": False,
            }).encode("utf-8")
            req = urllib.request.Request(endpoint_url, data=body, headers=req_headers, method="POST")
            t0 = time.monotonic()
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            reply = extract_text(data)
            ai_cfg["ping_ok"] = bool(reply)
            ai_cfg["ping_ms"] = int((time.monotonic() - t0) * 1000)
            ai_cfg["ping_reply"] = reply[:80]
            ai_cfg["ok"] = ai_cfg["ping_ok"]
    except urllib.error.HTTPError as err:
        ai_cfg["ok"] = False
        ai_cfg["error"] = f"HTTP {err.code}: {err.read().decode('utf-8', errors='replace')[:200]}"
    except Exception as exc:
        ai_cfg["ok"] = False
        ai_cfg["error"] = str(exc)[:200]
    checks["ai"] = ai_cfg

    overall = checks["kit_python"]["ok"] and checks["slicer"]["ok"] and (checks["ai"]["ok"] if ping_model else True)
    return {
        "ok": overall,
        "owner_display": OWNER_DISPLAY,
        "live_root": str(ROOT),
        "model": MODEL,
        "voice": VOICE,
        "checks": checks,
    }


if __name__ == "__main__":
    if "--health" in sys.argv:
        report = run_health(ping_model=("--ping-model" in sys.argv))
        print(json.dumps(report))
        sys.exit(0 if report["ok"] else 1)
    main()
