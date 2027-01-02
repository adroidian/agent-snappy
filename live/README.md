# Agent Snappy 95 — Live Workshop Setup Guide

Good heavens, sire — welcome to the servants' quarters! Whether you own a **Snapmaker U1** or simply wish to try the CAD and slicing atelier in simulator-only mode, you can have your own private Agent Snappy 95 running on a **Fly.io Sprite** in about **1–2 minutes**.

## Prerequisites

1. **Node.js 22+** and **Git** on your local machine (Node runs the bridge; npx uses Git to download this repository).
2. **Fly.io Sprites CLI** (`sprite`) installed and logged in (`sprite login`), plus a Fly Sprites API token saved to a private `chmod 600` file outside the repo (e.g. `~/.config/agent-snappy/sprite.token`).
3. **One AI backend**:
   - **Option A (Recommended):** A Fly Sprites OpenAI AI Gateway connector ID, **or**
   - **Option B:** Your own `OPENAI_API_KEY` (stored `0600` on your Sprite, never committed).
4. *(Optional)* A **Snapmaker U1** reachable via Moonraker on your LAN (leave blank for simulator-only mode).

---

## Fast Path: Install + Device-Code Pairing (No Hand-Editing Config)

Create a folder for your workshop (for example `mkdir -p ~/snappy && cd ~/snappy`) and run every command below from that folder. Pairing saves your private `snappy.env` there.

The shorter `npx agent-snappy ...` commands are coming once Agent Snappy is published on npm.

### Step 1 — Provision your Sprite

```sh
npx -y github:adroidian/agent-snappy init \
  --org YOUR_FLY_ORG \
  --sprite my-snappy-workshop \
  --token-file ~/.config/agent-snappy/sprite.token
```

*(If you cloned the repository, you can also run `bash scripts/install-sprite.sh` with the same flags.)*

This creates your Sprite (or reuses an existing one), pushes the Snappy workers and CAD kit, installs Python 3.11 + `manifold3d`/`trimesh`, `edge-tts`, offline Whisper STT (`faster-whisper-base`), `bubblewrap`, and Snapmaker Orca, and runs a Sprite health check.

**Expected output:**
```text
==> [1/6] Ensuring Sprite 'my-snappy-workshop' exists in org 'YOUR_FLY_ORG'...
==> [2/6] Pushing Snappy workers and CAD kit to /home/sprite/workshop...
==> [3/6] Installing Python 3.11 CAD kit venv & edge-tts voice deps...
==> [4/6] Installing offline Whisper STT (faster-whisper-base)...
==> [5/6] Installing bubblewrap and Snapmaker Orca slicer...
==> [6/6] Writing Sprite runtime config (0600) and running Sprite health check...
{"ok": true, "owner_display": "sire", ...}
```

### Step 2 — Pair your local bridge (device-code flow)

```sh
npx -y github:adroidian/agent-snappy pair \
  --org YOUR_FLY_ORG \
  --sprite my-snappy-workshop \
  --token-file ~/.config/agent-snappy/sprite.token
```

Your terminal displays a short 8-character pairing code (10-minute TTL, single use) and opens the pairing page hosted on your Sprite:

```text
Agent Snappy 95 — Device Pairing
================================
  Pairing code : XXXX-XXXX
  Open URL     : https://my-snappy-workshop-xxxx.sprites.app/pair?session=...
  Expires in   : 10 minutes (single use)

Waiting for confirmation on your Sprite...
```

Enter the code in your browser, fill in your name (who Snappy should flatter — leave blank for "sire"), your AI Gateway ID or OpenAI API key, and your optional U1 Moonraker URL, then click **Confirm & Pair Workshop**.

The Sprite and bridge exchange a fresh random secret (saved `chmod 600` as `pair.secret`), write `snappy.env` (`chmod 600`) automatically, and run `doctor` immediately.

### Step 3 — Verify with `doctor`

```sh
npx -y github:adroidian/agent-snappy doctor
```

**Expected output (without a printer configured):**
```text
Agent Snappy 95 — Workshop Doctor
=================================
[PASS] Config: org=YOUR_FLY_ORG sprite=my-snappy-workshop owner="Alex" model=gpt-6.2-sol
[PASS] Sprite reachable: YOUR_FLY_ORG/my-snappy-workshop responded in 1800 ms
[PASS] Sprite workers: kit=ok, tts=ok, stt=ok
[PASS] Model reply: mode=fly-gateway-connection model=gpt-6.2-sol (1400 ms) reply="ready"
[PASS] Slicer present: bwrap + Snapmaker Orca + presets verified (/home/sprite/workshop/orca)
[SKIP] Printer reachable: PRINTER_MOONRAKER_URL not set
       Hint: No printer configured (simulator-only mode). Set PRINTER_MOONRAKER_URL or run `npx -y github:adroidian/agent-snappy pair` to connect a Snapmaker U1.
[SKIP] Filament loaded: No printer configured
[SKIP] Bed camera: No printer configured
---------------------------------
ALL REQUIRED CHECKS PASSED (5 pass, 0 warn, 3 skip). At your service!
```

When `PRINTER_MOONRAKER_URL` is set, `doctor` also checks that the U1 is reachable, reports loaded filament toolheads (slots 1–4), and fetches a bed camera snapshot.

### Step 4 — Start the local workshop bridge

```sh
npx -y github:adroidian/agent-snappy start
# or, from a cloned repository: npm start
```

