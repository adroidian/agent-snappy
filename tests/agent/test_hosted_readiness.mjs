import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { PrintApprovalLedger } from "../../live/hosted_approval.mjs";
import {
  DEFAULT_HOSTED_LIMITS,
  hashBearerToken,
  validateTenantsConfig,
  loadTenantsRegistry,
  authenticateTenant,
} from "../../live/tenants.mjs";

const VALID_SHA = "a".repeat(64);
const OTHER_SHA = "b".repeat(64);

test("PrintApprovalLedger creates, consumes once, and blocks replay", () => {
  let clock = 1_000_000;
  const ledger = new PrintApprovalLedger({ defaultTtlMs: 60_000, now: () => clock });

  const pending = ledger.createPending({
    tenantId: "alice",
    sessionId: "sess-1",
    revision: "rev-001",
    gcodeSha256: VALID_SHA,
    plate: 1,
    plateLabel: "Plate 1",
    estimatedTime: "14m",
    totalFilamentG: 12.4,
  });

  assert.equal(pending.status, "pending");
  assert.equal(pending.approval_code.length, 6);
  assert.equal(ledger.listPending({ tenantId: "alice", sessionId: "sess-1" }).length, 1);

  // Wrong tenant, session, revision, or gcode digest must be rejected without consuming
  assert.equal(ledger.consume({ approvalToken: pending.approval_token, tenantId: "bob", sessionId: "sess-1", revision: "rev-001", gcodeSha256: VALID_SHA }).ok, false);
  assert.equal(ledger.consume({ approvalToken: pending.approval_token, tenantId: "alice", sessionId: "sess-2", revision: "rev-001", gcodeSha256: VALID_SHA }).ok, false);
  assert.equal(ledger.consume({ approvalToken: pending.approval_token, tenantId: "alice", sessionId: "sess-1", revision: "rev-002", gcodeSha256: VALID_SHA }).ok, false);
  assert.equal(ledger.consume({ approvalToken: pending.approval_token, tenantId: "alice", sessionId: "sess-1", revision: "rev-001", gcodeSha256: OTHER_SHA }).ok, false);

  // Exact match consumes atomically
  const ok = ledger.consume({
    approvalToken: pending.approval_token,
    tenantId: "alice",
    sessionId: "sess-1",
    revision: "rev-001",
    gcodeSha256: VALID_SHA,
  });
  assert.equal(ok.ok, true);
  assert.equal(ok.approval.gcode_sha256, VALID_SHA);

  // Replay is rejected
  const replay = ledger.consume({
    approvalToken: pending.approval_token,
    tenantId: "alice",
    sessionId: "sess-1",
    revision: "rev-001",
    gcodeSha256: VALID_SHA,
  });
  assert.equal(replay.ok, false);
  assert.equal(replay.status, "approval-replayed");
});

test("PrintApprovalLedger blocks expired and rejected approvals", () => {
  let clock = 2_000_000;
  const ledger = new PrintApprovalLedger({ defaultTtlMs: 5_000, now: () => clock });

  const p1 = ledger.createPending({ tenantId: "alice", sessionId: "s1", revision: "r1", gcodeSha256: VALID_SHA });
  clock += 6_000;
  const exp = ledger.consume({ approvalToken: p1.approval_token, tenantId: "alice", sessionId: "s1", revision: "r1", gcodeSha256: VALID_SHA });
  assert.equal(exp.ok, false);
  assert.equal(exp.status, "approval-expired");

  const p2 = ledger.createPending({ tenantId: "alice", sessionId: "s1", revision: "r2", gcodeSha256: VALID_SHA });
  const rej = ledger.reject({ approvalToken: p2.approval_token, tenantId: "alice", sessionId: "s1" });
  assert.equal(rej.ok, true);
  const afterRej = ledger.consume({ approvalToken: p2.approval_token, tenantId: "alice", sessionId: "s1", revision: "r2", gcodeSha256: VALID_SHA });
  assert.equal(afterRej.ok, false);
  assert.equal(afterRej.status, "approval-rejected");
});

test("Tenants registry validates schema, rejects plaintext tokens, and authenticates active tenants", () => {
  const aliceSecret = "snappy_live_alice_test_secret_123";
  const bobSecret = "snappy_live_bob_test_secret_456";

  // Reject plaintext auth_token field
  assert.throws(() => validateTenantsConfig({
    tenants: [{ tenant_id: "bad", auth_token: "plaintext", auth_token_sha256: hashBearerToken("x") }],
  }), /never a plaintext/);

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "snappy-tenants-"));
  const file = path.join(tmpDir, "tenants.json");
  fs.writeFileSync(file, JSON.stringify({
    version: 1,
    defaults: { sprite_org: "aaron-kasten" },
    tenants: [
      {
        tenant_id: "alice",
        display_name: "Alice",
        plan: "hosted_monthly",
        status: "active",
        sprite_name: "snappy-alice",
        auth_token_sha256: hashBearerToken(aliceSecret),
        print_target: "simulator",
      },
      {
        tenant_id: "bob",
        display_name: "Bob",
        plan: "hosted_monthly",
        status: "suspended",
        sprite_name: "snappy-bob",
        auth_token_sha256: hashBearerToken(bobSecret),
      },
    ],
  }));

  const reg = loadTenantsRegistry(file);
  assert.equal(reg.byId.get("alice").limits.monthly_usd, DEFAULT_HOSTED_LIMITS.monthly_usd);
  assert.equal(reg.byId.get("alice").require_explicit_print_approval, true);

  // Missing token -> 401
  assert.equal(authenticateTenant({ headers: {} }, reg).httpStatus, 401);
  // Wrong token -> 401
  assert.equal(authenticateTenant({ headers: { authorization: "Bearer wrong" } }, reg).httpStatus, 401);
  // Active tenant -> 200
  const ok = authenticateTenant({ headers: { authorization: "Bearer " + aliceSecret } }, reg);
  assert.equal(ok.ok, true);
  assert.equal(ok.tenant.tenant_id, "alice");
  assert.equal(ok.tenant.sprite_name, "snappy-alice");
  // Suspended tenant -> 403
  const susp = authenticateTenant({ headers: { "x-snappy-tenant-token": bobSecret } }, reg);
  assert.equal(susp.ok, false);
  assert.equal(susp.httpStatus, 403);

  fs.rmSync(tmpDir, { recursive: true, force: true });
});
