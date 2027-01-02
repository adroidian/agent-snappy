#!/usr/bin/env python3
"""Private model-usage log and the `agent-snappy usage` summary.

Each model response appends one JSON line with token counts, latency and ids.
Prompts, replies, audio and tool arguments are never written.
Default file: ~/snappy-data/usage.jsonl (mode 0600).
Config (environment or the Sprite's sprite.env):
  USAGE_LOG=on|off            default on
  USAGE_LOG_PATH=<path>       default ~/snappy-data/usage.jsonl
  USAGE_PRICE_TABLE=<path>    optional JSON price table (USD per 1M tokens)
"""
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PRICES = {
    # USD per 1M tokens. Source: OpenAI model pages, read Jan 2, 2027.
    "gpt-6.2-sol": {"input": 2.00, "cached_input": 0.10, "cache_write": 2.50, "output": 10.00},
    "gpt-4o-mini": {"input": 0.15, "cached_input": 0.075, "cache_write": 0.15, "output": 0.60},
}


def _truthy(v, default=True):
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip().lower() not in ("0", "off", "false", "no", "disabled")


def usage_log_path() -> Path:
    raw = (os.environ.get("USAGE_LOG_PATH") or "").strip()
    if raw:
        return Path(os.path.expanduser(raw))
    return Path.home() / "snappy-data" / "usage.jsonl"


def usage_log_enabled() -> bool:
    return _truthy(os.environ.get("USAGE_LOG"), True)


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def usage_record(resp: dict, latency_ms: float, session_id: str = "", turn_id: str = "", model_fallback: str = "") -> dict:
    u = resp.get("usage") or {}
    in_details = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
    out_details = u.get("output_tokens_details") or u.get("completion_tokens_details") or {}
    prompt = _int(u.get("input_tokens", u.get("prompt_tokens")))
    completion = _int(u.get("output_tokens", u.get("completion_tokens")))
    total = _int(u.get("total_tokens"))
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    return {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "session_id": session_id or None,
        "turn_id": turn_id or None,
        "response_id": resp.get("id"),
        "model": resp.get("model") or model_fallback or None,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_tokens": _int(in_details.get("cached_tokens")) or 0,
        "cache_write_tokens": _int(in_details.get("cache_write_tokens")) or 0,
        "reasoning_tokens": _int(out_details.get("reasoning_tokens")),
        "latency_ms": int(round(latency_ms)),
    }


def log_usage(resp: dict, latency_ms: float, session_id: str = "", turn_id: str = "", model_fallback: str = "") -> bool:
    """Append one usage line. Never raises: logging must not break a turn."""
    try:
        if not usage_log_enabled() or not isinstance(resp, dict):
            return False
        path = usage_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        line = json.dumps(usage_record(resp, latency_ms, session_id, turn_id, model_fallback), separators=(",", ":")) + "\n"
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except Exception as exc:  # pragma: no cover - defensive
        print(f"usage log skipped: {type(exc).__name__}", file=sys.stderr)
        return False


def load_prices(path: str | None = None) -> dict:
    prices = {k: dict(v) for k, v in DEFAULT_PRICES.items()}
    p = path or (os.environ.get("USAGE_PRICE_TABLE") or "").strip()
    if p:
        extra = json.loads(Path(os.path.expanduser(p)).read_text())
        for model, row in (extra.get("models") or extra).items():
            prices[model] = {**prices.get(model, {}), **row}
    return prices


def estimate_cost(row: dict, prices: dict):
    price = prices.get(row.get("model") or "")
    if not price:
        return None
    prompt = row.get("prompt_tokens") or 0
    cached = min(row.get("cached_tokens") or 0, prompt)
    writes = min(row.get("cache_write_tokens") or 0, max(prompt - cached, 0))
    plain = max(prompt - cached - writes, 0)
    completion = row.get("completion_tokens") or 0
    return (
        plain * price.get("input", 0)
        + cached * price.get("cached_input", price.get("input", 0))
        + writes * price.get("cache_write", price.get("input", 0))
        + completion * price.get("output", 0)
    ) / 1_000_000


def read_records(path: Path) -> list:
    rows = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def summarize(rows: list, prices: dict) -> dict:
    def bucket():
        return {"responses": 0, "turns": set(), "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "latency_ms": 0, "estimated_cost_usd": 0.0, "unpriced_responses": 0}
    days, months = defaultdict(bucket), defaultdict(bucket)
    for r in rows:
        ts = str(r.get("ts") or "")
        if len(ts) < 10:
            continue
        for table, key in ((days, ts[:10]), (months, ts[:7])):
            b = table[key]
            b["responses"] += 1
            if r.get("turn_id"):
                b["turns"].add(r["turn_id"])
            for f in ("prompt_tokens", "cached_tokens", "completion_tokens", "total_tokens", "latency_ms"):
                b[f] += r.get(f) or 0
            c = estimate_cost(r, prices)
            if c is None:
                b["unpriced_responses"] += 1
            else:
                b["estimated_cost_usd"] += c
    def finish(table):
        out = {}
        for k in sorted(table):
            b = dict(table[k])
            b["turns"] = len(b["turns"])
            b["estimated_cost_usd"] = round(b["estimated_cost_usd"], 6)
            out[k] = b
        return out
    return {"days": finish(days), "months": finish(months)}


def format_summary(summary: dict, path: Path) -> str:
    lines = [f"Usage log: {path}"]
    cols = ("responses", "turns", "prompt_tokens", "cached_tokens", "completion_tokens", "total_tokens", "estimated_cost_usd")
    for title, key in (("By day (UTC)", "days"), ("By month (UTC)", "months")):
        lines.append("")
        lines.append(title)
        lines.append(f"{'period':<10} " + " ".join(f"{c:>17}" for c in cols))
        if not summary[key]:
            lines.append("(no usage recorded)")
        for period, b in summary[key].items():
            lines.append(f"{period:<10} " + " ".join(f"{b[c]:>17}" for c in cols))
            if b["unpriced_responses"]:
                lines.append(f"{'':<10} {b['unpriced_responses']} response(s) used a model with no price in the table")
    lines.append("")
    lines.append("Costs are estimates from the price table (USD per 1M tokens), not a bill.")
    return "\n".join(lines)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="agent-snappy usage", description="Sum private model usage by day and month.")
    ap.add_argument("--file", help="usage JSONL path (default USAGE_LOG_PATH or ~/snappy-data/usage.jsonl)")
    ap.add_argument("--prices", help="JSON price table, USD per 1M tokens")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    a = ap.parse_args(argv)
    path = Path(os.path.expanduser(a.file)) if a.file else usage_log_path()
    summary = summarize(read_records(path), load_prices(a.prices))
    summary["file"] = str(path)
    print(json.dumps(summary, indent=2) if a.json else format_summary(summary, path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
