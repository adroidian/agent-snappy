#!/usr/bin/env node
/**
 * Agent Snappy 95 — Device-Code Pairing Client
 * Starts the short-lived pairing server on the user's Fly.io Sprite, shows (and opens)
 * a short 8-char pairing code + Sprite URL, waits for confirmation, and writes local
 * config + 0600 pair.secret automatically. Never prints secrets or tokens.
 */
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { spawn, spawnSync } from "node:child_process";
import { resolveConfig, parseCliArgs, writeEnvFile0600 } from "./config.mjs";

const { flags } = parseCliArgs();
if (flags.help || flags.h) {
  console.log([
    "Usage: npx -y github:adroidian/agent-snappy pair [options]",
    "",
    "Options:",
    "  --org <org>               Fly Sprites organization slug",
    "  --sprite <name>           Sprite name",
    "  --token-file <path>       Path to chmod 0600 Sprite token file",
    "  --config <path>           Output path for snappy.env (default: ./snappy.env)",
    "  --install-root <path>     Remote Sprite install root (default: /home/sprite/workshop)",
    "  --port <n>                Pairing HTTP port on Sprite (default: 8080)",
    "  --owner <name>            Pre-fill owner name on pairing page",
    "  --printer <url>           Pre-fill Moonraker URL on pairing page",
    "  --ai-gateway <id-or-url>  Pre-fill Fly AI Gateway connection on pairing page",
    "  --no-open                 Do not try to launch a local browser",
    "  --skip-doctor             Skip running doctor after pairing",
    "  --help                    Show this help",
  ].join("\n"));
  process.exit(0);
}

const existing = resolveConfig({ configPath: typeof flags.config === "string" ? flags.config : undefined });
const spriteOrg = String(flags.org || existing.spriteOrg || "").trim();
const spriteName = String(flags.sprite || existing.spriteName || "").trim();
const spriteBin = String(flags["sprite-bin"] || existing.spriteBin || "sprite");
const tokenFile = String(flags["token-file"] || existing.spriteTokenFile || "");
const installRoot = String(flags["install-root"] || "/home/sprite/workshop").replace(/\/+$/, "");
const remoteEnvFile = installRoot === "/home/sprite/workshop"
  ? "/home/sprite/.config/agent-snappy/sprite.env"
  : installRoot + "/sprite.env";
const remoteSecretFile = installRoot === "/home/sprite/workshop"
  ? "/home/sprite/.config/agent-snappy/pair.secret"
  : installRoot + "/pair.secret";
const pairPort = Number(flags.port || 8080);
const configOut = path.resolve(process.cwd(), String(flags.config || existing.configFile || "snappy.env"));
const secretOut = path.join(path.dirname(configOut), "pair.secret");

if (!spriteOrg || !spriteName) {
  console.error("Error: --org and --sprite are required (or set SPRITE_ORG and SPRITE_NAME in snappy.env).");
  process.exit(1);
}
if (!tokenFile || !fs.existsSync(tokenFile)) {
  console.error("Error: Sprite token file not found (" + (tokenFile || "unset") + "). Pass --token-file <path>.");
  process.exit(1);
}
const token = fs.readFileSync(tokenFile, "utf8").trim();

async function discoverPrinterHint() {
  if (flags.printer) return String(flags.printer).trim();
  if (existing.moonrakerUrl) return existing.moonrakerUrl;
  // Quick non-blocking LAN probe of common Snapmaker mDNS names (700ms timeout)
  for (const host of ["http://snapmaker-u1.local", "http://u1.local"]) {
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 700);
      const r = await fetch(host + "/printer/info", { signal: ctrl.signal });
      clearTimeout(t);
      if (r.ok) return host;
    } catch {}
  }
  return "";
}

function getSpriteUrl() {
  const info = spawnSync(spriteBin, ["info", "-o", spriteOrg, "-s", spriteName], {
    encoding: "utf8",
    timeout: 15000,
    env: { ...process.env, SPRITE_TOKEN: token },
  });
  const m = /^URL:\s+(\S+)/m.exec(info.stdout || "");
  return m ? m[1].replace(/\/+$/, "") : existing.spriteUrl;
}

