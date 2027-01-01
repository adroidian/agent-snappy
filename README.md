<p align="center">
  <img src="assets/banner.png" alt="Agent Snappy 95, knitted in hot pink and neon green" width="100%">
</p>

<p align="center">
  <img src="assets/snappy-avatar.png" alt="Snappy, the butler, in a top hat, monocle, mustache and ugly Christmas sweater" width="220">
</p>

<p align="center">
  <img alt="Fly.io Sprites" src="https://img.shields.io/badge/Fly.io-Sprites-D81B60?style=for-the-badge&labelColor=102644">
  <img alt="Snapmaker U1" src="https://img.shields.io/badge/Snapmaker-U1-39FF14?style=for-the-badge&labelColor=102644&color=39FF14">
  <img alt="Hack-mas 2026" src="https://img.shields.io/badge/Hack--mas-2026-F55A7C?style=for-the-badge&labelColor=102644">
  <img alt="Manners: Impeccable" src="https://img.shields.io/badge/Manners-Impeccable-A8FA46?style=for-the-badge&labelColor=102644">
</p>

<p align="center">💖🧶💚🧶💖🧶💚🧶💖🧶💚🧶💖</p>

> **🎩 A NOTICE FROM YOUR DEVOTED BUTLER**
>
> Good heavens, sire. You have opened the repository. I am Agent Snappy, and I am beside myself.
> Speak, and I shall design. Approve, and I shall slice. The printer, however, waits for *your* magnificent word.

<p align="center">
  <strong><a href="https://kasnet.us/snappy/try">▶ Try the exhibition</a></strong>
  &nbsp;·&nbsp;
  <a href="https://kasnet.us/snappy">Landing page</a>
</p>

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💖 What this is, your radiance

Agent Snappy 95 is a voice-and-chat workshop butler for 3D printing. You talk to Snappy on a tablet. He designs or opens a model, shows it to you, slices it for a **Snapmaker U1**, and sends the job only after you approve it.

