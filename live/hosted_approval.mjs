/**
 * Server-side explicit approval-before-print ledger for Hosted Snappy.
 *
 * Guarantees that an LLM tool call (source="natural") can NEVER dispatch
 * directly to a physical printer. Instead, a turn creates a short-lived,
 * single-use, hash-bound pending approval token that the user must explicitly
 * confirm via POST /api/print/approve (or reject via POST /api/print/reject).
 */
import crypto from "node:crypto";

const SHA256_RE = /^[0-9a-f]{64}$/;
const CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

function makeApprovalCode(len = 6) {
  const bytes = crypto.randomBytes(len);
  let out = "";
  for (let i = 0; i < len; i++) {
    out += CODE_ALPHABET[bytes[i] % CODE_ALPHABET.length];
  }
  return out;
}

export class PrintApprovalLedger {
  constructor({ defaultTtlMs = 5 * 60 * 1000, now = () => Date.now() } = {}) {
    this.defaultTtlMs = defaultTtlMs;
    this.now = now;
    this._entries = new Map();
  }

  createPending({
    tenantId = "default",
    sessionId,
    revision,
    gcodeSha256,
    plate = 1,
    plateLabel = "",
    estimatedTime = null,
    totalFilamentG = null,
    toolheadsUsed = [1],
    slice = null,
    ttlMs = this.defaultTtlMs,
  }) {
    if (!sessionId || typeof sessionId !== "string") {
      throw new Error("sessionId is required to create a pending print approval");
    }
    if (!revision || typeof revision !== "string") {
      throw new Error("revision is required to create a pending print approval");
    }
    if (!gcodeSha256 || !SHA256_RE.test(String(gcodeSha256))) {
      throw new Error("Valid 64-char hex gcodeSha256 is required");
    }

    const createdAt = this.now();
    const expiresAt = createdAt + Math.max(1000, Number(ttlMs) || this.defaultTtlMs);
    const approvalToken = crypto.randomBytes(32).toString("hex");
    const approvalCode = makeApprovalCode(6);

    const record = {
      approval_token: approvalToken,
      approval_code: approvalCode,
      tenant_id: String(tenantId || "default"),
      session_id: String(sessionId),
      revision: String(revision),
      gcode_sha256: String(gcodeSha256),
      plate: Number(plate) || 1,
      plate_label: plateLabel || "",
      estimated_time: estimatedTime ?? null,
      total_filament_g: totalFilamentG ?? null,
      toolheads_used: Array.isArray(toolheadsUsed) && toolheadsUsed.length ? toolheadsUsed : [1],
      slice: slice || null,
      status: "pending",
      created_at: createdAt,
      expires_at: expiresAt,
      consumed_at: null,
      rejected_at: null,
    };

    this._entries.set(approvalToken, record);
    return this._publicView(record);
  }

  consume({ approvalToken, tenantId = "default", sessionId, revision, gcodeSha256, approvalCode }) {
    const token = String(approvalToken || "").trim();
    if (!token) {
      return { ok: false, status: "approval-required", reason: "Explicit print approval_token is required before dispatching to a printer." };
    }
    const rec = this._entries.get(token);
    if (!rec) {
      return { ok: false, status: "approval-not-found", reason: "Pending print approval token was not found." };
    }
    if (rec.status === "consumed") {
      return { ok: false, status: "approval-replayed", reason: "This print approval has already been used." };
    }
    if (rec.status === "rejected") {
      return { ok: false, status: "approval-rejected", reason: "This print approval was declined and cannot be dispatched." };
    }
    if (this.now() > rec.expires_at) {
      rec.status = "expired";
      return { ok: false, status: "approval-expired", reason: "This print approval expired. Please request a fresh print confirmation." };
    }
    if (rec.tenant_id !== String(tenantId || "default")) {
      return { ok: false, status: "approval-mismatch", reason: "Print approval does not belong to this tenant." };
    }
    if (sessionId && rec.session_id !== String(sessionId)) {
      return { ok: false, status: "approval-mismatch", reason: "Print approval does not match this session." };
    }
    if (revision && rec.revision !== String(revision)) {
      return { ok: false, status: "approval-mismatch", reason: "Print approval does not match the requested revision." };
    }
    if (gcodeSha256 && rec.gcode_sha256 !== String(gcodeSha256)) {
      return { ok: false, status: "approval-mismatch", reason: "Sliced G-code digest changed since approval was requested." };
    }
    if (approvalCode !== undefined && approvalCode !== null && String(approvalCode).trim() !== "") {
      const given = String(approvalCode).toUpperCase().replace(/[^A-Z0-9]/g, "");
      if (given !== rec.approval_code) {
        return { ok: false, status: "approval-code-mismatch", reason: "The confirmation code does not match this print approval." };
      }
    }

    rec.status = "consumed";
    rec.consumed_at = this.now();
    return { ok: true, status: "approval-consumed", approval: { ...rec } };
  }

  reject({ approvalToken, tenantId = "default", sessionId }) {
    const token = String(approvalToken || "").trim();
    const rec = this._entries.get(token);
    if (!rec) {
      return { ok: false, status: "approval-not-found", reason: "Pending print approval token was not found." };
    }
    if (rec.tenant_id !== String(tenantId || "default")) {
      return { ok: false, status: "approval-mismatch", reason: "Print approval does not belong to this tenant." };
    }
    if (sessionId && rec.session_id !== String(sessionId)) {
      return { ok: false, status: "approval-mismatch", reason: "Print approval does not match this session." };
    }
    if (rec.status !== "pending") {
      return { ok: false, status: "approval-not-pending", reason: "Print approval is already " + rec.status + "." };
    }
    rec.status = "rejected";
    rec.rejected_at = this.now();
    return { ok: true, status: "approval-rejected", approval_token: token };
  }

  listPending({ tenantId = "default", sessionId = "" } = {}) {
    const now = this.now();
    const out = [];
    for (const rec of this._entries.values()) {
      if (rec.status !== "pending") continue;
      if (now > rec.expires_at) {
        rec.status = "expired";
        continue;
      }
      if (rec.tenant_id !== String(tenantId || "default")) continue;
      if (sessionId && rec.session_id !== String(sessionId)) continue;
      out.push(this._publicView(rec));
    }
    return out;
  }

  pruneExpired() {
    const now = this.now();
    let pruned = 0;
    for (const [k, rec] of this._entries.entries()) {
      if (now > rec.expires_at && rec.status !== "consumed") {
        this._entries.delete(k);
        pruned++;
      }
    }
    return pruned;
  }

  _publicView(rec) {
    return {
      approval_token: rec.approval_token,
      approval_code: rec.approval_code,
      tenant_id: rec.tenant_id,
      session_id: rec.session_id,
      revision: rec.revision,
      gcode_sha256: rec.gcode_sha256,
      plate: rec.plate,
      plate_label: rec.plate_label,
      estimated_time: rec.estimated_time,
      total_filament_g: rec.total_filament_g,
      toolheads_used: rec.toolheads_used,
      status: rec.status,
      created_at: rec.created_at,
      expires_at: rec.expires_at,
    };
  }
}
