#!/usr/bin/env node
import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");

const cmd = process.argv[2] || "help";
const rest = process.argv.slice(3);

function run(bin, args) {
  const child = spawn(bin, args, { stdio: "inherit", env: process.env });
  child.on("exit", (code, sig) => {
    if (sig) process.exit(1);
    process.exit(code ?? 0);
  });
}

if (cmd === "init" || cmd === "install-sprite") {
  run("bash", [path.join(ROOT, "scripts", "install-sprite.sh"), ...rest]);
} else if (cmd === "pair") {
  run(process.execPath, [path.join(ROOT, "live", "pair.mjs"), ...rest]);
} else if (cmd === "doctor") {
  run(process.execPath, [path.join(ROOT, "live", "doctor.mjs"), ...rest]);
} else if (cmd === "pair-hosted") {
  run(process.execPath, [path.join(ROOT, "live", "hosted_pair_client.mjs"), ...rest]);
} else if (cmd === "usage") {
  run("python3", [path.join(ROOT, "live", "sprite", "usage_log.py"), ...rest]);
} else if (cmd === "start" || cmd === "bridge") {
  run(process.execPath, [path.join(ROOT, "live", "server.mjs"), ...rest]);
} else {
  console.log([
    "Agent Snappy 95 — Portable Workshop CLI",
    "",
    "Usage:",
    "  npx agent-snappy init [flags]    Create/provision a Fly.io Sprite with Snappy workers",
    "  npx agent-snappy pair [flags]    Pair this local bridge with your Sprite (device-code flow)",
    "  npx agent-snappy doctor [flags]  Verify config, Sprite, model, slicer, printer, filament & camera",
    "  npx agent-snappy start [flags]   Start the local workshop bridge on http://127.0.0.1:8463",
    "  python3 live/sprite/usage_log.py [--json]            (on the Sprite) Sum private model usage by day and month",
    "",
    "Common flags:",
    "  --config <path>   Path to snappy.env (default: ./snappy.env)",
    "  --help            Show subcommand help",
  ].join("\n"));
  process.exit(cmd === "help" || cmd === "--help" || cmd === "-h" ? 0 : 1);
}
