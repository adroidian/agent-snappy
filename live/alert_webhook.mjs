/**
 * Pluggable alert delivery for Hosted Snappy (global spend alert at $150, hard stop at $190).
 * Off by default: nothing is sent unless ALERT_WEBHOOK_URL is set.
 * Optional ALERT_WEBHOOK_FORMAT: json (default) | slack | discord.
 * Optional ALERT_WEBHOOK_AUTH: full Authorization header value, sent only to the webhook.
 * Never logs the URL or auth value.
 */
export function alertWebhookConfig(env = process.env) {
  const url = String(env.ALERT_WEBHOOK_URL || "").trim();
  const format = String(env.ALERT_WEBHOOK_FORMAT || "json").trim().toLowerCase();
  return {
    enabled: /^https?:\/\//i.test(url),
    url,
    format: ["json", "slack", "discord"].includes(format) ? format : "json",
    auth: String(env.ALERT_WEBHOOK_AUTH || "").trim(),
  };
}

export function formatAlertPayload(alert, format = "json") {
  const text = alert.text || ("Hosted Snappy alert: " + alert.status);
  if (format === "slack") return { text };
  if (format === "discord") return { content: text };
  return { source: "agent-snappy-hosted", ...alert, text };
}

export async function sendAlert(alert, cfg, fetchImpl = fetch, timeoutMs = 5000) {
  if (!cfg || !cfg.enabled) return { sent: false, reason: "disabled" };
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const headers = { "Content-Type": "application/json" };
    if (cfg.auth) headers.Authorization = cfg.auth;
    const res = await fetchImpl(cfg.url, { method: "POST", headers, body: JSON.stringify(formatAlertPayload(alert, cfg.format)), signal: ctrl.signal });
    return { sent: Boolean(res.ok), status: res.status };
  } catch (e) {
    return { sent: false, reason: e instanceof Error ? e.name : "error" };
  } finally {
    clearTimeout(timer);
  }
}

export function spendAlertText(result) {
  const total = result.total_usd == null ? "unknown" : "$" + Number(result.total_usd).toFixed(2);
  if (result.status === "global-spend-stopped") {
    return "Hosted Snappy: monthly AI spend across all users is " + total + " (hard stop $" + Number(result.stop_usd).toFixed(2) + "). New AI requests are paused for UTC month " + result.month + ".";
  }
  if (result.status === "global-spend-unknown") {
    return "Hosted Snappy: usage for " + (result.unreadable_sprites || "some") + " Sprite(s) could not be read, so new AI requests are paused until it can.";
  }
  return "Hosted Snappy: monthly AI spend across all users is " + total + " (alert at $" + Number(result.alert_usd).toFixed(2) + ", hard stop at $" + Number(result.stop_usd).toFixed(2) + ", UTC month " + result.month + ").";
}
