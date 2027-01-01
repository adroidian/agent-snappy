
# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import json
import unittest
from unittest.mock import patch

from layer_reference import render_reference


XY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1]
START = b'G90\nM83\nT0\n;LAYER_CHANGE\nG0 X10 Y10 Z1\n'
LINE = START + b'G1 X30 E1\n'


class ReferenceTests(unittest.TestCase):
    def test_prefix_and_footer(self):
        data = (b'M83\nG0 X1 Y1 Z1\nG1 X5 E2\n' + LINE +
                b';LAYER_CHANGE\nT2\nG0 X10 Y30 Z2\nG1 X30 E1\n'
                b'; layer_change_gcode = ignored\n; filament_colour = #FF0000;;#00ff00\n')
        first, one = render_reference(data, 1, XY)
        final, two = render_reference(data, 2, XY)
        self.assertEqual(first.getpixel((20, 10)), (255, 0, 0))
        self.assertEqual(first.getpixel((3, 1)), first.getpixel((20, 30)))
        self.assertEqual(len(first.getcolors() or []), 2)
        self.assertEqual(final.getpixel((20, 30)), (0, 255, 0))
        self.assertEqual(final.getpixel((20, 10)), (255, 0, 0))
        self.assertEqual(one['segments'], 1)
        self.assertEqual(two['tool_segments'], {'T0': 1, 'T2': 1})
        self.assertEqual(two['layer_segments'], 1)
        self.assertEqual(two['z_range_mm'], [1, 2])
        self.assertEqual(json.loads(json.dumps(two, allow_nan=False)), two)
        self.assertRaises(ValueError, render_reference, data, 3)

    def test_partial_recovery_with_per_tool_debt(self):
        data = START + b'G1 X20 E-2\nT1\nG1 X30 E1\nT0\nG92 E0\nG1 E1\nG1 X50 E2\n'
        im, meta = render_reference(data, 1, XY)
        bg = im.getpixel((0, 0))
        for x in (15, 35, 39):
            self.assertEqual(im.getpixel((x, 10)), bg)
        self.assertNotEqual(im.getpixel((40, 10)), bg)
        self.assertNotEqual(im.getpixel((25, 10)), im.getpixel((40, 10)))
        self.assertEqual(meta['segments'], 2)

    def test_absolute_e_and_relative_xyz(self):
        im, meta = render_reference(START + b'M82\nG92 E5\nG91\nG1 X5 E4\nG1 X5 E5\nG1 X10 E6', 1, XY)
        self.assertEqual(im.getbbox(), (0, 0, 960, 540))
        self.assertEqual(meta['segments'], 1)
        self.assertEqual(im.getpixel((19, 10)), im.getpixel((0, 0)))
        self.assertNotEqual(im.getpixel((21, 10)), im.getpixel((0, 0)))

    def test_non_extruding_arc_and_perspective(self):
        p = [2, 0, 0, 0, 0, 2, 4, 0, 0, 0, 1, 1]
        im, meta = render_reference(START + b'G17\nG3 Z3 I1 J1 P1\nG1 X30 E1', 1, p, (64, 64))
        self.assertFalse(meta['schematic'])
        self.assertNotEqual(im.getpixel((7, 8)), im.getpixel((0, 0)))
        self.assertEqual(im.getpixel((7, 10)), im.getpixel((0, 0)))

    def test_schematic_is_explicit_and_does_not_open_files(self):
        with patch('builtins.open', side_effect=AssertionError), patch('socket.socket', side_effect=AssertionError):
            im, meta = render_reference(LINE, 1)
        self.assertEqual(im.mode, 'RGB')
        self.assertEqual(im.size, (960, 540))
        self.assertEqual(meta['mode'], 'schematic_top_down')
        self.assertEqual(meta['fallback_colors'], ['T0'])

    def test_marker_styles(self):
        for a, b in [(b'; CHANGE_LAYER', b'; CHANGE_LAYER'), (b';LAYER:0', b';LAYER:1')]:
            data = LINE.replace(b';LAYER_CHANGE', a) + b + b'\nG1 X40 E1'
            self.assertEqual(render_reference(data, 2)[1]['segments'], 2)
        self.assertRaises(ValueError, render_reference, LINE + b';LAYER:1\n', 1)
        self.assertRaises(ValueError, render_reference, LINE + b'SET_PRINT_STATS_INFO CURRENT_LAYER=2\n', 1)
        self.assertRaises(ValueError, render_reference, LINE.replace(b';LAYER_CHANGE', b';Z:1'), 1)

    def test_refuse_uncertain_or_empty(self):
        for line in (b'G20', b'M200 D1', b'G10', b'G92 X1', b'G2 X12 I1 E1', b'T4',
                     b'G1 X40 X20', b'G1 Xnan', b'G1 X300 E1', b'G1 X40E1', b'M82\nG1 X40 E5',
                     b'RESTORE_GCODE_STATE', b'G28', b'G1 X20\rG1 X30', b'G1 X20\0'):
            with self.subTest(line=line):
                self.assertRaises(ValueError, render_reference, LINE + line, 1)
        for data in (START, LINE.replace(b'M83', b''), LINE.replace(b'Z1', b''),
                     LINE + b';LAYER_CHANGE\nG1 E2', b';' * 65537 + b'\n' + LINE):
            self.assertRaises(ValueError, render_reference, data, 2 if data.startswith(LINE) else 1)

    def test_limits_and_invalid_camera(self):
        for matrix in ([0]*12, XY[:-1], XY[:-1]+[-1], XY[:-1]+[float('nan')],
                       XY[:-1]+[True], XY[:-1]+[1e-9], [1,0,0,2000] + XY[4:]):
            self.assertRaises(ValueError, render_reference, LINE, 1, matrix)
        for size in ((True, 42), (4096, 4096), (0, 100), (100,), (5000, 10)):
            self.assertRaises(ValueError, render_reference, LINE, 1, None, size)
        for layer in (True, 0, -1, 1.5):
            self.assertRaises(ValueError, render_reference, LINE, layer)
        with patch('layer_reference._MAX_BYTES', 1):
            self.assertRaises(ValueError, render_reference, LINE, 1)


if __name__ == '__main__':
    unittest.main()