function tryOpenBrowser(url) {
  if (flags["no-open"] || !process.stdout.isTTY) return;
  const plat = os.platform();
  const cmd = plat === "darwin" ? "open" : plat === "win32" ? "cmd" : "xdg-open";
  const args = plat === "win32" ? ["/c", "start", "", url] : [url];
  try {
    const c = spawn(cmd, args, { detached: true, stdio: "ignore" });
    c.unref();
  } catch {}
}

async function pollPairStatus(spriteUrl, sessionId, pollToken) {
  // Primary: poll over Sprite HTTPS URL (when running on port 8080)
  if (spriteUrl && pairPort === 8080) {
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 5000);
      const r = await fetch(spriteUrl + "/api/pair/poll?session=" + encodeURIComponent(sessionId), {
        headers: {
          Authorization: "Bearer " + token,
          "X-Poll-Token": pollToken,
        },
        signal: ctrl.signal,
      });
      clearTimeout(t);
      if (r.ok) return await r.json();
    } catch {}
  }
  // Fallback: poll localhost inside the Sprite via authenticated sprite exec
  const pyCode = [
    "import json, os, urllib.request",
    "req = urllib.request.Request(",
    "  f'http://127.0.0.1:" + pairPort + "/api/pair/poll?session=' + os.environ['PAIR_SID'],",
    "  headers={'X-Poll-Token': os.environ['PAIR_POLL_TOKEN']}",
    ")",
    "with urllib.request.urlopen(req, timeout=5) as r:",
    "  print(r.read().decode())",
  ].join("\n");
  const p = spawnSync(
    spriteBin,
    ["exec", "--no-stdin", "-o", spriteOrg, "-s", spriteName, "--env", "PAIR_SID=" + sessionId + ",PAIR_POLL_TOKEN=" + pollToken, "--", "python3", "-c", pyCode],
    { encoding: "utf8", timeout: 15000, env: { ...process.env, SPRITE_TOKEN: token } }
  );
  if (p.status === 0 && p.stdout.trim()) {
    try { return JSON.parse(p.stdout.trim().splitlines ? p.stdout.trim() : p.stdout.trim().split(/\r?\n/).pop()); }
    catch {}
  }
  return { ok: false, status: "pending" };
}

