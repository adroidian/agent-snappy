import os
import string
import tempfile
import unittest
from unittest.mock import patch

import trimesh
from fabrication import design_ornament


class Ornament(unittest.TestCase):
    def test_alphabet(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, SNAPPY_OUTPUT=root):
            plain = design_ornament('Stella')
            hashes = set()
            for letter in string.ascii_uppercase:
                with self.subTest(letter=letter):
                    result = design_ornament('Stella', letter, True)
                    self.assertEqual(result['pattern'], plain['pattern'])
                    self.assertFalse(result['printer_contact'])
                    mesh = trimesh.load_mesh(result['files'][0])
                    self.assertTrue(mesh.is_volume and mesh.body_count == 1)
                    self.assertAlmostEqual(mesh.extents[2], 2.6, places=5)
                    if letter in 'BOS':
                        cut = trimesh.intersections.mesh_plane(mesh, [0,0,1], [0,0,2.3])
                        loops = trimesh.load_path(cut).entities
                        self.assertEqual(len(loops), {'B':5,'O':4,'S':3}[letter])
                    hashes.add(result['sha256'])
            self.assertEqual(len(hashes), 26)
            for bad in ('', 'SS', '/', '1'):
                with self.assertRaises(ValueError):
                    design_ornament('Stella', bad)
