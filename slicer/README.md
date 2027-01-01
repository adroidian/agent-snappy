# Portable Winter native slicer + offline slice audit

These files are self-contained: no imports from the parent workspace, printer guard,
private state, or business tooling. `slice.py` uses Python's standard library. The
raster/QR audit additionally requires **already available** Pillow, numpy, OpenCV
(`cv2`) and `zxingcpp`. Nothing installs dependencies automatically.

## Contract and boundaries

- Four **already aligned, millimeter-scale** STLs, in role order **base, dark,
  accent, earrings**. One common translation preserves their relative alignment;
  the adapter does not validate topology or prove the source files were aligned.
- `--slots 3 2 1 3` is the default **one-based** physical filament mapping:
  base → slot 3/T2, dark/QR → slot 2/T1, accent → slot 1/T0,
  earrings → slot 3/T2. Slot preview colors are indexed by physical slot, not role.
- All parts share `assemble_index: [1]`; native arrangement is enabled on that
  grouped assembly, following the reference adapter. No independent recentering
  or per-part rotations are introduced. Conservative combined envelope:
  230 × 230 × 265 mm; common XY center is (135.5, 136), lowest Z becomes zero.
- Every output directory must be new. Input STLs are only read. The recorded
  hashes identify inputs; the audit itself inspects G-code, not mesh equivalence.
- Default mode **only prepares local artifacts**. Only an explicit `--execute`
  calls SSH. Neither entrypoint contains printer endpoints, printer telemetry,
  upload-to-printer, start-print, desktop automation or publishing operations.
- The QR audit is specific to the Winter layout: card below Y=140 and earrings
  above it in sliced coordinates. Adjust `--split-y` for a translated arrangement.
  Dark and accent must each use a distinct card slot; base/earrings may share a
  slot, or earrings can have their own. Any mapping of 1..4 is accepted for native
  preparation, but ambiguous same-slot card roles fail the role/QR audit rather
  than guessing. A contrast-free QR is not certified.
- Selected startup tools and object-extruding tools are checked separately.
  Retractions, travel, purge/startup moves outside object markers and E-only
  unretractions are not counted as object extrusion. Unsupported arcs, unknown
  tools, relative-XY object extrusion, crossing layout regions, absent parts,
  profile/end-marker mismatch and unexpected layer relationships fail closed.
- This is **slice inspection**, not print authorization or physical QR verification.
  Every successful audit retains `hold: true` and `physical_print_verified: false`.

## Local preparation (no contact)

Run these examples from this `slicer/` directory. Set `WINTER` to your source folder
and `PYTHON` to an existing suitable Python interpreter; paths need not be inside
this repository. For the example layout:

```sh
WINTER=../../Winter-RBW
PYTHON=python3
"$PYTHON" -B slice.py --config config.example.json \
  --base "$WINTER/base.stl" --dark "$WINTER/dark.stl" \
  --accent "$WINTER/accent.stl" --earrings "$WINTER/earrings.stl" \
  --slots 3 2 1 3 --out my-prepared-job
```

Outputs: `assemble.json`, `inputs.json` (bounds, common translation, hashes,
slot/tool mapping) and `run.ps1`. Example config uses a **placeholder SSH alias**;
it contains no real host, user, account, credential or lab workspace path. Replace
`ssh_target`, `install_dir`, `remote_root` and optional shipped preset names/colors
in your own config. `remote_root` must be an absolute Windows drive path with an
existing parent. No credentials go in config: configure SSH keys/agent and host
trust outside this kit. BatchMode disables interactive credential prompts.

## Windows native adapter (implemented; not remotely exercised here)

After separate authorization for Windows slicing, repeat the preparation command
with **your config**, a **new output folder**, and `--execute`. Merely preparing a
folder never creates a remote directory. Preparation jobs are not resumable: a
later execution creates its own new UUID-named Windows scratch directory.

The adapter uses OpenSSH scp (SFTP mode) for inputs, encoded PowerShell over SSH for slicing, and base64 stdout for results. It compiles a small C# console host for the installed
`Snapmaker_Orca.dll` / `Snapmaker_Orca_main` entrypoint, bypassing the GUI launcher
used by the parent reference. The installation directory is passed through the
remote process environment, not embedded into C# source. Shipped presets are
resolved recursively (bounded depth); user/cloud presets are not loaded. Scratch
contains isolated TEMP/TMP/datadir, a resources junction, native presets, invocation,
logs, receipt and output archive. Timeout targets only the spawned native child.

No software install, desktop session, printer action or remote cleanup is performed.
The scratch folder is deliberately retained for diagnosis. This mechanism is not
an OS/network sandbox; native DLL behavior and compatibility with another Orca
version are **not proven by these offline tests**. Windows SSH, PowerShell, C#
compiler availability, junction permissions, installed profile names and exported
entrypoint must be validated in an authorized Windows run. Do not infer native
success from preparation. On execution, local success requires exit 0 in the
retrieved receipt and nonempty G-code; this is still not an extrusion/QR pass.

## Audit an existing slice (offline)

Supply the expected QR payload explicitly: it is not read from the G-code or
silently taken from private Job state. An optional receipt verifies native exit 0;
without it the report explicitly says `native_receipt_checked: false`.

```sh
WINTER=../../Winter-RBW
# Existing parent interpreter used for this delivery; no installation needed:
PYTHON=../../.venv/bin/python
"$PYTHON" -B audit.py \
  --gcode "$WINTER/native/remote/out/plate_1.gcode" \
  --receipt "$WINTER/native/remote/receipt.json" \
  --expected-qr 'REPLACE_WITH_EXACT_SONG_FROM_JOB_JSON' \
  --slots 3 2 1 3 --out my-offline-audit
```

Outputs: `Slice.json`, `Top-QR.png` (top dark extrusion raster), `Toolpaths.png`.
QR decoding uses 11 px/mm and a 5 px raster stroke, tests Gaussian kernels
1/3/5/7, requires at least three successful exact payload matches, and rejects
any conflicting decoded payload. This models sliced paths, not lighting, actual
filament width, shrinkage or a physical camera scan. Raster stroke is a diagnostic
rendering choice, not an assertion of measured nozzle width.

## Standalone tests

Standard-library-only tests can run under any existing Python 3:

```sh
cd ..
python3 -B tests/run_all.py test_generic test_slicer -v
```

