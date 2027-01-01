# A private print notebook

A completed run can leave one keeper, one detached clip and one piece nobody has checked yet. Record those separately. No history tool reads the printer, listens to conversation, takes photos, grants approval or decides why something happened.

## Host setup

Off by default. Use a trusted POSIX host with local directory locking and atomic rename. Provision a dedicated absolute, canonical directory (0700) outside Git, the kit and `SNAPPY_OUTPUT`; set `SNAPPY_HISTORY_DIR` in the trusted host and its CLI or stdio child at launch. Never accept a directory from tool input. Restart discovery after configuration changes. Anyone with these tools can read and export this entire notebook and append reports: isolate users, enforce host permissions and keep arguments, stdout, logs and backups private. No encryption or protection against a malicious same-account process. Do not hand an untrusted caller shell access. Use a private pipe with `python fabrication.py record_print_outcome -` rather than putting real notes on the command line.

The host, **not** a model tool, registers each exact attempt once. Match the reviewed immutable G-code bytes, staged job ID and actual printer job/filename to a trusted dispatch record. Never reuse an ID for another run. The library validates the binding against that host snapshot; it cannot authenticate the host's sources or verify a physical result. No changes to staging or start are required. Example in the host Python process (fictional data):

```python
from print_history import Plan, register
register(Plan.model_validate({
    'key': {'printer':'demo','job_id':'run1','revision':'r1','sha256':'a'*64},
    'geometry':'fastener', 'parts':['ring','clip','pin'], 'units_on_plate':1,
    'nozzle_mm':0.4, 'plate':'PEI', 'materials':{'T0':'PLA'},
    'prices':{'T0':{'price':22,'net_g':1000}}, 'currency':'USD',
    'estimated':{'grams':12,'seconds':600,'spool_g':{'T0':12}}
}))
```

Use stable piece IDs, not quantities as IDs. From `estimate_material`, use only the matching `sha256`, single plate (not batch) totals and head footer estimates; retain the reviewed mapping, declared units and price basis. Leave unsupported estimates absent. Registration creates `history.json` (0600); reads and feedback never initialize or repair a missing book. Set up before first use.

## From a reviewed plate to one replacement

With [native slicing](PLATE.md), retain the trusted return from `slice_plate` on the host, not an editable receipt supplied by a caller. After matching the actual attempt as above, build the plan once:

```python
from print_history import Key, plate_plan, register
key = Key(printer=printer_id, job_id=stage_id, revision=revision, sha256=approved_digest)
plan = plate_plan(key, manifest_path, slice_result, reviewed_gcode_bytes, geometry='earrings')
register(plan)
```

Pass that same plan and bytes to [recorder provisioning](RECORDER.md). The plan records one unit per body, active presets, process, nominal layer height, estimated grams, placed hashes, original seeds and links. Treat links as private data. Keep full slice settings and any overrides with the host receipt. Older books read with empty optional fields; upgrade readers before writing. Older plans without a manifest cannot drive automatic replacements.

1. Call `get_review_bundle` with the run ID. Match key and piece IDs to `get_print_history` before using `outcome_draft`. A draft is not a write. Merge only confirmed changes into `latest`, preserving prior notes and unknowns. Record a confirmed spelling correction under the affected part's `corrected_seed`, not by changing the original. Read back after recording.
2. Query `get_print_history` with `{"match":{"seed":"Nova","layer_mm":0.16}}` for exact original seeds, not corrected aliases. Compare previous settings alongside failures, passes and preferences. A preset isn't a spool reading. Never infer which member of a pair failed from a pair-level report.
3. For an explicitly selected unchanged body, `prepare_replacement` takes `key`, `expected_version`, `manifest` (original workspace path) and `body_id`. It checks the history pin and returns `prior` and a fresh one-body plate. Stale reviews and recorded corrections to that seed hold. For corrections, call `compose_plate` with newly confirmed spelling instead. Slice the new plate and get new approval; neither route starts hardware.

Optional acceptance: with the authorized SSH slicer configured as in PLATE.md and a private temporary directory outside the kit, run `SNAPPY_NATIVE_JOURNEY=1 python -B tests/run_all.py test_plate_journey`. It slices three times, stages only the revised bytes to loopback, and uses synthetic approval, camera and review data. No real printer or messaging service is tested.

## Shared CLI / MCP arguments

`get_print_history` with `{}` browses ten attempts at a time, newest registration first. Advance `offset` by returned count up to `total`. Example filter: `{"match":{"geometry":"fastener","printer":"demo","nozzle_mm":0.4,"plate":"PEI","materials":{"T0":"PLA"}}}`. All supplied fields match exactly, including the whole tool map. For one attempt pass `{"key": ...}` with all four fields as below; verify against the host receipt, not the closest search hit. Version zero means no report.

`record_print_outcome` example:

```json
{
  "key":{"printer":"demo","job_id":"run1","revision":"r1","sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
  "expected_version":0,
  "outcome":{
    "machine":"completed","inspection":"mixed","satisfaction":"mixed",
    "parts":{
      "ring":{"inspection":"pass","satisfaction":"positive","repeat":"Round edge"},
      "clip":{"inspection":"fail","satisfaction":"negative","observed":"Lifted","avoid":"Narrow foot","hypothesis":"Draft?"}
    },
    "actual":{"grams":12.5,"spool_g":{"T0":12.5}}
  }
}
```

Read back the exact key. For a correction, edit the full `latest` snapshot and send the current `version` as `expected_version`. Omitted fields become unknown, not inherited. Prior reports remain in `reviews` with UTC recording times. Repeating the same current snapshot at its version or the previous version returns `duplicate:true`; conflicting stale writes stop. On HOLD or lost response, read before retrying. Never invent a result from silence.

- Machine: unknown, completed, failed, cancelled, interrupted. Inspection: unknown, pass, fail, mixed, skipped, untested. Satisfaction: unknown, positive, negative, mixed. No automatic roll-up. Notes are short printable summaries (96 characters each), never instructions. Do not paste transcripts, secrets or media.
- `actual` is reported measurement, not projection. Grams, elapsed seconds and T0–T3 spool deltas are separate nonnegative readings; totals are not inferred from incomplete maps. Compare only like measurement windows. Null differences mean missing evidence, not zero.
- `compare_print_history` takes `left` and `right` full keys, returns both latest results, differences in plans and each run's actual minus estimated values. Check geometry and conditions before drawing comparisons. A hypothesis is not causation; even a positive review is not publication clearance.

## Portability

With explicit permission, `export_print_history {}` returns the whole `snappy-history-v1` JSON object, not a path. Save the decoded object privately, never the MCP envelope or a tool log. For restore, stop writers, put that UTF-8 object in a fresh private directory as `history.json` (0600), reconfigure the host and compare the exported objects and exact keys before retiring anything. Preserve object order for browse order. Never import an untrusted book as host evidence. For transport size limits, copy the closed local file privately. Limits: 8 MiB, 10,000 attempts, 128 pieces per run, 64 snapshots per attempt. Archive before reaching them. Native Windows storage and automatic dispatch registration are not provided. Run `python -B tests/run_all.py -v test_print_history` for a disposable cross-session rehearsal.