async function main() {
  const [spriteUrl, printerHint] = await Promise.all([
    Promise.resolve(getSpriteUrl()),
    discoverPrinterHint(),
  ]);
  const pairScript = installRoot + "/snappy-live/pair_server.py";
  const serverArgs = [
    "exec", "--no-stdin", "-o", spriteOrg, "-s", spriteName, "--",
    "python3", pairScript,
    "--port", String(pairPort),
    "--env-file", remoteEnvFile,
    "--secret-file", remoteSecretFile,
    "--install-root", installRoot,
  ];
  if (flags.owner || existing.ownerName) serverArgs.push("--default-owner", String(flags.owner || existing.ownerName));
  if (printerHint) serverArgs.push("--default-printer", printerHint);
  if (flags["ai-gateway"] || existing.aiGatewayConnection || existing.aiGatewayUrl) {
    serverArgs.push("--default-gateway", String(flags["ai-gateway"] || existing.aiGatewayUrl || existing.aiGatewayConnection));
  }
  if (flags.model || existing.aiModel) serverArgs.push("--default-model", String(flags.model || existing.aiModel));

  const child = spawn(spriteBin, serverArgs, {
    env: { ...process.env, SPRITE_TOKEN: token },
    stdio: ["ignore", "pipe", "pipe"],
  });

  const ready = await new Promise((resolve, reject) => {
    let buf = "";
    let errBuf = "";
    const timer = setTimeout(() => reject(new Error("Timed out waiting for Sprite pairing server")), 30000);
    child.stdout.on("data", (d) => {
      buf += d.toString("utf8");
      for (const line of buf.split(/\r?\n/)) {
        if (!line.trim().startsWith("{")) continue;
        try {
          const j = JSON.parse(line.trim());
          if (j.event === "pair_ready") {
            clearTimeout(timer);
            resolve(j);
            return;
          }
        } catch {}
      }
    });
    child.stderr.on("data", (d) => { errBuf += d.toString("utf8"); });
    child.on("exit", (code) => {
      clearTimeout(timer);
      reject(new Error("Sprite pairing server exited early (" + code + "): " + errBuf.slice(-300)));
    });
  });

  const pairUrl = spriteUrl
    ? spriteUrl + "/pair?session=" + encodeURIComponent(ready.session_id)
    : "http://127.0.0.1:" + ready.port + "/pair?session=" + encodeURIComponent(ready.session_id);

  console.log("");
  console.log("Agent Snappy 95 — Device Pairing");
  console.log("================================");
  console.log("  Pairing code : " + ready.user_code);
  console.log("  Open URL     : " + pairUrl);
  console.log("  Expires in   : " + Math.round((ready.expires_in || 600) / 60) + " minutes (single use)");
  console.log("");
  console.log("Waiting for confirmation on your Sprite...");
  tryOpenBrowser(pairUrl);

  const deadline = Date.now() + (ready.expires_in || 600) * 1000;
  let pairedCfg = null;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 2000));
    const res = await pollPairStatus(spriteUrl, ready.session_id, ready.poll_token);
    if (res && res.status === "paired" && res.config) {
      pairedCfg = res.config;
      break;
    }
    if (res && (res.status === "expired" || res.status === "collected")) {
      break;
    }
  }

  try { child.kill("SIGTERM"); } catch {}

  if (!pairedCfg) {
    console.error("Pairing expired or was not confirmed.");
    process.exit(1);
  }

  // Write 0600 pair.secret and 0600 snappy.env — never print secrets!
  fs.mkdirSync(path.dirname(secretOut), { recursive: true });
  fs.writeFileSync(secretOut, String(pairedCfg.pair_secret) + "\n", { mode: 0o600 });
  try { fs.chmodSync(secretOut, 0o600); } catch {}

  const envEntries = {
    OWNER_NAME: pairedCfg.owner_name || "",
    VOICE_NAME: existing.voiceName || "en-GB-ThomasNeural",
    VOICE_RATE: existing.voiceRate || "-9%",
    SNAPPY_THEME: existing.theme || "ugly-sweater",
    SPRITE_ORG: spriteOrg,
    SPRITE_NAME: spriteName,
    SPRITE_URL: spriteUrl || "",
    SPRITE_BIN: spriteBin,
    SPRITE_TOKEN_FILE: tokenFile,
    PAIR_SECRET_FILE: secretOut,
    AI_GATEWAY_URL: pairedCfg.ai_gateway_url || "",
    AI_GATEWAY_CONNECTION: pairedCfg.ai_gateway_connection || "",
    AI_MODEL: pairedCfg.ai_model || existing.aiModel || "",
    PRINTER_MOONRAKER_URL: pairedCfg.printer_url || "",
    PORT: String(existing.port || 8463),
    SNAPPY_SPRITE_WORKSPACE: installRoot + "/snappy-workspace",
    SNAPPY_LIVE_ROOT: installRoot + "/snappy-live",
    SNAPPY_KIT_DIR: installRoot + "/snappy",
    SNAPPY_KIT_PYTHON: installRoot + "/snappy/.venv/bin/python",
    SNAPPY_VOICE_PYTHON: installRoot + "/voice/.venv/bin/python",
    SNAPPY_VOICE_DEPS: installRoot + "/voice-deps/site",
    SNAPPY_ORCA_DIR: installRoot + "/orca",
    SNAPPY_HANDOFF_DIR: installRoot + "/print-handoff",
    SNAPPY_STT_MODEL_DIR: installRoot + "/voice/models/faster-whisper-base",
    SNAPPY_SPRITE_ENV_FILE: pairedCfg.remote_env_file || remoteEnvFile,
  };
  writeEnvFile0600(configOut, envEntries);

  console.log("");
  console.log("Paired! Saved local config to " + configOut + " (mode 0600) and secret to " + secretOut + " (mode 0600).");

  if (!flags["skip-doctor"]) {
    console.log("");
    const doc = spawnSync(process.execPath, [path.join(path.dirname(new URL(import.meta.url).pathname), "doctor.mjs"), "--config", configOut], {
      stdio: "inherit",
    });
    process.exit(doc.status ?? 0);
  }
}

main().catch((err) => {
  console.error("Pairing failed:", err.message || err);
  process.exit(1);
});
