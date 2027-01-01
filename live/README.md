# Agent Snappy live + judges exhibition

This folder is the live Agent Snappy 95 workshop, current as of the final hosted demo.

- `live/`: browser UI, host bridge, and Sprite workers.
- `judges/`: a static exhibition copy of the same UI with canned replies, matching the public `/snappy/try` page.
- `examples/creeper-house/`: the prepared 59-part Creeper guinea pig house (`original.3mf`), its corrected slot mapping (`house.3mf.slots.json`), and colored previews.

## Layout

| Path | What it is |
| --- | --- |
| `live/server.mjs` | Node bridge on the host. Serves the UI, forwards turns to the Sprite, checks the U1 and stages prints. |
| `live/public/index.html` | Agent Snappy 95 UI: knit sweater, Win95 frame, mustache lip-sync rig, heart mouse trail, tap-to-open 3D viewer. |
| `live/public/viewer3d.js` | Interactive 3D viewer (drag to spin, pinch to zoom, auto-rotate, slot colors). |
| `live/public/vendor/three/` | Vendored three.js. No CDN. |
| `live/public/snappy-avatar.png` | Snappy portrait used by the rig. |
| `tests/agent/e2e-test.mjs` | Optional live end-to-end check against a running bridge and Sprite; not included in the offline test runner. |
| `live/sprite/agent_turn.py` | One conversation turn: model call through the Sprite AI gateway, tool routing, Thomas voice. |
| `live/sprite/workspace_worker.py` | Lists and opens workspace files, flips, scales, splits plates, recolors parts, renders previews. |
| `live/sprite/cad_worker.py` | Parametric CAD worker (manifold3d + trimesh, sandboxed with bwrap). |
| `live/sprite/fab_worker.py` | Shortcut designs from the Agent Snappy kit. |
| `live/sprite/slice_hosted.py` | Hosted Orca slicer for the U1 profiles, including multiple plates and the prime tower. |
| `live/sprite/slice_job.py` | Detached slicing job so a long slice does not block the chat. |
| `live/sprite/glb_export.py` | Exports a revision as a GLB for the 3D viewer. |
| `live/sprite/stt_worker.py` | Offline Whisper speech-to-text. |
| `live/sprite/starter-designs.json` | CAD recipes behind the starter chips. |
| `live/sprite/slice-presets-proven/` | U1 machine, process and filament presets used by the slicer. |
| `live/config.example.txt` | Every host-specific setting, as placeholders. |

## Run the live bridge

1. Copy `live/sprite/` to the Sprite, e.g. `/home/sprite/workshop/snappy-live/`, next to the Agent Snappy kit, Orca and the voice environment.
2. Copy `live/config.example.txt` to a private env file and fill in the Sprite org and name, the Sprite token file path, and the U1 Moonraker URL.
3. Start the bridge on the host:

```sh
set -a; . ./snappy.env; set +a
PORT=8463 node live/server.mjs
```

The bridge listens on 127.0.0.1 only. Put your own private tunnel or reverse proxy in front of it. It can stage prints on the printer, so do not expose it publicly.

Host-specific values are environment variables. `config.json`, `staged-u1.json`, caches, snapshots, backups, sessions and slice outputs are deliberately not included. The prepared house manifest is runtime state on the Sprite and is not committed, because it points at local artifact paths.

Printing stays attended: the bridge checks the printer is idle and the filament is loaded, and shows a camera snapshot before a job is sent. A person approves every print.

## judges/

Static files only. No model, no printer, no Sprite, no network calls beyond its own assets.

- Starter chips: Knit heart in a heart, Minecraft Esc keycap, Dapper robot in a top hat.
- House walkthrough chip: Find the house, then type "flip it upside down", "textured PEI, gyroid, brim", "print it".
- Tapping a model preview opens the interactive 3D viewer.
- "Print it" ends with: "In the real workshop, this would now start the U1."
- "Hear Snappy" plays a canned spoken greeting and never asks for the microphone.

Serve the folder as `/snappy/try/`. All asset paths are relative.
