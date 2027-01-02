import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { FixedWindowLimiter, TurnLock, rateLimitConfig, clientIp } from "../../live/rate_limit.mjs";
import { alertWebhookConfig, sendAlert, formatAlertPayload, spendAlertText } from "../../live/alert_webhook.mjs";
import { HostedPairing, normalizePairCode } from "../../live/hosted_pair.mjs";
import { PrintApprovalLedger } from "../../live/hosted_approval.mjs";
import { planProvision, planDelete, applyDelete } from "../../scripts/provision-tenant.mjs";
import { claimHostedPairing } from "../../live/hosted_pair_client.mjs";

test("Rate limits: per-key fixed window, retry-after, and window reset", () => {
  let t = 0;
  const lim = new FixedWindowLimiter({ windowMs: 60_000, now: () => t });
  assert.equal(lim.hit("ip:a", 2).allowed, true);
  assert.equal(lim.hit("ip:a", 2).allowed, true);
  const blocked = lim.hit("ip:a", 2);
  assert.equal(blocked.allowed, false);
  assert.ok(blocked.retryAfterS > 0);
  assert.equal(lim.hit("ip:b", 2).allowed, true);
  t = 60_001;
  assert.equal(lim.hit("ip:a", 2).allowed, true);
  assert.equal(rateLimitConfig({}, false).enabled, false);
  assert.equal(rateLimitConfig({}, true).enabled, true);
  assert.equal(rateLimitConfig({ RATE_LIMIT: "off" }, true).enabled, false);
});

test("Client IP trusts X-Forwarded-For only from loopback with SNAPPY_TRUST_PROXY", () => {
  const req = { socket: { remoteAddress: "127.0.0.1" }, headers: { "x-forwarded-for": "203.0.113.9, 10.0.0.1" } };
  assert.equal(clientIp(req, {}), "127.0.0.1");
  assert.equal(clientIp(req, { SNAPPY_TRUST_PROXY: "1" }), "203.0.113.9");
  assert.equal(clientIp({ socket: { remoteAddress: "198.51.100.2" }, headers: { "x-forwarded-for": "1.2.3.4" } }, { SNAPPY_TRUST_PROXY: "1" }), "198.51.100.2");
});

test("Concurrent-turn lock allows one turn per tenant and releases", () => {
  let t = 1000;
  const lock = new TurnLock({ staleMs: 5000, now: () => t });
  assert.equal(lock.acquire("alice"), true);
  assert.equal(lock.acquire("alice"), false);
  assert.equal(lock.acquire("bob"), true);
  lock.release("alice");
  assert.equal(lock.acquire("alice"), true);
  t += 6000;
  assert.equal(lock.acquire("alice"), true, "stale lock expires");
});

test("Alert webhook is off by default and posts formatted payloads when configured", async () => {
  assert.equal(alertWebhookConfig({}).enabled, false);
  const calls = [];
  const fakeFetch = async (url, opts) => { calls.push({ url, body: JSON.parse(opts.body) }); return { ok: true, status: 200 }; };
  const off = await sendAlert({ status: "global-spend-alert" }, alertWebhookConfig({}), fakeFetch);
  assert.equal(off.sent, false);
  assert.equal(calls.length, 0);
  const cfg = alertWebhookConfig({ ALERT_WEBHOOK_URL: "https://hooks.example/x", ALERT_WEBHOOK_FORMAT: "slack" });
  const result = { status: "global-spend-alert", month: "2027-01", total_usd: 151.2, alert_usd: 150, stop_usd: 190 };
  const on = await sendAlert({ ...result, text: spendAlertText(result) }, cfg, fakeFetch);
  assert.equal(on.sent, true);
  assert.equal(calls.length, 1);
  assert.match(calls[0].body.text, /\$151\.20/);
  assert.deepEqual(Object.keys(formatAlertPayload({ status: "x" }, "discord")), ["content"]);
});

