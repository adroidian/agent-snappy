# First Snow

Run `python generate.py --name Winter --out /path/to/new-folder` after installing the [toolkit dependencies](../../README.md). The QR opens the public First Snow player. The name is visible in the link. For offline playback use `Play-melody.html`. To self-host, serve `FirstSnow.html` over HTTPS and set `SNAPPY_MELODY_URL` to its short URL before generation. Verify the link and playback before printing.

## Shared registration and print handoff

Import **all four STLs together as one multi-part object**, preserving source coordinates. Do not auto-center, auto-arrange, drop-to-bed, or scale the parts individually. Card origin is (0,0,0); the pair starts at Y=69, Z=0 with a 5 mm horizontal gap and is centered at X=45. The dark/accent islands sit on the card's 1.2 mm substrate, not directly on the bed. Select each named part for material assignment; STL itself has no color metadata. Material colors in `Plate.png` are suggestions, not slicer mappings.

All meshes are reloaded and checked for closed positive-volume geometry, consistent winding, plate bounds and two earring bodies. The card's actual mesh raster must decode to the exact song URL. This is **mesh-validated, not sliced or physically printed**. Validate small features, supports, first layers, tools/materials and hardware eye fit in your own slicer before any physical run. No machine profile, tool slots, telemetry, printer credentials, or live printer state is included.

## Tests

From the toolkit root, run `python -B tests/run_all.py test_recipe -v`.
