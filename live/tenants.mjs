/**
 * Multi-tenant configuration skeleton & bearer-token authentication for Hosted Snappy.
 *
 * Tenants are stored in a private JSON registry (SNAPPY_TENANTS_FILE, mode 0600).
 * Plaintext bearer tokens are NEVER stored in the config file — only SHA-256 hex digests.
 * Each tenant maps to an isolated Sprite (1 Sprite per paying user recommended)
 * with explicit per-tenant usage caps and print-approval enforcement.
 */
import crypto from "node:crypto";
import fs from "node:fs";

export const DEFAULT_HOSTED_LIMITS = Object.freeze({
  monthly_usd: 4.0,
  daily_usd: 1.0,
  monthly_tokens: null,
  daily_turns: 60,
  warn_ratio: 0.8,
});

const TENANT_ID_RE = /^[a-z0-9][a-z0-9_-]{1,63}$/;
const SHA256_HEX_RE = /^[0-9a-f]{64}$/;
const CLERK_USER_ID_RE = /^user_[A-Za-z0-9]{1,64}$/;
const VALID_STATUSES = new Set(["active", "suspended", "canceled"]);
const VALID_PLANS = new Set(["waitlist", "hosted_monthly", "self_hosted"]);
const VALID_TARGETS = new Set(["simulator", "u1_bridge", "u1_local"]);

export function hashBearerToken(token) {
  return crypto.createHash("sha256").update(String(token || ""), "utf8").digest("hex");
}

function timingSafeHexEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  try {
    return crypto.timingSafeEqual(Buffer.from(a, "hex"), Buffer.from(b, "hex"));
  } catch {
    return false;
  }
}

function normalizeLimits(raw, defaults) {
  const merged = { ...DEFAULT_HOSTED_LIMITS, ...(defaults || {}), ...(raw || {}) };
  for (const key of ["monthly_usd", "daily_usd", "warn_ratio"]) {
    if (merged[key] !== null && merged[key] !== undefined) {
      const n = Number(merged[key]);
      if (!Number.isFinite(n) || n <= 0) {
        throw new Error(`Invalid tenant limit "${key}": must be a positive number or null`);
      }
      merged[key] = n;
    } else {
      merged[key] = null;
    }
  }
  for (const key of ["monthly_tokens", "daily_turns"]) {
    if (merged[key] !== null && merged[key] !== undefined) {
      const n = Number(merged[key]);
      if (!Number.isInteger(n) || n <= 0) {
        throw new Error(`Invalid tenant limit "${key}": must be a positive integer or null`);
      }
      merged[key] = n;
    } else {
      merged[key] = null;
    }
  }
  return merged;
}

