import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(__dirname, "..");
// npx installs into npm's cache; keep user data outside it. Git checkouts keep live/.
export const STATE_DIR = REPO_ROOT.split(path.sep).includes("node_modules")
  ? path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"), "agent-snappy")
  : __dirname;

export function expandHome(p) {
  if (!p) return "";
  if (p === "~") return os.homedir();
  if (p.startsWith("~/")) return path.join(os.homedir(), p.slice(2));
  return p;
}

export function parseEnvText(text) {
  const out = {};
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const eq = line.indexOf("=");
    if (eq <= 0) continue;
    const key = line.slice(0, eq).trim();
    let val = line.slice(eq + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"') && val.length >= 2) ||
      (val.startsWith("'") && val.endsWith("'") && val.length >= 2)
    ) {
      val = val.slice(1, -1);
    }
    out[key] = val;
  }
  return out;
}

export function parseCliArgs(argv = process.argv.slice(2)) {
  const flags = {};
  const positionals = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--") {
      positionals.push(...argv.slice(i + 1));
      break;
    }
    if (a.startsWith("--")) {
      const eq = a.indexOf("=");
      if (eq > 2) {
        flags[a.slice(2, eq)] = a.slice(eq + 1);
      } else {
        const k = a.slice(2);
        const next = argv[i + 1];
        if (next !== undefined && !next.startsWith("--")) {
          flags[k] = next;
          i++;
        } else {
          flags[k] = true;
        }
      }
    } else if (a === "-c" && argv[i + 1]) {
      flags.config = argv[++i];
    } else {
      positionals.push(a);
    }
  }
  return { flags, positionals };
}

export function findConfigFile(explicitPath, cwd = process.cwd()) {
  if (explicitPath) {
    const resolved = path.resolve(cwd, expandHome(explicitPath));
    return { path: resolved, exists: fs.existsSync(resolved), explicit: true };
  }
  if (process.env.SNAPPY_CONFIG_FILE) {
    const resolved = path.resolve(cwd, expandHome(process.env.SNAPPY_CONFIG_FILE));
    return { path: resolved, exists: fs.existsSync(resolved), explicit: true };
  }
  const candidates = [
    path.join(cwd, "snappy.env"),
    path.join(cwd, ".env"),
    path.join(__dirname, "snappy.env"),
    path.join(REPO_ROOT, "snappy.env"),
    path.join(os.homedir(), ".config", "agent-snappy", "snappy.env"),
  ];
  for (const c of candidates) {
    if (fs.existsSync(c)) return { path: c, exists: true, explicit: false };
  }
  return { path: path.join(cwd, "snappy.env"), exists: false, explicit: false };
}

export function parseFilamentSlots(raw) {
  const s = String(raw || "").trim();
  if (!s) return [];
  if (s.startsWith("[")) {
    try {
      const arr = JSON.parse(s);
      if (Array.isArray(arr)) return arr;
    } catch {}
  }
  const slots = [];
  for (const part of s.split(",")) {
    const trimmed = part.trim();
    if (!trimmed) continue;
    const [slotStr, mat, color] = trimmed.split(":").map((x) => (x || "").trim());
    const slot = Number(slotStr);
    if (!Number.isInteger(slot) || slot < 1 || slot > 4) continue;
    slots.push({
      slot,
      loaded: true,
      type: mat || "PLA",
      color_name: color || "",
      color_hex: color && color.startsWith("#") ? color : null,
      vendor: "configured",
    });
  }
  return slots;
}

