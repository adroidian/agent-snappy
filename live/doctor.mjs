#!/usr/bin/env node
/**
 * Agent Snappy 95 — Workshop Doctor
 * Checks config, Sprite reachability, Sprite workers, AI model reply, OrcaSlicer,
 * and (when configured) Snapmaker U1 printer, filament slots, and bed camera.
 * Works cleanly with no printer configured (printer checks show SKIP).
 * Never prints secrets, tokens, or API keys.
 */
import fs from "node:fs";
import { spawnSync } from "node:child_process";
import { resolveConfig, parseCliArgs, buildSpriteEnvVars, formatSpriteExecEnv } from "./config.mjs";

const { flags } = parseCliArgs();
if (flags.help || flags.h) {
  console.log([
    "Usage: node live/doctor.mjs [--config path/to/snappy.env] [--json] [--skip-model]",
    "",
    "Checks every link in the Agent Snappy 95 workshop:",
    "  1. Config & token file permissions",
    "  2. Fly.io Sprite CLI & Sprite reachability",
    "  3. Sprite workers (kit Python, voice TTS, STT)",
    "  4. AI model reply (unless --skip-model)",
    "  5. Slicer (bwrap + Snapmaker Orca + presets)",
    "  6. Snapmaker U1 printer reachability (SKIP if unset)",
    "  7. Filament loaded on U1 (SKIP if unset)",
    "  8. Bed camera snapshot (SKIP if unset)",
  ].join("\n"));
  process.exit(0);
}

const cfg = resolveConfig({ configPath: typeof flags.config === "string" ? flags.config : undefined });
const jsonOut = Boolean(flags.json);
const skipModel = Boolean(flags["skip-model"]);

const results = [];
function add(id, label, status, detail, hint = "") {
  results.push({ id, label, status, detail, ...(hint ? { hint } : {}) });
}

async function fetchWithTimeout(url, ms = 5000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), ms);
  try { return await fetch(url, { signal: ctrl.signal }); }
  finally { clearTimeout(t); }
}

function readTokenSafe() {
  if (!cfg.spriteTokenFile || !fs.existsSync(cfg.spriteTokenFile)) return "";
  try { return fs.readFileSync(cfg.spriteTokenFile, "utf8").trim(); }
  catch { return ""; }
}

