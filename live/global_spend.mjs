/**
 * Global monthly AI spend guard across all Hosted Snappy tenants.
 *
 * Each paying user has their own Sprite, and each Sprite writes its own private
 * usage log, so the hosted server asks every tenant Sprite for its current UTC
 * month cost (agent_turn mode "usage_status") and sums them.
 *
 * Defaults (Aaron, Jan 2, 2027): alert at $150, hard stop at $190 of the
 * $200/month OpenAI budget. Override with USAGE_GLOBAL_ALERT_USD / USAGE_GLOBAL_STOP_USD.
 * Enabled in hosted mode; set USAGE_GLOBAL_GUARD=off to disable.
 *
 * Fails closed: if any tenant Sprite's usage cannot be read, new model turns are
 * refused until it can. Results are cached briefly (USAGE_GLOBAL_CACHE_MS, default 60 s).
 */
import fs from "node:fs";
import path from "node:path";

export const DEFAULT_GLOBAL_ALERT_USD = 150;
export const DEFAULT_GLOBAL_STOP_USD = 190;

function positiveNumber(raw, fallback) {
  const n = Number(String(raw ?? "").trim());
  return String(raw ?? "").trim() !== "" && Number.isFinite(n) && n > 0 ? n : fallback;
}

export function globalGuardConfig(env = process.env, hostedMode = false) {
  const flag = String(env.USAGE_GLOBAL_GUARD || "").trim().toLowerCase();
  const enabled = flag ? !["0", "off", "false", "no", "disabled"].includes(flag) : Boolean(hostedMode);
  const alertUsd = positiveNumber(env.USAGE_GLOBAL_ALERT_USD, DEFAULT_GLOBAL_ALERT_USD);
  let stopUsd = positiveNumber(env.USAGE_GLOBAL_STOP_USD, DEFAULT_GLOBAL_STOP_USD);
  if (stopUsd < alertUsd) stopUsd = alertUsd;
  const cacheMs = Math.max(0, Number(env.USAGE_GLOBAL_CACHE_MS ?? 60000) || 0);
  return { enabled, alertUsd, stopUsd, cacheMs };
}

export function evaluateGlobalSpend(totalUsd, cfg, month) {
  const total = Math.round((Number(totalUsd) || 0) * 1e6) / 1e6;
  const stopped = total >= cfg.stopUsd;
  const alert = total >= cfg.alertUsd;
  return {
    allowed: !stopped,
    status: stopped ? "global-spend-stopped" : alert ? "global-spend-alert" : "ok",
    month,
    total_usd: total,
    alert_usd: cfg.alertUsd,
    stop_usd: cfg.stopUsd,
    alert,
    reason: stopped
      ? `Hosted Snappy paused new AI requests: monthly spend across all users reached $${total.toFixed(2)} (hard stop $${cfg.stopUsd.toFixed(2)}, UTC month ${month}).`
      : null,
  };
}

export function utcMonth(now = new Date()) {
  return now.toISOString().slice(0, 7);
}

export class GlobalSpendGuard {
  /**
   * listSprites(): [{ key, tenant }] unique Sprites to total.
   * readSpriteMonthUsd(entry, month): Promise<number> this UTC month's estimated cost on that Sprite.
   */
  constructor({ listSprites, readSpriteMonthUsd, config, stateFile = "", now = () => new Date(), log = (o) => console.log(JSON.stringify(o)) }) {
    this.listSprites = listSprites;
    this.readSpriteMonthUsd = readSpriteMonthUsd;
    this.config = config;
    this.stateFile = stateFile;
    this.now = now;
    this.log = log;
    this.cache = null;
    this.inflight = null;
    this.lastAlertMonth = "";
  }

  async refresh(force = false) {
    const month = utcMonth(this.now());
    const t = this.now().getTime();
    if (!force && this.cache && this.cache.month === month && t - this.cache.at < this.config.cacheMs) return this.cache.result;
    if (this.inflight) return this.inflight;
    this.inflight = (async () => {
      const sprites = this.listSprites();
      const perSprite = [];
      const errors = [];
      const values = await Promise.all(sprites.map(async (s) => {
        try {
          const usd = Number(await this.readSpriteMonthUsd(s, month));
          if (!Number.isFinite(usd) || usd < 0) throw new Error("invalid usage value");
          return { key: s.key, usd };
        } catch (e) {
          errors.push({ key: s.key, error: e instanceof Error ? e.message : String(e) });
          return null;
        }
      }));
      for (const v of values) if (v) perSprite.push(v);
      let result;
      if (errors.length) {
        result = {
          allowed: false, status: "global-spend-unknown", month, total_usd: null,
          alert_usd: this.config.alertUsd, stop_usd: this.config.stopUsd, alert: false,
          reason: "Hosted Snappy paused new AI requests because usage for " + errors.length + " Sprite(s) could not be read.",
          unreadable_sprites: errors.length,
        };
      } else {
        const total = perSprite.reduce((a, b) => a + b.usd, 0);
        result = evaluateGlobalSpend(total, this.config, month);
        result.sprites = perSprite.length;
      }
      if (result.alert && this.lastAlertMonth !== month + ":" + result.status) {
        this.lastAlertMonth = month + ":" + result.status;
        this.log({ event: "global_spend_alert", status: result.status, month, total_usd: result.total_usd, alert_usd: result.alert_usd, stop_usd: result.stop_usd });
        this.writeState(result);
      }
      this.cache = { at: t, month, result };
      return result;
    })();
    try { return await this.inflight; } finally { this.inflight = null; }
  }

  writeState(result) {
    if (!this.stateFile) return;
    try {
      fs.mkdirSync(path.dirname(this.stateFile), { recursive: true });
      fs.writeFileSync(this.stateFile, JSON.stringify({ ...result, recorded_at: this.now().toISOString() }) + "\n", { mode: 0o600 });
    } catch {}
  }
}
