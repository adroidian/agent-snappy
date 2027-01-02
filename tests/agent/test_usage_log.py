#!/usr/bin/env python3
"""Private usage logging: fields, permissions, opt-out, and day/month summaries."""
import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
USAGE = ROOT / "live" / "sprite" / "usage_log.py"


def load():
    spec = importlib.util.spec_from_file_location("usage_log_test", USAGE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RESP = {
    "id": "resp_123",
    "model": "gpt-6.2-sol",
    "output": [{"type": "message", "content": [{"type": "output_text", "text": "SECRET REPLY"}]}],
    "usage": {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100,
              "input_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 0},
              "output_tokens_details": {"reasoning_tokens": 20}},
}


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "snappy-data" / "usage.jsonl"
        self.old = {k: os.environ.get(k) for k in ("USAGE_LOG", "USAGE_LOG_PATH", "USAGE_PRICE_TABLE")}
        os.environ["USAGE_LOG_PATH"] = str(self.path)
        os.environ.pop("USAGE_LOG", None)
        os.environ.pop("USAGE_PRICE_TABLE", None)
        self.mod = load()

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_logs_usage_without_content_and_private_mode(self):
        self.assertTrue(self.mod.log_usage(RESP, 1234.5, "sess-1", "turn-1"))
        row = json.loads(self.path.read_text().splitlines()[0])
        self.assertEqual(row["model"], "gpt-6.2-sol")
        self.assertEqual(row["prompt_tokens"], 1000)
        self.assertEqual(row["completion_tokens"], 100)
        self.assertEqual(row["total_tokens"], 1100)
        self.assertEqual(row["cached_tokens"], 400)
        self.assertEqual(row["latency_ms"], 1234)
        self.assertEqual(row["turn_id"], "turn-1")
        self.assertEqual(row["session_id"], "sess-1")
        self.assertTrue(row["ts"].endswith("Z"))
        self.assertNotIn("SECRET", self.path.read_text())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_default_path(self):
        os.environ.pop("USAGE_LOG_PATH")
        self.assertEqual(self.mod.usage_log_path(), Path.home() / "snappy-data" / "usage.jsonl")

    def test_disabled_by_config(self):
        os.environ["USAGE_LOG"] = "off"
        self.assertFalse(self.mod.log_usage(RESP, 10))
        self.assertFalse(self.path.exists())

    def test_logging_error_does_not_raise(self):
        os.environ["USAGE_LOG_PATH"] = str(self.path.parent)  # parent is a dir after mkdir? use file as dir
        blocker = Path(self.tmp.name) / "file"
        blocker.write_text("x")
        os.environ["USAGE_LOG_PATH"] = str(blocker / "usage.jsonl")
        self.assertFalse(self.mod.log_usage(RESP, 10))

    def test_chat_completions_field_names(self):
        rec = self.mod.usage_record({"model": "m", "usage": {"prompt_tokens": 5, "completion_tokens": 2}}, 1)
        self.assertEqual((rec["prompt_tokens"], rec["completion_tokens"], rec["total_tokens"]), (5, 2, 7))

    def test_summary_by_day_and_month_with_cost(self):
        rows = [
            {"ts": "2026-12-30T10:00:00Z", "turn_id": "a", "model": "gpt-6.2-sol", "prompt_tokens": 1_000_000,
             "cached_tokens": 0, "completion_tokens": 0, "total_tokens": 1_000_000},
            {"ts": "2026-12-30T11:00:00Z", "turn_id": "a", "model": "gpt-6.2-sol", "prompt_tokens": 1_000_000,
             "cached_tokens": 1_000_000, "completion_tokens": 100_000, "total_tokens": 1_100_000},
            {"ts": "2027-01-01T00:00:00Z", "turn_id": "b", "model": "unknown-model", "prompt_tokens": 10,
             "completion_tokens": 1, "total_tokens": 11},
        ]
        s = self.mod.summarize(rows, self.mod.load_prices())
        d = s["days"]["2026-12-30"]
        self.assertEqual(d["responses"], 2)
        self.assertEqual(d["turns"], 1)
        self.assertAlmostEqual(d["estimated_cost_usd"], 2.0 + 0.10 + 1.0, places=6)
        self.assertEqual(s["months"]["2026-12"]["responses"], 2)
        self.assertEqual(s["months"]["2027-01"]["unpriced_responses"], 1)

    def test_custom_price_table(self):
        p = Path(self.tmp.name) / "prices.json"
        p.write_text(json.dumps({"models": {"unknown-model": {"input": 1, "output": 2}}}))
        prices = self.mod.load_prices(str(p))
        self.assertIn("gpt-6.2-sol", prices)
        self.assertEqual(self.mod.estimate_cost({"model": "unknown-model", "prompt_tokens": 1_000_000}, prices), 1)

    def test_agent_turn_records_usage(self):
        src = (ROOT / "live" / "sprite" / "agent_turn.py").read_text()
        self.assertIn("_record_usage(data", src)
        self.assertIn('USAGE_CONTEXT["turn_id"] = turn_id', src)


if __name__ == "__main__":
    unittest.main()
