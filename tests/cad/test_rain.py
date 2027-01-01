"""Real STL regression checks, no network, renderer, slicer or printer required."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['recipes/first_rain', '', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.insert(0, _dirs[0])
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import trimesh

import generate


class FirstRainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='first-rain-', dir=os.environ.get('TMPDIR'))
        cls.root = Path(cls.temporary.name)
        cls.jobs = {}
        with patch('socket.socket.connect', side_effect=AssertionError('network forbidden')):
            for label, seed, diameter in (('default', 'Rain', 34), ('repeat', 'Rain', 34),
                                          ('other', 'Drizzle', 34), ('small', 'Rain', 24),
                                          ('large', 'Rain', 60)):
                cls.jobs[label] = generate.build(cls.root/label, seed, diameter)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_reloaded_single_closed_volume_and_one_through_hole(self):
        for label, job in self.jobs.items():
            with self.subTest(label=label):
                path = self.root/label/'pendant.stl'
                mesh = trimesh.load_mesh(path)
                self.assertTrue(mesh.is_watertight)
                self.assertTrue(mesh.is_winding_consistent)
                self.assertTrue(mesh.is_volume)
                self.assertEqual(len(mesh.split()), 1)
                self.assertEqual(mesh.body_count, 1)
                self.assertEqual(mesh.euler_number, 0)  # closed orientable genus-one solid
                self.assertTrue(np.all(mesh.area_faces > 1e-10))
                self.assertTrue(np.allclose(mesh.extents[:2], job['diameter_mm'], atol=1e-4))
                self.assertAlmostEqual(mesh.bounds[0, 2], 0)
                self.assertAlmostEqual(mesh.bounds[1, 2], 2.6, places=5)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), job['parts']['pendant.stl'])
                json.dumps(job, allow_nan=False)
                self.assertEqual([p.name for p in path.parent.iterdir()], ['pendant.stl'])

    def test_continuous_flat_back_and_open_jewelry_bore(self):
        for label, job in self.jobs.items():
            with self.subTest(label=label):
                mesh = trimesh.load_mesh(self.root/label/'pendant.stl')
                radius = job['diameter_mm']/2
                center = np.array([0, radius-4.5])
                triangles = mesh.triangles
                back = np.all(np.abs(triangles[:, :, 2]) < 1e-6, axis=1)
                expected_area = math.pi*(radius**2-generate.HOLE_RADIUS**2)
                self.assertLess(abs(float(mesh.area_faces[back].sum())/expected_area-1), 0.0001)
                self.assertTrue(np.all(mesh.face_normals[back, 2] < -0.999))
                # Mid-substrate section must be exactly two closed polygonal loops.
                # Testing actual exported triangles avoids optional ray/rtree dependencies.
                segments = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, 0.9])
                points = segments[:, :, :2].reshape(-1, 2)
                bore_distance = np.linalg.norm(points-center, axis=1)
                outer_distance = np.linalg.norm(points, axis=1)
                inner = bore_distance < 2
                self.assertGreater(np.count_nonzero(inner), 100)
                self.assertTrue(np.allclose(bore_distance[inner], 1.6, atol=0.0002))
                self.assertTrue(np.allclose(outer_distance[~inner], radius, atol=0.01))
                self.assertTrue(np.all(mesh.vertices[mesh.vertices[:, 2] > 0, 2] >= 1.8-1e-6))

    def test_seed_repeatability_and_variation(self):
        data = lambda label: (self.root/label/'pendant.stl').read_bytes()
        self.assertEqual(data('default'), data('repeat'))
        self.assertNotEqual(data('default'), data('other'))

    def test_raised_drop_rings_really_intersect(self):
        curves = generate._drops('Rain', 1)
        # Every pair crosses or comes within a single shared raised stroke.
        for i in range(3):
            for j in range(i):
                distances = np.linalg.norm(curves[i][:, None]-curves[j][None, :], axis=2)
                self.assertLess(float(distances.min()), 0.25)
        # Distinct enclosed centers remain lower than the raised outlines.
        center = np.array([0.0, 12.5])
        crown = generate._height(curves[0][30:60], 'Rain', 17, center)
        self.assertTrue(np.all(crown > 2.59))
        self.assertLess(float(generate._height(np.array([[-4.0, -2.0]]), 'Rain', 17, center)[0]), 2.0)

    def test_existing_output_and_invalid_inputs_do_not_write(self):
        existing = self.root/'default'
        before = (existing/'pendant.stl').read_bytes()
        with self.assertRaises(ValueError):
            generate.build(existing)
        self.assertEqual(before, (existing/'pendant.stl').read_bytes())
        target = self.root/'invalid'
        for diameter in (0, 23.9, 60.1, float('nan'), float('inf'), True, '34', None):
            with self.subTest(diameter=diameter), self.assertRaises(ValueError):
                generate.build(target, diameter=diameter)
            self.assertFalse(target.exists())
        for seed in ('', 'x'*129, '\n', None):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                generate.build(target, seed=seed)
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
