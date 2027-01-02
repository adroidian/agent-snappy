/**
 * Hosted Snappy abuse limits: fixed-window rate limits per client IP and per
 * tenant, plus a per-tenant concurrent-turn lock. In-memory, no dependencies.
 * Enabled in hosted mode; RATE_LIMIT=on|off overrides.
 */
export function rateLimitConfig(env = process.env, hostedMode = false) {
  const flag = String(env.RATE_LIMIT || "").trim().toLowerCase();
  const enabled = flag ? !["0", "off", "false", "no", "disabled"].includes(flag) : Boolean(hostedMode);
  const num = (raw, fallback) => {
    const n = Number(String(raw ?? "").trim());
    return String(raw ?? "").trim() !== "" && Number.isInteger(n) && n > 0 ? n : fallback;
  };
  return {
    enabled,
    windowMs: 60_000,
    ipPerMinute: num(env.RATE_LIMIT_IP_PER_MIN, 120),
    tenantPerMinute: num(env.RATE_LIMIT_TENANT_PER_MIN, 60),
    pairClaimPerMinute: num(env.RATE_LIMIT_PAIR_PER_MIN, 10),
  };
}

export class FixedWindowLimiter {
  constructor({ windowMs = 60_000, now = () => Date.now() } = {}) {
    this.windowMs = windowMs;
    this.now = now;
    this.buckets = new Map();
  }

  hit(key, limit) {
    const t = this.now();
    let b = this.buckets.get(key);
    if (!b || t - b.start >= this.windowMs) {
      b = { start: t, count: 0 };
      this.buckets.set(key, b);
    }
    b.count++;
    if (this.buckets.size > 10_000) this.prune(t);
    const allowed = b.count <= limit;
    return { allowed, remaining: Math.max(0, limit - b.count), retryAfterS: Math.max(1, Math.ceil((b.start + this.windowMs - t) / 1000)) };
  }

  prune(t = this.now()) {
    for (const [k, b] of this.buckets) if (t - b.start >= this.windowMs) this.buckets.delete(k);
  }
}

export class TurnLock {
  constructor({ staleMs = 5 * 60_000, now = () => Date.now() } = {}) {
    this.staleMs = staleMs;
    this.now = now;
    this.active = new Map();
  }

  acquire(tenantId) {
    const key = String(tenantId || "default");
    const t = this.now();
    const since = this.active.get(key);
    if (since !== undefined && t - since < this.staleMs) return false;
    this.active.set(key, t);
    return true;
  }

  release(tenantId) {
    this.active.delete(String(tenantId || "default"));
  }
}

export function clientIp(req, env = process.env) {
  const remote = String(req?.socket?.remoteAddress || "");
  const loopback = remote === "127.0.0.1" || remote === "::1" || remote === "::ffff:127.0.0.1";
  if (loopback && /^(1|true|yes|on)$/i.test(String(env.SNAPPY_TRUST_PROXY || ""))) {
    const fwd = String(req?.headers?.["x-forwarded-for"] || "").split(",")[0].trim();
    if (fwd) return fwd;
  }
  return remote || "unknown";
}
