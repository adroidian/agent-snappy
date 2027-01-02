import json, sys, traceback
from pathlib import Path

def main():
    req = json.loads(Path(sys.argv[1]).read_text())
    out = Path(req["result_path"])
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("slice_hosted", Path(__file__).with_name("slice_hosted.py"))
        sh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sh)
        # Sane per-attempt limit: successful slices finished within 152 s; longer runs were
        # tree-support cases that timed out or ran out of memory. slice_parts retries once on safer settings.
        sh.TIMEOUT = min(int(req.get("timeout") or 300), 420)
        res = sh.slice_parts(req["parts"], req["revision"], enable_supports=req.get("enable_supports"), settings=req.get("settings"), timeout=sh.TIMEOUT)
    except Exception as exc:
        res = {"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-800:]}
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(res))
    tmp.replace(out)

if __name__ == "__main__":
    main()
