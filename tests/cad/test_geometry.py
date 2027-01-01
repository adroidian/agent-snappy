"""Exercise real import, geometry metrics, deterministic PNGs and failure paths.

Run: uv run --no-project --offline --python 3.11 --with-requirements
recipes/first_snow/requirements.txt python -B tests/run_all.py test_geometry
Temporary fixtures are created inside this repository and removed after tests.
"""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
import trimesh

import fab_geometry as geometry


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.box = trimesh.creation.box(extents=[2, 3, 4])
        self.path = self.root / "box.stl"
        self.box.export(self.path)

    def assert_error(self, result, code=None):
        json.dumps(result, allow_nan=False)
        self.assertFalse(result["ok"], result)
        if code:
            self.assertEqual(result["error"]["code"], code, result)

    def test_box_metrics_and_determinism(self):
        result = geometry.inspect_model(self.path)
        self.assertEqual(result, geometry.inspect_model(self.path))
        json.dumps(result, allow_nan=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["vertices"], 8)
        self.assertEqual(result["faces"], 12)
        self.assertEqual(result["components"], 1)
        self.assertEqual(result["extents"], [2, 3, 4])
        self.assertEqual(result["bounds"], [[-1, -1.5, -2], [1, 1.5, 2]])
        self.assertTrue(result["watertight"])
        self.assertTrue(result["winding_consistent"])
        self.assertAlmostEqual(result["surface_area"], 52)
        self.assertAlmostEqual(result["volume"], 24)
        self.assertIsNone(result["units"])

    def test_self_contained_formats(self):
        for extension in geometry.SUPPORTED_FORMATS:
            with self.subTest(extension=extension):
                path = self.root / ("test." + extension)
                self.box.export(path)
                result = geometry.inspect_model(path)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["extents"], [2, 3, 4])
                self.assertAlmostEqual(result["volume"], 24)

    def test_open_mesh_and_components(self):
        mesh = trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                               faces=[[0, 1, 2]], process=False)
        path = self.root / "open.ply"
        mesh.export(path)
        result = geometry.inspect_model(path)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["watertight"])
        self.assertIsNone(result["volume"])
        self.assertAlmostEqual(result["surface_area"], .5)
        other = self.box.copy()
        other.apply_translation([10, 0, 0])
        trimesh.util.concatenate([self.box, other]).export(path)
        self.assertEqual(geometry.inspect_model(path)["components"], 2)

    def test_invalid_inputs(self):
        self.assert_error(geometry.inspect_model(str(self.path)), "invalid_path")
        self.assert_error(geometry.inspect_model(self.root / "missing.stl"), "not_found")
        self.assert_error(geometry.inspect_model(self.root / "unsafe.obj"), "unsupported_format")
        directory = self.root / "directory.stl"
        directory.mkdir()
        self.assert_error(geometry.inspect_model(directory), "invalid_path")
        path = self.root / "broken.stl"
        path.write_bytes(b"")
        self.assert_error(geometry.inspect_model(path), "empty_model")
        path.write_bytes(b"not a mesh")
        self.assert_error(geometry.inspect_model(path))
        with patch.object(geometry, "MAX_FILE_BYTES", 8):
            self.assert_error(geometry.inspect_model(self.path), "model_too_large")
        with patch.object(geometry, "MAX_FACES", 1):
            self.assert_error(geometry.inspect_model(self.path), "model_too_large")

    def test_nonfinite_degenerate_and_bad_indices(self):
        # Mock only the parser to ensure validation cannot be bypassed by its
        # automatic processing. All other tests exercise on-disk parsing.
        for vertices, faces, code in [
            ([[0, 0, 0], [1, 0, 0], [0, float("nan"), 0]], [[0, 1, 2]], "nonfinite_geometry"),
            ([[0, 0, 0], [1, 0, 0], [2, 0, 0]], [[0, 1, 2]], "degenerate_model"),
            ([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1, 9]], "invalid_model"),
        ]:
            mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
            with patch.object(geometry.trimesh, "load", return_value=mesh):
                self.assert_error(geometry.inspect_model(self.path), code)

    def test_signed_volume_is_not_silently_repaired(self):
        self.box.invert()
        self.box.export(self.path)
        result = geometry.inspect_model(self.path)
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["volume"], -24)
        self.assertTrue(any("non-positive" in warning for warning in result["warnings"]))

    def test_nonfinite_file(self):
        path = self.root / "nonfinite.off"
        path.write_text("OFF\n3 1 0\n0 0 0\n1 0 0\n0 nan 0\n3 0 1 2\n")
        self.assert_error(geometry.inspect_model(path), "nonfinite_geometry")
        self.assert_error(geometry.render_model(path, self.root / "bad.png"), "nonfinite_geometry")
        self.assertFalse((self.root / "bad.png").exists())

    def test_real_png_deterministic_and_geometry_dependent(self):
        first, second = self.root / "one.png", self.root / "two.png"
        for output in [first, second]:
            result = geometry.render_model(self.path, output)
            self.assertTrue(result["ok"], result)
            json.dumps(result, allow_nan=False)
            with Image.open(output) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.size, (640, 640))
                pixels = np.asarray(image)
                changed = np.any(pixels != [243, 246, 250], axis=2)
                self.assertGreater(int(changed.sum()), 10_000)
                self.assertLess(int(changed.sum()), 350_000)
                self.assertGreater(len(np.unique(pixels.reshape(-1, 3), axis=0)), 2)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        sphere = self.root / "sphere.stl"
        trimesh.creation.icosphere(subdivisions=2).export(sphere)
        third = self.root / "sphere.png"
        self.assertTrue(geometry.render_model(sphere, third)["ok"])
        self.assertNotEqual(first.read_bytes(), third.read_bytes())

    def test_depth_buffer_independent_of_face_order(self):
        image = np.asarray(geometry._rasterize(self.box))
        reversed_faces = trimesh.Trimesh(vertices=self.box.vertices,
                                         faces=self.box.faces[::-1], process=False)
        np.testing.assert_array_equal(image, np.asarray(geometry._rasterize(reversed_faces)))

    def test_render_output_guards(self):
        output = self.root / "keep.png"
        output.write_bytes(b"do not touch")
        self.assert_error(geometry.render_model(self.path, output), "output_exists")
        self.assertEqual(output.read_bytes(), b"do not touch")
        self.assert_error(geometry.render_model(self.path, self.path), "invalid_output")
        self.assert_error(geometry.render_model(self.path, "bad.png"), "invalid_output")
        self.assert_error(geometry.render_model(self.path, self.root / "bad.jpg"), "invalid_output")
        self.assert_error(geometry.render_model(self.path, self.root / "missing" / "new.png"), "not_found")
        new = self.root / "new.png"
        self.assert_error(geometry.render_model(self.root / "missing.stl", new), "not_found")
        self.assertFalse(new.exists())
        link = self.root / "link.png"
        link.symlink_to(self.root / "absent")
        self.assert_error(geometry.render_model(self.path, link), "output_exists")
        self.assertTrue(link.is_symlink())

    def test_flat_mesh_render(self):
        path = self.root / "flat.off"
        mesh = trimesh.Trimesh(vertices=[[0, 0, 0], [2, 0, 0], [0, 2, 0]], faces=[[0, 1, 2]], process=False)
        mesh.export(path)
        self.assertTrue(geometry.render_model(path, self.root / "flat.png")["ok"])


if __name__ == "__main__":
    unittest.main()