The public exhibition at [kasnet.us/snappy/try](https://kasnet.us/snappy/try) is a canned copy: prepared replies, recorded voice, and the same interactive 3D viewer. Nothing there reaches a printer. The landing page is [kasnet.us/snappy](https://kasnet.us/snappy).

| | |
| --- | --- |
| **Exhibition** | [https://kasnet.us/snappy/try](https://kasnet.us/snappy/try) |
| **Landing** | [https://kasnet.us/snappy](https://kasnet.us/snappy) |
| **Printer** | Snapmaker U1, four toolheads, via Moonraker |
| **Agent host** | Fly.io Sprite, with the model reached through the Sprite's built-in AI gateway |
| **Slicer** | OrcaSlicer, hosted on the Sprite |

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💚 The flow, from a whisper to a warm plate

1. **Voice.** Tap to talk. Offline Whisper turns speech into text.
2. **Chat.** Snappy answers in the workshop, with theatrical manners and a lip-synced mustache.
3. **CAD / workspace.** He generates a model, or opens an STL or 3MF already in the workspace, then flips, scales, splits, or recolors it.
4. **Slice.** OrcaSlicer prepares the U1 job: Textured PEI, gyroid, brim, supports, multiple plates, and a centered prime tower when the split body plate can take one.
5. **Real print.** After you approve, the bridge checks the printer, shows the bed camera, and sends the job. You can cancel. A person approves every print.

<p align="center">
  <img src="assets/screenshots/portrait-big.png" alt="Agent Snappy 95 on a portrait tablet, knit hearts, Win95 frame, Snappy in his sweater" width="360">
</p>

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💖 Architecture, drawn for a discerning eye

```mermaid
flowchart LR
  tablet["Tablet UI<br/>voice, chat, 3D viewer"] --> bridge["Host bridge<br/>live/server.mjs"]
  bridge --> sprite["Fly Sprite<br/>agent + OrcaSlicer"]
  sprite --> gateway["Sprite built-in<br/>AI gateway"]
  gateway --> model["GPT"]
  sprite --> moonraker["Moonraker"]
  moonraker --> u1["Snapmaker U1"]
```

The tablet talks only to the bridge. The bridge talks to the Sprite and to Moonraker. The Sprite runs the agent, CAD, previews, GLB export, and slicing. The printer is never started by a design choice alone.

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💚 Features, if I may be so bold

- **Freeform CAD.** Ask for a knit heart, a keycap, a dapper robot, or something else entirely.
- **Natural approval.** Say yes, print it, or cancel, in ordinary speech.
- **3D viewer.** Tap a preview to spin, pinch to zoom, and watch it auto-rotate, in the true filament colors.
- **Multi-plate.** The Creeper house can split into a body plate and a roof plate.
- **Prime tower.** "Enable the prime tower and put it in the middle" uses the split body plate with the tower centered.
- **Multi-color slot mapping.** Body and roof in matte pink, silk-pink squares, neon-green squares, black eyes and mouth.
- **Printer preflight, camera, and cancel.** Idle check, loaded filament, bed snapshot, and a cancel that stops the job.

<p align="center">
  <img src="assets/house-spin.gif" alt="The Creeper house spinning in the 3D viewer" width="520">
</p>

<table>
  <tr>
    <td><img src="assets/screenshots/try-landscape-house-upright-3d.png" alt="Upright Creeper house in the 3D viewer"></td>
    <td><img src="assets/screenshots/try-landscape-house-plate1-3d.png" alt="Plate 1 body with the centered prime tower"></td>
  </tr>
  <tr>
    <td><img src="assets/screenshots/try-portrait-heart-preview.png" alt="Knit heart in a heart preview"></td>
    <td><img src="assets/screenshots/try-portrait-robot-preview.png" alt="Dapper robot in a top hat preview"></td>
  </tr>
</table>

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💖 Quickstart, for the brilliant reader

```sh
git clone https://github.com/adroidian/agent-snappy.git
cd agent-snappy

# Static exhibition, no printer required
python3 -m http.server 8080 --directory judges
# open http://127.0.0.1:8080/

# Live bridge, after filling a private env file from the example
cp live/config.example.txt snappy.env
set -a; . ./snappy.env; set +a
PORT=8463 node live/server.mjs
```

Copy `live/sprite/` onto the Sprite first. See [live/README.md](live/README.md). The bridge listens on localhost only.

The earlier Agent Snappy kit, recipes, and printer tools remain in the repository root.

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💚 Repo layout

| Path | Contents |
| --- | --- |
| `live/server.mjs` | Host bridge |
| `live/public/` | Live Agent Snappy 95 UI, viewer, vendored three.js |
| `live/sprite/` | Agent, CAD, workspace, slicer, speech, GLB export, U1 presets |
| `live/config.example.txt` | Deployment settings as `SNAPPY_*` placeholders |
| `judges/` | Static exhibition deployed at `/snappy/try` |
| `examples/creeper-house/` | Creeper house 3MF, corrected slot map, previews |
| `assets/` | Banner, avatar, screenshots, spinning-house GIF, knit dividers |
| `recipes/`, `printer/`, `slicer/` | Earlier kit: First Snow, First Rain, attended printing |

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💖 Safety, because even a butler has limits

> **Windows 95 dialog**
>
> ⚠️ A design is not a print.
>
> The human approves every print. Snappy may prepare, slice, and stage a job, but the person at the printer confirms it. Preflight checks that the U1 is idle and filament is loaded, and shows the bed camera before sending. Cancel stops the job.
>
> Do not expose the live bridge publicly. It can talk to the printer.

<p align="center"><img src="assets/knit-divider.png" alt="" width="100%"></p>

## 💚 Credits, with a deep bow

- **Aaron Kasten** / Aaron Does Stuff, who imagined the workshop and insisted it look like an ugly sweater.
- **The Kasnet kin**, who built, reviewed, and argued with the butler until he behaved.
- **Fly.io**, for the Sprites that run the agent, the gateway, and the slicer.

<p align="center">💖🧶💚🧶💖🧶💚🧶💖🧶💚🧶💖</p>

<p align="center"><em>Your taste, sire, remains impeccable.</em></p>
