# Agent Snappy

Describe an object in chat, review the render on your phone and refine it with your agent before committing to plastic. [Watch First Snow on the U1](https://www.youtube.com/watch?v=Y7C3D18tuBk).

Start with the [portable skill](SKILL.md) for the design conversation. The MCP server makes the First Snow example. Custom models need separate CAD tools. For attended U1 printing, [use your agent’s existing conversation](printer/APPROVAL.md). The agent can choose native actions or a one-time plain-text reply from the methods its host supports. Telegram is an [optional example](printer/TELEGRAM.md), not a dependency. The host must authenticate the maker and connect its messaging service.

The QR opens the public First Snow player. The name is visible in the link. For offline playback use `Play-melody.html`. To self-host, serve `FirstSnow.html` over HTTPS and set `SNAPPY_MELODY_URL` to its short URL before generation. Verify the link and playback before printing.

Original Agent Snappy code is MIT licensed (LICENSE). Third-party tools, assets and libraries retain their own licenses. Preserve embedded notices.

## Local MCP design tool

After installing the recipe dependencies below, install `mcp==1.30.0` in that same Python environment. Configure a stdio MCP client with the absolute path to that Python interpreter as command and the absolute path to `snappy_mcp.py` as its single argument. Ensure Node is on PATH. Call `design_first_snow` with `{"design":{"name":"Winter"}}`. The response includes a plate preview and paths to four STL files under `~/SnappyDesigns` (override locally with `SNAPPY_OUTPUT`). The name is encoded in the QR link. This tool never connects to a printer. Run `python test_mcp_roundtrip.py` for a real client/server test. Review the render before preparing any physical job.

First Snow is the first recipe: one name becomes a pair of snowflakes and a corresponding song card. No printer or Windows computer needed to generate the models. See SKILL.md for operating rules. Keep all output folders outside this package; never distribute operator configs, private names, logs or machine files.

## Run from this folder

Use Python 3.11 in a fresh virtual environment and Node 22. Install the recipe dependencies and QR audit library: `python -m pip install -r recipes/first_snow/requirements.txt zxing-cpp==3.2.2`. See the recipe README for offline preparation.

`python snappy.py --name Winter --out ../winter-design`

Inspect design/Plate.png, the models, QR and melody in the fresh output. Open Play-melody.html for local playback. The link contains the name.

## Slice, never auto-print

Copy slicer/config.example.json outside this folder, configure an existing trusted Windows SSH host, Snapmaker Orca installation and scratch parent. Use OpenSSH with modern SFTP-mode scp. Read slicer/README.md. Verify the physical mapping before use. For a red, black, white, green PLA load:

`python snappy.py --name Winter --out ../winter-slice --slicer-config ../windows.json --slots 3 2 1 3 --execute-slice`

Omit --execute-slice for local preparation only. The executed command returns Result.json and audit/Toolpaths.png. Check these against the operator's materials and design. The native output is native/remote/out/plate_1.gcode. The audit is specific to this layout. It is not a general G-code safety validator. Never run third-party jobs through the printer controls.

## Hardware is separate

Read printer/README.md for the attended workflow. Choose a supported chat method or the interactive terminal command. Both require a human beside the printer; only the latter requires typing at a computer. Never automate confirmation. Treat every re-slice as a new job requiring fresh review and consent, even when meshes match. A completed printer job alone does not establish physical QR readability or earring fit.

## Checks without a printer

```sh
python test_mcp_roundtrip.py
python recipes/first_snow/test_recipe.py
(cd printer && python -m unittest discover)
(cd slicer && python -m unittest discover)
```

The optional historical slice fixture is not distributed. Printer tests use simulations. Retain third-party notices embedded in the HTML player.
