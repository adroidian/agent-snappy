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

**On ambiguous upload/start:** inspect the printer and Moonraker state independently. Do not rerun a write to see whether it works, delete consumed markers, or manufacture a new preflight to retry without reconciling the physical state. A crash between consuming and sending deliberately burns the grant. Recover only through a newly reviewed, explicit human decision.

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
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_snappy_u1
```

Fixtures bind only `127.0.0.1` on a random port, use isolated temporary files **inside this directory**, and clean them up. Test material/printer names are explicitly fake. They run the real CLI for offline inspection, status, upload/readback, preflight, denied piped start, and a successful attended start through a POSIX pseudoterminal. Only the fixture receives POST requests. POSIX-only PTY test skips on other platforms; the CLI itself uses portable stdlib APIs. The test harness types confirmation **only to its isolated fake server**; it is not a pattern for unattended hardware approval.

Denial tests cover all four motion/feeder paths, hot/heating/invalid bed, busy/not-ready controller, missing telemetry, wrong identity, unsupported commands/tools, invalid targets, redirects, upload corruption, changed staged bytes/materials, preflight expiry/future time, incorrect/nonterminal confirmation, changed state after confirmation, reused/copied receipts, failed start, timeout, and ambiguous readback. Consumed grants remain consumed after ambiguous outcomes.
