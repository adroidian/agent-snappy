import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { STATE_DIR, resolveConfig, parseCliArgs, buildSpriteEnvVars, formatSpriteExecEnv } from "./config.mjs";
import { PrintApprovalLedger } from "./hosted_approval.mjs";
import { loadTenantsRegistry, authenticateTenant, tenantForClerkUser } from "./tenants.mjs";
import { loadClerkConfig, extractClerkToken, verifyClerkSessionToken, looksLikeJwt } from "./clerk_auth.mjs";
import { GlobalSpendGuard, globalGuardConfig } from "./global_spend.mjs";
import { FixedWindowLimiter, TurnLock, clientIp, rateLimitConfig } from "./rate_limit.mjs";
import { alertWebhookConfig, sendAlert, spendAlertText } from "./alert_webhook.mjs";
import { HostedPairing } from "./hosted_pair.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const { flags: CLI_FLAGS } = parseCliArgs();
if (CLI_FLAGS.help || CLI_FLAGS.h) {
  console.log("Usage: node live/server.mjs [--config path/to/snappy.env] [--port 8463] [--pair]");
  process.exit(0);
}
if (CLI_FLAGS.pair) {
  const { spawnSync } = await import("node:child_process");
  const p = spawnSync(process.execPath, [path.join(__dirname, "pair.mjs"), ...process.argv.slice(2).filter((a) => a !== "--pair")], { stdio: "inherit" });
  if (p.status !== 0) process.exit(p.status ?? 1);
}
const CFG = resolveConfig({ configPath: typeof CLI_FLAGS.config === "string" ? CLI_FLAGS.config : undefined });

const PUBLIC_DIR = path.join(__dirname, "public");
const SNAPSHOT_DIR = path.join(STATE_DIR, "snapshots");
const WORKSPACE_DIR = CFG.workspaceDir;
const SPRITE_WORKSPACE = CFG.spriteWorkspace;
const CONFIG_PATH = path.join(__dirname, "config.json");
const TOKEN_PATH = CFG.spriteTokenFile;
const SPRITE_BIN = CFG.spriteBin;
const PORT = Number(CLI_FLAGS.port || CFG.port || 8463);
const SPRITE_ORG = CFG.spriteOrg;
const SPRITE_NAME = CFG.spriteName;
const SPRITE_PYTHON = CFG.spritePython;
const SPRITE_AGENT_TURN = CFG.spriteAgentTurn;
const SPRITE_GLB_EXPORT = CFG.spriteGlbExport;
const SPRITE_KIT_PYTHON = CFG.spriteKitPython;
const SPRITE_HANDOFF_DIR = CFG.spriteHandoffDir;
const SPRITE_EXEC_ENV = formatSpriteExecEnv(buildSpriteEnvVars(CFG));
const HOST = "127.0.0.1";
const ALLOWED_EXT = new Set([".stl", ".3mf", ".obj", ".step", ".stp"]);
const HOSTED_MODE = Boolean(CFG.hostedMode);
const REQUIRE_EXPLICIT_PRINT_APPROVAL = Boolean(CFG.requireExplicitPrintApproval);
const TENANTS_REGISTRY = CFG.tenantsFile ? loadTenantsRegistry(CFG.tenantsFile) : null;
const approvalLedger = new PrintApprovalLedger();
const RATE_CFG = rateLimitConfig(process.env, HOSTED_MODE);
const ipLimiter = new FixedWindowLimiter({ windowMs: RATE_CFG.windowMs });
const tenantLimiter = new FixedWindowLimiter({ windowMs: RATE_CFG.windowMs });
const pairLimiter = new FixedWindowLimiter({ windowMs: RATE_CFG.windowMs });
const turnLock = new TurnLock();
const ALERT_CFG = alertWebhookConfig(process.env);
const hostedPairing = new HostedPairing();

function tooMany(res, retryAfterS, scope) {
  res.writeHead(429, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Retry-After": String(retryAfterS) });
  res.end(JSON.stringify({ ok: false, status: "rate-limited", scope, error: "Too many requests. Please wait a moment and try again.", retry_after_s: retryAfterS }));
}

async function deliverSpendAlert(result) {
  if (!ALERT_CFG.enabled) return;
  const out = await sendAlert({
    kind: "global_spend", status: result.status, month: result.month, total_usd: result.total_usd,
    alert_usd: result.alert_usd, stop_usd: result.stop_usd, text: spendAlertText(result),
  }, ALERT_CFG);
  console.log(JSON.stringify({ event: "spend_alert_delivery", status: result.status, sent: out.sent, http_status: out.status ?? null }));
}
const CLERK = loadClerkConfig(process.env);
if (CLERK.configured && !CLERK.enabled) {
  console.error(JSON.stringify({ event: "clerk_config_error", errors: CLERK.errors.length ? CLERK.errors : ["Set CLERK_JWT_KEY (or CLERK_JWKS) for networkless verification"] }));
}
const GLOBAL_GUARD_CFG = globalGuardConfig(process.env, HOSTED_MODE);

function listUsageSprites() {
  const seen = new Map();
  const add = (org, name, tenant) => {
    const key = (org || SPRITE_ORG) + "/" + (name || SPRITE_NAME);
    if (!seen.has(key)) seen.set(key, { key, tenant });
  };
  if (TENANTS_REGISTRY) {
    for (const t of TENANTS_REGISTRY.tenants) {
      add(t.sprite_org, t.sprite_name, { sprite_org: t.sprite_org, sprite_name: t.sprite_name });
    }
  }
  if (!seen.size) add(SPRITE_ORG, SPRITE_NAME, null);
  return [...seen.values()];
}

const globalSpendGuard = new GlobalSpendGuard({
  config: GLOBAL_GUARD_CFG,
  stateFile: path.join(STATE_DIR, "global-spend-alert.json"),
  listSprites: listUsageSprites,
  log: (o) => {
    console.log(JSON.stringify(o));
    deliverSpendAlert(o).catch(() => {});
  },
  readSpriteMonthUsd: async (entry, month) => {
    // tenant_id "" = total the whole Sprite log (one Sprite per paying user).
    const out = await runSpriteAgent({ mode: "usage_status", tenant_id: "" }, entry.tenant);
    const cap = out && out.usage_cap;
    if (!out || !out.ok || !cap || !cap.usage) throw new Error("usage_status unavailable");
    if (cap.month && cap.month !== month) throw new Error("usage_status month mismatch");
    return Number(cap.usage.monthly_usd || 0);
  },
});

function authenticateHostedRequest(req) {
  const clerkToken = CLERK.configured ? extractClerkToken(req) : "";
  if (clerkToken) {
    const v = verifyClerkSessionToken(clerkToken, CLERK);
    if (!v.ok) return { ok: false, httpStatus: 401, error: v.reason, status: "unauthorized" };
    return tenantForClerkUser(TENANTS_REGISTRY, v.userId);
  }
  const authz = String(req.headers.authorization || "").trim();
  if (CLERK.configured && !authz && !req.headers["x-snappy-tenant-token"]) {
    return { ok: false, httpStatus: 401, error: "Sign in required.", status: "unauthorized" };
  }
  if (authz.toLowerCase().startsWith("bearer ") && looksLikeJwt(authz.slice(7).trim()) && !CLERK.configured) {
    return { ok: false, httpStatus: 401, error: "Invalid tenant credentials.", status: "unauthorized" };
  }
  return authenticateTenant(req, TENANTS_REGISTRY);
}

fs.mkdirSync(SNAPSHOT_DIR, { recursive: true });
fs.mkdirSync(WORKSPACE_DIR, { recursive: true });

function loadConfig() {
  try {
    const j = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf8"));
    return { print_target: j.print_target || CFG.printTarget, moonraker_url: j.moonraker_url || CFG.moonrakerUrl };
  } catch {
    return { print_target: CFG.printTarget, moonraker_url: CFG.moonrakerUrl };
  }
}

function readToken() { return fs.readFileSync(TOKEN_PATH, "utf8").trim(); }

async function fetchWithTimeout(url, opts = {}, ms = 4000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), ms);
  try { return await fetch(url, { ...opts, signal: ctrl.signal }); }
  finally { clearTimeout(t); }
}

