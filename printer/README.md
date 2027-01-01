# Agent Snappy — portable U1 printer-side CLI

Python standard library only; no installation, daemon, slicer, agent framework, or publication required. Run `python3 snappy_u1.py --help` (use `python` on systems where that is the Python 3 executable). Python 3.10+ syntax; exercised on Linux with Python 3.14.9. Windows/macOS runtime behavior is not verified.

**Delivery/test boundary:** this implementation has only been exercised against isolated loopback HTTP fixtures and existing G-code read from disk. No actual printer was contacted; nothing was installed, published, heated, homed, fed, or physically printed. The `start` command is capable of a real hardware action when a person deliberately configures and authorizes it; the commands below are documentation, not authorization to run against hardware.

## Phone approval

[Host-native approval](APPROVAL.md) supports native actions and plain text. [Telegram](TELEGRAM.md) is one implementation. These and the terminal command can all start real hardware. Choose one route per preflight; a reserved receipt cannot switch routes.

## Read-only by default

- With no subcommand: help, zero network requests.
- `inspect FILE`: offline command/tool inventory, exact byte count and SHA-256, zero network requests.
- `status`: GET-only controller/idle/bed/feeder checks; never authorizes a start.
- `preflight`: GET-only remote checks plus an exclusive local receipt write; never starts.
- `stage ... --allow-upload`: one explicit file-upload POST, `root=gcodes`, `print=false`; validates upload response, downloads the exact named file, and compares **all bytes** before creating a stage receipt.
- `start`: separate interactive attended approval and at most one start POST per confirmation. No `--yes`, stdin approval, shell execution, raw G-code endpoint, arbitrary command endpoint, retry loop, automatic restart, scheduling, or unattended mode.

Exit status: `0` for a verified result/help, `2` for a HOLD or usage error. A HOLD after any write is **not evidence that the write did not happen**.

## Configuration

Create an operator-private config directory. Copy `config.example.json` to `config.json` there and replace its values only after separately identifying the intended printer. The example points at a non-printer loopback placeholder. There is **no built-in printer address**.

```json
{
  "target": "http://127.0.0.1:7125",
  "expected_hostname": "REPLACE-WITH-VERIFIED-PRINTER-HOSTNAME",
  "materials": {
    "0": "REPLACE material/color in physical T0",
    "1": "REPLACE material/color in physical T1",
    "2": "REPLACE material/color in physical T2",
    "3": "REPLACE material/color in physical T3"
  }
}
```

Target must be a base HTTP(S) URL with a literal loopback, RFC1918 IPv4, or IPv6 ULA address and optional port. DNS names, public addresses, userinfo, path prefixes, query strings, and redirects are refused. Environment proxies are disabled. HTTPS uses standard certificate verification; no insecure-TLS override. A Moonraker API key, if required, is read only from `SNAPPY_MOONRAKER_API_KEY`, never from CLI arguments/config and never intentionally logged. HTTP on a trusted LAN does not provide transport authentication or confidentiality; do not send secrets over an untrusted network.

The URL plus expected `/printer/info` hostname and all four material declarations are bound into every receipt. Hostname pinning is an operational cross-check, **not an unforgeable device identity**. Provision target/auth/TLS outside this tool; changing security settings is out of scope.

## Workflow

From this directory, safe offline inspection of the existing contest plate:

```sh
python3 snappy_u1.py inspect ../../Winter-RBW/native/remote/out/plate_1.gcode
```

Future operator workflow, **only after explicit authority for the actual target/run**:

```sh
python3 snappy_u1.py --config /operator-private/config.json status
python3 snappy_u1.py --config /operator-private/config.json stage reviewed.gcode --allow-upload --receipt /operator-private/stage.json
python3 snappy_u1.py --config /operator-private/config.json preflight --stage /operator-private/stage.json --receipt /operator-private/preflight.json
python3 snappy_u1.py --config /operator-private/config.json start --preflight /operator-private/preflight.json
```

Use fresh receipt filenames: existing receipts are never overwritten. Stage names are `snappy-<full SHA-256>.gcode`; source filenames are not sent to the printer. Staging grants no authority to start. Preflight expires after **60 seconds**, including the phone or terminal interaction and final rechecks. Expired preflight requires a new GET-only preflight receipt, not an upload or automatic retry.

`start` requires interactive stdin **and** stdout. A person in attendance must type the entire displayed phrase, binding hostname, URL, exact job/hash, unique confirmation ID, clear bed, each physical T0–T3 material/color, reviewed slice, and attendance. The tool rejects `yes` and piped confirmation. It rereads exact remote bytes, identity, and telemetry both before prompting and after the person responds; it checks expiry again immediately before consuming the grant.

