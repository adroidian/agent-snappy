# Approve in the conversation you already use

Snappy asks **what the current conversation supports**, not which app the maker installed. An agent can choose `action` (native controls) or `text` (a single-use reply). By default native actions win when both are available. The host supplies the authenticated conversation. The agent cannot pick another recipient, issue the approval itself or retry via another channel.

## Try the two paths without an account or printer

From the toolkit root, run `python3 -B tests/run_all.py printer -v`. The [text example and tests](../tests/printer/test_approval.py) use an in-memory messaging host with no reply threading. The [Telegram tests](../tests/printer/test_telegram_start.py) simulate the HTTPS boundary. Both use an isolated HTTP printer and check actual start requests and readback. No real message or hardware action is needed. For a standalone bot see [Telegram](TELEGRAM.md).

## Connect a text host once

Run this Python integration on the trusted host with `printer/` on the import path. Use the existing [printer setup and staging workflow](README.md). The host must already know the operator, reviewed revision, exact final G-code digest, private config and fresh preflight path. Start the preflight only once the maker is beside the printer. Chat approval requires Moonraker `/server/job_queue/status` reporting an empty queue in `ready` or `paused` state. Use exclusive printer control.

```python
import snappy_approval as approval
import snappy_u1 as u1


def request_from_host(host, plan, preference=None):
    active = host.authorized_private_route()
    transport = approval.TextTransport(host.authorized_private_route,
                                       host.send_text, host.read_verified_batches)
    methods = approval.discover(transport, active)
    if preference is not None and preference not in methods:
        raise u1.Hold('Unsupported method')
    client = u1.Client(u1.config(plan.config))
    return approval.attended(client, plan.config, plan.preflight,
                             plan.revision, plan.sha256, active, transport,
                             prefer=preference)
```

`host` and `plan` above belong to your integration, not the model. Expose the method names and a request operation for an already reviewed plan to your agent. Never expose arbitrary paths, the transport, raw events, approval codes, the printer API or shell access on that worker. A design-only MCP connection does not grant printer access.

- `authorized_private_route()` returns `Route(channel, account, conversation, operator)` using stable, nonempty string IDs from the authenticated session and local operator policy. Include the topic if applicable. Raise if authorization changes. Only construct `TextTransport` for a verified private human channel. Its capability declarations rely on this host guarantee.
- `send_text(route, text)` sends the complete prompt to that exact route and returns a nonempty provider message ID as a string. Never truncate the safety information. The prompt includes printer identity and address, materials and digest. Protect the route and state directory accordingly.
- `read_verified_batches()` yields lists of `Event(route, 'text', body, provider_event_id, reply_to)` from authenticated inbound events. Derive the event route independently from the incoming provider envelope. Use the actual reply ID if present, otherwise `None`. Yield empty batches at least every two seconds while idle. Run the host ingress concurrently. Serialize prompts per printer and conversation. Reject stale, duplicate, edited, bot-generated or forwarded events before normalization. Direct a cancellation to the pending request, not the model.
- For SMS, authenticate the provider webhook, check the receiving account and enrolled sender, prevent replay and require sufficient independent assurance of the maker's identity. A phone number or echoed code alone is not proof. Support multipart delivery and reject incomplete messages. If your host cannot establish those guarantees, do not enable this path. No SMS carrier SDK or subscription is bundled.

## Native controls or both methods

Implement `Transport` in [snappy_approval.py](snappy_approval.py). Advertise `private`, `authenticated-human` and only supported methods. Call `discover(transport, active)` before selection. With `action`, send the supplied labels and opaque callback values intact. Return verified `Event` objects with kind `action`, the selected value and the exact prompt ID as `reply_to`. Acknowledge the callback or raise; remove controls on close. [TelegramTransport](telegram_start.py) is the reference. With `text`, the action map is empty: send the prompt verbatim and return exact text. No platform-specific approval logic belongs in the printer driver.

## What a decision means

The maker confirms physical attendance throughout the print, bed clearance, all four loads, queue and reviewed slice/startup macros. Only an exact positive action or `PRINT` plus the fresh displayed code can start the job. Wrong, ambiguous or cancelled decisions stop the attempt. Expiry is 60 seconds from preflight including all final checks. Slow delivery requires a new preflight, never a longer-lived code or automatic fallback. After the final decision, use physical controls for emergency stops.

The adapter rechecks identity, staged bytes, queue, telemetry and authorization. It records consumption before dispatch and rechecks route, configuration, preflight and expiry after the disk write. A start is sent at most once per receipt. A missing response or unverified filename requires direct inspection, not an automatic retry. These checks are not a hardware interlock. Keep the trusted worker, files and printer isolated from untrusted local code.