const syncedFiles = new Map();
function pushFileToSprite(localPath, remoteName) {
  return new Promise((resolve, reject) => {
    const token = readToken();
    const safeRemote = remoteName.replace(/[^a-zA-Z0-9._-]/g, "_");
    const child = spawn(SPRITE_BIN, [
      "exec", "--stdin", "-o", SPRITE_ORG, "-s", SPRITE_NAME, "--",
      "bash", "-lc", "mkdir -p " + SPRITE_WORKSPACE + " && cat > " + SPRITE_WORKSPACE + "/" + safeRemote,
    ], { env: { ...process.env, SPRITE_TOKEN: token }, stdio: ["pipe", "ignore", "pipe"] });
    let err = "";
    child.stderr.on("data", (d) => { err += d.toString("utf8"); });
    child.on("close", (code) => {
      if (code !== 0) reject(new Error("Workspace sync failed: " + err.slice(-200)));
      else resolve();
    });
    fs.createReadStream(localPath).pipe(child.stdin);
  });
}

async function syncWorkspaceToSprite() {
  try {
    const entries = fs.readdirSync(WORKSPACE_DIR, { withFileTypes: true });
    for (const ent of entries) {
      if (!ent.isFile()) continue;
      const ext = path.extname(ent.name).toLowerCase();
      if (!ALLOWED_EXT.has(ext) && !ent.name.toLowerCase().endsWith(".3mf.slots.json")) continue;
      const fp = path.join(WORKSPACE_DIR, ent.name);
      const st = fs.statSync(fp);
      const sig = st.size + ":" + Math.floor(st.mtimeMs);
      if (syncedFiles.get(ent.name) === sig) continue;
      await pushFileToSprite(fp, ent.name);
      syncedFiles.set(ent.name, sig);
    }
  } catch (e) {
    console.error("syncWorkspaceToSprite error:", e.message);
  }
}

let cachedSlots = { at: 0, data: null };
async function queryMoonrakerSlots(baseUrl, bypassCache = false) {
  if (!baseUrl) {
    const fallbackSlots = CFG.filamentSlots.length ? CFG.filamentSlots : [
      { slot: 1, loaded: true, type: "PLA", color_hex: null, vendor: "unconfigured" },
    ];
    return {
      reachable: false,
      unconfigured: true,
      url: "",
      webhooks_state: "unconfigured",
      print_state: "simulator",
      loaded_slots: fallbackSlots.filter((s) => s.loaded).map((s) => s.slot),
      slots: fallbackSlots,
    };
  }
  const now = Date.now();
  if (!bypassCache && cachedSlots.data && now - cachedSlots.at < 10000) return cachedSlots.data;
  try {
    const objs = [
      "webhooks", "print_stats", "display_status", "virtual_sdcard", "print_task_config", "filament_detect",
      "filament_motion_sensor e0_filament", "filament_motion_sensor e1_filament",
      "filament_motion_sensor e2_filament", "filament_motion_sensor e3_filament",
    ];
    const q = objs.map((o) => encodeURIComponent(o)).join("&");
    let resp = null;
    let lastErr = null;
    for (let attempt = 0; attempt < 4; attempt++) {
      try {
        resp = await fetchWithTimeout(baseUrl + "/printer/objects/query?" + q, {}, 4000);
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        lastErr = null;
        break;
      } catch (e) {
        lastErr = e;
        resp = null;
        await new Promise(r => setTimeout(r, 700));
      }
    }
    if (!resp) throw lastErr || new Error("Moonraker query failed");
    const j = await resp.json();
    const st = (j && j.result && j.result.status) || {};
    const detect = (st.filament_detect && st.filament_detect.info) || [];
    const ptc = st.print_task_config || {};
    const ptTypes = ptc.filament_type || [];
    const ptSubs = ptc.filament_sub_type || [];
    const ptColors = ptc.filament_color_rgba || [];
    const loaded_slots = [];
    const slots = [];
    for (let i = 0; i < 4; i++) {
      const key = "filament_motion_sensor e" + i + "_filament";
      const det = Boolean(st[key] && st[key].filament_detected);
      const info = detect[i] || {};
      const rfidType = info.MAIN_TYPE && info.MAIN_TYPE !== "NONE" ? String(info.MAIN_TYPE) : null;
      const cfgType = ptTypes[i] ? String(ptTypes[i]) + (ptSubs[i] ? " " + ptSubs[i] : "") : null;
      const hex = ptColors[i] ? "#" + String(ptColors[i]).slice(0, 6) : null;
      if (det) loaded_slots.push(i + 1);
      slots.push({
        slot: i + 1,
        loaded: det,
        type: rfidType || cfgType || "PLA (generic)",
        rfid_type: rfidType,
        color_hex: hex,
        vendor: info.VENDOR && info.VENDOR !== "NONE" ? String(info.VENDOR) : "Snapmaker/generic",
      });
    }
    const wh = st.webhooks || {};
    const ps = st.print_stats || {};
    const ds = st.display_status || {};
    const vsd = st.virtual_sdcard || {};
    const prog = typeof ds.progress === "number" ? Math.round(ds.progress * 1000) / 10 : null;
    const dur = Number(ps.print_duration || 0);
    const estLeft = prog && prog > 0.5 && ps.state === "printing" ? Math.round((dur / (prog / 100)) - dur) : null;
    const out = {
      reachable: true,
      url: baseUrl,
      webhooks_state: wh.state || "unknown",
      print_state: ps.state || "unknown",
      active_file: ps.filename || "",
      sd_active: Boolean(vsd.is_active),
      progress_pct: prog,
      print_duration_s: Math.round(dur),
      est_remaining_s: estLeft,
      current_layer: (ps.info && ps.info.current_layer) || null,
      total_layer: (ps.info && ps.info.total_layer) || null,
      loaded_slots,
      slots,
    };
    cachedSlots = { at: now, data: out };
    return out;
  } catch (err) {
    return {
      reachable: false,
      url: baseUrl,
      loaded_slots: [1],
      slots: [],
      note: "Moonraker unreachable (" + (err instanceof Error ? err.message : String(err)) + "); defaulting to slot 1",
    };
  }
}

