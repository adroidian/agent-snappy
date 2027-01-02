#!/usr/bin/env python3
"""Offline tests for portable config, OWNER_NAME persona, AI endpoint routing,
device-code pairing security, and doctor CLI."""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENT_TURN_PATH = ROOT / "live" / "sprite" / "agent_turn.py"
PAIR_SERVER_PATH = ROOT / "live" / "sprite" / "pair_server.py"


def _load_agent_turn(env_overrides: dict):
    old = {k: os.environ.get(k) for k in env_overrides}
    # Clear keys that could leak from host env
    for k in ("OWNER_NAME", "SNAPPY_OWNER_NAME", "AI_GATEWAY_URL", "AI_GATEWAY_CONNECTION",
              "OPENAI_API_KEY", "OPENAI_BASE_URL", "AI_MODEL", "SNAPPY_SPRITE_ENV_FILE"):
        old.setdefault(k, os.environ.get(k))
        os.environ.pop(k, None)
    os.environ["SNAPPY_SPRITE_ENV_FILE"] = "/nonexistent/sprite.env"
    for k, v in env_overrides.items():
        if v is not None:
            os.environ[k] = v
    try:
        spec = importlib.util.spec_from_file_location("agent_turn_test_" + str(time.time_ns()), AGENT_TURN_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class TestPortableAgentTurn(unittest.TestCase):
    def test_default_owner_is_generic_sire(self):
        mod = _load_agent_turn({})
        self.assertEqual(mod.OWNER_DISPLAY, "sire")
        self.assertNotIn("Aaron", mod.SYSTEM_PROMPT)
        self.assertIn("(sire)", mod.SYSTEM_PROMPT)

    def test_custom_owner_name_in_prompt_and_flattery(self):
        mod = _load_agent_turn({"OWNER_NAME": "Test Stranger"})
        self.assertEqual(mod.OWNER_DISPLAY, "Test Stranger")
        self.assertIn("(Test Stranger)", mod.SYSTEM_PROMPT)
        self.assertNotIn("Aaron", mod.SYSTEM_PROMPT)
        state = {"turns": [], "used_addresses": [], "flattery_count": 0}
        fl = mod.select_flattery(state, "hello")
        self.assertIn("Test Stranger's", fl["theme"])
        styled = mod.style_reply(state, fl, "Dear Test Stranger, your genius is dazzling! The plate is ready.")
        self.assertNotIn("Dear Test Stranger", styled)

    def test_ai_endpoint_modes(self):
        m_unconf = _load_agent_turn({})
        with self.assertRaises(RuntimeError):
            m_unconf.resolve_ai_endpoint()

        m_conn = _load_agent_turn({"AI_GATEWAY_CONNECTION": "conn123"})
        url, hdrs, mode = m_conn.resolve_ai_endpoint()
        self.assertEqual(mode, "fly-gateway-connection")
        self.assertEqual(url, "http://sprite.internal/v1/gateway/openai/conn123/v1/responses")
        self.assertNotIn("Authorization", hdrs)

        m_url = _load_agent_turn({"AI_GATEWAY_URL": "https://gw.example.com/v1"})
        url, hdrs, mode = m_url.resolve_ai_endpoint()
        self.assertEqual(mode, "fly-gateway-url")
        self.assertEqual(url, "https://gw.example.com/v1/responses")

        m_oai = _load_agent_turn({"OPENAI_API_KEY": "sk-test-dummy", "AI_MODEL": "gpt-4o-mini"})
        url, hdrs, mode = m_oai.resolve_ai_endpoint()
        self.assertEqual(mode, "openai-api-key")
        self.assertEqual(url, "https://api.openai.com/v1/responses")
        self.assertEqual(hdrs.get("Authorization"), "Bearer sk-test-dummy")
        self.assertEqual(m_oai.MODEL, "gpt-4o-mini")


class TestConfigAndDoctor(unittest.TestCase):
    def test_config_mjs_parsing_and_env_override(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / "snappy.env"
            env_file.write_text(
                'OWNER_NAME="Test Stranger"\n'
                'SPRITE_ORG=demo-org\n'
                'SPRITE_NAME=demo-sprite\n'
                'FILAMENT_SLOTS=1:PLA:White,2:PETG:#112233\n',
                encoding="utf-8",
            )
            js = (
                "import { resolveConfig } from './live/config.mjs';"
                "const c = resolveConfig({ configPath: process.argv[1], env: { OWNER_NAME: 'Override Name' } });"
                "console.log(JSON.stringify({ owner: c.ownerName, org: c.spriteOrg, sprite: c.spriteName, slots: c.filamentSlots }));"
            )
            p = subprocess.run(["node", "-e", js, str(env_file)], cwd=ROOT, capture_output=True, text=True, check=True)
            out = json.loads(p.stdout.strip())
            self.assertEqual(out["owner"], "Override Name")
            self.assertEqual(out["org"], "demo-org")
            self.assertEqual(out["sprite"], "demo-sprite")
            self.assertEqual(len(out["slots"]), 2)
            self.assertEqual(out["slots"][1]["color_hex"], "#112233")

    def test_doctor_reports_missing_config_and_skips_printer(self):
        with tempfile.TemporaryDirectory() as td:
            empty_env = Path(td) / "empty.env"
            empty_env.write_text("# empty\n", encoding="utf-8")
            p = subprocess.run(
                ["node", "live/doctor.mjs", "--config", str(empty_env), "--json", "--skip-model"],
                cwd=ROOT, capture_output=True, text=True,
                env={k: v for k, v in os.environ.items() if not k.startswith(("SPRITE_", "SNAPPY_", "PRINTER_", "OWNER_", "AI_", "OPENAI_"))},
            )
            self.assertNotEqual(p.returncode, 0)
            rep = json.loads(p.stdout)
            by_id = {c["id"]: c for c in rep["checks"]}
            self.assertEqual(by_id["config"]["status"], "FAIL")
            self.assertEqual(by_id["printer"]["status"], "SKIP")
            self.assertEqual(by_id["filament"]["status"], "SKIP")
            self.assertEqual(by_id["camera"]["status"], "SKIP")


class TestDeviceCodePairing(unittest.TestCase):
    def test_pairing_single_use_and_0600_secret(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / "sprite.env"
            secret_file = Path(td) / "pair.secret"
            proc = subprocess.Popen(
                [
                    sys.executable, str(PAIR_SERVER_PATH),
                    "--port", "0",
                    "--ttl", "120",
                    "--env-file", str(env_file),
                    "--secret-file", str(secret_file),
                    "--install-root", "/tmp/test-root",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                ready = json.loads(proc.stdout.readline().strip())
                port = ready["port"]
                sid = ready["session_id"]
                code = ready["user_code"]
                poll_tok = ready["poll_token"]
                base = f"http://127.0.0.1:{port}"

                # Wrong poll token -> 403
                req_bad_poll = urllib.request.Request(
                    f"{base}/api/pair/poll?session={sid}",
                    headers={"X-Poll-Token": "wrong"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad_poll, timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # Wrong user code -> 400
                req_bad_code = urllib.request.Request(
                    f"{base}/api/pair/confirm",
                    data=json.dumps({"code": "AAAA-0000"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad_code, timeout=5)
                self.assertEqual(ctx.exception.code, 400)

                # Valid confirmation -> 200
                req_ok = urllib.request.Request(
                    f"{base}/api/pair/confirm",
                    data=json.dumps({
                        "code": code,
                        "owner_name": "Test Stranger",
                        "printer_url": "",
                        "ai_gateway": "test-conn-id",
                    }).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_ok, timeout=5) as r:
                    self.assertEqual(r.status, 200)

                # Single-use replay -> 410
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_ok, timeout=5)
                self.assertEqual(ctx.exception.code, 410)

                # Poll with valid token collects config + secret once
                req_poll = urllib.request.Request(
                    f"{base}/api/pair/poll?session={sid}",
                    headers={"X-Poll-Token": poll_tok},
                )
                with urllib.request.urlopen(req_poll, timeout=5) as r:
                    polled = json.loads(r.read().decode())
                self.assertEqual(polled["status"], "paired")
                self.assertEqual(polled["config"]["owner_name"], "Test Stranger")
                self.assertTrue(len(polled["config"]["pair_secret"]) >= 32)

                # Check 0600 permissions on both files
                self.assertEqual(stat.S_IMODE(secret_file.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
                self.assertIn("OWNER_NAME=Test Stranger", env_file.read_text(encoding="utf-8"))
            finally:
                proc.terminate()
                if proc.stdout: proc.stdout.close()
                if proc.stderr: proc.stderr.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


class TestDoctorPrinter(unittest.TestCase):
    def test_docs_use_runnable_install_command(self):
        for name in ("README.md", "live/README.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            for cmd in ("init", "pair", "doctor", "start"):
                self.assertIn("npx -y github:adroidian/agent-snappy " + cmd, text)
        self.assertIn("## Printer Troubleshooting", (ROOT / "live/README.md").read_text(encoding="utf-8"))

    def run_doctor_against(self, mode):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, code, body, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if mode == "offline":
                    return self.send(503, b"{}")
                if self.path == "/printer/info":
                    return self.send(200, json.dumps({"result": {"state": "ready"}}).encode())
                if self.path.startswith("/printer/objects/query"):
                    status = {
                        "filament_motion_sensor e0_filament": {"filament_detected": True},
                        "print_task_config": {"filament_type": ["PLA"], "filament_color_rgba": ["D81B60FF"]},
                    }
                    return self.send(200, json.dumps({"result": {"status": status}}).encode())
                if self.path == "/server/files/camera/monitor.jpg" and mode != "camera":
                    return self.send(200, b"\xff\xd8" + b"x" * 2048, "image/jpeg")
                return self.send(200, b"<html>" + b"x" * 2048 + b"</html>", "text/html")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                env_file = Path(td) / "snappy.env"
                slots = "1:PLA Silk:#D81B60"
                if mode == "mismatch":
                    slots = "1:PLA Silk:#39FF14,2:PETG:#000000"
                env_file.write_text(
                    f"PRINTER_MOONRAKER_URL=http://127.0.0.1:{server.server_address[1]}\n"
                    f'FILAMENT_SLOTS="{slots}"\n'
                    f"SPRITE_BIN={Path(td) / 'no-sprite'}\n",
                    encoding="utf-8",
                )
                prefixes = ("SPRITE_", "SNAPPY_", "PRINTER_", "FILAMENT_", "OWNER_", "AI_", "OPENAI_")
                env = {k: v for k, v in os.environ.items() if not k.startswith(prefixes)}
                p = subprocess.run(
                    ["node", "live/doctor.mjs", "--config", str(env_file), "--json", "--skip-model"],
                    cwd=ROOT, capture_output=True, text=True, env=env, timeout=40,
                )
                return {c["id"]: c for c in json.loads(p.stdout)["checks"]}
        finally:
            server.shutdown()
            server.server_close()

    def test_u1_camera_and_matching_filament(self):
        c = self.run_doctor_against("ok")
        self.assertEqual(c["printer"]["status"], "PASS")
        self.assertEqual(c["filament"]["status"], "PASS")
        self.assertEqual(c["camera"]["status"], "PASS")

    def test_printer_failure_hints(self):
        c = self.run_doctor_against("offline")
        self.assertEqual(c["printer"]["status"], "FAIL")
        for word in ("DHCP", "7125", "VLAN", "asleep"):
            self.assertIn(word, c["printer"]["hint"])

    def test_filament_and_camera_failure_hints(self):
        c = self.run_doctor_against("mismatch")
        self.assertEqual(c["filament"]["status"], "WARN")
        self.assertIn("FILAMENT_SLOTS", c["filament"]["hint"])
        self.assertIn("slot 2 is empty", c["filament"]["detail"])
        c = self.run_doctor_against("camera")
        self.assertEqual(c["camera"]["status"], "WARN")
        self.assertIn("/server/files/camera/monitor.jpg", c["camera"]["hint"])


if __name__ == "__main__":
    unittest.main()
