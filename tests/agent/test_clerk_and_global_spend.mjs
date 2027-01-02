import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import { loadClerkConfig, verifyClerkSessionToken, extractClerkToken, looksLikeJwt } from "../../live/clerk_auth.mjs";
import { validateTenantsConfig, authenticateTenant, tenantForClerkUser, hashBearerToken } from "../../live/tenants.mjs";
import { GlobalSpendGuard, globalGuardConfig, evaluateGlobalSpend } from "../../live/global_spend.mjs";

const { publicKey, privateKey } = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
const { privateKey: otherPrivate } = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
const pem = publicKey.export({ type: "spki", format: "pem" });

function b64url(buf) {
  return Buffer.from(buf).toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function signJwt(claims, key = privateKey, header = { alg: "RS256", typ: "JWT", kid: "k1" }) {
  const h = b64url(JSON.stringify(header));
  const p = b64url(JSON.stringify(claims));
  const sig = crypto.sign("RSA-SHA256", Buffer.from(h + "." + p), key);
  return h + "." + p + "." + b64url(sig);
}

const now = Math.floor(Date.now() / 1000);
const baseClaims = { sub: "user_2abcDEF", sid: "sess_1", iss: "https://clerk.hosted-snappy.example", azp: "https://snappy.example", exp: now + 60, nbf: now - 5, iat: now - 5 };

test("Clerk config loads PEM with escaped newlines and JWKS JSON", () => {
  const escaped = pem.replace(/\n/g, "\\n");
  const c1 = loadClerkConfig({ CLERK_PUBLISHABLE_KEY: "pk_test_x", CLERK_JWT_KEY: escaped });
  assert.equal(c1.enabled, true);
  const jwk = publicKey.export({ format: "jwk" });
  const c2 = loadClerkConfig({ CLERK_JWKS: JSON.stringify({ keys: [{ ...jwk, kid: "k1", use: "sig", alg: "RS256" }] }) });
  assert.equal(c2.enabled, true);
  const c3 = loadClerkConfig({ CLERK_SECRET_KEY: "sk_test_placeholder" });
  assert.equal(c3.configured, true);
  assert.equal(c3.enabled, false);
  assert.equal(loadClerkConfig({}).configured, false);
});

test("Valid mocked Clerk session JWT verifies; bad signature, expiry, issuer, azp and pending fail", () => {
  const clerk = loadClerkConfig({
    CLERK_JWT_KEY: pem,
    CLERK_ISSUER: "https://clerk.hosted-snappy.example",
    CLERK_AUTHORIZED_PARTIES: "https://snappy.example",
  });
  const ok = verifyClerkSessionToken(signJwt(baseClaims), clerk);
  assert.equal(ok.ok, true);
  assert.equal(ok.userId, "user_2abcDEF");

  assert.equal(verifyClerkSessionToken(signJwt(baseClaims, otherPrivate), clerk).ok, false);
  assert.equal(verifyClerkSessionToken(signJwt({ ...baseClaims, exp: now - 120 }), clerk).ok, false);
  assert.equal(verifyClerkSessionToken(signJwt({ ...baseClaims, iss: "https://evil.example" }), clerk).ok, false);
  assert.equal(verifyClerkSessionToken(signJwt({ ...baseClaims, azp: "https://evil.example" }), clerk).ok, false);
  assert.equal(verifyClerkSessionToken(signJwt({ ...baseClaims, sts: "pending" }), clerk).ok, false);
  assert.equal(verifyClerkSessionToken(signJwt({ ...baseClaims, sub: "org_123" }), clerk).ok, false);
  const none = signJwt(baseClaims, privateKey, { alg: "none", typ: "JWT" });
  assert.equal(verifyClerkSessionToken(none, clerk).ok, false);
  const parts = signJwt(baseClaims).split(".");
  const tampered = parts[0] + "." + b64url(JSON.stringify({ ...baseClaims, sub: "user_other" })) + "." + parts[2];
  assert.equal(verifyClerkSessionToken(tampered, clerk).ok, false);
});

test("Clerk token comes from Bearer JWT or __session cookie; opaque bearer is not a JWT", () => {
  const jwt = signJwt(baseClaims);
  assert.equal(looksLikeJwt(jwt), true);
  assert.equal(looksLikeJwt("snappy_opaque_tenant_token"), false);
  assert.equal(extractClerkToken({ headers: { authorization: "Bearer " + jwt } }), jwt);
  assert.equal(extractClerkToken({ headers: { cookie: "a=1; __session=" + jwt + "; b=2" } }), jwt);
  assert.equal(extractClerkToken({ headers: { authorization: "Bearer snappy_opaque_tenant_token" } }), "");
});

test("Clerk user id maps to a tenant; bearer-token path still works for self-hosted and tests", () => {
  const secret = "opaque-tenant-secret";
  const reg = validateTenantsConfig({
    tenants: [
      { tenant_id: "alice", clerk_user_id: "user_2abcDEF", sprite_name: "snappy-alice", status: "active" },
      { tenant_id: "bob", auth_token_sha256: hashBearerToken(secret), status: "active" },
      { tenant_id: "carol", clerk_user_id: "user_carol", status: "suspended" },
    ],
  });
  assert.equal(reg.byId.get("alice").limits.monthly_usd, 4.0);
  const a = tenantForClerkUser(reg, "user_2abcDEF");
  assert.equal(a.ok, true);
  assert.equal(a.tenant.tenant_id, "alice");
  assert.equal(a.tenant.sprite_name, "snappy-alice");
  assert.equal(tenantForClerkUser(reg, "user_unknown").httpStatus, 403);
  assert.equal(tenantForClerkUser(reg, "user_carol").httpStatus, 403);
  const b = authenticateTenant({ headers: { authorization: "Bearer " + secret } }, reg);
  assert.equal(b.ok, true);
  assert.equal(b.tenant.tenant_id, "bob");
  // A Clerk-only tenant has no bearer hash, so no bearer token can match it.
  assert.equal(authenticateTenant({ headers: { authorization: "Bearer " } }, reg).httpStatus, 401);
  assert.throws(() => validateTenantsConfig({ tenants: [{ tenant_id: "dup1", clerk_user_id: "user_x" }, { tenant_id: "dup2", clerk_user_id: "user_x" }] }), /Duplicate clerk_user_id/);
  assert.throws(() => validateTenantsConfig({ tenants: [{ tenant_id: "none" }] }), /auth_token_sha256 or clerk_user_id/);
});

test("Global spend guard: ok below $150, alert at $150, hard stop at $190, sums Sprites, fails closed", async () => {
  const cfg = globalGuardConfig({}, true);
  assert.equal(cfg.enabled, true);
  assert.equal(cfg.alertUsd, 150);
  assert.equal(cfg.stopUsd, 190);
  assert.equal(globalGuardConfig({}, false).enabled, false);
  assert.equal(evaluateGlobalSpend(149.99, cfg, "2027-01").status, "ok");
  assert.equal(evaluateGlobalSpend(150, cfg, "2027-01").status, "global-spend-alert");
  assert.equal(evaluateGlobalSpend(150, cfg, "2027-01").allowed, true);
  assert.equal(evaluateGlobalSpend(190, cfg, "2027-01").allowed, false);

  const costs = { "org/a": 80, "org/b": 75 };
  const logs = [];
  const guard = new GlobalSpendGuard({
    config: { ...cfg, cacheMs: 0 },
    listSprites: () => [{ key: "org/a" }, { key: "org/b" }],
    readSpriteMonthUsd: async (s) => { if (costs[s.key] === null) throw new Error("unreachable"); return costs[s.key]; },
    log: (o) => logs.push(o),
  });
  let r = await guard.refresh();
  assert.equal(r.total_usd, 155);
  assert.equal(r.status, "global-spend-alert");
  assert.equal(r.allowed, true);
  assert.equal(logs.length, 1);
  costs["org/b"] = 110;
  r = await guard.refresh();
  assert.equal(r.status, "global-spend-stopped");
  assert.equal(r.allowed, false);
  costs["org/b"] = null;
  r = await guard.refresh();
  assert.equal(r.status, "global-spend-unknown");
  assert.equal(r.allowed, false);
});

test("Clerk RS256 session JWTs with RSA-3072 keys verify using PEM and JWKS", () => {
  const pair = crypto.generateKeyPairSync("rsa", { modulusLength: 3072 });
  const other = crypto.generateKeyPairSync("rsa", { modulusLength: 3072 });
  assert.equal(pair.publicKey.asymmetricKeyDetails?.modulusLength, 3072);
  const pem3072 = pair.publicKey.export({ type: "spki", format: "pem" });
  const kid = "ins_rsa3072";
  const jwks = JSON.stringify({ keys: [{ ...pair.publicKey.export({ format: "jwk" }), kid, use: "sig", alg: "RS256" }] });
  const header = { alg: "RS256", typ: "JWT", kid };
  const n = Math.floor(Date.now() / 1000);
  const claims = { ...baseClaims, exp: n + 60, nbf: n - 5, iat: n - 5 };
  const token = signJwt(claims, pair.privateKey, header);
  assert.equal(Buffer.from(token.split(".")[2], "base64url").length, 384);

  for (const source of [
    { CLERK_JWT_KEY: pem3072 },
    { CLERK_JWT_KEY: pem3072.replace(/\n/g, "\\n") },
    { CLERK_JWKS: jwks },
    { CLERK_JWT_KEY: pem3072, CLERK_JWKS: jwks },
  ]) {
    const clerk = loadClerkConfig({
      ...source,
      CLERK_ISSUER: baseClaims.iss,
      CLERK_AUTHORIZED_PARTIES: baseClaims.azp,
    });
    assert.equal(clerk.enabled, true);
    assert.deepEqual(clerk.errors, []);
    assert.equal(verifyClerkSessionToken(token, clerk).ok, true);
    assert.equal(verifyClerkSessionToken(token, clerk).userId, claims.sub);
    assert.equal(verifyClerkSessionToken(signJwt(claims, other.privateKey, header), clerk).ok, false);
    assert.equal(verifyClerkSessionToken(signJwt(claims), clerk).ok, false);
    assert.equal(verifyClerkSessionToken(signJwt({ ...claims, exp: n - 120 }, pair.privateKey, header), clerk).ok, false);
    assert.equal(verifyClerkSessionToken(signJwt({ ...claims, iss: "https://evil.example" }, pair.privateKey, header), clerk).ok, false);
    assert.equal(verifyClerkSessionToken(signJwt({ ...claims, azp: "https://evil.example" }, pair.privateKey, header), clerk).ok, false);

    const [h, , sig] = token.split(".");
    const tampered = h + "." + b64url(JSON.stringify({ ...claims, sub: "user_other" })) + "." + sig;
    assert.equal(verifyClerkSessionToken(tampered, clerk).ok, false);
    const truncated = h + "." + token.split(".")[1] + "." + b64url(Buffer.from(sig, "base64url").subarray(0, 256));
    assert.equal(verifyClerkSessionToken(truncated, clerk).ok, false);
  }

  const pinned = loadClerkConfig({ CLERK_JWKS: jwks });
  assert.equal(verifyClerkSessionToken(signJwt(claims, pair.privateKey, { ...header, kid: "unknown" }), pinned).ok, false);
});