test("Hosted pairing: start, claim once, status, expiry, no Fly credentials", async () => {
  let t = 1_000_000;
  const p = new HostedPairing({ ttlMs: 10_000, now: () => t });
  const started = p.start("alice");
  assert.match(started.code, /^[A-Z2-9]{4}-[A-Z2-9]{4}$/);
  assert.equal(p.status("alice").paired, false);
  const claimed = p.claim({ code: started.code.toLowerCase().replace("-", " "), bridgeName: "alice-pc" });
  assert.equal(claimed.ok, true);
  assert.equal(claimed.tenant_id, "alice");
  assert.ok(claimed.bridge_secret.length >= 40);
  assert.equal(p.claim({ code: started.code }).status, "already_used");
  const st = p.status("alice");
  assert.equal(st.paired, true);
  assert.equal(st.bridge_name, "alice-pc");
  assert.equal(p.verifyBridgeSecret("alice", claimed.bridge_secret), true);
  assert.equal(p.verifyBridgeSecret("alice", "wrong"), false);
  const again = p.start("bob");
  t += 11_000;
  assert.equal(p.claim({ code: again.code }).status, "expired");
  assert.equal(p.claim({ code: "ZZZZ-ZZZZ" }).status, "invalid_code");
  assert.equal(normalizePairCode("abcd2345"), "ABCD-2345");

  await assert.rejects(() => claimHostedPairing({ hostedUrl: "http://example.com", code: "ABCD-2345" }), /https/);
  const fake = async () => ({ ok: true, status: 200, json: async () => ({ ok: true, tenant_id: "alice", bridge_secret: "s3cret" }) });
  const c = await claimHostedPairing({ hostedUrl: "https://snappy.example/", code: "ABCD-2345", fetchImpl: fake });
  assert.equal(c.tenant_id, "alice");
});

test("Approval code must match when the page sends it", () => {
  const ledger = new PrintApprovalLedger();
  const sha = "c".repeat(64);
  const p = ledger.createPending({ tenantId: "alice", sessionId: "s1", revision: "rev-1", gcodeSha256: sha });
  const bad = ledger.consume({ approvalToken: p.approval_token, tenantId: "alice", sessionId: "s1", approvalCode: "000000" });
  assert.equal(bad.ok, false);
  assert.equal(bad.status, "approval-code-mismatch");
  const good = ledger.consume({ approvalToken: p.approval_token, tenantId: "alice", sessionId: "s1", approvalCode: p.approval_code.toLowerCase() });
  assert.equal(good.ok, true);
});

test("Provision and delete plans are dry-run safe and delete stays inside the data root", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "snappy-prov-"));
  const registry = path.join(dir, "tenants.json");
  fs.writeFileSync(registry, JSON.stringify({ tenants: [
    { tenant_id: "alice", clerk_user_id: "user_alice", sprite_name: "snappy-user-alice" },
    { tenant_id: "bob", clerk_user_id: "user_bob", sprite_name: "snappy-user-bob" },
  ] }));
  const plan = planProvision({ tenant: "carol", org: "aaron-kasten", registry });
  assert.equal(plan.sprite_name, "snappy-user-carol");
  assert.equal(plan.limits.monthly_usd, 4);
  const dataRoot = path.join(dir, "data");
  fs.mkdirSync(path.join(dataRoot, "alice"), { recursive: true });
  fs.writeFileSync(path.join(dataRoot, "alice", "session.json"), "{}");
  fs.mkdirSync(path.join(dataRoot, "bob"), { recursive: true });
  const del = planDelete({ tenant: "alice", registry, dataRoot });
  assert.equal(del.in_registry, true);
  assert.equal(del.data_dir_exists, true);
  assert.equal(JSON.parse(fs.readFileSync(registry, "utf8")).tenants.length, 2, "planning changes nothing");
  const res = applyDelete(del, { registry, dataRoot });
  assert.equal(res.removed_from_registry, true);
  assert.equal(res.deleted_data_dir, true);
  assert.deepEqual(JSON.parse(fs.readFileSync(registry, "utf8")).tenants.map((x) => x.tenant_id), ["bob"]);
  assert.equal(fs.existsSync(path.join(dataRoot, "bob")), true);
  assert.throws(() => planProvision({ tenant: "../etc", registry }), /--tenant/);
  fs.rmSync(dir, { recursive: true, force: true });
});