export function resolveConfig(opts = {}) {
  const cwd = opts.cwd || process.cwd();
  const env = opts.env || process.env;
  const found = findConfigFile(opts.configPath, cwd);
  const fileVals = found.exists ? parseEnvText(fs.readFileSync(found.path, "utf8")) : {};

  // Optional legacy live/config.json fallback for printer URL
  const legacyJsonPath = path.join(__dirname, "config.json");
  let legacyJson = {};
  if (fs.existsSync(legacyJsonPath)) {
    try { legacyJson = JSON.parse(fs.readFileSync(legacyJsonPath, "utf8")); } catch {}
  }

  // Env vars override file values
  const get = (...keys) => {
    for (const k of keys) {
      if (env[k] !== undefined && String(env[k]).trim() !== "") return String(env[k]).trim();
    }
    for (const k of keys) {
      if (fileVals[k] !== undefined && String(fileVals[k]).trim() !== "") return String(fileVals[k]).trim();
    }
    return "";
  };

  const liveRoot = get("SNAPPY_LIVE_ROOT") || "/home/sprite/workshop/snappy-live";
  const defaultSpriteBin = (() => {
    const explicit = get("SPRITE_BIN", "SNAPPY_SPRITE_BIN");
    if (explicit) return expandHome(explicit);
    const localBin = path.join(os.homedir(), ".local", "bin", "sprite");
    if (fs.existsSync(localBin)) return localBin;
    return "sprite";
  })();

  const tokenFileRaw = get("SPRITE_TOKEN_FILE", "SNAPPY_SPRITE_TOKEN_FILE");
  const tokenFile = tokenFileRaw ? expandHome(tokenFileRaw) : path.join(STATE_DIR, "sprite.token");
  const pairSecretRaw = get("PAIR_SECRET_FILE", "SNAPPY_PAIR_SECRET_FILE");
  const pairSecretFile = pairSecretRaw ? expandHome(pairSecretRaw) : "";

  const aiGatewayUrl = get("AI_GATEWAY_URL", "SNAPPY_AI_GATEWAY_URL");
  const aiGatewayConnection = get("AI_GATEWAY_CONNECTION", "SNAPPY_AI_GATEWAY_CONNECTION");
  const openaiApiKey = get("OPENAI_API_KEY");
  const openaiBaseUrl = get("OPENAI_BASE_URL") || "https://api.openai.com/v1";
  const aiModel = get("AI_MODEL", "SNAPPY_AI_MODEL", "OPENAI_MODEL") ||
    (aiGatewayUrl || aiGatewayConnection ? "gpt-6.2-sol" : "gpt-4o-mini");

  const moonrakerUrl = (
    get("PRINTER_MOONRAKER_URL", "SNAPPY_MOONRAKER_URL") ||
    (legacyJson.moonraker_url ? String(legacyJson.moonraker_url).trim() : "")
  ).replace(/\/+$/, "");

  const filamentSlotsRaw = get("FILAMENT_SLOTS", "SNAPPY_FILAMENT_SLOTS");

  return {
    configFile: found.path,
    configFileExists: found.exists,
    host: "127.0.0.1",
    port: Number(get("PORT") || 8463),
    ownerName: get("OWNER_NAME", "SNAPPY_OWNER_NAME"),
    voiceName: get("VOICE_NAME", "SNAPPY_VOICE") || "en-GB-ThomasNeural",
    voiceRate: get("VOICE_RATE", "SNAPPY_VOICE_RATE") || "-9%",
    theme: get("SNAPPY_THEME") || "ugly-sweater",

    aiGatewayUrl,
    aiGatewayConnection,
    openaiApiKey,
    openaiBaseUrl,
    aiModel,

    spriteBin: defaultSpriteBin,
    spriteOrg: get("SPRITE_ORG", "SNAPPY_SPRITE_ORG"),
    spriteName: get("SPRITE_NAME", "SNAPPY_SPRITE_NAME"),
    spriteUrl: get("SPRITE_URL", "SNAPPY_SPRITE_URL").replace(/\/+$/, ""),
    spriteTokenFile: tokenFile,
    pairSecretFile,

    moonrakerUrl,
    printTarget: legacyJson.print_target || "u1_local",
    filamentSlotsRaw,
    filamentSlots: parseFilamentSlots(filamentSlotsRaw),

    workspaceDir: path.resolve(cwd, expandHome(get("SNAPPY_WORKSPACE_DIR") || path.join(STATE_DIR, "workspace"))),
    spriteWorkspace: get("SNAPPY_SPRITE_WORKSPACE") || "/home/sprite/workshop/snappy-workspace",
    spritePython: get("SNAPPY_SPRITE_PYTHON") || "python3",
    spriteLiveRoot: liveRoot,
    spriteAgentTurn: get("SNAPPY_SPRITE_AGENT_TURN") || path.posix.join(liveRoot, "agent_turn.py"),
    spriteGlbExport: get("SNAPPY_SPRITE_GLB_EXPORT") || path.posix.join(liveRoot, "glb_export.py"),
    spriteKitDir: get("SNAPPY_KIT_DIR") || "/home/sprite/workshop/snappy",
    spriteKitPython: get("SNAPPY_KIT_PYTHON") || "/home/sprite/workshop/snappy/.venv/bin/python",
    spriteVoicePython: get("SNAPPY_VOICE_PYTHON") || "/home/sprite/workshop/voice/.venv/bin/python",
    spriteVoiceDeps: get("SNAPPY_VOICE_DEPS") || "/home/sprite/workshop/voice-deps/site",
    spriteOrcaDir: get("SNAPPY_ORCA_DIR") || "/home/sprite/workshop/orca",
    spriteBwrap: get("SNAPPY_BWRAP") || "/usr/bin/bwrap",
    spriteHandoffDir: get("SNAPPY_SPRITE_HANDOFF_DIR", "SNAPPY_HANDOFF_DIR") || "/home/sprite/workshop/print-handoff",
    spriteSttModelDir: get("SNAPPY_STT_MODEL_DIR") || "/home/sprite/workshop/voice/models/faster-whisper-base",
    spriteEnvFile: get("SNAPPY_SPRITE_ENV_FILE"),

    hostedMode: /^(1|true|yes|on)$/i.test(get("HOSTED_MODE", "SNAPPY_HOSTED_MODE")),
    requireExplicitPrintApproval:
      get("SNAPPY_REQUIRE_EXPLICIT_PRINT_APPROVAL") !== ""
        ? /^(1|true|yes|on)$/i.test(get("SNAPPY_REQUIRE_EXPLICIT_PRINT_APPROVAL"))
        : /^(1|true|yes|on)$/i.test(get("HOSTED_MODE", "SNAPPY_HOSTED_MODE")),
    tenantsFile: get("SNAPPY_TENANTS_FILE") ? path.resolve(cwd, expandHome(get("SNAPPY_TENANTS_FILE"))) : "",
    usageCapMonthlyUsd: get("USAGE_CAP_MONTHLY_USD"),
    usageCapDailyUsd: get("USAGE_CAP_DAILY_USD"),
    usageCapMonthlyTokens: get("USAGE_CAP_MONTHLY_TOKENS"),
    usageCapDailyTurns: get("USAGE_CAP_DAILY_TURNS"),
  };
}