export function validateTenantsConfig(raw) {
  if (!raw || typeof raw !== "object") {
    throw new Error("Tenants config must be a JSON object");
  }
  if (!Array.isArray(raw.tenants)) {
    throw new Error('Tenants config must include a "tenants" array');
  }

  const defaults = raw.defaults && typeof raw.defaults === "object" ? raw.defaults : {};
  const seen = new Set();
  const seenClerk = new Set();
  const tenants = [];

  for (const entry of raw.tenants) {
    if (!entry || typeof entry !== "object") {
      throw new Error("Each tenant entry must be an object");
    }
    const id = String(entry.tenant_id || "").trim();
    if (!TENANT_ID_RE.test(id)) {
      throw new Error(`Invalid tenant_id "${id}" (use 2-64 lowercase letters, digits, _ or -)`);
    }
    if (seen.has(id)) {
      throw new Error(`Duplicate tenant_id "${id}"`);
    }
    seen.add(id);

    if ("auth_token" in entry || "bearer_token" in entry) {
      throw new Error(`Tenant "${id}" must store auth_token_sha256, never a plaintext bearer token`);
    }
    const hash = String(entry.auth_token_sha256 || "").trim().toLowerCase();
    const clerkUserId = String(entry.clerk_user_id || "").trim();
    if (clerkUserId && !CLERK_USER_ID_RE.test(clerkUserId)) {
      throw new Error(`Tenant "${id}" has an invalid clerk_user_id`);
    }
    if (clerkUserId && seenClerk.has(clerkUserId)) {
      throw new Error(`Duplicate clerk_user_id on tenant "${id}"`);
    }
    if (clerkUserId) seenClerk.add(clerkUserId);
    if (!hash && !clerkUserId) {
      throw new Error(`Tenant "${id}" requires auth_token_sha256 or clerk_user_id`);
    }
    if (hash && !SHA256_HEX_RE.test(hash)) {
      throw new Error(`Tenant "${id}" requires a valid 64-char hex auth_token_sha256`);
    }

    const status = String(entry.status || "active").trim().toLowerCase();
    if (!VALID_STATUSES.has(status)) {
      throw new Error(`Tenant "${id}" has invalid status "${status}"`);
    }

    const plan = String(entry.plan || "hosted_monthly").trim().toLowerCase();
    if (!VALID_PLANS.has(plan)) {
      throw new Error(`Tenant "${id}" has invalid plan "${plan}"`);
    }

    const printTarget = String(entry.print_target || defaults.print_target || "simulator").trim();
    if (!VALID_TARGETS.has(printTarget)) {
      throw new Error(`Tenant "${id}" has invalid print_target "${printTarget}"`);
    }

    tenants.push({
      tenant_id: id,
      display_name: String(entry.display_name || id).trim(),
      plan,
      status,
      sprite_org: String(entry.sprite_org || defaults.sprite_org || "").trim(),
      sprite_name: String(entry.sprite_name || "").trim(),
      sprite_url: String(entry.sprite_url || "").trim(),
      auth_token_sha256: hash,
      clerk_user_id: clerkUserId,
      print_target: printTarget,
      moonraker_url: String(entry.moonraker_url || "").trim(),
      require_explicit_print_approval:
        entry.require_explicit_print_approval !== undefined
          ? Boolean(entry.require_explicit_print_approval)
          : true,
      limits: normalizeLimits(entry.limits, defaults.limits),
    });
  }

  return {
    version: Number(raw.version || 1),
    defaults,
    tenants,
    byId: new Map(tenants.map((t) => [t.tenant_id, t])),
  };
}

export function loadTenantsRegistry(filePath) {
  const raw = JSON.parse(fs.readFileSync(filePath, "utf8"));
  return validateTenantsConfig(raw);
}

export function extractBearerToken(req) {
  const headers = req?.headers || {};
  const auth = String(headers.authorization || headers.Authorization || "").trim();
  if (auth.toLowerCase().startsWith("bearer ")) {
    return auth.slice(7).trim();
  }
  const alt = String(headers["x-snappy-tenant-token"] || "").trim();
  return alt || "";
}

export function authenticateTenant(req, registry) {
  if (!registry || !Array.isArray(registry.tenants)) {
    return { ok: false, httpStatus: 503, error: "Tenant registry is not configured." };
  }
  const token = extractBearerToken(req);
  if (!token) {
    return { ok: false, httpStatus: 401, error: "Authentication required (Bearer token missing)." };
  }
  const digest = hashBearerToken(token);
  let matched = null;
  for (const tenant of registry.tenants) {
    if (tenant.auth_token_sha256 && timingSafeHexEqual(digest, tenant.auth_token_sha256)) {
      matched = tenant;
    }
  }
  if (!matched) {
    return { ok: false, httpStatus: 401, error: "Invalid tenant credentials." };
  }
  if (matched.status !== "active") {
    return {
      ok: false,
      httpStatus: 403,
      error: `Tenant account "${matched.tenant_id}" is ${matched.status}.`,
      tenant_id: matched.tenant_id,
      status: matched.status,
    };
  }
  return { ok: true, httpStatus: 200, tenant: matched };
}

export function tenantForClerkUser(registry, clerkUserId) {
  if (!registry || !Array.isArray(registry.tenants)) {
    return { ok: false, httpStatus: 503, error: "Tenant registry is not configured." };
  }
  const id = String(clerkUserId || "").trim();
  const matched = id ? registry.tenants.find((x) => x.clerk_user_id && x.clerk_user_id === id) : null;
  if (!matched) {
    return { ok: false, httpStatus: 403, error: "This account is not linked to a Hosted Snappy tenant yet.", status: "no-tenant" };
  }
  if (matched.status !== "active") {
    return {
      ok: false,
      httpStatus: 403,
      error: `Tenant account "${matched.tenant_id}" is ${matched.status}.`,
      tenant_id: matched.tenant_id,
      status: matched.status,
    };
  }
  return { ok: true, httpStatus: 200, tenant: matched, auth_method: "clerk" };
}
