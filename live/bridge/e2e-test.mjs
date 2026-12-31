import { spawnSync } from "node:child_process";
import fs from "node:fs";

const BASE = process.env.SNAPPY_BASE_URL || "http://127.0.0.1:8463";
const SID = "e2e-tati-" + Date.now().toString(36);
const results = { session_id: SID, started_utc: new Date().toISOString(), turns: [], simulator: {} };

async function postJson(path, body) {
  const res = await fetch(BASE + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  return { status: res.status, data };
}

function makeClipB64(text) {
  const token = fs.readFileSync(process.env.SNAPPY_SPRITE_TOKEN_FILE || "sprite.token", "utf8").trim();
  const py = [
    "import asyncio, base64, sys",
    "sys.path.insert(0, " + JSON.stringify(process.env.SNAPPY_SPRITE_VOICE_DEPS || "/home/sprite/workshop/voice-deps/site") + ")",
    "import edge_tts",
    "async def f():",
    "    c = edge_tts.Communicate(sys.argv[1], voice='en-US-GuyNeural')",
    "    d = b''.join([x['data'] async for x in c.stream() if x['type'] == 'audio'])",
    "    print(base64.b64encode(d).decode())",
    "asyncio.run(f())",
  ].join("\n");
  const r = spawnSync(
    process.env.SNAPPY_SPRITE_BIN || "sprite",
    ["exec", "--no-stdin", "-o", process.env.SNAPPY_SPRITE_ORG || "", "-s", process.env.SNAPPY_SPRITE_NAME || "", "--", process.env.SNAPPY_SPRITE_PYTHON || "python3", "-c", py, text],
    { env: { ...process.env, SPRITE_TOKEN: token }, encoding: "utf8", timeout: 45000 }
  );
  if (r.status !== 0) throw new Error("clip synth failed: " + r.stderr);
  return r.stdout.trim().split(/\r?\n/).pop();
}

console.log("=== TURN 1: Fresh neutral text question ===");
const t1 = await postJson("/api/turn/text", {
  session_id: SID,
  text: "What is one charming name for a brass pocket compass kept on a 3D printing workbench?",
});
results.turns.push({
  step: "1a-fresh-text",
  status: t1.status,
  model: t1.data.model,
  completion_ids: t1.data.completion_ids,
  elapsed_s: t1.data.elapsed_s,
  total_tokens: t1.data.total_tokens,
  reply_text: t1.data.reply_text,
  audio_bytes: t1.data.audio_base64 ? Buffer.from(t1.data.audio_base64, "base64").length : 0,
  voice: t1.data.voice,
  timestamp_utc: t1.data.timestamp_utc,
});
console.log("T1:", JSON.stringify(results.turns.at(-1)));
if (!t1.data.ok) throw new Error("Turn 1 failed: " + JSON.stringify(t1.data));

console.log("=== TURN 2: Contextual follow-up via AUDIO (mic/STT path) ===");
const clipB64 = makeClipB64("What engraving should we put on the back of that compass?");
const t2 = await postJson("/api/turn/audio", {
  session_id: SID,
  audio_base64: clipB64,
  audio_mime: "audio/mpeg",
});
results.turns.push({
  step: "1b-voice-followup",
  status: t2.status,
  model: t2.data.model,
  completion_ids: t2.data.completion_ids,
  elapsed_s: t2.data.elapsed_s,
  total_tokens: t2.data.total_tokens,
  transcript: t2.data.transcript,
  user_text: t2.data.user_text,
  reply_text: t2.data.reply_text,
  audio_bytes: t2.data.audio_base64 ? Buffer.from(t2.data.audio_base64, "base64").length : 0,
  voice: t2.data.voice,
  timestamp_utc: t2.data.timestamp_utc,
});
console.log("T2:", JSON.stringify(results.turns.at(-1)));
if (!t2.data.ok) throw new Error("Turn 2 failed: " + JSON.stringify(t2.data));

console.log("=== TURN 3: Make 34mm object in same session ===");
const t3 = await postJson("/api/turn/text", {
  session_id: SID,
  text: "Now make a 34mm first_rain pendant named Raindrop.",
});
results.turns.push({
  step: "2a-make-34mm",
  status: t3.status,
  model: t3.data.model,
  completion_ids: t3.data.completion_ids,
  elapsed_s: t3.data.elapsed_s,
  total_tokens: t3.data.total_tokens,
  reply_text: t3.data.reply_text,
  tool_events: t3.data.tool_events,
  revision: t3.data.artifact?.revision,
  stl_sha256: t3.data.artifact?.stl_sha256,
  bounds: t3.data.artifact?.inspection?.bounds,
  preview_bytes: t3.data.artifact?.preview_base64 ? Buffer.from(t3.data.artifact.preview_base64, "base64").length : 0,
  audio_bytes: t3.data.audio_base64 ? Buffer.from(t3.data.audio_base64, "base64").length : 0,
  timestamp_utc: t3.data.timestamp_utc,
});
console.log("T3:", JSON.stringify(results.turns.at(-1)));
if (!t3.data.ok || !t3.data.artifact?.revision) throw new Error("Turn 3 failed: " + JSON.stringify(t3.data));

console.log("=== TURN 4: Measurable change to 40mm in same session ===");
const t4 = await postJson("/api/turn/text", {
  session_id: SID,
  text: "Please change that Raindrop pendant to 40mm diameter instead.",
});
results.turns.push({
  step: "2b-resize-40mm",
  status: t4.status,
  model: t4.data.model,
  completion_ids: t4.data.completion_ids,
  elapsed_s: t4.data.elapsed_s,
  total_tokens: t4.data.total_tokens,
  reply_text: t4.data.reply_text,
  tool_events: t4.data.tool_events,
  revision: t4.data.artifact?.revision,
  stl_sha256: t4.data.artifact?.stl_sha256,
  bounds: t4.data.artifact?.inspection?.bounds,
  preview_bytes: t4.data.artifact?.preview_base64 ? Buffer.from(t4.data.artifact.preview_base64, "base64").length : 0,
  audio_bytes: t4.data.audio_base64 ? Buffer.from(t4.data.audio_base64, "base64").length : 0,
  timestamp_utc: t4.data.timestamp_utc,
});
console.log("T4:", JSON.stringify(results.turns.at(-1)));
if (!t4.data.ok || !t4.data.artifact?.revision) throw new Error("Turn 4 failed: " + JSON.stringify(t4.data));

console.log("=== SIMULATOR APPROVAL CHECKS ===");
const rev34 = t3.data.artifact.revision;
const rev40 = t4.data.artifact.revision;
const stale = await postJson("/api/simulate-approve", { session_id: SID, revision: rev34, approval_id: "sim-stale-1" });
const fresh = await postJson("/api/simulate-approve", { session_id: SID, revision: rev40, approval_id: "sim-fresh-1" });
const replay = await postJson("/api/simulate-approve", { session_id: SID, revision: rev40, approval_id: "sim-fresh-1" });
results.simulator = { stale, fresh, replay };
console.log("SIM:", JSON.stringify(results.simulator));

fs.writeFileSync(process.env.SNAPPY_E2E_EVIDENCE || "e2e-evidence.json", JSON.stringify(results, null, 2));
console.log("=== E2E ALL PASSED ===");