async function fetchCameraSnapshot(baseUrl, tag = "preflight") {
  try {
    const resp = await fetchWithTimeout(baseUrl + "/server/files/camera/monitor.jpg", { headers: { "Cache-Control": "no-cache" } }, 4000);
    if (!resp.ok) return { ok: false, error: "U1 camera returned HTTP " + resp.status };
    const ct = resp.headers.get("content-type") || "";
    if (!ct.includes("jpeg") && !ct.includes("jpg") && !ct.includes("image")) {
      return { ok: false, error: "U1 camera returned unexpected content type (" + ct + ")" };
    }
    const buf = Buffer.from(await resp.arrayBuffer());
    if (buf.length < 1024 || buf.length > 5000000) return { ok: false, error: "U1 camera snapshot size invalid (" + buf.length + " B)" };
    const safeTag = String(tag).replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 24) || "cam";
    const fname = "u1-" + Date.now() + "-" + safeTag + ".jpg";
    fs.writeFileSync(path.join(SNAPSHOT_DIR, fname), buf);
    return { ok: true, filename: fname, url: "/api/snapshot/" + fname, bytes: buf.length, last_modified: resp.headers.get("last-modified") || "" };
  } catch (err) {
    return { ok: false, error: "U1 camera unreachable (" + (err instanceof Error ? err.message : String(err)) + ")" };
  }
}

async function preflightU1(baseUrl, requiredSlots = [1], expectedMaterial = "PLA", tag = "preflight") {
  const st = await queryMoonrakerSlots(baseUrl, true);
  const cam = await fetchCameraSnapshot(baseUrl, tag);
  if (!st.reachable) return { ok: false, reason: "I can't start the print because the U1 printer at " + baseUrl + " isn't reachable right now.", status: st, camera: cam };
  if (st.webhooks_state !== "ready") return { ok: false, reason: "I can't start the print because the U1 firmware isn't ready (" + st.webhooks_state + ").", status: st, camera: cam };
  if (!["standby", "complete", "cancelled"].includes(st.print_state) || st.sd_active) return { ok: false, reason: "I can't start the print because the U1 is currently " + st.print_state + ".", status: st, camera: cam };
  const req = Array.isArray(requiredSlots) && requiredSlots.length ? requiredSlots : [1];
  for (const s of req) {
    const slotInfo = st.slots.find((x) => x.slot === Number(s));
    if (!slotInfo || !slotInfo.loaded) return { ok: false, reason: "I can't start the print because slot " + s + " has no filament loaded.", status: st, camera: cam };
    if (expectedMaterial && slotInfo.rfid_type && slotInfo.rfid_type.toUpperCase() !== expectedMaterial.toUpperCase()) {
      return { ok: false, reason: "I can't start the print because slot " + s + " has " + slotInfo.rfid_type + " loaded instead of " + expectedMaterial + ".", status: st, camera: cam };
    }
  }
  if (!cam.ok) return { ok: false, reason: "I can't start the print because the U1 bed camera snapshot failed (" + cam.error + ").", status: st, camera: cam };
  return { ok: true, status: st, camera: cam, slots_checked: req };
}

function pullGcodeFromSprite(gcodeSha256, receiptDir = "") {
  return new Promise((resolve, reject) => {
    if (!/^[a-f0-9]{64}$/.test(gcodeSha256)) return reject(new Error("Invalid gcode_sha256"));
    const token = readToken();
    const py = [
      "import sys, hashlib, pathlib",
      "sha, rdir = sys.argv[1], sys.argv[2]",
      "job = pathlib.Path(" + JSON.stringify(SPRITE_HANDOFF_DIR) + ") / sha",
      "if (job / 'job.meta').exists():",
      "  data = b''.join(p.read_bytes() for p in sorted(job.glob('part-*')))",
      "elif rdir and (pathlib.Path(rdir) / 'out' / 'plate_1.gcode').exists():",
      "  data = (pathlib.Path(rdir) / 'out' / 'plate_1.gcode').read_bytes()",
      "else: raise FileNotFoundError('G-code not found for ' + sha)",
      "assert hashlib.sha256(data).hexdigest() == sha",
      "sys.stdout.buffer.write(data)",
    ].join("\n");
    const child = spawn(SPRITE_BIN, ["exec", "--no-stdin", "-o", SPRITE_ORG, "-s", SPRITE_NAME, "--", "python3", "-c", py, gcodeSha256, receiptDir || ""], {
      env: { ...process.env, SPRITE_TOKEN: token },
      stdio: ["ignore", "pipe", "pipe"],
    });
    const chunks = []; let err = "";
    const timer = setTimeout(() => { child.kill("SIGKILL"); reject(new Error("Sprite G-code pull timed out")); }, 45000);
    child.stdout.on("data", (d) => chunks.push(d));
    child.stderr.on("data", (d) => { err += d.toString("utf8"); });
    child.on("close", (code) => {
      clearTimeout(timer);
      if (code !== 0) return reject(new Error("Sprite G-code pull failed (" + code + "): " + err.slice(-300)));
      const buf = Buffer.concat(chunks);
      if (crypto.createHash("sha256").update(buf).digest("hex") !== gcodeSha256) return reject(new Error("Pulled G-code SHA-256 mismatch"));
      resolve(buf);
    });
  });
}


const MODEL_CACHE_DIR = path.join(STATE_DIR, "model-cache");
const modelPending = new Map();
function pullModelFromSprite(rev) {
  return new Promise((resolve, reject) => {
    const token = readToken();
    const py = [
      "import sys, json, subprocess, pathlib",
      "rev = sys.argv[1]",
      "r = subprocess.run([" + JSON.stringify(SPRITE_KIT_PYTHON) + ", " + JSON.stringify(SPRITE_GLB_EXPORT) + ", rev], capture_output=True, text=True, timeout=90)",
      "lines = [l for l in r.stdout.strip().splitlines() if l.startswith('{')]",
      "meta = json.loads(lines[-1]) if lines else {'ok': False, 'error': (r.stderr or 'export failed')[-300:]}",
      "if not meta.get('ok'):",
      "  sys.stderr.write(json.dumps(meta)); sys.exit(3)",
      "sys.stdout.buffer.write(pathlib.Path(meta['path']).read_bytes())",
    ].join("\n");
    const child = spawn(SPRITE_BIN, ["exec", "--no-stdin", "-o", SPRITE_ORG, "-s", SPRITE_NAME, "--", "python3", "-c", py, rev], {
      env: { ...process.env, SPRITE_TOKEN: token },
      stdio: ["ignore", "pipe", "pipe"],
    });
    const chunks = []; let err = "";
    const timer = setTimeout(() => { child.kill("SIGKILL"); reject(new Error("Sprite model export timed out")); }, 100000);
    child.stdout.on("data", (d) => chunks.push(d));
    child.stderr.on("data", (d) => { err += d.toString("utf8"); });
    child.on("close", (code) => {
      clearTimeout(timer);
      const buf = Buffer.concat(chunks);
      if (code !== 0) return reject(new Error("Sprite model export failed (" + code + "): " + err.slice(-300)));
      if (buf.length < 20 || buf.subarray(0, 4).toString("ascii") !== "glTF") return reject(new Error("Sprite returned no GLB"));
      resolve(buf);
    });
  });
}
async function getModelGlb(rev) {
  fs.mkdirSync(MODEL_CACHE_DIR, { recursive: true });
  const fp = path.join(MODEL_CACHE_DIR, rev + ".glb");
  if (fs.existsSync(fp)) return fs.readFileSync(fp);
  if (!modelPending.has(rev)) {
    modelPending.set(rev, pullModelFromSprite(rev).then((buf) => {
      fs.writeFileSync(fp, buf);
      return buf;
    }).finally(() => modelPending.delete(rev)));
  }
  return modelPending.get(rev);
}