export function buildSpriteEnvVars(cfg) {
  // Non-secret runtime config forwarded to Sprite workers (secrets stay in 0600 files on the Sprite).
  const vars = {
    SNAPPY_LIVE_ROOT: cfg.spriteLiveRoot,
    SNAPPY_KIT_DIR: cfg.spriteKitDir,
    SNAPPY_KIT_PYTHON: cfg.spriteKitPython,
    SNAPPY_VOICE_PYTHON: cfg.spriteVoicePython,
    SNAPPY_VOICE_DEPS: cfg.spriteVoiceDeps,
    SNAPPY_ORCA_DIR: cfg.spriteOrcaDir,
    SNAPPY_BWRAP: cfg.spriteBwrap,
    SNAPPY_HANDOFF_DIR: cfg.spriteHandoffDir,
    SNAPPY_STT_MODEL_DIR: cfg.spriteSttModelDir,
    OWNER_NAME: cfg.ownerName || "",
    VOICE_NAME: cfg.voiceName,
    VOICE_RATE: cfg.voiceRate,
    AI_MODEL: cfg.aiModel,
  };
  if (cfg.aiGatewayUrl) vars.AI_GATEWAY_URL = cfg.aiGatewayUrl;
  if (cfg.aiGatewayConnection) vars.AI_GATEWAY_CONNECTION = cfg.aiGatewayConnection;
  if (cfg.openaiBaseUrl) vars.OPENAI_BASE_URL = cfg.openaiBaseUrl;
  if (cfg.spriteEnvFile) vars.SNAPPY_SPRITE_ENV_FILE = cfg.spriteEnvFile;
  if (cfg.requireExplicitPrintApproval) vars.SNAPPY_REQUIRE_EXPLICIT_PRINT_APPROVAL = "1";
  if (cfg.usageCapMonthlyUsd) vars.USAGE_CAP_MONTHLY_USD = cfg.usageCapMonthlyUsd;
  if (cfg.usageCapDailyUsd) vars.USAGE_CAP_DAILY_USD = cfg.usageCapDailyUsd;
  if (cfg.usageCapMonthlyTokens) vars.USAGE_CAP_MONTHLY_TOKENS = cfg.usageCapMonthlyTokens;
  if (cfg.usageCapDailyTurns) vars.USAGE_CAP_DAILY_TURNS = cfg.usageCapDailyTurns;
  return vars;
}

export function formatSpriteExecEnv(vars) {
  // Format for `sprite exec --env KEY=VAL,...` (omit values with commas so CLI parsing stays exact)
  const parts = [];
  for (const [k, v] of Object.entries(vars)) {
    if (v === undefined || v === null || String(v) === "") continue;
    const s = String(v);
    if (s.includes(",") || s.includes("\n")) continue;
    parts.push(k + "=" + s);
  }
  return parts.join(",");
}

export function writeEnvFile0600(filePath, entries) {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const lines = [
    "# Generated by Agent Snappy 95. Mode 0600 — do not commit.",
  ];
  for (const [k, v] of Object.entries(entries)) {
    if (v === undefined || v === null) continue;
    const s = String(v);
    const needsQuote = /[\s#"'$]/.test(s);
    lines.push(k + "=" + (needsQuote ? JSON.stringify(s) : s));
  }
  fs.writeFileSync(filePath, lines.join("\n") + "\n", { mode: 0o600 });
  try { fs.chmodSync(filePath, 0o600); } catch {}
}
