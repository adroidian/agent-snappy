# Agent Snappy live + judges exhibition

This branch adds three things next to the existing Agent Snappy kit:

- `live/`: the live Agent Snappy 95 workshop (browser UI, host bridge, Sprite workers), current as of Dec 30, 2026 evening.
- `judges/`: a static exhibition copy of the same UI with canned replies, for a public `/snappy/try` page.
- `examples/creeper-house/`: the prepared 59-part Creeper guinea pig house (`original.3mf`), its slot mapping (`house.3mf.slots.json`), and colored previews.

## live/

| Path | What it is |
| --- | --- |
| `live/bridge/server.mjs` | Node bridge on the host. Serves the UI, forwards turns to the Sprite, checks the U1 and stages prints. |
| `live/bridge/public/index.html` | Agent Snappy 95 UI: knit sweater, Win95 frame, mustache lip-sync rig, heart mouse trail, tap-to-enlarge previews. |
| `live/bridge/public/snappy-avatar.png` | Snappy portrait used by the rig. |
| `live/bridge/e2e-test.mjs` | End-to-end check against a running bridge. |
| `live/workers/agent_turn.py` | One conversation turn: model call, tool routing, Thomas voice (edge-tts `en-GB-ThomasNeural`). |
| `live/workers/workspace_worker.py` | Lists and opens workspace files (STL, 3MF, OBJ), flips, scales, splits plates, renders previews. |
| `live/workers/cad_worker.py` | Parametric CAD worker (manifold3d + trimesh, sandboxed with bwrap). |
| `live/workers/fab_worker.py` | Shortcut designs from the Agent Snappy kit (pendant, ornament, snowflake). |
| `live/workers/slice_hosted.py` | Hosted Orca slicer for the U1 profiles, including multiple plates. |
| `live/workers/stt_worker.py` | Offline Whisper speech-to-text. |
| `live/workers/starter-designs.json` | CAD recipes behind the starter chips. |
| `live/workers/slice-presets-proven/` | U1 machine, process and filament presets used by the slicer. |
| `live/config.example.txt` | Every host-specific setting, as placeholders. |

### Run the live bridge

1. Copy the workers to the Sprite, e.g. `/home/sprite/workshop/snappy-live/`, next to the Agent Snappy kit, Orca and the voice environment.
2. Copy `live/config.example.txt` to a private env file and fill in the Sprite org and name, the Sprite token file path, and the U1 Moonraker URL.
3. Start the bridge on the host:

```sh
set -a; . ./snappy.env; set +a
PORT=8463 node live/bridge/server.mjs
```

The bridge listens on 127.0.0.1 only. Put your own private tunnel or reverse proxy in front of it. It can stage prints on the printer, so do not expose it publicly.

Host-specific values (Sprite org and name, token file, Moonraker URL, workspace paths) are environment variables. `config.json`, `staged-u1.json`, `gcode-cache/`, `snapshots/`, backups, sessions and slice outputs are deliberately not included.

Printing stays attended: the bridge checks the printer is idle and the filament is loaded, and shows a camera snapshot before a job is sent.

## judges/

Static files only. No model, no printer, no Sprite, no network calls beyond its own assets.

- Starter chips: Knit heart in a heart, Minecraft Esc keycap, Dapper robot in a top hat.
- House walkthrough chip: Find the house, then type "flip it upside down", "textured PEI, gyroid, brim", "print it".
- "Print it" ends with: "In the real workshop, this would now start the U1."
- "Hear Snappy" plays a canned spoken greeting and never asks for the microphone.
- Free text and file drops get a gentle canned reply that points back to the chips.
- Replies are pre-rendered MP3s in `assets/voice/` (edge-tts `en-GB-ThomasNeural`, rate -9%).

Serve the folder as `/snappy/try/`. All asset paths are relative.