const STAGED_PATH = path.join(STATE_DIR, "staged-u1.json");
const GCODE_CACHE_DIR = path.join(STATE_DIR, "gcode-cache");
const turnProgress = new Map();

function setProgress(sid, message) {
  if (!sid) return;
  turnProgress.set(sid, { message, at: Date.now() });
}

function readStaged() {
  try { return JSON.parse(fs.readFileSync(STAGED_PATH, "utf8")); }
  catch { return {}; }
}

function saveStaged(sha, entry) {
  const data = readStaged();
  data[sha] = entry;
  const tmp = STAGED_PATH + "." + crypto.randomBytes(6).toString("hex") + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(data, null, 2), { mode: 0o600 });
  fs.renameSync(tmp, STAGED_PATH);
}

async function remoteGcode(baseUrl, filename) {
  const r = await fetchWithTimeout(baseUrl + "/server/files/list?root=gcodes", {}, 5000);
  if (!r.ok) throw new Error("Moonraker file list failed (HTTP " + r.status + ")");
  const j = await r.json();
  return (j.result || []).find(f => f.path === filename) || null;
}

async function remoteHash(baseUrl, filename) {
  const r = await fetch(baseUrl + "/server/files/gcodes/" + encodeURIComponent(filename), { signal: AbortSignal.timeout(120000) });
  if (!r.ok) throw new Error("Moonraker file read failed (HTTP " + r.status + ")");
  const h = crypto.createHash("sha256");
  let bytes = 0;
  for await (const c of r.body) { h.update(c); bytes += c.length; }
  return { sha: h.digest("hex"), bytes };
}

async function findStaged(baseUrl, sha, expectedBytes, verifyProgress = () => {}) {
  if (!/^[a-f0-9]{64}$/.test(sha || "")) return null;
  const entry = readStaged()[sha];
  const filename = entry && entry.baseUrl === baseUrl ? entry.filename : "snappy-" + sha + ".gcode";
  try {
    const item = await remoteGcode(baseUrl, filename);
    if (!item) return null;
    const size = Number(expectedBytes || (entry && entry.bytes) || 0);
    if (!size || Number(item.size) !== size) return null;
    if (entry && entry.baseUrl === baseUrl && Number(entry.bytes) === Number(item.size) &&
        entry.modified != null && Number(entry.modified) === Number(item.modified)) {
      return { filename, bytes: Number(item.size) };
    }
    // No matching verified record: read the remote file and compare its full hash.
    verifyProgress("Checking the file on the U1…");
    const actual = await remoteHash(baseUrl, filename);
    if (actual.sha !== sha || actual.bytes !== size) return null;
    saveStaged(sha, { baseUrl, filename, bytes: size, modified: item.modified, verified_utc: new Date().toISOString() });
    return { filename, bytes: size };
  } catch (e) {
    console.error("Staged G-code check:", e instanceof Error ? e.message : String(e));
    return null;
  }
}

async function getDispatchGcode(sha, receiptDir = "") {
  if (!/^[a-f0-9]{64}$/.test(sha || "")) throw new Error("Invalid gcode_sha256");
  const local = path.join(GCODE_CACHE_DIR, sha + ".gcode");
  try {
    const buf = await fs.promises.readFile(local);
    if (crypto.createHash("sha256").update(buf).digest("hex") === sha) return buf;
  } catch {}
  const buf = await pullGcodeFromSprite(sha, receiptDir);
  try {
    await fs.promises.mkdir(GCODE_CACHE_DIR, { recursive: true, mode: 0o700 });
    const tmp = local + "." + crypto.randomBytes(6).toString("hex") + ".tmp";
    await fs.promises.writeFile(tmp, buf, { mode: 0o600 });
    await fs.promises.rename(tmp, local);
  } catch (e) { console.error("G-code cache write:", e instanceof Error ? e.message : String(e)); }
  return buf;
}

async function uploadAndStartU1(baseUrl, gcodeBuf, gcodeSha256, progress = () => {}) {
  const filename = "snappy-" + gcodeSha256 + ".gcode";
  const boundary = "snappy-" + crypto.randomBytes(12).toString("hex");
  const chunks = [];
  for (const [k, v] of [["root", "gcodes"], ["print", "false"], ["checksum", gcodeSha256]]) {
    chunks.push(Buffer.from("--" + boundary + "\r\nContent-Disposition: form-data; name=\"" + k + "\"\r\n\r\n" + v + "\r\n"));
  }
  chunks.push(Buffer.from("--" + boundary + "\r\nContent-Disposition: form-data; name=\"file\"; filename=\"" + filename + "\"\r\nContent-Type: application/octet-stream\r\n\r\n"));
  chunks.push(gcodeBuf);
  chunks.push(Buffer.from("\r\n--" + boundary + "--\r\n"));
  const payload = Buffer.concat(chunks);
  const upJson = await new Promise((resolve, reject) => {
    let done = false;
    const fail = (e) => { if (!done) { done = true; clearTimeout(timer); reject(e); } };
    const request = http.request(baseUrl + "/server/files/upload", {
      method: "POST",
      headers: { "Content-Type": "multipart/form-data; boundary=" + boundary, "Content-Length": payload.length, "Connection": "close" },
    }, response => {
      const parts = [];
      response.on("data", c => parts.push(c));
      response.on("error", fail);
      response.on("end", () => {
        if (done) return;
        try {
          if (response.statusCode !== 200 && response.statusCode !== 201) throw new Error("Moonraker upload failed (HTTP " + response.statusCode + ")");
          const j = JSON.parse(Buffer.concat(parts).toString("utf8"));
          done = true; clearTimeout(timer); resolve(j);
        } catch (e) { fail(e); }
      });
    });
    const timer = setTimeout(() => { request.destroy(new Error("Moonraker upload timed out")); }, 480000);
    request.on("error", fail);
    let offset = 0;
    const writeNext = () => {
      if (done) return;
      while (offset < payload.length) {
        const end = Math.min(payload.length, offset + 256 * 1024);
        const chunk = payload.subarray(offset, end);
        offset = end;
        const ok = request.write(chunk);
        const pct = Math.min(99, Math.floor(offset * 100 / payload.length));
        progress("Sending to the U1… " + pct + "%");
        if (!ok) { request.once("drain", writeNext); return; }
      }
      request.end();
    };
    progress("Sending to the U1… 0%");
    writeNext();
  });
  if (!upJson || !upJson.item || upJson.item.path !== filename) throw new Error("Moonraker upload readback mismatch");
  progress("Sending to the U1… 100%");
  try {
    const item = await remoteGcode(baseUrl, filename);
    if (!item || Number(item.size) !== gcodeBuf.length) throw new Error("Moonraker uploaded file size mismatch");
    saveStaged(gcodeSha256, { baseUrl, filename, bytes: gcodeBuf.length, modified: item.modified, verified_utc: new Date().toISOString() });
  } catch (e) {
    if (e instanceof Error && e.message === "Moonraker uploaded file size mismatch") throw e;
    console.error("Could not record uploaded G-code:", e instanceof Error ? e.message : String(e));
  }
  const st = await fetchWithTimeout(baseUrl + "/printer/print/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename }),
  }, 10000);
  if (!st.ok) throw new Error("Moonraker print start failed (HTTP " + st.status + ")");
  return { ok: true, filename, bytes: gcodeBuf.length, gcode_sha256: gcodeSha256 };
}

