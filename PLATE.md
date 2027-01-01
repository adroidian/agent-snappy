# Independent plates · snappy-plate-v1

`compose_plate` and `reprint_piece` are offline design tools, not print commands. Discover both with `get_capabilities`. The CLI and `snappy_mcp.py` stdio server accept the same JSON arguments. Use the toolkit environment and a private `SNAPPY_OUTPUT` workspace. Only the earrings generator needs Node 22+.

```sh
python fabrication.py compose_plate '{"items":[{"id":"oak","seed":"Winter","confirmed_seed":"Winter","slot":2},{"id":"pine","seed":"Nova","confirmed_seed":"Nova","slot":3}]}'
```

This makes four solids, no card, QR or alternate finish. Obtain an exact spelling from the maker **before** supplying `confirmed_seed`. Equality is a consistency check, not authentication. Seeds must already be trimmed NFC, 1–20 characters, ≤40 UTF-8 bytes, alphanumeric first, then alphanumerics, spaces, apostrophes or hyphens. A different generator key fails closed. Repeat a seed under another ID for another pair. Optional `right_slot` overrides `slot` for that half only. The bundled pair geometry keeps its original spacing, orientation and 1.6 mm thickness. The song fragment uses the exact input with `m=pair&t=1.6` and the recipe's HTTPS player (host override `SNAPPY_MELODY_URL`). Links and labels disclose the seed. Generation does not fetch the player or test playback. Review the exact seed alongside the preview. For a spelling change create a new composition with the corrected confirmation; never rename existing geometry.

For a trusted single-solid STL in the workspace, repeat it or mix with pairs:

```sh
python fabrication.py compose_plate '{"items":[{"id":"pin","file":"pin.stl","slot":1,"center_mm":[75,136]},{"id":"spare","file":"pin.stl","slot":4,"center_mm":[185,136]}]}'
```

- Each item has a unique ID `[a-z][a-z0-9_-]{0,23}` and integer physical slot 1–4. Reserve `-left` and `-right` expansions for pairs. Up to 32 output bodies, 500,000 triangles total, subject to the toolkit's input limits. STL units are mm. Use separate files for independent solids, not registered layers or card parts.
- Supply every item's XY bounding-box center (whole pair for earrings) or omit all centers for centered shelves in request order. No rotation, scaling or optimized nesting. Bottom Z is translated to zero. Conservative U1 box: X 20.5–250.5, Y 21–251, Z 0–265 mm. Require ≥3 mm separation on X or Y between projected bounding boxes (0.0001 mm float tolerance). Overlapping boxes fail even if the shapes could interlock. Recheck slicer-specific exclusions, brims and towers separately.
- Validate input and exported solids for finite, nondegenerate triangles, one connected closed shell, consistent winding and positive volume. No hole filling. Not a self-intersection, adhesion, strength or printability guarantee. Labels and slot colors are preview annotations only, not geometry or known spool colors.

## Replace exactly one

Call `reprint_piece` with `manifest` and `sha256` copied from the **reviewed receipt**, `body_id` from `plate.bodies` (e.g. `pine-right`) and optional integer `slot`. For example, with those receipt fields in shell variables:

```sh
python fabrication.py reprint_piece "$(python -c 'import json,sys; print(json.dumps(dict(manifest=sys.argv[1],sha256=sys.argv[2],body_id="pine-right",slot=4)))' "$manifest" "$sha256")"
```

Every source body must still verify. The new directory contains only the selected STL, byte-identical at the original coordinates, its labeled preview and a new manifest referencing the parent digest. ID and assembly index do not change. The original directory and siblings stay untouched. Re-slice the new plate; never reuse the old toolpaths.

## Slicer interface

Both operations return `{manifest, sha256, preview, plate, printer_contact:false, print_authorized:false}`; stdio also returns PNG bytes. Absolute paths are local to the host. `sha256` covers the exact UTF-8 `Plate.json` bytes, not the pretty-printed transport. `plate` is its decoded object. Move the directory intact within a trusted workspace; pass the new manifest path and the original digest. A digest is not a signature or operator approval.

