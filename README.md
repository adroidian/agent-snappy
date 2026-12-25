![Agent Snappy — From chat to print. “A little bolder, with her initial?” An illustrated revision of Stella’s snowflake with an S at its center.](docs/chat-to-print.jpg)

# Agent Snappy

Design a 3D print with the agent already on your phone. Ask for a change, see the new render in chat, then decide what’s worth printing. Your computer handles the modeling and slicing.

**[Get Snappy free](https://kasnet.us/snappy/guide.html)** · [Try First Snow](https://aaron.kasnet.us/snow) · [Watch the First Snow card demo](https://www.youtube.com/watch?v=Y7C3D18tuBk)

**Tested end to end on a real Snapmaker U1.** We designed First Snow earrings in a phone chat, reviewed the render, changed the material and approved the print in that same conversation. Our agent sliced the design and started the U1 while we were there. We took the earrings off the plate and inspected them.

## Give this to your agent

> Read https://github.com/adroidian/agent-snappy/blob/main/agent.md and check what’s available. Ask before installing anything. Show me a 34 mm First Rain pendant named Ripple. Then show me the same design at 28 mm alongside it, at the same scale. Don’t connect to a printer.

Bring a trusted STL or start with [First Rain](recipes/first_rain/README.md) or [First Snow](recipes/first_snow/README.md). Try the illustrated revision with `design_ornament` using `{"name":"Stella"}`, then `{"name":"Stella","initial":"S","bold":true}`. Keep the name to preserve the pattern. One A–Z initial and its rim rise 0.6 mm above the 2 mm base. Bold widens the branches without closing the hanging hole. The red preview suggests a filament change above 2 mm; the single STL carries no color. This tool is for tree ornaments, not earrings or arbitrary STLs. You can inspect and render models without a printer.

## Set up your workshop

- **Connect your agent:** [Setup and tool reference](agent.md) · [Portable skill](SKILL.md) · [What’s new in 0.4.1](RELEASE.md)
- **Prepare a print:** [Compose a plate and slice](PLATE.md) · [Estimate material costs](MATERIAL.md)
- **Follow a print:** [Camera checks](VISION.md) · [Private recorder](RECORDER.md) · [Review and replace one piece](HISTORY.md)

Use MCP or the command line. For attended Snapmaker U1 printing, the host must [authenticate your approval](printer/APPROVAL.md) for the exact job. A design choice never starts a print. [Telegram](printer/TELEGRAM.md) is optional.

## Quick start without a printer

With Python 3.11 and Node 22 on PATH, run from the repository root:

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python doctor.py
python fabrication.py get_capabilities
python fabrication.py run_recipe '{"recipe":"first_rain","name":"Ripple","diameter":34}'
```

The JSON points to the STL and a preview rendered from its triangles. Supply your own trusted STL in `~/SnappyDesigns` for the same inspection, preview and offline preparation tools. See [the agent guide](agent.md) for workspace configuration, optional native slicing and hardware boundaries.

## Local MCP design tools

Configure a stdio MCP client with the absolute path to that Python interpreter as command and the absolute path to `snappy_mcp.py` as its single argument. Ensure Node is on PATH. Call `design_first_snow` with `{"design":{"name":"Winter"}}`. The response includes a plate preview and paths to four STL files under `~/SnappyDesigns` (override locally with `SNAPPY_OUTPUT`). The name is encoded in the QR link. This tool never connects to a printer. Run `python test_mcp_roundtrip.py` for a real client/server test. Review the render before preparing any physical job.

First Snow is the first recipe: one name becomes a pair of snowflakes and a corresponding song card. No printer or Windows computer needed to generate the models. See SKILL.md for operating rules. Keep all output folders outside this package; never distribute operator configs, private names, logs or machine files.

The QR opens the public First Snow player. The name is visible in the link. For offline playback use `Play-melody.html`. To self-host, serve `FirstSnow.html` over HTTPS and set `SNAPPY_MELODY_URL` to its short URL before generation. Verify the link and playback before printing.

## Inspect or convert a 3MF offline

Put a local project under `SNAPPY_OUTPUT` and run `python fabrication.py inspect_3mf '{"file":"tile.3mf"}'` or call `inspect_3mf` with the same JSON via stdio MCP. Review transformed part bounds and source filament numbers, not just the palette. For supported assemblies, `convert_3mf` writes a new U1-oriented 3MF with your slot order. See [examples and limits](THREE_MF.md). Neither operation slices or checks live spools. STL remains the only input for rendering and slicing.

## Run from this folder

Use Python 3.11 in a fresh virtual environment and Node 22. Install the recipe dependencies and QR audit library: `python -m pip install -r requirements.txt`. See the recipe README for offline preparation.

`python snappy.py --name Winter --out ../winter-design`

Inspect design/Plate.png, the models, QR and melody in the fresh output. Open Play-melody.html for local playback. The link contains the name.

## Slice, never auto-print

Copy slicer/config.example.json outside this folder, configure an existing trusted Windows SSH host, Snapmaker Orca installation and scratch parent. Use OpenSSH with modern SFTP-mode scp. Read slicer/README.md. Verify the physical mapping before use. For a red, black, white, green PLA load:

`python snappy.py --name Winter --out ../winter-slice --slicer-config ../windows.json --slots 3 2 1 3 --execute-slice`

Omit --execute-slice for local preparation only. The executed command returns Result.json and audit/Toolpaths.png. Check these against the operator's materials and design. The native output is native/remote/out/plate_1.gcode. The audit is specific to this layout. It is not a general G-code safety validator. Never run third-party jobs through the printer controls.

## Hardware is separate

Read printer/README.md for the attended workflow. Choose a supported chat method or the interactive terminal command. Both require a human beside the printer; only the latter requires typing at a computer. Never automate confirmation. Treat every re-slice as a new job requiring fresh review and consent, even when meshes match. A completed printer job alone does not establish physical QR readability or earring fit.

For a stopped job, [check the surviving height and review a separate repair STL](REPAIR.md) offline. Never resume over the partial print.

Compare [material and spool cost](MATERIAL.md) for trusted U1 G-code with `estimate_material` through the CLI or MCP. No printer configuration required.

With [private print history](HISTORY.md) enabled by the host, keep the successful pieces alongside the failures. `record_print_outcome`, `get_print_history`, `compare_print_history` and `export_print_history` use the same local notebook across CLI and MCP sessions. Off by default; no automatic collection.

## Checks without a printer

```sh
python test_mcp_roundtrip.py
python test_workshop.py
python -m unittest discover
python recipes/first_rain/test_rain.py
python recipes/first_snow/test_recipe.py
(cd printer && python -m unittest discover)
(cd slicer && python -m unittest discover)
```

The optional historical slice and Orca export are not distributed. See [fixture instructions](RELEASE.md). The automated printer tests use simulations so they can run without hardware. Retain third-party notices embedded in the HTML player.

## License

Original Agent Snappy code is [MIT licensed](LICENSE). Third-party tools, assets and libraries retain their own licenses. Preserve embedded notices.