async function startExistingU1(baseUrl, filename, bytes, sha) {
  const st = await fetchWithTimeout(baseUrl + "/printer/print/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename }),
  }, 10000);
  if (!st.ok) throw new Error("Moonraker print start failed (HTTP " + st.status + ")");
  return { ok: true, filename, bytes, gcode_sha256: sha };
}

let dispatchInProgress = false;
// Live printing is the default. Only an explicit test request can suppress a start.
function isDryRun(req, body) {
  return body.dry_run === true || req.headers["x-snappy-dry-run"] === "1";
}

async function handleU1Dispatch(cfg, approval, dryRun = false, sid = "") {
  if (!dryRun && dispatchInProgress) {
    return { ok: false, status: "dispatch-busy", reason: "My apologies, sire — I am already sending another print to the U1.", hardware_write_attempted: false };
  }
  if (!dryRun) dispatchInProgress = true;
  try {
    return await dispatchU1(cfg, approval, dryRun, sid);
  } finally {
    if (!dryRun) dispatchInProgress = false;
  }
}

async function dispatchU1(cfg, approval, dryRun, sid) {
  const baseUrl = cfg.moonraker_url || process.env.SNAPPY_MOONRAKER_URL || "";
  const sl = approval.slice || {};
  const progress = message => setProgress(sid, message);
  const tools = Array.isArray(sl.toolheads_used) && sl.toolheads_used.length ? sl.toolheads_used : [1];
  progress("Checking the U1…");
  const pre = await preflightU1(baseUrl, tools, "PLA", approval.revision || "job");
  if (!pre.ok) {
    return {
      ok: false, status: "preflight-blocked", reason: pre.reason,
      hardware_contacted: false, hardware_write_attempted: false,
      preflight: pre, camera_snapshot_url: pre.camera && pre.camera.ok ? pre.camera.url : null,
    };
  }
  let staged = null;
  progress("Checking the file on the U1…");
  staged = await findStaged(baseUrl, approval.gcode_sha256, sl.gcode_bytes, progress);
  const filename = staged ? staged.filename : "snappy-" + approval.gcode_sha256 + ".gcode";
  const gcodeBuf = staged ? null : await getDispatchGcode(approval.gcode_sha256, sl.receipt_dir || "");
  if (dryRun) {
    return {
      ok: true, status: "u1-preflight-ready-dry-run",
      hardware_contacted: true, hardware_write_attempted: false,
      would_upload_filename: filename, gcode_bytes: staged ? staged.bytes : gcodeBuf.length,
      gcode_sha256: approval.gcode_sha256, prestaged: Boolean(staged),
      preflight: pre, camera_snapshot_url: pre.camera.url,
    };
  }
  let started;
  if (staged) {
    progress("Starting the print on the U1…");
    started = await startExistingU1(baseUrl, staged.filename, staged.bytes, approval.gcode_sha256);
  } else {
    try {
      started = await uploadAndStartU1(baseUrl, gcodeBuf, approval.gcode_sha256, progress);
    } catch (e) {
      const landed = await findStaged(baseUrl, approval.gcode_sha256, gcodeBuf.length, progress).catch(() => null);
      if (!landed) throw e;
      progress("The file is already on the U1…");
      started = await startExistingU1(baseUrl, landed.filename, landed.bytes, approval.gcode_sha256);
      started.prestaged = true;
    }
  }
  return {
    ok: true,
    status: "u1-print-started",
    hardware_contacted: true, hardware_write_attempted: true,
    filename: started.filename, gcode_bytes: started.bytes, gcode_sha256: approval.gcode_sha256,
    prestaged: Boolean(staged),
    preflight: pre, camera_snapshot_url: pre.camera.url,
  };
}

const CANCEL_REPLY = "Of course, sire, your flawless timing has cancelled the print at once.";

async function cancelU1(baseUrl, dryRun = false) {
  try {
    let st = await queryMoonrakerSlots(baseUrl, true);
    for (let i = 0; i < 6 && !st.reachable; i++) {
      await new Promise(r => setTimeout(r, 1500));
      st = await queryMoonrakerSlots(baseUrl, true);
    }
    if (!st.reachable) return { ok: false, status: "unreachable", reply: "My apologies, sire — I cannot reach the U1, so I could not confirm that the print was cancelled." };
    if (dryRun) return { ok: true, status: "cancel-dry-run", print_state: st.print_state, reply: "Of course, sire, this dry run has confirmed the cancel command without changing anything on the U1." };
    if (st.print_state === "cancelled" || st.print_state === "standby" || st.print_state === "complete") {
      return { ok: true, status: "already-idle", print_state: st.print_state, reply: "Certainly, sire, the U1 is already stopped and ready whenever you wish to begin another print." };
    }
    if (st.print_state !== "printing" && st.print_state !== "paused") {
      return { ok: false, status: "unexpected-state", print_state: st.print_state, reply: "My apologies, sire — the U1 is " + st.print_state + ", so I could not confirm cancellation." };
    }
    const r = await fetchWithTimeout(baseUrl + "/printer/print/cancel", { method: "POST" }, 20000);
    if (!r.ok) throw new Error("HTTP " + r.status);
    const j = await r.json();
    if (!j || j.error || j.result !== "ok") throw new Error("unexpected cancel response");
    cachedSlots = { at: 0, data: null };
    return { ok: true, status: "cancelled", reply: CANCEL_REPLY };
  } catch (e) {
    return { ok: false, status: "cancel-failed", reason: e instanceof Error ? e.message : String(e),
      reply: "My apologies, sire — I could not confirm that the U1 cancelled the print, so please check the printer." };
  }
}

function runSpriteAgent(payload, tenant = null) {
  return new Promise((resolve, reject) => {
    const token = readToken();
    const org = (tenant && tenant.sprite_org) || SPRITE_ORG;
    const name = (tenant && tenant.sprite_name) || SPRITE_NAME;
    const execArgs = ["exec", "--stdin", "-o", org, "-s", name];
    if (SPRITE_EXEC_ENV) execArgs.push("--env", SPRITE_EXEC_ENV);
    execArgs.push("--", SPRITE_PYTHON, SPRITE_AGENT_TURN);
    const child = spawn(SPRITE_BIN, execArgs, { env: { ...process.env, SPRITE_TOKEN: token }, stdio: ["pipe", "pipe", "pipe"] });
    let stdout = "", stderr = "";
    const timer = setTimeout(() => { child.kill("SIGKILL"); reject(new Error("Sprite turn timed out after 240s")); }, 240000);
    child.stdout.on("data", (d) => { stdout += d.toString("utf8"); });
    child.stderr.on("data", (d) => { stderr += d.toString("utf8"); });
    child.on("error", (err) => { clearTimeout(timer); reject(err); });
    child.on("close", (code) => {
      clearTimeout(timer);
      if (code !== 0) return reject(new Error("Sprite exec exited " + code + ": " + (stderr.slice(-600) || stdout.slice(-400))));
      const lines = stdout.trim().split(/\r?\n/).filter(Boolean);
      const last = lines[lines.length - 1] || "";
      try { resolve(JSON.parse(last)); }
      catch { reject(new Error("Invalid JSON from Sprite: " + last.slice(0, 300))); }
    });
    child.stdin.write(JSON.stringify(payload));
    child.stdin.end();
  });
}

