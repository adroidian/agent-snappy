# Expected paths through a layer

```python
from layer_reference import render_reference
image, metadata = render_reference(slice_bytes, layer=1)
```

Supply the complete, audited U1 Orca slice as bytes. The function reads no files, makes no network requests and executes no macros. It returns a Pillow RGB image and JSON-compatible metadata. `layer` is **one-based and inclusive**: a frame taken partway through layer N may legitimately lack some of these paths. This is not evidence of feed, adhesion, completion, failure or physical spool color.

- Without a matrix, `mode=schematic_top_down`, `schematic=true`: fixed 270 mm square bed, X right, Y up, centered, same scale across layers. The default 960×540 canvas also labels the schematic in its margin. Preserve metadata on small crops. Do not register this view against camera pixels.
- With `projection=[...]`, `mode=projected`: supply 12 row-major coefficients for exactly `size=(width,height)`. Multiply by `[X,Y,Z,1]` in mm, then divide the first two components by positive depth. Pixel origin is upper left. The host owns calibration, distortion correction and matching viewpoint. A supplied invalid projection raises `ValueError`; there is no silent fallback. Off-frame portions clip. This is a one-pixel centerline drawing in command order, not a depth-buffered surface, lens simulation or extrusion-width model.
- `segments` counts cumulative explicit paths before clipping; `layer_segments` counts only N. `tool_segments`, `tool_colors` and `fallback_colors` describe used tools; `z_range_mm` covers deposition endpoints, not travel hops. Includes explicit brim, supports, infill and tower paths, excludes pre-layer priming, E-only moves and travel. Orca `filament_colour` hex slots provide display colors; missing, malformed or background-matching slots use illustrative colors.

## Supported subset

Use standalone `;LAYER_CHANGE`, `; CHANGE_LAYER`, or consecutive `;LAYER:0` / `;LAYER:1` style numbering beginning at zero or one. Do not mix conventions. A Z hop or `;Z:` alone never starts a layer or establishes position. Supplied `CURRENT_LAYER` must agree. Only motion up to the next boundary is interpreted; the whole buffer is checked for record limits and palette comments. A truncated final layer cannot be distinguished reliably from a complete one. Bind the reviewed slice digest in the caller.

Assumes mm, absolute XYZ and T0 initially. Use whitespace-separated numeric words, G90/G91 for XYZ, M83 or M82 for E (absolute requires a known G92 E origin), and T0–T3. E is a shared logical coordinate, separate from each head's retraction debt. G92 E changes the coordinate, not the debt. A positive G0/G1 with XY movement draws only the fraction remaining after linear recovery. XYZ must be established before deposition. Non-extruding G2/G3 travel updates endpoints only. Stock startup E-only negative retraction before mode selection is treated as debt; known U1 pre-extrusion primes that head and invalidates position until re-established. Other recognized housekeeping, timing and camera macros are assumed to preserve print state; firmware-internal paths are unknown. No simulation of exclusions, skipped objects, flow changes or firmware offsets.

Unsupported commands, extruding arcs, inch mode, firmware retractions, XYZ resets, uncertain coordinates, missing/empty requested layers and invalid bounds raise `ValueError`. Limits: 64 MiB, two million LF/CRLF records of at most 65,536 bytes each, 8,192 stripped command bytes, layer 1–999999, one million segments, 64 million raster steps, dimensions 16–4096 and at most 8,388,608 pixels. Deposited XYZ must stay within 0–270 mm. Camera coefficients are bounded to magnitude 1e100, with numerical rank/depth checks and projected coordinates within ±16,384 px.

Run `python -B tests/run_all.py -v test_layer_reference` with Pillow installed. Synthetic camera tests establish pixel arithmetic only; they do not qualify a real camera.