- `schema_id: "snappy-plate-v1"`, `parent_sha256: null` or original manifest digest, `bodies`: nonempty ordered array.
- Body: `id`, `assemble_index` (unique positive integer, possibly sparse on replacement), `slot` (one-based), `file` (`body-<id>.stl` relative to manifest), `sha256` (placed STL bytes), `source_sha256` (input bytes or unsplit generator STL), `bounds_mm` (`[[xmin,ymin,zmin],[xmax,ymax,zmax]]`), `snow` (null or `{pair_id,side,seed,confirmed_seed,design_id,song}`). See `plate.Plate.model_json_schema()` for field types.
- Call `plate.read_plate(manifest, sha256)` before staging. It returns a list of `(Body, verified_stl_bytes)` after validating **all** entries. Stage those bytes, not paths reopened later. The STLs already contain absolute bed coordinates: use one object per body, count 1, `filaments:[body.slot]`, distinct `assemble_index:[body.assemble_index]`, zero additional XYZ translation and `need_arrange:false`. Do not center each body or apply CLI transforms. Confirm placement, exclusion groups and tool mappings against actual native output. This contract does not itself prove native slicing or firmware exclusion support.

## Native offline slicing

The host sets `SNAPPY_ENABLE_SLICE=1` and `SNAPPY_SLICER_CONFIG` to a trusted private file outside `SNAPPY_OUTPUT` (see `slicer/config.example.json` and `slicer/README.md`). Use a private single-writer workspace and trusted Windows install. The registered CLI/stdio operations are identical:

- `discover_presets {}` reads shipped U1 0.4 profiles over SSH, resolves inheritance and returns the installed subset of supported Standard processes (mm) and PLA/PETG filaments (family). No user presets, GUI state, spool sensing or printer request. Colors come from the host config, not the spool. Process and filament defaults in the config are not used for plates.
- `slice_plate` requires the reviewed plate path and digest, exact discovered process, **four** exact filament names ordered by physical slot and `execute:true`. A fresh inventory is checked before slicing. Set slots 1–4 at composition, not by editing the manifest. Recompose for a whole-order slot change or use `reprint_piece` for a single replacement. Use only one active material family per plate; unused slots still matter for startup. Example with the two-pair composition above:

```sh
python fabrication.py discover_presets
python fabrication.py slice_plate - <<JSON
{"manifest":"$manifest","sha256":"$sha256","execute":true,
 "process":"0.16mm Standard @Snapmaker U1 (0.4 nozzle)",
 "filaments":["Snapmaker PLA Basic @U1 0.4 nozzle","Snapmaker PLA Basic @U1 0.4 nozzle","Snapmaker PLA Matte @U1 0.4 nozzle","Snapmaker PETG @U1 0.4 nozzle"]}
JSON
```

The fixed process overrides are Arachne, 15% min feature, 50/60 mm/s initial outlines/fill, 10% gyroid, prime volume 25, no fitted arcs. Textured PEI; initial height is separate from nominal layer height. No support generation. The native CLI runs in isolated scratch. Preserve `Slice.json` beside `FirstLayer.png`; the returned `sha256` now covers `gcode`, not `manifest_sha256`. Local/remote job trees contain private profiles and paths. Quarantine failed jobs; never dispatch from scratch or a missing receipt.

Check `model_tools`, `explicit_tools`, `referenced_tools`, `required_tools` (zero-based), startup feed/calibration, each object's group and commanded initial temperatures, `estimated_time`, `grams`, `grams_by_slot` (rounded separately). The PNG shows actual first-layer extrusion centerlines, not bead widths: T0 coral, T1 violet, T2 white, T3 mint. Ungrouped paths can include a purge tower; inspect placement. Exclusion names are slicer evidence only. All four heads can be needed even on a one-piece replacement.

The audit rejects missing or displaced groups, wrong model tools, unexpected process/material metadata, missing startup calibration, unsupported motion, missing first-layer paths, section contours over 1 mm from paths and missing/blocked First Snow eyelets. It samples the mesh at half initial height, rasterizes at 0.05 mm, and checks for enclosed clearance around the upper hole. `inspect_small_gaps` flags other opening candidates for manual review. This is not proof of adhesion, strength, exact void dimensions, firmware registration, physical spool identity or print approval. Unsupported layouts may conservatively fail.

Run `python -B tests/run_all.py -v test_plate test_geometry test_native_plate test_layer_reference`. To replay a private native result and reject mutations offline, set `SNAPPY_REPLAY_ARGS` and `SNAPPY_REPLAY_RESULT` to files containing the slice request and response JSON, with the same workspace and intact job tree.