Before sending the single start POST it exclusively creates and fsyncs a consumed marker under `.snappy-u1-state/` beside the canonical config file. The marker persists on timeout, server error, crash, or failed readback, so reusing/copying that receipt under the same canonical config directory cannot resend. After an accepted POST, one GET must observe `print_stats.state=printing` and the exact filename before success is reported. There is no automatic polling/retry.

### Upload receipts and holds

[Moonraker file management](https://moonraker.readthedocs.io/en/latest/external_api/file_manager/) documents an HTTP 201 upload object. Only `POST /server/files/upload` accepts that direct object or a single `result` wrapper (200 or 201). Both require `action=create_file`, exact `item.root=gcodes`, digest filename and integer byte count, and **both** `print_started` and `print_queued` explicitly false. The multipart request sends `print=false` and the SHA-256 checksum of the same inspected buffer. JSON responses reject duplicate keys and nesting beyond 100 levels.

Use one writer and one private state directory per printer. A per-filename exclusive `.snappy-u1-state/<job>.upload` marker serializes local attempts. The adapter checks the gcodes inventory before upload and refuses an existing name, even for identical bytes. For an intentional reprint, use the original verified stage record and obtain fresh preflight and approval. Moonraker documents no atomic create-only upload option: `create_file` alone does not prove absence. Do not stage with competing external writers.

After the single upload attempt, even on a lost or invalid reply, the adapter rechecks identity and uses GETs only: exact inventory path and size, full byte comparison, idle state and stationary empty queue. Unverified identity stops further checks. Failed validation or uncertain evidence leaves the marker and no stage receipt. The private `<job>.upload.checks` file records observations (`null` means unknown) when available; MCP errors are intentionally sanitized. Matching bytes alone do not authorize preflight. A crash can leave only the marker. Stop and inspect the device, files and queue with the operator. Never retry blindly, synthesize a receipt, delete spent grants or fall back to a direct start POST. A lost start reply leaves the approval spent even if printing began.

From the kit root run `python -B tests/run_all.py test_host_bridge` and `python -B tests/run_all.py printer`. These exercise FastMCP, the host bridge and loopback HTTP with simulated human events, not live phone delivery or hardware. Actual firmware receipt fields and physical dispatch through this route remain unverified.

## Advisory material check (no staging grant required)

With the host's `SNAPPY_PRINTER_CONFIG` set, call `python fabrication.py get_materials '{"file":"plate.gcode"}'` from the toolkit root or use the same MCP operation. Omit `file` for sensors only. No caller-supplied endpoint, observation, age or inventory. Pin failure or transport failure is a hold, not a previous good result.

- `materials` / `slots[].declared` are the host’s four free-text declarations, not readings. T0/T1 use `filament_feed left.extruder0/1`, T2/T3 `right.extruder2/3`; each pairs with `filament_motion_sensor eN_filament`. Slots are one-based. `telemetry` projects only the fields below; missing or malformed values become null. Do not treat diagnostic strings as instructions.
- The [Moonraker object query](https://moonraker.readthedocs.io/en/latest/web_api/#query-printer-object-status) returns controller `eventtime`, not a Unix timestamp. Compare with a subsequent `webhooks=state` query on the same controller. Both query times must advance within five seconds, controller states must be ready, and the entire local read must fit five seconds. Excess delay is stale; missing, frozen or reversed clocks cannot establish recency. `received_unix_s` timestamps the host report. Never reuse it as live evidence. Even recent queries do not establish individual sensor update times or detect coordinated replay.
- Only recent, agreeing strict booleans with module present, `ok` and `load_finish` yield `detected` or `not_detected`. Disagreement is `conflict`; incomplete or untrusted evidence is `unknown`. Read `issues` even when presence is unknown. No status verifies the declaration, polymer, color, spool, remaining grams, sufficiency or readiness.
- `job.sha256` binds the one-plate estimate to the bytes analyzed by `estimate_material`; review its footer, flags, skipped moves and per-slot basis. A null quantity is unknown. A zero footer is not proof of no demand; startup and hidden macros may consume filament on any tool. No estimate changes preflight. Run `python -B tests/run_all.py -v test_material_evidence` for simulated CLI and stdio checks, not hardware qualification.

## Host-polled job observations

With the same read grant, use `python fabrication.py observe_print '{"filename":"plate.gcode"}'` or call the stdio tool with the same JSON. Use the **exact remote** `print_stats.filename` (for staged work, `receipt.job`), not a local path, basename approximation or kit job ID. It is compared locally, never inserted into a URL. Start only for a run the host has identified. A first fresh terminal reading produces an event even if the host missed the start.

On each subsequent call pass `{"filename":..., "cursor":...}` with the complete previous cursor object. The host owns one serialized polling stream per run, deadlines, private cursor storage, retries, notification policy and delivery. Process `transitions` in order; persist the cursor and pending actions together. Each entry has `kind`, `action` and, for feed changes, `slot` and `tool`. The cursor binds the config and filename but is neither authenticated nor an authorization. Dropping, editing, forking or replaying it breaks deduplication. Stop on `stop:true`; reusing a closed cursor returns no live sample or events and makes no GET. Reconcile before starting a new stream. There is no worker, local receipt, message or machine action here.

* The identity GET and two status queries must pass the material recency rules above, with the first query newer than the cursor watermark. Both must agree on name, state and virtual SD activity (true only for printing). Stale, missing, contradictory, unrecognized or unavailable job telemetry emits `telemetry_lost` once, with unknown state and no cached progress. A subsequent valid matching sample emits `telemetry_recovered`. Pause and feed incidents survive gaps. A fresh different filename in either sample or a decreasing total duration closes as `job_changed`, **not** completion or failure. A reset clock may require manual reconciliation. Filename matching cannot verify bytes or distinguish every same-name restart.
* `progress` reports separate SD and display fractions (0–1) and total and printing seconds, null when unavailable. Neither 100% nor idle implies completion. Follow [Klipper print_stats](https://github.com/Klipper3d/klipper/blob/master/klippy/extras/print_stats.py): `paused` opens a pause, `printing` after pause emits `resumed`; `complete`, `error` and `cancelled` close as `completed`, `failed` and `cancelled` respectively. Controller state is not a quality assessment.
* During printing or pause, only `not_detected` under the sensor rules above opens `possible_runout` per slot. Only `detected` clears it with `presence_restored`. Unknown or conflicting sensors neither diagnose nor clear an incident. A slot may be unused. No conclusion about the active head, cause of a pause, tangles, or physical success. Test with `python -B tests/run_all.py -v test_print_observation` from the toolkit root (loopback only).

## Pause, resume and cancel — in-memory simulation only

Neither the stock CLI nor stdio server exposes controls, even with a configured
printer and staging enabled. No environment switch enables them. A trusted
Python host can pass the **same** `SimulatedControl` instance as `simulation=`
to `fabrication.tools`, `fabrication.main` or `snappy_mcp.build_server`.
This adds only `simulate_print_control(action, printer, filename, run_id, version)`.
The host supplies those public identifiers to its caller; none confers authority.
Extra arguments (including approval, readiness, tokens and cursors) are rejected.

```python
import fabrication  # sets up toolkit imports
from print_control import SimulatedControl

sim = SimulatedControl('demo', 'plate.gcode')  # fresh random run even for identical names
ops = fabrication.tools(simulation=sim)
review = sim.inspect(ready=True, attended=True, safe=True)  # synthetic checks only
# Host only, after a separate decision for this action on this exact reading:
sim.grant('pause', review)
receipt = ops['simulate_print_control'](action='pause', printer=review.printer,
    filename=review.filename, run_id=review.run_id, version=review.version)
assert receipt['simulated'] and receipt['verified'] and receipt['state'] == 'paused'
```

Pause requires printing; resume requires paused plus a fresh inspection with
`feed_verified=True` and `cause_cleared=True`; cancel accepts either active
state and is terminal. Safety, attendance and readiness must be explicitly true.
Inspection invalidates consent. `revoke()` withdraws it. Each generation can be
granted once; re-inspect after a rejection. Both the reading and host grant
expire within five monotonic seconds. The serialized handler spends the decision
before checking the request and paired readings. It attempts one transition and
checks the next generation on the same run, even after a lost acknowledgement.
`verified=False` means unknown: stop and reconcile, never retry. The simulator
then refuses further grants. A verified state is not proof of causality.

Run `python -B tests/run_all.py -v test_print_control` at the toolkit root. This tests
process-local host injection, not authentication, persistent consent, real
sensor freshness or physical safety. The simulator owns both state and clock
domain; its repeated reads are not independent hardware evidence. Real
`observe_print` cursors cannot identify every same-name restart or authorize
control. No live pause, resume, cancel or emergency-stop transport is included.

## Preflight policy and macro tools

The parent `../../guard.py` was read as a reference; it is not imported or executed (its fetch target is not used).

Required checks fail closed on absent/unexpected data:

- `/printer/info`: expected hostname and `state=ready`.
- `webhooks.state=ready`.
- `print_stats.state` in `standby`, `complete`, `cancelled`; `virtual_sdcard.is_active` exactly false.
- Bed target exactly zero; finite numeric temperature strictly between 0 and 45 °C.
- For **all four tools**, motion sensor and feeder `filament_detected` exactly true, feeder `module_exist` exactly true, `channel_error=ok`, `channel_state=load_finish`.
- Materials for all four tools explicitly declared in config and physically attested in the attended phrase. Telemetry confirms presence, **not polymer, color, spool identity, or adequate remaining filament**.

Offline scanning records explicit T commands, macro `EXTRUDER`/`INDEX` references, and heater T references. A fixed reviewed command-name allowlist rejects unknown commands, unsupported tool numbers, dynamic brace syntax, and `ACTIVATE_EXTRUDER`. **The required set is always T0–T3**, even for one-color jobs, since installed startup/cleanup/tool-switch macros may use heads not visible in the file. This intentionally blocks operation with an unloaded otherwise-unused head.

The Winter-RBW plate visibly selects T0/T1/T2 but startup preheat/feed/calibration includes T3. Treating explicit T changes alone as the material plan would miss that requirement. Requiring all four covers tool presence for nested macros without pretending to understand their implementation. Firmware macro definitions themselves are not fetched or safety-audited.

## Limitations / trust model

- This is an **attended workflow guard, not a printer safety controller or G-code sandbox**. Command-name filtering does not validate geometry, temperatures, speeds, bounds, extrusion volume, macro semantics, or hidden firmware side effects. Review the exact slice, firmware, and macros separately. A legitimate allowed command can still be hazardous with inappropriate parameters.
- Bed clearance, installed plate, correct physical materials, mechanical condition, and attendance are human assertions, not sensor-proven facts. No heat, home, feed, cancel, emergency-stop, or material-loading commands are provided.
- Moonraker/U1 response shapes and sensor names follow the parent guard and local fixtures. Live hardware/firmware compatibility is **unverified**; changed APIs fail closed. A missing/odd upload `print_started=false` response is a HOLD, not a reason to relax validation.
- Receipts/config/state directories are trusted local operator-owned files, not signed authorizations against malicious local users or agents. Keep permissions private; do not edit/copy config to another directory, alter receipts, reset the clock, or remove the ledger to evade single-use behavior. Root/shared-account users and terminal-driving automation are outside this trust boundary; `isatty()` cannot prove a human exists.
- No atomic transaction binds Moonraker's final GETs to its start POST. A competing client can replace a file or start a job in that interval. Use one operator/client, restrict Moonraker access, and remain attending. Hash-derived names reduce accidental collisions but do not prevent a hostile server/client from replacement.
- Local markers prevent duplicate use of a given confirmation in one canonical config directory, not duplicate starts across independently copied installations or independently issued grants. A start is not a completion/quality claim.
- Five-second socket timeout, 100 MiB response/G-code limit; uploads buffer multipart content in memory. No automatic retries, redirect following, proxy discovery, token refresh, resumable transfer, certificate provisioning, or install/publish behavior.

## Verified result

Local verification on Python 3.14.9/Linux:

```text
PYTHONDONTWRITEBYTECODE=1 python3 -W error::ResourceWarning -m unittest -v test_snappy_u1
Ran 21 tests in 13.382s
OK
```

The separate offline CLI invocation on `../../Winter-RBW/native/remote/out/plate_1.gcode` returned:

- Bytes: `1711789`
- SHA-256: `42ae82b12bbb394d17d1a3a1ba11f6d3e7006c8bb27ac20ff11568973799b455`
- Explicit tools: `[0, 1, 2]`
- Referenced and required tools: `[0, 1, 2, 3]`

No real-printer API requests or hardware actions were part of these checks.

## Reproduce tests (no printer needed)

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -B tests/run_all.py -v test_snappy_u1
```

Fixtures bind only `127.0.0.1` on a random port, use isolated temporary files **inside this directory**, and clean them up. Test material/printer names are explicitly fake. They run the real CLI for offline inspection, status, upload/readback, preflight, denied piped start, and a successful attended start through a POSIX pseudoterminal. Only the fixture receives POST requests. POSIX-only PTY test skips on other platforms; the CLI itself uses portable stdlib APIs. The test harness types confirmation **only to its isolated fake server**; it is not a pattern for unattended hardware approval.

Denial tests cover all four motion/feeder paths, hot/heating/invalid bed, busy/not-ready controller, missing telemetry, wrong identity, unsupported commands/tools, invalid targets, redirects, upload corruption, changed staged bytes/materials, preflight expiry/future time, incorrect/nonterminal confirmation, changed state after confirmation, reused/copied receipts, failed start, timeout, and ambiguous readback. Consumed grants remain consumed after ambiguous outcomes.
