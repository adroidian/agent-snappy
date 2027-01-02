/**
 * Hosted pairing: link a user's home printer bridge to their Hosted Snappy tenant
 * without the user's own Fly credentials. The hosted server owns the Sprite.
 *
 * 1. Signed-in user (Clerk session or tenant bearer) calls POST /api/hosted/pair/start
 *    and sees an 8-character code (10-minute TTL, single use).
 * 2. The bridge on the user's computer calls POST /api/hosted/pair/claim with the code
 *    and receives a bridge secret once. Only its SHA-256 is stored server-side.
 * 3. The user (or the page) polls POST /api/hosted/pair/status.
 *
 * Pairing records live in memory on the hosted server; bridge credentials are kept
 * as SHA-256 hashes in the tenant registry file only if persistBridge is configured.
 */
import crypto from "node:crypto";

const ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

export function makePairCode() {
  const bytes = crypto.randomBytes(8);
  let s = "";
  for (let i = 0; i < 8; i++) s += ALPHABET[bytes[i] % ALPHABET.length];
  return s.slice(0, 4) + "-" + s.slice(4);
}

export function normalizePairCode(raw) {
  const s = String(raw || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  return s.length === 8 ? s.slice(0, 4) + "-" + s.slice(4) : "";
}

const sha256 = (v) => crypto.createHash("sha256").update(String(v), "utf8").digest("hex");

export class HostedPairing {
  constructor({ ttlMs = 10 * 60_000, now = () => Date.now(), onPaired = null } = {}) {
    this.ttlMs = ttlMs;
    this.now = now;
    this.onPaired = onPaired;
    this.byCode = new Map();
    this.bridges = new Map(); // tenant_id -> { bridge_secret_sha256, paired_at, bridge_name }
  }

  start(tenantId) {
    const tenant = String(tenantId || "");
    if (!tenant) throw new Error("tenantId required");
    for (const [code, rec] of this.byCode) {
      if (rec.tenant_id === tenant && rec.status === "pending") this.byCode.delete(code);
    }
    let code = makePairCode();
    while (this.byCode.has(code)) code = makePairCode();
    const created = this.now();
    const rec = { code, tenant_id: tenant, status: "pending", created_at: created, expires_at: created + this.ttlMs, attempts: 0 };
    this.byCode.set(code, rec);
    return { code, expires_at: rec.expires_at, expires_in_s: Math.round(this.ttlMs / 1000), tenant_id: tenant };
  }

  claim({ code, bridgeName = "" }) {
    const norm = normalizePairCode(code);
    const rec = norm ? this.byCode.get(norm) : null;
    if (!rec) return { ok: false, status: "invalid_code", httpStatus: 400, error: "Pairing code not found. Check the code and try again." };
    if (rec.status !== "pending") return { ok: false, status: "already_used", httpStatus: 410, error: "This pairing code was already used." };
    if (this.now() > rec.expires_at) {
      rec.status = "expired";
      return { ok: false, status: "expired", httpStatus: 410, error: "This pairing code expired. Ask for a new one." };
    }
    rec.status = "paired";
    rec.paired_at = this.now();
    const secret = crypto.randomBytes(32).toString("base64url");
    const bridge = {
      tenant_id: rec.tenant_id,
      bridge_secret_sha256: sha256(secret),
      paired_at: rec.paired_at,
      bridge_name: String(bridgeName || "").slice(0, 64),
    };
    this.bridges.set(rec.tenant_id, bridge);
    if (this.onPaired) {
      try { this.onPaired(bridge); } catch {}
    }
    return { ok: true, status: "paired", httpStatus: 200, tenant_id: rec.tenant_id, bridge_secret: secret };
  }

  status(tenantId) {
    const tenant = String(tenantId || "");
    const bridge = this.bridges.get(tenant);
    let pending = null;
    for (const rec of this.byCode.values()) {
      if (rec.tenant_id === tenant && rec.status === "pending" && this.now() <= rec.expires_at) pending = { code: rec.code, expires_at: rec.expires_at };
    }
    return { ok: true, tenant_id: tenant, paired: Boolean(bridge), paired_at: bridge ? bridge.paired_at : null, bridge_name: bridge ? bridge.bridge_name : "", pending };
  }

  verifyBridgeSecret(tenantId, secret) {
    const bridge = this.bridges.get(String(tenantId || ""));
    if (!bridge || !secret) return false;
    const a = Buffer.from(sha256(secret), "hex");
    const b = Buffer.from(bridge.bridge_secret_sha256, "hex");
    return crypto.timingSafeEqual(a, b);
  }
}
