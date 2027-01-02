#!/usr/bin/env node
/**
 * Plan (and only with explicit flags, perform) one Fly Sprite per Hosted Snappy tenant.
 *
 * Dry-run by default: prints the plan and changes nothing.
 *   node scripts/provision-tenant.mjs --tenant alice --registry /path/tenants.json [--org aaron-kasten]
 *
 * Apply requires BOTH --apply and --confirm-create-sprites, plus --registry.
 * It creates the Sprite with the sprite CLI (SPRITE_TOKEN_FILE), runs scripts/install-sprite.sh,
 * and adds/updates the tenant in the registry. It never prints tokens.
 *
 * Delete a tenant's data (dry-run by default):
 *   node scripts/provision-tenant.mjs --delete --tenant alice --registry /path/tenants.json [--data-root DIR]
 *   add --apply to remove the tenant from the registry and delete <data-root>/<tenant>/.
 *   Sprite destruction is never done here; it is listed as a manual step.
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { validateTenantsConfig, hashBearerToken, DEFAULT_HOSTED_LIMITS } from "../live/tenants.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const TENANT_RE = /^[a-z0-9][a-z0-9_-]{1,63}$/;

export function parseArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const k = a.slice(2);
      const next = argv[i + 1];
      if (next !== undefined && !next.startsWith("--")) { out[k] = next; i++; }
      else out[k] = true;
    } else out._.push(a);
  }
  return out;
}

export function spriteNameFor(tenantId) {
  return "snappy-user-" + tenantId;
}

function readRegistry(file) {
  if (!file || !fs.existsSync(file)) return { version: 1, defaults: {}, tenants: [] };
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

function writeRegistry(file, raw) {
  const tmp = file + "." + process.pid + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(raw, null, 2) + "\n", { mode: 0o600 });
  fs.renameSync(tmp, file);
  try { fs.chmodSync(file, 0o600); } catch {}
}

export function planProvision({ tenant, org, registry, clerkUserId }) {
  if (!TENANT_RE.test(tenant || "")) throw new Error("--tenant must be 2-64 lowercase letters, digits, _ or -");
  const raw = readRegistry(registry);
  const existing = (raw.tenants || []).find((t) => t.tenant_id === tenant) || null;
  const sprite = spriteNameFor(tenant);
  return {
    action: "provision",
    tenant_id: tenant,
    sprite_org: org || (raw.defaults && raw.defaults.sprite_org) || "",
    sprite_name: sprite,
    already_in_registry: Boolean(existing),
    clerk_user_id: clerkUserId || (existing && existing.clerk_user_id) || "",
    limits: { ...DEFAULT_HOSTED_LIMITS },
    steps: [
      "sprite create -o <org> " + sprite + "   (creates a billable Fly Sprite)",
      "bash scripts/install-sprite.sh --org <org> --sprite " + sprite + " --token-file <0600 token file>",
      "add tenant " + tenant + " to the registry with sprite_name " + sprite + ", status active, explicit print approval on",
    ],
  };
}

export function applyProvision(plan, { registry, tokenFile, clerkUserId, runner = spawnSync }) {
  if (!registry) throw new Error("--registry is required with --apply");
  if (!plan.sprite_org) throw new Error("Sprite org is required (--org or registry defaults.sprite_org)");
  if (!tokenFile || !fs.existsSync(tokenFile)) throw new Error("--token-file must point to an existing 0600 Sprite token file");
  const env = { ...process.env, SPRITE_TOKEN: fs.readFileSync(tokenFile, "utf8").trim() };
  const created = runner("sprite", ["create", "-o", plan.sprite_org, plan.sprite_name], { env, stdio: "inherit" });
  if (created.status !== 0) throw new Error("sprite create failed");
  const installed = runner("bash", [path.join(HERE, "install-sprite.sh"), "--org", plan.sprite_org, "--sprite", plan.sprite_name, "--token-file", tokenFile], { env, stdio: "inherit" });
  if (installed.status !== 0) throw new Error("install-sprite.sh failed");
  const raw = readRegistry(registry);
  raw.tenants = raw.tenants || [];
  const bearer = crypto.randomBytes(32).toString("base64url");
  const entry = {
    tenant_id: plan.tenant_id,
    display_name: plan.tenant_id,
    plan: "hosted_monthly",
    status: "active",
    sprite_org: plan.sprite_org,
    sprite_name: plan.sprite_name,
    auth_token_sha256: hashBearerToken(bearer),
    print_target: "simulator",
    require_explicit_print_approval: true,
    limits: { ...DEFAULT_HOSTED_LIMITS },
  };
  if (clerkUserId) entry.clerk_user_id = clerkUserId;
  const idx = raw.tenants.findIndex((t) => t.tenant_id === plan.tenant_id);
  if (idx >= 0) raw.tenants[idx] = { ...raw.tenants[idx], ...entry, auth_token_sha256: raw.tenants[idx].auth_token_sha256 || entry.auth_token_sha256 };
  else raw.tenants.push(entry);
  validateTenantsConfig(raw);
  writeRegistry(registry, raw);
  return { ok: true, tenant_id: plan.tenant_id, sprite_name: plan.sprite_name, bearer_token_written: false };
}

export function planDelete({ tenant, registry, dataRoot }) {
  if (!TENANT_RE.test(tenant || "")) throw new Error("--tenant must be 2-64 lowercase letters, digits, _ or -");
  const raw = readRegistry(registry);
  const entry = (raw.tenants || []).find((t) => t.tenant_id === tenant) || null;
  const dataDir = dataRoot ? path.join(path.resolve(dataRoot), tenant) : "";
  return {
    action: "delete",
    tenant_id: tenant,
    in_registry: Boolean(entry),
    sprite: entry ? (entry.sprite_org || "") + "/" + (entry.sprite_name || "") : "",
    data_dir: dataDir,
    data_dir_exists: Boolean(dataDir && fs.existsSync(dataDir)),
    steps: [
      "remove tenant " + tenant + " from the registry",
      dataDir ? "delete data directory " + dataDir : "no --data-root given; no local data directory will be deleted",
      "manual: destroy the tenant's Sprite after the grace period (not done by this tool)",
    ],
  };
}

export function applyDelete(plan, { registry, dataRoot }) {
  if (!registry) throw new Error("--registry is required with --apply");
  const raw = readRegistry(registry);
  const before = (raw.tenants || []).length;
  raw.tenants = (raw.tenants || []).filter((t) => t.tenant_id !== plan.tenant_id);
  if (fs.existsSync(registry)) writeRegistry(registry, raw);
  let deletedDir = false;
  if (dataRoot) {
    const root = path.resolve(dataRoot);
    const dir = path.resolve(root, plan.tenant_id);
    if (path.dirname(dir) !== root) throw new Error("Refusing to delete outside the data root");
    if (fs.existsSync(dir)) { fs.rmSync(dir, { recursive: true, force: true }); deletedDir = true; }
  }
  return { ok: true, tenant_id: plan.tenant_id, removed_from_registry: before !== raw.tenants.length, deleted_data_dir: deletedDir };
}

async function main() {
  const a = parseArgs(process.argv.slice(2));
  if (a.help || !a.tenant) {
    console.log("Usage: node scripts/provision-tenant.mjs [--delete] --tenant <id> --registry <file> [--org <org>] [--clerk-user user_...] [--data-root <dir>] [--apply [--confirm-create-sprites]]");
    process.exit(a.help ? 0 : 1);
  }
  const tenant = String(a.tenant);
  const registry = typeof a.registry === "string" ? path.resolve(a.registry) : "";
  if (a.delete) {
    const plan = planDelete({ tenant, registry, dataRoot: typeof a["data-root"] === "string" ? a["data-root"] : "" });
    if (!a.apply) return console.log(JSON.stringify({ dry_run: true, ...plan }, null, 2));
    return console.log(JSON.stringify({ dry_run: false, ...applyDelete(plan, { registry, dataRoot: typeof a["data-root"] === "string" ? a["data-root"] : "" }) }, null, 2));
  }
  const plan = planProvision({ tenant, org: typeof a.org === "string" ? a.org : "", registry, clerkUserId: typeof a["clerk-user"] === "string" ? a["clerk-user"] : "" });
  if (!a.apply) return console.log(JSON.stringify({ dry_run: true, ...plan }, null, 2));
  if (!a["confirm-create-sprites"]) {
    console.error("--apply also needs --confirm-create-sprites, because it creates a billable Fly Sprite. Nothing was changed.");
    process.exit(2);
  }
  const res = applyProvision(plan, { registry, tokenFile: typeof a["token-file"] === "string" ? a["token-file"] : "", clerkUserId: typeof a["clerk-user"] === "string" ? a["clerk-user"] : "" });
  console.log(JSON.stringify({ dry_run: false, ...res }, null, 2));
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((e) => { console.error(e instanceof Error ? e.message : String(e)); process.exit(1); });
}
