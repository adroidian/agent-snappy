#!/usr/bin/env python3
"""Agent Snappy 95 — Sprite-side device-code pairing server.

Serves a short-lived (10 min), single-use pairing confirmation page on the Sprite.
Exchanges a cryptographically random pair_secret (stored 0600) with the local bridge
authenticated via a separate poll_token that never appears in browser URLs.
Never prints secrets, tokens, or API keys.
"""
import argparse
import html
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
TTL_SECONDS = 600


def make_user_code() -> str:
    chars = "".join(secrets.choice(ALPHABET) for _ in range(8))
    return f"{chars[:4]}-{chars[4:]}"


def normalize_code(raw: str) -> str:
    clean = "".join(ch for ch in str(raw or "").upper() if ch.isalnum())
    if len(clean) == 8:
        return f"{clean[:4]}-{clean[4:]}"
    return clean


def write_0600(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    finally:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def merge_env_file(path: Path, updates: dict) -> None:
    existing = {}
    if path.is_file():
        try:
            for raw in path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                existing[k.strip()] = v.strip()
        except OSError:
            pass
    for k, v in updates.items():
        if v is not None and str(v) != "":
            existing[k] = str(v)
    lines = ["# Updated by Agent Snappy 95 device-code pairing (mode 0600)"]
    for k, v in existing.items():
        lines.append(f"{k}={v}")
    write_0600(path, "\n".join(lines) + "\n")


def render_pair_html(state: dict, error_msg: str = "", done: bool = False) -> str:
    owner = html.escape(state.get("default_owner", ""))
    printer = html.escape(state.get("default_printer", ""))
    gateway = html.escape(state.get("default_gateway", ""))
    model = html.escape(state.get("default_model", ""))
    sid = html.escape(state["session_id"])
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    if done:
        body = """
        <div class="ok">
          <h2>Workshop Paired!</h2>
          <p>Splendid work, sire. Your local bridge now holds a fresh 0600 secret and your configuration is saved. You may close this tab and return to your terminal.</p>
        </div>
        """
    else:
        body = f"""
        <p class="lead">Enter the 8-character code displayed by your local Agent Snappy bridge to pair this Sprite.</p>
        {err_html}
        <form method="POST" action="/pair">
          <input type="hidden" name="session" value="{sid}">
          <label>Pairing Code (from your terminal)
            <input name="code" required placeholder="XXXX-XXXX" autocomplete="off" style="text-transform:uppercase;letter-spacing:2px;font-weight:700;">
          </label>
          <label>Your Name (who should Snappy flatter? Leave blank for "sire")
            <input name="owner_name" value="{owner}" placeholder="e.g. Alex">
          </label>
          <label>Snapmaker U1 Moonraker URL (optional — leave blank for simulator-only)
            <input name="printer_url" value="{printer}" placeholder="http://192.168.1.50">
          </label>
          <label>Fly Sprites AI Gateway Connection ID or URL (leave blank if using OpenAI key)
            <input name="ai_gateway" value="{gateway}" placeholder="connector-id or http://sprite.internal/...">
          </label>
          <label>OpenAI API Key (optional; stored 0600 on Sprite only, never echoed)
            <input name="openai_api_key" type="password" autocomplete="new-password" placeholder="sk-...">
          </label>
          <label>AI Model (optional)
            <input name="ai_model" value="{model}" placeholder="gpt-6.2-sol or gpt-4o-mini">
          </label>
          <button type="submit">Confirm &amp; Pair Workshop</button>
        </form>
        """
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Agent Snappy 95 — Pair Workshop</title>
<style>
  body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#102644;font-family:Tahoma,Verdana,sans-serif;color:#182e3b;padding:16px}}
  .win{{width:min(460px,100%);background:#dedfd8;border:3px solid;border-color:#fff #3d4d49 #3d4d49 #fff;box-shadow:8px 10px 0 #07122299}}
  .bar{{background:#102644;color:#fff;padding:8px 12px;font-weight:700;display:flex;justify-content:space-between}}
  .body{{padding:16px;background:#fff2cf}}
  .lead{{margin:0 0 12px;font-size:14px}}
  label{{display:block;font-size:13px;font-weight:700;margin:10px 0 4px}}
  input{{width:100%;box-sizing:border-box;padding:8px;font:inherit;border:2px solid;border-color:#4f605c #fff #fff #4f605c;background:#fff}}
  button{{margin-top:14px;width:100%;padding:10px;font:inherit;font-weight:700;background:#a8fa46;color:#102644;border:3px solid;border-color:#fff #4f605c #4f605c #fff;cursor:pointer}}
  .err{{background:#ffe0ea;border:2px solid #ff449a;padding:8px;margin-bottom:10px;font-size:13px;font-weight:700}}
  .ok{{background:#e6ffd1;border:2px solid #03735e;padding:12px}}
</style></head>
<body><div class="win"><div class="bar"><span>Agent Snappy 95 — Device Pairing</span><span>10 min TTL</span></div><div class="body">{body}</div></div></body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--ttl", type=int, default=TTL_SECONDS)
    ap.add_argument("--env-file", default=str(Path.home() / ".config" / "agent-snappy" / "sprite.env"))
    ap.add_argument("--secret-file", default=str(Path.home() / ".config" / "agent-snappy" / "pair.secret"))
    ap.add_argument("--install-root", default="/home/sprite/workshop")
    ap.add_argument("--default-owner", default="")
    ap.add_argument("--default-printer", default="")
    ap.add_argument("--default-gateway", default="")
    ap.add_argument("--default-model", default="")
    ap.add_argument("--state-file", default="")
    args = ap.parse_args()

    now = time.time()
    state = {
        "session_id": secrets.token_urlsafe(12),
        "user_code": make_user_code(),
        "poll_token": secrets.token_urlsafe(24),
        "created_at": now,
        "expires_at": now + max(30, min(args.ttl, 900)),
        "status": "pending",  # pending -> paired -> collected | expired
        "paired_payload": None,
        "default_owner": args.default_owner,
        "default_printer": args.default_printer,
        "default_gateway": args.default_gateway,
        "default_model": args.default_model,
    }
    lock = threading.Lock()
    stop_event = threading.Event()
    env_path = Path(args.env_file)
    secret_path = Path(args.secret_file)
    install_root = args.install_root.rstrip("/")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass  # Never log request params or tokens

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if u.path in ("/", "/pair"):
                with lock:
                    if time.time() > state["expires_at"]:
                        state["status"] = "expired"
                        return self._send(410, b"Pairing code expired.", "text/plain; charset=utf-8")
                    if state["status"] in ("paired", "collected"):
                        return self._send(410, b"Pairing code already used.", "text/plain; charset=utf-8")
                    html_doc = render_pair_html(state).encode("utf-8")
                return self._send(200, html_doc, "text/html; charset=utf-8")

            if u.path == "/api/pair/poll":
                tok = self.headers.get("X-Poll-Token") or ""
                sid = (qs.get("session") or [""])[0]
                if not secrets.compare_digest(tok, state["poll_token"]) or not secrets.compare_digest(sid, state["session_id"]):
                    return self._send(403, json.dumps({"ok": False, "error": "forbidden"}).encode(), "application/json")
                with lock:
                    if time.time() > state["expires_at"] and state["status"] == "pending":
                        state["status"] = "expired"
                    st = state["status"]
                    if st == "paired":
                        payload = state["paired_payload"]
                        state["paired_payload"] = None
                        state["status"] = "collected"
                        stop_event.set()
                        return self._send(200, json.dumps({"ok": True, "status": "paired", "config": payload}).encode(), "application/json")
                    return self._send(200, json.dumps({"ok": True, "status": st}).encode(), "application/json")

            return self._send(404, b"Not found", "text/plain; charset=utf-8")

        def do_POST(self):
            u = urlparse(self.path)
            if u.path not in ("/pair", "/api/pair/confirm"):
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 65536:
                return self._send(400, b"Invalid body", "text/plain; charset=utf-8")
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                try:
                    data = json.loads(raw)
                except ValueError:
                    return self._send(400, b"Invalid JSON", "text/plain; charset=utf-8")
            else:
                parsed = parse_qs(raw)
                data = {k: (v[0] if v else "") for k, v in parsed.items()}

            is_json = "application/json" in ctype or u.path == "/api/pair/confirm"
            with lock:
                if time.time() > state["expires_at"]:
                    state["status"] = "expired"
                    if is_json:
                        return self._send(410, json.dumps({"ok": False, "error": "expired"}).encode(), "application/json")
                    return self._send(410, render_pair_html(state, "This pairing code has expired.").encode(), "text/html; charset=utf-8")
                if state["status"] != "pending":
                    if is_json:
                        return self._send(410, json.dumps({"ok": False, "error": "already_used"}).encode(), "application/json")
                    return self._send(410, render_pair_html(state, "This pairing code has already been used.").encode(), "text/html; charset=utf-8")

                submitted = normalize_code(data.get("code", ""))
                if not secrets.compare_digest(submitted, state["user_code"]):
                    if is_json:
                        return self._send(400, json.dumps({"ok": False, "error": "invalid_code"}).encode(), "application/json")
                    return self._send(400, render_pair_html(state, "Pairing code did not match. Check your terminal and try again.").encode(), "text/html; charset=utf-8")

                owner_name = str(data.get("owner_name") or "").strip()
                printer_url = str(data.get("printer_url") or "").strip().rstrip("/")
                ai_gateway = str(data.get("ai_gateway") or "").strip()
                openai_key = str(data.get("openai_api_key") or "").strip()
                ai_model = str(data.get("ai_model") or "").strip()

                pair_secret = secrets.token_urlsafe(32)
                write_0600(secret_path, pair_secret + "\n")

                env_updates = {
                    "OWNER_NAME": owner_name,
                    "AI_MODEL": ai_model,
                    "SNAPPY_LIVE_ROOT": f"{install_root}/snappy-live",
                    "SNAPPY_KIT_DIR": f"{install_root}/snappy",
                    "SNAPPY_KIT_PYTHON": f"{install_root}/snappy/.venv/bin/python",
                    "SNAPPY_VOICE_PYTHON": f"{install_root}/voice/.venv/bin/python",
                    "SNAPPY_VOICE_DEPS": f"{install_root}/voice-deps/site",
                    "SNAPPY_ORCA_DIR": f"{install_root}/orca",
                    "SNAPPY_STT_MODEL_DIR": f"{install_root}/voice/models/faster-whisper-base",
                }
                if ai_gateway.startswith("http://") or ai_gateway.startswith("https://"):
                    env_updates["AI_GATEWAY_URL"] = ai_gateway
                elif ai_gateway:
                    env_updates["AI_GATEWAY_CONNECTION"] = ai_gateway
                if openai_key:
                    env_updates["OPENAI_API_KEY"] = openai_key
                merge_env_file(env_path, env_updates)

                state["paired_payload"] = {
                    "owner_name": owner_name,
                    "printer_url": printer_url,
                    "ai_gateway_url": env_updates.get("AI_GATEWAY_URL", ""),
                    "ai_gateway_connection": env_updates.get("AI_GATEWAY_CONNECTION", ""),
                    "ai_model": ai_model,
                    "install_root": install_root,
                    "remote_env_file": str(env_path),
                    "pair_secret": pair_secret,
                }
                state["status"] = "paired"

            if is_json:
                return self._send(200, json.dumps({"ok": True, "status": "paired"}).encode(), "application/json")
            return self._send(200, render_pair_html(state, done=True).encode("utf-8"), "text/html; charset=utf-8")

    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    srv.timeout = 0.5

    ready_info = {
        "event": "pair_ready",
        "session_id": state["session_id"],
        "user_code": state["user_code"],
        "poll_token": state["poll_token"],
        "port": srv.server_address[1],
        "expires_in": int(state["expires_at"] - time.time()),
    }
    if args.state_file:
        write_0600(Path(args.state_file), json.dumps(ready_info) + "\n")
    print(json.dumps(ready_info), flush=True)

    try:
        while not stop_event.is_set() and time.time() < state["expires_at"]:
            srv.handle_request()
        # Drain one final beat so the poll response flushes cleanly
        time.sleep(0.2)
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
