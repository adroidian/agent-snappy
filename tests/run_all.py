#!/usr/bin/env python3
"""Run Agent Snappy's offline tests from any working directory."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
GROUPS = ("printer", "slicer", "cad", "agent", "kit")
SCRIPTS = {"test_mcp_roundtrip", "test_workshop", "test_recipe"}


def child():
    """Run in a separate process so test modules and their imports stay isolated."""
    spec = json.loads(sys.argv[2])
    path = Path(spec["path"])
    sys.argv = [str(path)] + (["-v"] if spec["verbose"] else [])
    sys.path[0] = str(path.parent)
    for p in reversed(spec["paths"]):
        sys.path.insert(0, p)
    if path.stem in SCRIPTS:
        import runpy
        runpy.run_path(str(path), run_name="__main__")
        return
    import unittest
    suite = unittest.defaultTestLoader.loadTestsFromName(path.stem)
    result = unittest.TextTestRunner(verbosity=2 if spec["verbose"] else 1).run(suite)
    # Print a machine-readable summary after the normal unittest output.
    print("SNAPPY_TEST_COUNTS " + json.dumps({
        "run": result.testsRun,
        "skipped": len(result.skipped),
        "failed": len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses),
    }), flush=True)
    sys.exit(0 if result.wasSuccessful() else 1)


def paths_for(path):
    dirs = [path.parent, ROOT, ROOT / "printer", ROOT / "slicer"]
    dirs += [TESTS / g for g in GROUPS]
    if path.name == "test_recipe.py":
        dirs.insert(0, ROOT / "recipes" / "first_snow")
    elif path.name == "test_rain.py":
        dirs.insert(0, ROOT / "recipes" / "first_rain")
    return [str(p) for p in dict.fromkeys(dirs)]


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="The live end-to-end test, tests/agent/e2e-test.mjs, is never run here.",
    )
    parser.add_argument("selectors", nargs="*", help="Groups or test names, e.g. printer test_plate")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show individual unittest results")
    parser.add_argument("--list", action="store_true", help="List tests without running them")
    parser.add_argument("-W", dest="warnings", action="append", default=[], help="Python warning filter")
    parser.add_argument("-j", "--jobs", type=int, default=1, help="Number of test files to run concurrently")
    args = parser.parse_args()

    all_tests = sorted(p for g in GROUPS for p in (TESTS / g).glob("test_*.py"))
    selected = []
    if not args.selectors:
        selected = all_tests
    else:
        for selector in args.selectors:
            name = Path(selector).stem if selector.endswith(".py") else selector
            matches = [
                p for p in all_tests
                if selector == p.parent.name or name == p.stem
            ]
            if not matches:
                parser.error("unknown group or test: " + selector)
            for p in matches:
                if p not in selected:
                    selected.append(p)

    if args.list:
        for p in selected:
            print(p.relative_to(ROOT).as_posix())
        return 0

    def run(path):
        paths = paths_for(path)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env["PYTHONPATH"] = os.pathsep.join(paths + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
        spec = json.dumps({"path": str(path), "paths": paths, "verbose": args.verbose})
        cmd = [sys.executable, "-B"]
        for warning in args.warnings:
            cmd += ["-W", warning]
        cmd += [str(Path(__file__).resolve()), "--child", spec]
        try:
            proc = subprocess.run(cmd, cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            output, code = proc.stdout, proc.returncode
        except OSError as exc:
            output, code = str(exc), 1

        counts = {"run": 1 if path.stem in SCRIPTS else 0, "skipped": 0, "failed": 0}
        lines = []
        for line in output.splitlines():
            if line.startswith("SNAPPY_TEST_COUNTS "):
                counts = json.loads(line[len("SNAPPY_TEST_COUNTS "):])
            else:
                lines.append(line)
        if code and not counts["failed"]:
            counts["failed"] = 1
        status = "FAIL" if code else "PASS"
        return path, code, counts, "\n".join(lines), status

    from concurrent.futures import ThreadPoolExecutor
    totals = {"run": 0, "skipped": 0, "failed": 0}
    failed_files = 0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for path, code, counts, output, status in pool.map(run, selected):
            label = path.relative_to(ROOT).as_posix()
            print(f"{status}  {label}  ({counts['run']} run, {counts['skipped']} skipped)", flush=True)
            if code or args.verbose:
                print(output, flush=True)
            else:
                for line in output.splitlines():
                    if re.search(r"\bskipped\b", line) and not line.startswith("OK"):
                        print("  " + line, flush=True)
            failed_files += bool(code)
            for k in totals:
                totals[k] += counts[k]

    print(
        f"\n{len(selected)} test files: {len(selected) - failed_files} passed, {failed_files} failed. "
        f"{totals['run']} tests: {totals['run'] - totals['skipped'] - totals['failed']} passed, "
        f"{totals['skipped']} skipped, {totals['failed']} failed."
    )
    return 1 if failed_files else 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child()
    else:
        sys.exit(main())
