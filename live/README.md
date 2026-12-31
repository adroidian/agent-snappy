# Agent Snappy live + judges exhibition

This branch adds two things next to the existing Agent Snappy kit:

- `live/`: the live Agent Snappy 95 workshop (browser UI, host bridge, Sprite workers).
- `judges/`: a static exhibition copy of the same UI with canned replies, for a public `/snappy/try` page.

## live/

| Path | What it is |
| --- | --- |
| `live/bridge/server.mjs` | Node bridge on the host. Serves the UI, forwards turns to the Sprite, checks the U1 and stages prints. |
| `live/bridge/public/index.html` | Agent Snappy 95 UI: knit sweater, Win95 frame, mustache lip-sync rig, heart mouse trail, tap-to-enlarge previews. |
| `live/bridge/public/snappy-avatar.png` | Snappy portrait used by the rig. |
| `live/bridge/e2e-test.mjs` | End-to-end check against a running bridge. |
| `live/workers/agent_turn.py` | One conversation turn: model call, tool routing, Thomas voice (edge-tts `en-GB-ThomasNeural`). |
| `live/workers/workspace_worker.py` | Lists and opens workspace files (STL, 3MF, OBJ), flips and scales them, renders previews, handles plates. |
| `live/workers/fab_worker.py` | Shortcut designs from the Agent Snappy kit (pendant, ornament, snowflake). |
| `live/workers/slice_hosted.py` | Hosted Orca slicer for the U1 profiles. |
| `live/config.example.txt` | Every host-specific setting, as placeholders. |

Not included yet: `cad_worker.py` and `stt_worker.py`. They live only on the Sprite, and the worker copies here are a snapshot from Dec 30, 5:03 PM CT, before the later multi-plate changes. Pull the current Sprite files before relying on this as the source of truth.

Host-specific values (Sprite org and name, token file, Moonraker URL, workspace paths) were replaced with environment variables. `config.json`, `staged-u1.json`, `gcode-cache/`, `snapshots/`, backups and workspace 3MF files are deliberately not included.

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

The house preview renders are left out of this branch until the house geometry is cleared for publication. Until then the house cards show a broken image in the repo copy; the local preview build at `/workspace/snappy-judge/site` has them.
