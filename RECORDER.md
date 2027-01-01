# Private recorder → per-piece review

Optional host Python adapter, not a daemon. No recorder root, network callback, permission switch or arbitrary path is accepted from CLI/MCP. Without host provisioning there is no bound review. Use one serialized producer and one fresh private `SNAPPY_VISION_DIR` per attempt and viewpoint as in [VISION.md](VISION.md); use a separate process per store. A vision reader can see the review key, part IDs, frame metadata and images. Only give that process to the authorized maker. Keep it separate from shared model folders, Git, logs and the history book.

## Binding and host loop

The host first verifies the exact dispatch receipt, bytes, printer, revision, unique attempt and matching machine history row. Do not pick a job by filename alone. A `print_history.Plan` carries the host attempt key and stable individual part IDs. Its `key.job_id` need not be the printer's history ID. The bridge checks the plan digest against the supplied bytes, printer ID and exact receipt filename against the history filename. It cannot authenticate telemetry, prove physical slice identity or know whether the host selected the right attempt. If that association is missing, inspect the archive separately; never manufacture IDs.

```python
from functools import partial
from pathlib import Path
import recorder_bridge as bridge

# Values and callbacks come from the trusted host, not a tool request.
run = bridge.provision(plan, reviewed_bytes, printer=printer_id, address=device_address,
                       receipt_job=receipt.job, job=verified_row, producer='lapse', capacity=24)
# Persist run privately. Resume with watch, not provision, after a restart.
poll = partial(bridge.lapse_tick, root=Path(private_readonly_mount))
for event in bridge.watch(run, address=device_address, read_job=read_exact_row, poll=poll):
    handle_privately(event)  # contains image data; do not log
```

`read_exact_row()` returns a trusted mapping with `job_id` (nonempty string), `filename`, `start_time` (positive Unix seconds, preserve JSON numeric representation), `status`, and `end_time` for terminal states. Run identity includes address, history ID, start and filename, as in `u1_camera`. Active states: printing, in_progress, paused or unknown. Terminal: completed, failed/error or cancelled, with a matching end timestamp. Do not synthesize a terminal event from an idle machine, stopped recorder, render, timeout or missing source. The iterator polls every eight seconds plus read time and yields through terminal. The host sets deadlines and stops on lost identity; exceptions are not machine failures. A discarded camera transition can leave a gap. If capture fails after telemetry, recover the last committed bundle with `print_vision.get_review_bundle(run)`; reconcile before restarting. No automatic intervention.

Event-driven hosts may instead call the poll callback on each recorder notification and `bridge.observe(run, address=device_address, job=row)` on matching telemetry. Poll once more after the last immutable recorder write if delayed. Each accepted frame advances the on-disk cursor atomically, not the entire batch. Earlier committed frames survive a later bad file. Errors require reconciliation. Keep input clocks synchronized.

* **lapse**: use a trusted, printer-specific, canonical absolute root. `lapse_tick` selects only `print-<integer start>-<12 hex>` via `lapse_key(job)`, matching the original Python tuple hash. It scans immutable `<19 Unix ns digits>-L<6 digits>-<12 SHA256 prefix>.jpg` in order. The timestamp is the recorder's sample/write time, not a verified camera clock. Short hashes check association/corruption, not authenticity. Files must arrive in order; older arrivals behind the cursor require a new offline replay. No symlinks, video-derived timestamps, `.part` imports or MP4 decoding. A missing folder yields no new evidence. These are printing-only archive samples, even when the machine completed; frame rate conversion can repeat or drop images. Layer zero means unknown.
* **archive**: provision with `producer='archive'`; call `archive_tick(run, samples)` with consecutive new `Sample(run, data, captured, layer, state, view)` records from a trusted adapter. Use true Unix capture seconds and actual observed state, or unknown. Replaying the exact last frame is safe. A terminal shot requires prior matching terminal telemetry and capture at or within 45 seconds after the end. No archive sample qualifies as live.
* **stock**: provision with `producer='stock'` and the exact canonical address configured for `u1_camera`. Only with separate live authorization use `poll=bridge.stock_tick`; this is the hardware path. Wake is separately opt-in and off by default. Never run a second producer on the same folder. The producer checks job and layer around the shot, requires a recent active predecessor for a terminal frame, and rejects stale or repeated terminal imagery. Missing shots remain missing.

## Review, not a verdict

Start the existing CLI/stdio reader with the same private vision directory. Call `get_review_bundle` with just `run`. It reconstructs the current sheet from the bounded ring (3–96 normalized frames), lists retained IDs, and returns `rolling`, `completion`, or `failure` (including cancellation). Older unbound stores return `not_bound`. Check `terminal_frame` and `missing_terminal_frame`: machine completion without a completion image is possible. Use `get_print_frames` for detail and `get_failure_timeline` to narrow an incident. The rolling window may not cover the onset; replay earlier originals separately if authorized.

Optional `view={'bed_z_mm': measured_z, 'coverage': 'partial'}` on a Sample or stock tick describes the contemporaneous bed, not layer height. Use visible, partial, out_of_view or unknown. No universal Z threshold, inferred obstruction or projection. The sheet preferentially retains the last explicitly visible in-print view still in the ring. A lowered bed may leave the frame. Check each region and actual visible features; do not move the bed for a view.

`key` and `outcome_draft` match `print_history.Key` and `Outcome`. Only machine state is populated; physical inspection and satisfaction remain unknown per piece. With separate permission look up the exact registered plan, merge confirmed findings into its latest snapshot, preserve earlier feedback, and use the normal history version check. Never submit the whole bundle or overwrite a review with the draft. No image, sheet, path or raw recorder output belongs in history.

Offline verification: `python -B tests/run_all.py test_recorder_bridge test_vision test_layer_reference test_print_history`. The stock path uses mocks, not a printer.
