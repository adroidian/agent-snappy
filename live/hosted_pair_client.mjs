#!/usr/bin/env node
/**
 * Hosted pairing client for the home printer bridge.
 * Claims a pairing code shown to the signed-in hosted user and saves the bridge
 * secret (0600). Needs no Fly credentials: the hosted server owns the Sprite.
 *
 *   node live/hosted_pair_client.mjs --hosted-url https://snappy.example --code XXXX-XXXX [--out ./bridge.secret]
 */
import fs from "node:fs";
import path from "node:path";
import os from "node:os";

export async function claimHostedPairing({ hostedUrl, code, bridgeName = os.hostname(), fetchImpl = fetch }) {
  const base = String(hostedUrl || "").replace(/\/+$/, "");
  if (!/^https:\/\//i.test(base) && !/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i.test(base)) {
    throw new Error("--hosted-url must be https (http is allowed only for localhost)");
  }
  const res = await fetchImpl(base + "/api/hosted/pair/claim", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, bridge_name: bridgeName }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.ok) throw new Error(data.error || ("Pairing failed (HTTP " + res.status + ")"));
  return { tenant_id: data.tenant_id, bridge_secret: data.bridge_secret };
}

function arg(name) {
  const i = process.argv.indexOf("--" + name);
  return i >= 0 ? process.argv[i + 1] : "";
}

async function main() {
  if (process.argv.includes("--help") || !arg("hosted-url") || !arg("code")) {
    console.log("Usage: node live/hosted_pair_client.mjs --hosted-url <https://...> --code XXXX-XXXX [--out ./bridge.secret]");
    process.exit(process.argv.includes("--help") ? 0 : 1);
  }
  const out = path.resolve(arg("out") || "bridge.secret");
  const paired = await claimHostedPairing({ hostedUrl: arg("hosted-url"), code: arg("code") });
  fs.writeFileSync(out, paired.bridge_secret + "\n", { mode: 0o600 });
  fs.chmodSync(out, 0o600);
  console.log("Paired with Hosted Snappy tenant " + paired.tenant_id + ". Bridge secret saved (0600) to " + out);
}

if (process.argv[1] && path.resolve(process.argv[1]).endsWith("hosted_pair_client.mjs")) {
  main().catch((e) => { console.error(e instanceof Error ? e.message : String(e)); process.exit(1); });
}