When launched through npx, the bridge keeps uploaded models, snapshots and caches in `~/.local/share/agent-snappy/`, outside the npm cache.

Open **http://127.0.0.1:8463** in your browser. The bridge listens **only on `127.0.0.1`** — never expose it directly to the public internet, as it can stage prints on your U1.

---

## Manual Config Alternative

If you prefer a hand-managed env file instead of device-code pairing:

```sh
curl -fsSL https://raw.githubusercontent.com/adroidian/agent-snappy/main/config.example -o snappy.env
chmod 600 snappy.env
# Edit snappy.env (see inline comments for every key)
npx -y github:adroidian/agent-snappy doctor --config ./snappy.env
npx -y github:adroidian/agent-snappy start --config ./snappy.env
```

Every setting is documented in `config.example` (and `live/config.example.txt`).

---

## Printer Troubleshooting

Run these checks on the computer that runs the bridge, then run `npx -y github:adroidian/agent-snappy doctor` again.

| Problem | What to do |
| --- | --- |
| Wrong IP or the printer changed IP | Find the current IP on the U1's network screen and update `PRINTER_MOONRAKER_URL`. Add a **DHCP reservation** for the printer in your router so its IP stays the same. |
| Moonraker port | Use `http://PRINTER_IP`, the default port 80 through the U1's web UI. If that fails, try `http://PRINTER_IP:7125`. Open `<PRINTER_MOONRAKER_URL>/printer/info`; a working printer returns JSON. |
| Different Wi-Fi or VLAN | Put the U1 and the bridge computer on the same local network. Guest Wi-Fi, client isolation, and VLAN rules can block communication between them. |
| Printer asleep or offline | Turn the U1 on or wake it, and check its Wi-Fi connection. Wait for it to finish starting, then retry. |
| Camera URL | Open `http://PRINTER_IP/server/files/camera/monitor.jpg` (add `:7125` after the IP if you use that port). You should see a JPEG snapshot. If not, check that the camera is enabled, or restart the printer when it is idle. |
| Filament-slot mismatches | Slots 1–4 are the U1's four toolheads. Check the printer screen and load any empty slot you need. Update `FILAMENT_SLOTS` to match, for example `FILAMENT_SLOTS="1:PLA Silk:#D81B60,2:PLA Basic:#39FF14"`, and correct the material and color on the printer if needed. Before printing, verify that each model color maps to the intended toolhead. |

---

## Private Usage Log

Every model response appends one line to a private JSONL file on the Sprite: `~/snappy-data/usage.jsonl` (mode 0600, folder 0700). Each line records the UTC timestamp, session and turn id, response id, model, prompt, completion, total, cached and cache-write tokens, reasoning tokens, and latency. Prompts, replies, audio, and tool arguments are never written, and a logging failure never breaks a turn.

| Setting (environment or the Sprite's `sprite.env`) | Default | Meaning |
| --- | --- | --- |
| `USAGE_LOG` | `on` | Set to `off` to stop logging. |
| `USAGE_LOG_PATH` | `~/snappy-data/usage.jsonl` | Where the log is written. |
| `USAGE_PRICE_TABLE` | built-in | Optional JSON file of USD prices per 1M tokens, e.g. `{"models": {"gpt-6.2-sol": {"input": 2.0, "cached_input": 0.1, "cache_write": 2.5, "output": 10.0}}}`. |

Summarize usage by day and month (UTC), with an estimated cost:

```bash
# On the Sprite
python3 /home/sprite/workshop/snappy-live/usage_log.py
python3 /home/sprite/workshop/snappy-live/usage_log.py --json --prices prices.json
# From a checkout, against a copied log
npx -y github:adroidian/agent-snappy usage --file ./usage.jsonl
```

Costs are estimates from the price table, not a bill.

---

## Layout

| Path | What it is |
| --- | --- |
| `bin/agent-snappy.mjs` | CLI entrypoint (`init`, `pair`, `doctor`, `start`, `usage`). |
| `scripts/install-sprite.sh` | Provisions a Fly.io Sprite with workers, CAD kit, TTS/STT, and Snapmaker Orca. |
| `live/config.mjs` | Unified `.env` / CLI config loader shared by bridge, doctor, and pairing. |
| `live/pair.mjs` + `live/sprite/pair_server.py` | Short-lived, single-use device-code pairing flow. |
| `live/doctor.mjs` | End-to-end health check across config, Sprite, model, slicer, printer, filament, and camera. |
| `live/server.mjs` | Localhost-only Node 22 bridge serving the UI and staging attended U1 prints. |
| `live/public/theme.js` | Theme & persona registry (default: `ugly-sweater`; see `ROADMAP.md`). |
| `live/public/index.html` | Agent Snappy 95 Win95 UI, mustache lip-sync rig, tap-to-open 3D viewer. |
| `live/sprite/agent_turn.py` | Conversation turn runner (Fly AI Gateway or direct OpenAI, tool routing, TTS). |
| `live/sprite/slice_hosted.py` | Sandboxed (`bwrap`) Snapmaker Orca slicer with proven U1 presets, mesh checks, input-hash slice cache, and one retry on safer settings. |
| `live/sprite/usage_log.py` | Private per-response model usage log and summary. |
| `judges/` | Static offline exhibition copy matching `/snappy/try`. |

Printing always stays attended: the bridge checks that the printer is idle and filament is loaded, shows a fresh bed camera snapshot, and waits for explicit human approval before starting any print.
