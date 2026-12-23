# Approve an attended U1 job from Telegram

The maker can stay beside the printer with a phone. The trusted host handles the files, preflight and start. This is an alternative to `start`, not a way to automate its terminal prompt. A tap can start real motion and heating. The adapter does not infer attendance, verify physical colors, inspect your bed or stop a running machine.

## Try it without hardware

From the toolkit root run `python3 -B -m unittest discover -s printer`. The phone tests exercise the CLI through a simulated Telegram HTTPS connection and a local HTTP printer fixture, including cancellation, replay, identity checks, queue changes, changed files and uncertain starts. They require no account, secrets or printer. This does not establish live Telegram delivery or compatibility with a particular firmware.

## One-time host setup

1. Follow [printer setup](README.md) with one private config, one persistent state directory and exclusive printer control. Moonraker must expose `/server/job_queue/status` with an empty `queued_jobs` list and `ready` or `paused` queue state. Missing support blocks chat starts. Never use concurrent operators or automatic queue runners.
2. For standalone mode use a dedicated Telegram bot from BotFather on a POSIX host. The maker must first open its private chat and press Start. Do not use a bot with a webhook, agent gateway or another poller: `getUpdates` consumes updates and changes the bot's update subscription. Supply `SNAPPY_TELEGRAM_TOKEN` from the host's secret manager, not arguments or a model prompt. Add integer fields `telegram_user_id` (the maker's verified private user ID) and `telegram_bot_id` (the bot's verified ID) to the existing private printer JSON. Verify both independently before enabling. No automatic pairing.
3. Keep config, code, secrets, receipts, network access and the printer API outside untrusted agent control. Pin the config and command in a trusted runner; do not give a model shell access to that runner. This is not a sandbox against local code execution. Telegram receives printer hostname, LAN target, revision, digest and materials. Use non-sensitive labels. Bot chats are not end-to-end encrypted.

## Each job

Show the actual slice preview, revision, materials and final file SHA-256 to the maker. Stage only with separate permission, then obtain a fresh preflight as in the printer guide. The host invokes the following from `printer/` with the reviewed values, **instead of** the terminal start:

```sh
python3 telegram_start.py --config "$CONFIG" --preflight "$PREFLIGHT" \
  --revision Winter-r2 --sha256 "$REVIEWED_GCODE_SHA256"
```

The revision is a short display label; the digest identifies the bytes. Check both against the reviewed slice. Only approve while physically present, with empty bed and queue, correct loads, safe machine and reviewed startup macros. Cancel or ignore if uncertain. Approval is the final decision, not a countdown. There is no chat emergency stop. Use physical controls if needed.

Only the pinned operator's callback on this bot's exact private message counts. Text is ignored. The first valid decision batch closes the prompt; conflicting decisions in that batch fail closed. The 60 seconds run from preflight through final checks. The host rechecks the staged bytes, printer identity, telemetry and queue, spends the confirmation before sending one start, then reads back the active filename and state. A cancelled, expired or lost prompt needs a new preflight. If the result is missing or ambiguous, inspect the printer directly; never automatically retry. A stale button cannot authorize a later job.

## Existing agent bot: same private chat

Do **not** run the standalone poller against that bot. The host must integrate its authenticated callback stream. Call `telegram_start.attended(client, config_path, preflight_path, revision, sha256, api, batches)` in a trusted worker while the bot's existing event loop runs. Use `snappy_u1.Client(snappy_u1.config(config_path))` and `telegram_start.Telegram()` with the pinned bot. Supply `batches` as an iterator of lists of raw Bot API callback_query objects from that bot's authenticated ingress only, yielding an empty list at least every two seconds when idle. Route callbacks before generic handlers answer them. Serialize jobs and reserve this operator's private DM (no topics). Do not expose the iterator, callbacks or final start function as model tools. The adapter owns the prompt, callback answer and status edit. The host-specific router is not installed by this package.
