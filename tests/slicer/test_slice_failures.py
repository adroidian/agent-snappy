#!/usr/bin/env python3
"""Slice failure fixes: ceiling fallback, timeout/OOM retry, wipe-tower retry,
bad mesh fail-fast, input-hash cache, and no duplicate concurrent slices."""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPRITE = ROOT / "live" / "sprite"


def load_hosted(root: Path):
    os.environ["SNAPPY_LIVE_ROOT"] = str(root)
    spec = importlib.util.spec_from_file_location("slice_hosted_test_" + str(time.time_ns()), SPRITE / "slice_hosted.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ROOT = root
    mod.PRESETS = SPRITE / "slice-presets-proven"
    return mod


def meta(high_down, height=246.0):
    return {"ok": True, "finite": True, "bounds": [[0, 0, 0], [240, 240, height]], "extents": [240, 240, height],
            "overhang_mm2": high_down, "needs_supports": True, "high_down_mm2": high_down}


class SliceFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sh = load_hosted(self.root)
        self.stl = self.root / "model.stl"
        self.stl.write_bytes(b"solid x\nendsolid x\n")
        self.parts = [{"path": str(self.stl), "sha256": "", "slot": 1}]
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def fake_once(self, outcomes):
        def once(parts, revision, enable_supports=None, timeout=None, settings=None,
                 force_support_type=None, disable_prime_tower=False, notes=None):
            self.calls.append({"force": force_support_type, "no_tower": disable_prime_tower, "timeout": timeout})
            out = dict(outcomes[min(len(self.calls) - 1, len(outcomes) - 1)])
            out.setdefault("support_type", force_support_type or (settings or {}).get("support_type") or "tree(auto)")
            out.setdefault("prime_tower", not disable_prime_tower)
            out.setdefault("supports_enabled", True)
            out.setdefault("revision", revision)
            d = self.root / ("attempt-%d" % len(self.calls))
            (d / "out").mkdir(parents=True, exist_ok=True)
            if out.get("stage") == "native-sliced":
                g = d / "out" / "plate_1.gcode"
                g.write_text(";LAYER_CHANGE\n" + "G1 X1\n" * 50)
                out["gcode_sha256"] = self.sh.sha(g.read_bytes())
            out["dir"] = str(d)
            return out
        return once

    def run_slice(self, outcomes, metas=None, **kw):
        metas = metas if metas is not None else [meta(1000)]
        with mock.patch.object(self.sh, "_slice_once", side_effect=self.fake_once(outcomes)), \
             mock.patch.object(self.sh, "_inspect_only", side_effect=lambda p: metas[0]):
            return self.sh.slice_parts(self.parts, "rev-0123456789ab", **kw)

    def test_ceiling_model_starts_on_normal_supports(self):
        res = self.run_slice([{"stage": "native-sliced"}], metas=[meta(70398)])
        self.assertEqual(res["stage"], "native-sliced")
        self.assertEqual(self.calls[0]["force"], "normal(auto)")
        self.assertIn("normal(auto)", res["support_fallback"])

    def test_flat_plate_with_large_top_overhang_keeps_tree_supports(self):
        self.run_slice([{"stage": "native-sliced"}], metas=[meta(62753, height=18.0)])
        self.assertIsNone(self.calls[0]["force"])

    def test_timeout_retries_once_with_normal_supports(self):
        res = self.run_slice([
            {"stage": "failed", "error": "TimeoutExpired: Command timed out after 300 seconds", "exit_code": None},
            {"stage": "native-sliced"},
        ])
        self.assertEqual(res["stage"], "native-sliced")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1]["force"], "normal(auto)")
        self.assertIn("normal(auto)", res["retry"])
        self.assertEqual(len(res["attempts"]), 2)

    def test_oom_kill_retries_with_normal_supports_not_same_settings(self):
        res = self.run_slice([
            {"stage": "failed", "error": "RuntimeError: native exit 137: the slicer was killed (out of memory) while exporting G-code", "exit_code": 137},
            {"stage": "native-sliced"},
        ])
        self.assertEqual(res["stage"], "native-sliced")
        self.assertEqual(self.calls[1]["force"], "normal(auto)")

    def test_failed_retry_reports_clear_reason(self):
        res = self.run_slice([
            {"stage": "failed", "error": "RuntimeError: native exit 137: killed", "exit_code": 137},
            {"stage": "failed", "error": "RuntimeError: native exit 137: killed", "exit_code": 137},
        ])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(res["reason"], "The slicer ran out of memory and was stopped.")

    def test_wipe_tower_conflict_retries_with_tower_off(self):
        res = self.run_slice([
            {"stage": "failed", "error": "RuntimeError: native exit 155: G-code conflicts detected after slicing.", "exit_code": 155, "prime_tower": True},
            {"stage": "native-sliced"},
        ])
        self.assertEqual(res["stage"], "native-sliced")
        self.assertTrue(self.calls[1]["no_tower"])
        self.assertIn("prime tower off", res["retry"])

    def test_bad_mesh_fails_fast_with_reason(self):
        def bad(p):
            raise self.sh.SliceInputError("part1.stl: mesh has no triangles")
        with mock.patch.object(self.sh, "_slice_once") as once, \
             mock.patch.object(self.sh, "_inspect_only", side_effect=bad):
            res = self.sh.slice_parts(self.parts, "rev-0123456789ab")
        once.assert_not_called()
        self.assertEqual(res["stage"], "failed")
        self.assertIn("no triangles", res["reason"])

    def test_cached_slice_reused_on_input_hash_match(self):
        first = self.run_slice([{"stage": "native-sliced"}])
        self.assertFalse(first.get("cached"))
        second = self.run_slice([{"stage": "native-sliced"}])
        self.assertTrue(second.get("cached"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(second["gcode_sha256"], first["gcode_sha256"])
        self.stl.write_bytes(b"solid y\nendsolid y\n")
        third = self.run_slice([{"stage": "native-sliced"}])
        self.assertFalse(third.get("cached"))
        self.assertEqual(len(self.calls), 2)

    def test_failed_slice_is_not_cached(self):
        self.run_slice([{"stage": "failed", "error": "RuntimeError: native exit 5", "exit_code": 5}])
        self.run_slice([{"stage": "native-sliced"}])
        self.assertEqual(len(self.calls), 2)

    def test_duplicate_concurrent_slice_waits_and_reuses(self):
        started = threading.Event()
        release = threading.Event()
        base = self.fake_once([{"stage": "native-sliced"}])

        def slow(*a, **kw):
            started.set()
            release.wait(5)
            return base(*a, **kw)

        results = {}
        with mock.patch.object(self.sh, "_slice_once", side_effect=slow), \
             mock.patch.object(self.sh, "_inspect_only", side_effect=lambda p: meta(1000)):
            t1 = threading.Thread(target=lambda: results.__setitem__("a", self.sh.slice_parts(self.parts, "rev-0123456789ab")))
            t1.start()
            self.assertTrue(started.wait(5))
            t2 = threading.Thread(target=lambda: results.__setitem__("b", self.sh.slice_parts(self.parts, "rev-0123456789ab")))
            t2.start()
            time.sleep(0.3)
            release.set()
            t1.join(10)
            t2.join(10)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(results["a"]["stage"], "native-sliced")
        self.assertTrue(results["b"].get("cached"))
        self.assertTrue(results["b"].get("waited_for_duplicate"))

    def test_job_timeout_is_sane(self):
        src = (SPRITE / "slice_job.py").read_text()
        self.assertIn("min(int(req.get(\"timeout\") or 300), 420)", src)
        self.assertNotIn('"timeout": 1200', (SPRITE / "agent_turn.py").read_text())

    def test_prime_tower_moves_or_turns_off_when_it_does_not_fit(self):
        # Small model: default corner position is fine.
        self.assertEqual(self.sh.prime_tower_fits(3.5, 85.0, [40, 40, 20]), (3.5, 85.0))
        # Full-size house (~240 mm) centered on the bed overlaps the default tower at (3.5, 85).
        spot = self.sh.prime_tower_fits(3.5, 85.0, [240.6, 246.3, 246.0])
        self.assertIsNone(spot)
        # Tower placed in the middle of the model is moved or disabled, never left overlapping.
        spot = self.sh.prime_tower_fits(130.0, 120.0, [240.0, 240.0, 246.0])
        self.assertIsNone(spot)

    def test_mesh_repair_fixes_duplicate_faces_and_keeps_size(self):
        try:
            import numpy as np
            import trimesh
        except ImportError:
            self.skipTest("trimesh not installed")
        os.environ["SNAPPY_KIT_PYTHON"] = sys.executable
        box = trimesh.creation.box(extents=(20, 20, 10))
        m = trimesh.Trimesh(vertices=box.vertices.copy(), faces=np.vstack([box.faces, box.faces[:1]]), process=False)
        p = self.root / "dup.stl"
        m.export(p)
        meta = self.sh._stl_bounds_and_overhang(p)
        self.assertTrue(meta["ok"])
        if meta.get("repaired_applied"):
            fixed = trimesh.load(str(p), force="mesh")
            self.assertTrue(fixed.is_watertight)
            self.assertEqual([round(float(x), 3) for x in fixed.extents], [20.0, 20.0, 10.0])
        self.assertFalse((self.root / "dup.repaired.stl").exists())

    def test_exit_137_is_classified_as_out_of_memory(self):
        src = (SPRITE / "slice_hosted.py").read_text()
        self.assertIn("if code in (137, -9):", src)
        self.assertNotIn("retry after native exit 137", src)
        self.assertEqual(self.sh._failure_reason({"error": "RuntimeError: native exit 137: the slicer was killed (out of memory) while exporting G-code"}),
                         "The slicer ran out of memory and was stopped.")


if __name__ == "__main__":
    unittest.main()