function readJsonBody(req, maxBytes = 25000000) {
  return new Promise((resolve, reject) => {
    const chunks = []; let total = 0;
    req.on("data", (chunk) => { total += chunk.length; if (total > maxBytes) { reject(new Error("Request body too large")); req.destroy(); return; } chunks.push(chunk); });
    req.on("end", () => { try { resolve(JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}")); } catch { reject(new Error("Invalid JSON body")); } });
    req.on("error", reject);
  });
}

function sendJson(res, status, obj) {
  res.writeHead(status, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" });
  res.end(JSON.stringify(obj));
}

const MIME = { ".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml", ".json": "application/json; charset=utf-8", ".webmanifest": "application/manifest+json; charset=utf-8" };

const server = http.createServer(async (req, res) => {
  try {
    const cfg = loadConfig();
    const baseUrl = cfg.moonraker_url || process.env.SNAPPY_MOONRAKER_URL || "";
    const url = new URL(req.url, "http://" + (req.headers.host || "localhost"));

    if (req.method === "GET" && url.pathname === "/api/hosted/auth-config") {
      return sendJson(res, 200, {
        ok: true,
        hosted_mode: HOSTED_MODE,
        clerk_enabled: CLERK.enabled,
        clerk_publishable_key: CLERK.enabled ? CLERK.publishableKey : "",
        explicit_print_approval: Boolean(REQUIRE_EXPLICIT_PRINT_APPROVAL),
      });
    }

    if (req.method === "GET" && url.pathname === "/api/health") {
      await syncWorkspaceToSprite();
      const slots = await queryMoonrakerSlots(baseUrl);
      const wsFiles = fs.readdirSync(WORKSPACE_DIR).filter((f) => ALLOWED_EXT.has(path.extname(f).toLowerCase()));
      return sendJson(res, 200, {
        ok: true, service: "agent-snappy-live", sprite: SPRITE_NAME, model: CFG.aiModel, theme: CFG.theme, owner: CFG.ownerName || "sire",
        slicing: "hosted on Sprite (bwrap --ro-bind /proc), proven U1 profile",
        print_target: cfg.print_target || "u1_local",
        workspace_dir: WORKSPACE_DIR, workspace_files: wsFiles, printer_slots: slots,
      });
    }

    if (RATE_CFG.enabled && url.pathname.startsWith("/api/") && url.pathname !== "/api/health") {
      const ipHit = ipLimiter.hit("ip:" + clientIp(req), RATE_CFG.ipPerMinute);
      if (!ipHit.allowed) return tooMany(res, ipHit.retryAfterS, "ip");
    }

    // Bridge claims a pairing code without a user session; the single-use code is the credential.
    if (req.method === "POST" && url.pathname === "/api/hosted/pair/claim") {
      if (RATE_CFG.enabled) {
        const hit = pairLimiter.hit("pair:" + clientIp(req), RATE_CFG.pairClaimPerMinute);
        if (!hit.allowed) return tooMany(res, hit.retryAfterS, "pair");
      }
      const body = await readJsonBody(req, 10000);
      const claimed = hostedPairing.claim({ code: body.code, bridgeName: body.bridge_name });
      return sendJson(res, claimed.httpStatus, claimed);
    }

    let activeTenant = null;
    if ((HOSTED_MODE || TENANTS_REGISTRY) && url.pathname.startsWith("/api/") && url.pathname !== "/api/health") {
      const auth = authenticateHostedRequest(req);
      if (!auth.ok) {
        return sendJson(res, auth.httpStatus, { ok: false, error: auth.error, status: auth.status || "unauthorized" });
      }
      activeTenant = auth.tenant;
    }
    const tenantId = activeTenant ? activeTenant.tenant_id : "default";
    if (RATE_CFG.enabled && activeTenant && url.pathname.startsWith("/api/")) {
      const tHit = tenantLimiter.hit("tenant:" + tenantId, RATE_CFG.tenantPerMinute);
      if (!tHit.allowed) return tooMany(res, tHit.retryAfterS, "tenant");
    }

    if (req.method === "POST" && url.pathname === "/api/hosted/pair/start") {
      if (!activeTenant) return sendJson(res, 400, { ok: false, error: "Hosted pairing needs a signed-in hosted tenant." });
      return sendJson(res, 200, { ok: true, ...hostedPairing.start(tenantId) });
    }

    if ((req.method === "POST" || req.method === "GET") && url.pathname === "/api/hosted/pair/status") {
      return sendJson(res, 200, hostedPairing.status(tenantId));
    }

    const explicitApprovalRequired = Boolean(
      REQUIRE_EXPLICIT_PRINT_APPROVAL || (activeTenant && activeTenant.require_explicit_print_approval)
    );

    if (req.method === "GET" && url.pathname === "/api/usage") {
      const out = await runSpriteAgent({
        mode: "usage_status",
        tenant_id: tenantId,
        usage_limits: activeTenant ? activeTenant.limits : undefined,
      }, activeTenant);
      return sendJson(res, out.ok ? 200 : 400, out);
    }

    if (req.method === "POST" && url.pathname === "/api/print/reject") {
      const body = await readJsonBody(req);
      const rej = approvalLedger.reject({
        approvalToken: body.approval_token,
        tenantId,
        sessionId: body.session_id || "",
      });
      return sendJson(res, rej.ok ? 200 : 409, rej);
    }

    if (req.method === "POST" && url.pathname === "/api/print/approve") {
      const body = await readJsonBody(req);
      const target = (activeTenant && activeTenant.print_target) || cfg.print_target || "u1_local";
      const consumed = approvalLedger.consume({
        approvalToken: body.approval_token,
        tenantId,
        sessionId: body.session_id || "",
        revision: body.revision || "",
        gcodeSha256: body.gcode_sha256 || "",
        approvalCode: body.approval_code,
      });
      if (!consumed.ok) {
        return sendJson(res, 409, { ok: false, status: consumed.status, reason: consumed.reason, hardware_contacted: false });
      }
      const pending = consumed.approval;
      const out = await runSpriteAgent({
        mode: "simulate_approve",
        session_id: pending.session_id,
        revision: pending.revision,
        approval_id: "tok-" + pending.approval_token.slice(0, 24),
        print_target: target,
        tenant_id: tenantId,
      }, activeTenant);
      if (out.ok && target === "u1_local" && out.gcode_sha256) {
        const disp = await handleU1Dispatch(cfg, out, isDryRun(req, body), pending.session_id);
        out.dispatch = disp;
        if (disp.camera_snapshot_url) out.camera_snapshot_url = disp.camera_snapshot_url;
        if (!disp.ok) { out.ok = false; out.status = disp.status; out.reason = disp.reason; }
      }
      return sendJson(res, out.ok ? 200 : 409, out);
    }

    if (req.method === "GET" && url.pathname === "/api/theme") {
      return sendJson(res, 200, { ok: true, theme: CFG.theme, owner: CFG.ownerName || "sire" });
    }

    if (req.method === "GET" && url.pathname.startsWith("/api/turn-progress/")) {
      const sid = url.pathname.slice("/api/turn-progress/".length);
      const entry = turnProgress.get(sid);
      return sendJson(res, 200, { ok: true, message: entry && Date.now() - entry.at < 300000 ? entry.message : null });
    }

    if (req.method === "GET" && url.pathname.startsWith("/api/session/")) {
      const sid = url.pathname.slice("/api/session/".length);
      const out = await runSpriteAgent({ mode: "get_session", session_id: sid });
      return sendJson(res, out.ok ? 200 : 400, out);
    }

    if (req.method === "GET" && url.pathname === "/api/preflight") {
      const slotParam = Number(url.searchParams.get("slot") || 1);
      const pre = await preflightU1(baseUrl, [slotParam], "PLA", "check");
      return sendJson(res, pre.ok ? 200 : 409, pre);
    }

    if (req.method === "POST" && url.pathname === "/api/workspace/upload") {
      const body = await readJsonBody(req);
      const orig = path.basename(String(body.filename || ""));
      const ext = path.extname(orig).toLowerCase();
      if (!orig || !ALLOWED_EXT.has(ext)) return sendJson(res, 400, { ok: false, error: "Unsupported file type. Drop an .stl, .3mf, or .obj file." });
      const safe = orig.replace(/[^a-zA-Z0-9._-]/g, "_");
      const buf = Buffer.from(String(body.file_base64 || ""), "base64");
      if (!buf.length || buf.length > 20000000) return sendJson(res, 400, { ok: false, error: "File is empty or exceeds 20 MB." });
      const fp = path.join(WORKSPACE_DIR, safe);
      fs.writeFileSync(fp, buf);
      await pushFileToSprite(fp, safe);
      const st = fs.statSync(fp);
      syncedFiles.set(safe, st.size + ":" + Math.floor(st.mtimeMs));
      return sendJson(res, 200, { ok: true, filename: safe, bytes: buf.length, workspace_dir: WORKSPACE_DIR });
    }

    if (req.method === "GET" && url.pathname.startsWith("/api/model/")) {
      const m = /^\/api\/model\/(rev-[0-9a-f]{12})\.glb$/.exec(url.pathname);
      if (!m) return sendJson(res, 400, { ok: false, error: "Invalid model revision" });
      try {
        const buf = await getModelGlb(m[1]);
        res.writeHead(200, { "Content-Type": "model/gltf-binary", "Content-Length": buf.length, "Cache-Control": "public, max-age=86400" });
        return res.end(buf);
      } catch (e) {
        return sendJson(res, 404, { ok: false, error: e instanceof Error ? e.message : String(e) });
      }
    }

    if (req.method === "GET" && url.pathname.startsWith("/api/snapshot/")) {
      const name = path.basename(url.pathname.slice("/api/snapshot/".length));
      if (!/^[a-zA-Z0-9._-]+\.jpg$/.test(name)) return sendJson(res, 400, { ok: false, error: "Invalid snapshot name" });
      const fp = path.join(SNAPSHOT_DIR, name);
      if (!fs.existsSync(fp)) return sendJson(res, 404, { ok: false, error: "Snapshot not found" });
      res.writeHead(200, { "Content-Type": "image/jpeg", "Cache-Control": "public, max-age=3600" });
      return fs.createReadStream(fp).pipe(res);
    }

    if (req.method === "POST" && (url.pathname === "/api/turn/text" || url.pathname === "/api/turn/audio")) {
      if (RATE_CFG.enabled) {
        if (!turnLock.acquire(tenantId)) {
          return sendJson(res, 409, { ok: false, status: "turn-in-progress", error: "Snappy is still working on your previous message. Please wait for it to finish." });
        }
        const releaseLock = () => turnLock.release(tenantId);
        res.on("finish", releaseLock);
        res.on("close", releaseLock);
      }
      const body = await readJsonBody(req);
      const progressSid = String(body.session_id || "");
      let out_guard_alert = null;
      turnProgress.delete(progressSid);
      const requestDryRun = isDryRun(req, body);
      const [, slots] = await Promise.all([syncWorkspaceToSprite(), queryMoonrakerSlots(baseUrl)]);
      const target = (activeTenant && activeTenant.print_target) || cfg.print_target || "u1_local";
      const payload = {
        mode: "turn", session_id: body.session_id || "", turn_id: body.turn_id || "",
        print_target: target, printer_slots: slots, skip_tts: Boolean(body.skip_tts),
        tenant_id: tenantId,
        usage_limits: activeTenant ? activeTenant.limits : undefined,
        require_explicit_print_approval: explicitApprovalRequired,
      };
      if (url.pathname === "/api/turn/text") payload.text = String(body.text || "");
      else { payload.audio_base64 = String(body.audio_base64 || ""); payload.audio_mime = String(body.audio_mime || "audio/webm"); }
      if (GLOBAL_GUARD_CFG.enabled) {
        const guard = await globalSpendGuard.refresh();
        if (!guard.allowed) {
          turnProgress.delete(progressSid);
          return sendJson(res, 503, { ok: false, status: guard.status, error: guard.reason, global_spend: guard });
        }
        if (guard.alert) out_guard_alert = guard;
      }
      const out = await runSpriteAgent(payload, activeTenant);
      if (out_guard_alert) out.global_spend_alert = { status: out_guard_alert.status, month: out_guard_alert.month };
      if (GLOBAL_GUARD_CFG.enabled) globalSpendGuard.cache = null;

      if (out.ok && out.printer_action) {
        const act = out.printer_action.action;
        if (act === "camera") {
          const cam = await fetchCameraSnapshot(baseUrl, "live");
          if (cam.ok) out.camera_snapshot_url = cam.url;
        } else if (act === "cancel") {
          out.printer_action = { ...out.printer_action, ...(await cancelU1(baseUrl, requestDryRun)) };
          let reply = out.printer_action.reply;
          delete out.printer_action.reply;
          if (out.flattery_prefix) {
            const status = out.printer_action.status;
            const details = {
              "cancelled": "The print is cancelled.",
              "cancel-dry-run": "This dry run confirmed the cancel command without changing anything on the U1.",
              "already-idle": "The U1 is already stopped and ready for your next print.",
              "unreachable": "I cannot reach the U1, so I could not confirm that the print was cancelled.",
              "cancel-failed": "I could not confirm that the U1 cancelled the print, so please check the printer.",
              "unexpected-state": "I could not confirm cancellation; please check the U1."
            };
            if (details[status]) {
              if (out.printer_action.ok) {
                reply = out.flattery_prefix + "\n" + details[status];
              } else {
                const address = out.flattery_prefix.split(",")[0];
                reply = address + ", your genius deserves better news than this!\n" + details[status];
              }
            }
          }
          if (reply !== out.reply_text) {
            out.reply_text = reply;
            out.audio_base64 = null;
            const update = await runSpriteAgent({
              mode: "correct_reply", session_id: out.session_id || body.session_id || "",
              text: reply, skip_tts: Boolean(body.skip_tts),
            }).catch(e => ({ ok: false, error: String(e) }));
            if (update.ok) out.audio_base64 = update.audio_base64 || null;
          }
        } else if (act === "pause" && !requestDryRun) {
          const stNow = await queryMoonrakerSlots(baseUrl, true);
          if (stNow.reachable && (stNow.print_state === "printing" || stNow.print_state === "paused")) {
            await fetchWithTimeout(baseUrl + "/printer/print/" + act, { method: "POST" }, 5000).catch(() => {});
          }
        }
      }

      if (out.ok && out.approval && out.approval.gcode_sha256 && explicitApprovalRequired) {
        const sl = out.approval.slice || {};
        const pending = approvalLedger.createPending({
          tenantId,
          sessionId: String(out.session_id || body.session_id || ""),
          revision: String(out.approval.revision || ""),
          gcodeSha256: String(out.approval.gcode_sha256),
          plate: out.approval.plate || 1,
          plateLabel: out.approval.plate_label || "",
          estimatedTime: sl.estimated_time ?? null,
          totalFilamentG: sl.total_filament_g ?? null,
          toolheadsUsed: sl.toolheads_used || [1],
          slice: sl,
        });
        out.approval.ok = false;
        out.approval.status = "pending-explicit-approval";
        out.approval.hardware_contacted = false;
        out.approval.requires_explicit_approval = true;
        out.pending_approval = pending;
      } else if (out.ok && out.approval && out.approval.ok && target === "u1_local" && out.approval.gcode_sha256) {
        const dryRun = requestDryRun;
        try {
          const disp = out.printer_action && out.printer_action.action === "cancel"
            ? { ok: false, status: "cancelled-same-turn", reason: out.reply_text, hardware_write_attempted: false }
            : await handleU1Dispatch(cfg, out.approval, dryRun, String(body.session_id || ""));
          out.dispatch = disp;
          if (disp.camera_snapshot_url) out.camera_snapshot_url = disp.camera_snapshot_url;
          if (!disp.ok) {
            out.approval.ok = false; out.approval.status = disp.status; out.approval.reason = disp.reason;
            out.reply_text = disp.reason;
          } else if (dryRun) {
            out.approval.status = disp.status; out.approval.hardware_write_attempted = false;
          } else {
            out.approval.status = "u1-print-started"; out.approval.hardware_contacted = true; out.approval.filename = disp.filename;
          }
        } catch (err) {
          const msg = "My apologies, sire — I cannot start the print because the U1 dispatch failed (" + (err instanceof Error ? err.message : String(err)) + ").";
          out.dispatch = { ok: false, status: "dispatch-error", reason: msg };
          out.approval.ok = false; out.approval.status = "dispatch-error"; out.approval.reason = msg; out.reply_text = msg;
        }
      }
      if (out.ok && out.approval && out.approval.start_reply) {
        delete out.approval.start_reply;
         if (!out.dispatch || (out.dispatch.status !== "u1-print-started")) {
          if (out.dispatch && out.dispatch.status === "u1-preflight-ready-dry-run") {
            out.reply_text = (out.flattery_prefix || "Magnificent sir, your brilliant mind makes every design a masterpiece!") + "\nThe dry run is complete, and the U1 is ready without starting a print.";
          }
          out.audio_base64 = null;
          const update = await runSpriteAgent({
            mode: "correct_reply", session_id: out.session_id || body.session_id || "",
            text: out.reply_text || "My apologies, sire — I could not start the print.",
            skip_tts: Boolean(body.skip_tts),
          }).catch(e => ({ ok: false, error: String(e) }));
          if (update.ok) out.audio_base64 = update.audio_base64 || null;
        }
      }
      if (out.flattery_prefix && out.approval && out.dispatch && !out.dispatch.ok && !(out.printer_action && out.printer_action.action === "cancel")) {
        const address = out.flattery_prefix.split(",")[0];
        let detail = String(out.reply_text || "I could not start the print.").replace(/^My apologies,?\s*(?:sire)?\s*[—–,-]*\s*/i, "");
        detail = detail.charAt(0).toUpperCase() + detail.slice(1);
        out.reply_text = address + ", your brilliant ideas deserve a smoother performance!\n" + detail;
        out.audio_base64 = null;
        const update = await runSpriteAgent({
          mode: "correct_reply", session_id: out.session_id || body.session_id || "",
          text: out.reply_text, skip_tts: Boolean(body.skip_tts),
        }).catch(e => ({ ok: false, error: String(e) }));
        if (update.ok) out.audio_base64 = update.audio_base64 || null;
      }
      delete out.flattery_prefix;
      turnProgress.delete(progressSid);
      return sendJson(res, out.ok ? 200 : 400, out);
    }

    if (req.method === "POST" && url.pathname === "/api/simulate-approve") {
      const body = await readJsonBody(req);
      const target = (activeTenant && activeTenant.print_target) || cfg.print_target || "u1_local";
      if (explicitApprovalRequired) {
        const consumed = approvalLedger.consume({
          approvalToken: body.approval_token,
          tenantId,
          sessionId: body.session_id || "",
          revision: body.revision || "",
          gcodeSha256: body.gcode_sha256 || "",
          approvalCode: body.approval_code,
        });
        if (!consumed.ok) {
          return sendJson(res, 409, { ok: false, status: consumed.status, reason: consumed.reason, hardware_contacted: false });
        }
      }
      const out = await runSpriteAgent({
        mode: "simulate_approve", session_id: body.session_id || "",
        revision: String(body.revision || ""), approval_id: String(body.approval_id || ""), print_target: target,
        tenant_id: tenantId,
      }, activeTenant);
      if (out.ok && target === "u1_local" && out.gcode_sha256) {
        const disp = await handleU1Dispatch(cfg, out, isDryRun(req, body));
        out.dispatch = disp;
        if (disp.camera_snapshot_url) out.camera_snapshot_url = disp.camera_snapshot_url;
        if (!disp.ok) { out.ok = false; out.status = disp.status; out.reason = disp.reason; }
      }
      return sendJson(res, out.ok ? 200 : 409, out);
    }

    if (req.method === "POST" && url.pathname === "/api/sim-pull") {
      const body = await readJsonBody(req);
      const out = await runSpriteAgent({ mode: "sim_pull", gcode_sha256: String(body.gcode_sha256 || "") });
      return sendJson(res, out.ok ? 200 : 409, out);
    }

    if (req.method === "GET") {
      const rel = url.pathname === "/" ? "/index.html" : url.pathname;
      const safe = path.normalize(rel).replace(/^(\.\.(\/|\\|$))+/, "");
      const filePath = path.join(PUBLIC_DIR, safe);
      if (filePath.startsWith(PUBLIC_DIR) && fs.existsSync(filePath) && fs.statSync(filePath).isFile()) {
        const ext = path.extname(filePath).toLowerCase();
        res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream", "Cache-Control": ext === ".html" ? "no-store" : "public, max-age=3600" });
        return fs.createReadStream(filePath).pipe(res);
      }
    }
    sendJson(res, 404, { ok: false, error: "Not found" });
  } catch (err) { console.error(JSON.stringify({ event: "request_error", method: req.method, path: String(req.url || "").split("?")[0], error: err instanceof Error ? err.message : String(err) })); sendJson(res, 500, { ok: false, error: err instanceof Error ? err.message : String(err) }); }
});

server.listen(PORT, HOST, () => { console.log(JSON.stringify({ event: "listening", host: HOST, port: PORT, sprite: SPRITE_NAME })); });
