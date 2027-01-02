/**
 * Clerk session verification for Hosted Snappy (networkless).
 *
 * Verifies Clerk session JWTs (RS256) locally with the instance public key
 * (CLERK_JWT_KEY, PEM) or a pinned JWKS (CLERK_JWKS, JSON). No network call and
 * no dependency on the Clerk SDK. CLERK_SECRET_KEY is accepted as configuration
 * but is not needed for verification and is never logged or returned.
 *
 * Configure through environment variables only:
 *   CLERK_PUBLISHABLE_KEY        public, used by the browser sign-in widget
 *   CLERK_JWT_KEY                PEM public key from Clerk Dashboard > API keys > Show JWT public key
 *   CLERK_JWKS                   optional JWKS JSON (alternative to CLERK_JWT_KEY)
 *   CLERK_SECRET_KEY             optional, not used for networkless verification
 *   CLERK_ISSUER                 optional expected iss (https://<frontend-api>)
 *   CLERK_AUTHORIZED_PARTIES     optional comma-separated allowed azp origins
 */
import crypto from "node:crypto";

const CLOCK_SKEW_S = 5;

function b64urlDecode(part) {
  return Buffer.from(String(part).replace(/-/g, "+").replace(/_/g, "/"), "base64");
}

export function looksLikeJwt(token) {
  const parts = String(token || "").split(".");
  if (parts.length !== 3 || parts.some((p) => !/^[A-Za-z0-9_-]+$/.test(p))) return false;
  try {
    const header = JSON.parse(b64urlDecode(parts[0]).toString("utf8"));
    return Boolean(header && typeof header === "object" && header.alg);
  } catch {
    return false;
  }
}

function normalizePem(raw) {
  let pem = String(raw || "").trim();
  if ((pem.startsWith('"') && pem.endsWith('"')) || (pem.startsWith("'") && pem.endsWith("'"))) pem = pem.slice(1, -1);
  pem = pem.replace(/\\n/g, "\n").trim();
  if (pem && !pem.includes("BEGIN")) {
    // Bare base64 DER/PEM body: wrap it.
    pem = "-----BEGIN PUBLIC KEY-----\n" + pem.replace(/\s+/g, "").replace(/(.{64})/g, "$1\n") + "\n-----END PUBLIC KEY-----";
  }
  return pem;
}

export function loadClerkConfig(env = process.env) {
  const publishableKey = String(env.CLERK_PUBLISHABLE_KEY || "").trim();
  const jwtKeyPem = normalizePem(env.CLERK_JWT_KEY || "");
  const jwksRaw = String(env.CLERK_JWKS || "").trim();
  const issuer = String(env.CLERK_ISSUER || "").trim().replace(/\/+$/, "");
  const authorizedParties = String(env.CLERK_AUTHORIZED_PARTIES || "")
    .split(",").map((s) => s.trim().replace(/\/+$/, "")).filter(Boolean);

  const keys = [];
  const errors = [];
  if (jwtKeyPem) {
    try {
      keys.push({ kid: null, key: crypto.createPublicKey(jwtKeyPem) });
    } catch {
      errors.push("CLERK_JWT_KEY is not a valid public key");
    }
  }
  if (jwksRaw) {
    try {
      const jwks = JSON.parse(jwksRaw);
      for (const jwk of Array.isArray(jwks.keys) ? jwks.keys : []) {
        if (jwk && jwk.kty === "RSA") keys.push({ kid: jwk.kid || null, key: crypto.createPublicKey({ key: jwk, format: "jwk" }) });
      }
      if (!keys.length) errors.push("CLERK_JWKS has no RSA keys");
    } catch {
      errors.push("CLERK_JWKS is not valid JWKS JSON");
    }
  }
  const configured = Boolean(publishableKey || jwtKeyPem || jwksRaw || String(env.CLERK_SECRET_KEY || "").trim());
  return {
    configured,
    enabled: configured && keys.length > 0,
    publishableKey,
    issuer,
    authorizedParties,
    keys,
    errors,
  };
}

export function extractClerkToken(req) {
  const headers = req?.headers || {};
  const auth = String(headers.authorization || "").trim();
  if (auth.toLowerCase().startsWith("bearer ")) {
    const t = auth.slice(7).trim();
    if (looksLikeJwt(t)) return t;
  }
  const cookie = String(headers.cookie || "");
  for (const part of cookie.split(";")) {
    const eq = part.indexOf("=");
    if (eq <= 0) continue;
    if (part.slice(0, eq).trim() === "__session") {
      const v = decodeURIComponent(part.slice(eq + 1).trim());
      if (looksLikeJwt(v)) return v;
    }
  }
  return "";
}

export function verifyClerkSessionToken(token, clerk, nowMs = Date.now()) {
  if (!clerk || !clerk.enabled) {
    return { ok: false, reason: "Clerk verification is not configured (set CLERK_JWT_KEY or CLERK_JWKS)." };
  }
  const parts = String(token || "").split(".");
  if (parts.length !== 3) return { ok: false, reason: "Malformed session token." };
  let header, claims;
  try {
    header = JSON.parse(b64urlDecode(parts[0]).toString("utf8"));
    claims = JSON.parse(b64urlDecode(parts[1]).toString("utf8"));
  } catch {
    return { ok: false, reason: "Malformed session token." };
  }
  if (!header || header.alg !== "RS256") return { ok: false, reason: "Unsupported session token algorithm." };

  const candidates = clerk.keys.filter((k) => !k.kid || !header.kid || k.kid === header.kid);
  const signed = Buffer.from(parts[0] + "." + parts[1], "utf8");
  const sig = b64urlDecode(parts[2]);
  const verified = candidates.some((k) => {
    try { return crypto.verify("RSA-SHA256", signed, k.key, sig); } catch { return false; }
  });
  if (!verified) return { ok: false, reason: "Session token signature is invalid." };

  const now = Math.floor(nowMs / 1000);
  if (typeof claims.exp !== "number" || claims.exp + CLOCK_SKEW_S < now) return { ok: false, reason: "Session token expired." };
  if (typeof claims.nbf === "number" && claims.nbf - CLOCK_SKEW_S > now) return { ok: false, reason: "Session token not yet valid." };
  if (clerk.issuer && String(claims.iss || "").replace(/\/+$/, "") !== clerk.issuer) {
    return { ok: false, reason: "Session token issuer mismatch." };
  }
  if (clerk.authorizedParties.length && claims.azp && !clerk.authorizedParties.includes(String(claims.azp).replace(/\/+$/, ""))) {
    return { ok: false, reason: "Session token authorized party mismatch." };
  }
  // Pending sessions (e.g. unfinished organization choice) are not signed in.
  if (claims.sts && claims.sts !== "active") return { ok: false, reason: "Session is not active." };
  const userId = String(claims.sub || "");
  if (!/^user_[A-Za-z0-9]+$/.test(userId)) return { ok: false, reason: "Session token has no Clerk user id." };
  return { ok: true, userId, sessionId: String(claims.sid || ""), claims: { iss: claims.iss, exp: claims.exp, azp: claims.azp } };
}