async function main() {
  // 1. Config check
  const missing = [];
  if (!cfg.spriteOrg) missing.push("SPRITE_ORG");
  if (!cfg.spriteName) missing.push("SPRITE_NAME");
  const token = readTokenSafe();
  if (!token) missing.push("SPRITE_TOKEN_FILE");
  const hasAiLocal = Boolean(cfg.aiGatewayUrl || cfg.aiGatewayConnection || cfg.openaiApiKey);

  let permNote = "";
  if (token && fs.existsSync(cfg.spriteTokenFile)) {
    try {
      const mode = fs.statSync(cfg.spriteTokenFile).mode & 0o777;
      if ((mode & 0o077) !== 0) {
        permNote = ` (warning: token file mode is ${mode.toString(8)}, recommend chmod 600)`;
      }
    } catch {}
  }

  if (missing.length === 0) {
    add(
      "config",
      "Config",
      "PASS",
      `org=${cfg.spriteOrg} sprite=${cfg.spriteName} owner="${cfg.ownerName || "sire"}" model=${cfg.aiModel}${permNote}`
    );
  } else {
    add(
      "config",
      "Config",
      "FAIL",
      `Missing required settings: ${missing.join(", ")}`,
      "Copy config.example to snappy.env (chmod 600) or run `npx agent-snappy pair`."
    );
  }

  // 2. Sprite CLI & Reachability
  let spriteReachable = false;
  let spriteHealth = null;
  const cliCheck = spawnSync(cfg.spriteBin, ["--version"], { encoding: "utf8", timeout: 8000 });
  if (cliCheck.error || cliCheck.status !== 0) {
    add(
      "sprite",
      "Sprite reachable",
      "FAIL",
      `sprite CLI not runnable (${cfg.spriteBin})`,
      "Install the Fly Sprites CLI (https://sprites.dev) or set SPRITE_BIN in snappy.env."
    );
  } else if (!cfg.spriteOrg || !cfg.spriteName || !token) {
    add("sprite", "Sprite reachable", "FAIL", "Skipped because Sprite org/name/token is missing", "Fill in SPRITE_ORG, SPRITE_NAME, and SPRITE_TOKEN_FILE.");
  } else {
    const execEnv = formatSpriteExecEnv(buildSpriteEnvVars(cfg));
    const args = ["exec", "--no-stdin", "-o", cfg.spriteOrg, "-s", cfg.spriteName];
    if (execEnv) args.push("--env", execEnv);
    args.push("--", cfg.spritePython, cfg.spriteAgentTurn, "--health");
    if (!skipModel) args.push("--ping-model");

    const t0 = Date.now();
    const proc = spawnSync(cfg.spriteBin, args, {
      encoding: "utf8",
      timeout: 90000,
      env: { ...process.env, SPRITE_TOKEN: token },
    });
    const elapsedMs = Date.now() - t0;
    const outLines = (proc.stdout || "").trim().split(/\r?\n/).filter(Boolean);
    const lastLine = outLines[outLines.length - 1] || "";
    try { spriteHealth = JSON.parse(lastLine); } catch {}

    if (spriteHealth && typeof spriteHealth === "object") {
      spriteReachable = true;
      add("sprite", "Sprite reachable", "PASS", `${cfg.spriteOrg}/${cfg.spriteName} responded in ${elapsedMs} ms`);
    } else {
      const errSnippet = (proc.stderr || proc.stdout || String(proc.error || "")).trim().slice(-240);
      add(
        "sprite",
        "Sprite reachable",
        "FAIL",
        `sprite exec failed (exit ${proc.status}): ${errSnippet || "no output"}`,
        "Verify your Sprite exists (`sprite list -o <org>`) and run `scripts/install-sprite.sh` to push workers."
      );
    }
  }

  // 3. Sprite Workers (Python kit, TTS, STT)
  if (!spriteReachable || !spriteHealth?.checks) {
    add("workers", "Sprite workers", "FAIL", "Could not inspect workers (Sprite unreachable)");
  } else {
    const kp = spriteHealth.checks.kit_python || {};
    const tts = spriteHealth.checks.voice_tts || {};
    const stt = spriteHealth.checks.voice_stt || {};
    if (kp.ok) {
      const extras = [
        `kit=ok`,
        `tts=${tts.ok ? "ok" : "warn"}`,
        `stt=${stt.ok ? "ok" : "skipped"}`,
      ].join(", ");
      add("workers", "Sprite workers", "PASS", extras);
    } else {
      add("workers", "Sprite workers", "FAIL", `kit Python check failed: ${kp.detail || "missing"}`, "Re-run `scripts/install-sprite.sh` to install Python dependencies.");
    }
  }

  // 4. Model Reply
  if (skipModel) {
    add("model", "Model reply", "SKIP", "Skipped via --skip-model");
  } else if (!spriteReachable || !spriteHealth?.checks?.ai) {
    add("model", "Model reply", "FAIL", "Could not test model (Sprite unreachable)");
  } else {
    const ai = spriteHealth.checks.ai;
    if (ai.ok && ai.ping_ok) {
      add("model", "Model reply", "PASS", `mode=${ai.mode} model=${ai.model} (${ai.ping_ms} ms) reply="${ai.ping_reply}"`);
    } else if (!hasAiLocal && ai.mode === "unconfigured") {
      add("model", "Model reply", "FAIL", "No AI endpoint configured", "Set AI_GATEWAY_CONNECTION (Fly Sprites AI Gateway) or OPENAI_API_KEY in snappy.env.");
    } else {
      add("model", "Model reply", "FAIL", `mode=${ai.mode} model=${ai.model}: ${ai.error || "no reply"}`, "Check your Fly Sprites OpenAI connector ID or OPENAI_API_KEY and AI_MODEL.");
    }
  }

  // 5. Slicer Present
  if (!spriteReachable || !spriteHealth?.checks?.slicer) {
    add("slicer", "Slicer present", "FAIL", "Could not check slicer (Sprite unreachable)");
  } else {
    const sl = spriteHealth.checks.slicer;
    if (sl.ok) {
      add("slicer", "Slicer present", "PASS", `bwrap + Snapmaker Orca + presets verified (${sl.orca_dir})`);
    } else {
      const missingParts = [!sl.bwrap && "bwrap", !sl.orca_bin && "snapmaker-orca", !sl.presets && "presets"].filter(Boolean);
      add("slicer", "Slicer present", "FAIL", `Missing: ${missingParts.join(", ")}`, "Run `scripts/install-sprite.sh` to install bwrap and Snapmaker Orca.");
    }
  }

  // 6, 7, 8. Printer Reachable, Filament Loaded, Camera
  if (!cfg.moonrakerUrl) {
    const hint = "No printer configured (simulator-only mode). Set PRINTER_MOONRAKER_URL or run `npx agent-snappy pair` to connect a Snapmaker U1.";
    add("printer", "Printer reachable", "SKIP", "PRINTER_MOONRAKER_URL not set", hint);
    add("filament", "Filament loaded", "SKIP", "No printer configured");
    add("camera", "Bed camera", "SKIP", "No printer configured");
  } else {
    let printerUp = false;
    try {
      const r = await fetchWithTimeout(cfg.moonrakerUrl + "/printer/info", 5000);
      if (r.ok) {
        const j = await r.json();
        const st = j?.result?.state || "unknown";
        printerUp = true;
        add("printer", "Printer reachable", "PASS", `${cfg.moonrakerUrl} (state=${st})`);
      } else {
        add("printer", "Printer reachable", "FAIL", `HTTP ${r.status} from ${cfg.moonrakerUrl}`, "Verify PRINTER_MOONRAKER_URL and that the U1 is powered on on your LAN.");
      }
    } catch (e) {
      add("printer", "Printer reachable", "FAIL", `Unreachable: ${e.message}`, "Verify PRINTER_MOONRAKER_URL and LAN connectivity to the Snapmaker U1.");
    }

    if (!printerUp) {
      add("filament", "Filament loaded", "SKIP", "Printer unreachable");
      add("camera", "Bed camera", "SKIP", "Printer unreachable");
    } else {
      // Filament check
      try {
        const objs = [
          "filament_motion_sensor e0_filament",
          "filament_motion_sensor e1_filament",
          "filament_motion_sensor e2_filament",
          "filament_motion_sensor e3_filament",
        ].map(encodeURIComponent).join("&");
        const r = await fetchWithTimeout(cfg.moonrakerUrl + "/printer/objects/query?" + objs, 5000);
        const j = await r.json();
        const st = j?.result?.status || {};
        const loaded = [];
        for (let i = 0; i < 4; i++) {
          if (st["filament_motion_sensor e" + i + "_filament"]?.filament_detected) loaded.push(i + 1);
        }
        if (loaded.length > 0) {
          add("filament", "Filament loaded", "PASS", `Loaded toolhead slots: ${loaded.join(", ")}`);
        } else {
          add("filament", "Filament loaded", "WARN", "No filament detected on slots 1-4", "Load filament into at least one U1 toolhead before starting a print.");
        }
      } catch (e) {
        add("filament", "Filament loaded", "WARN", `Could not query filament sensors: ${e.message}`);
      }

      // Camera check
      const camPaths = ["/webcam/?action=snapshot", ":8080/?action=snapshot", "/webcam/snapshot"];
      let camOk = false;
      for (const suffix of camPaths) {
        const camUrl = suffix.startsWith(":")
          ? cfg.moonrakerUrl.replace(/(:\d+)?$/, suffix)
          : cfg.moonrakerUrl + suffix;
        try {
          const r = await fetchWithTimeout(camUrl, 5000);
          if (r.ok) {
            const buf = Buffer.from(await r.arrayBuffer());
            if (buf.length > 500) {
              add("camera", "Bed camera", "PASS", `Snapshot received (${buf.length} bytes)`);
              camOk = true;
              break;
            }
          }
        } catch {}
      }
      if (!camOk) {
        add("camera", "Bed camera", "WARN", "Camera snapshot endpoint did not return an image", "Check that the U1 webcam stream is enabled on your LAN.");
      }
    }
  }

  const failed = results.filter((r) => r.status === "FAIL");
  const summary = {
    ok: failed.length === 0,
    passed: results.filter((r) => r.status === "PASS").length,
    warned: results.filter((r) => r.status === "WARN").length,
    skipped: results.filter((r) => r.status === "SKIP").length,
    failed: failed.length,
    checks: results,
  };

  if (jsonOut) {
    console.log(JSON.stringify(summary, null, 2));
  } else {
    console.log("Agent Snappy 95 — Workshop Doctor");
    console.log("=================================");
    for (const r of results) {
      const tag = r.status.padEnd(4);
      console.log(`[${tag}] ${r.label}: ${r.detail}`);
      if (r.hint) console.log(`       Hint: ${r.hint}`);
    }
    console.log("---------------------------------");
    console.log(
      summary.ok
        ? `ALL REQUIRED CHECKS PASSED (${summary.passed} pass, ${summary.warned} warn, ${summary.skipped} skip). At your service!`
        : `DOCTOR FOUND ${summary.failed} ISSUE(S) (${summary.passed} pass, ${summary.warned} warn, ${summary.skipped} skip).`
    );
  }
  process.exit(summary.ok ? 0 : 1);
}

main().catch((err) => {
  console.error("Doctor error:", err.message || err);
  process.exit(1);
});
