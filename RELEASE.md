# Agent Snappy 0.4.1 · A snowflake with your initial

Ask for a First Snow ornament, then add a raised initial and widen the branches without changing the pattern. See [the example](README.md). We checked all 26 letters in software. The ornament awaits its first physical test.

**Tested end to end on a real Snapmaker U1.** We designed First Snow earrings in a phone chat, reviewed the render, changed the material and approved the print in that same conversation. Our agent sliced the design and started the U1 while we were there. We took the earrings off the plate and inspected them.

Changes since `3aa475d`. Install from this folder using the [quick start](README.md). Use the matching [skill](SKILL.md) and [stdio setup](agent.md). Discover tools before use: installing the kit grants no printer access.

1. [Compose a plate](PLATE.md) of independent STL solids or confirmed First Snow pairs. Correct a spelling by regenerating the affected design and link, not by relabeling the old mesh.
2. Discover supported installed presets and slice the reviewed manifest on a configured Windows host. Inspect the audited first layer and tool assignments before proceeding.
3. [Stage and verify](printer/README.md) the selected bytes. An uncertain upload blocks continuation. A separate authenticated, attended decision is required to start; stock stdio cannot start a printer.
4. Bind [private recorder evidence](RECORDER.md) to a specific attempt. Archived images are not live views, and completion alone says nothing about quality.
5. Save [per-piece outcomes](HISTORY.md) and prepare just the identified replacement from the reviewed plate. Re-slice and seek new approval.

The opt-in `test_plate_journey` uses real Windows slicing, a loopback printer with simulated approval and synthetic recorder evidence. Run only on a configured slicer host with `SNAPPY_ENABLE_SLICE=1`, `SNAPPY_SLICER_CONFIG` pointing to the private config, `SNAPPY_NATIVE_JOURNEY=1` and private `TMPDIR` outside Git and the kit. This automated run is separate from the attended U1 print described above.

## Other tools since 0.3.0

- Inspect [3MF assemblies](THREE_MF.md) and remap supported explicit assignments into a new U1-oriented file. Independent mesh reload is not editable native project round-tripping. The built-in slice route still takes STL.
- Compare [filament and cost estimates](MATERIAL.md) by head. Actual consumption, firmware overhead and remaining spool mass are not measured.
- Keep [per-piece reviews](HISTORY.md) in an opt-in private host notebook. No automatic job capture. Export only with permission.
- Separate declared loads from sensor evidence and track [alert transitions](printer/README.md). Tested on loopback only. The host polls, retains the cursor and delivers notifications. Pause, resume and cancel are simulator contracts only, absent from stock CLI and MCP.
- [Diagnose a stopped job](REPAIR.md) and, with a separately verified host pin, generate a standalone upper STL. Narrow synthetic tests only: paired layer comments and convex two-ring prisms. No in-place restart, seam or strength validation.

No hardware qualification. Review orientation independently of rendered previews. No live messaging or printer test is needed for the README checks. For optional offline tests, set `ORCA_FIXTURE` as described in the 3MF guide and `WINTER_FIXTURE` to the original Winter-RBW directory with Job.json, native/remote/receipt.json and native/remote/out/plate_1.gcode. Keep both outside this tree. Without them the corresponding tests skip.