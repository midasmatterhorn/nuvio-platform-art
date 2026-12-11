#!/usr/bin/env python3
"""Renderer contract: reference wall geometry, orientation sign, logo, no frame."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import template  # noqa: E402
import validate_covers  # noqa: E402
from support import make_logo, make_posters  # noqa: E402


class RendererTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.posters = [Image.open(p).convert("RGB")
                       for p in make_posters(cls.tmp.name, count=6)]
        cls.logo_path = os.path.join(cls.tmp.name, "logo.png")
        make_logo(cls.logo_path, color=(255, 255, 255))
        cls.image, cls.meta = template.render_cover(
            cls.posters, Image.open(cls.logo_path).convert("RGBA"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_canvas_is_16_9_and_published_size(self):
        self.assertEqual(self.image.size, (1600, 900))
        self.assertAlmostEqual(self.image.width / self.image.height, 16 / 9, places=3)
        self.assertEqual(self.meta["aspect"], "16:9")

    def test_measured_reference_geometry_constants(self):
        self.assertEqual(template.CARD_W, 148.5)
        self.assertEqual(template.CARD_H, 222.8)
        self.assertEqual(template.CARD_RADIUS, 8.0)
        self.assertEqual(template.COL_PITCH, 162.3)
        self.assertEqual(template.ROW_PITCH, 236.7)
        self.assertEqual(template.ROTATION_CV, -21.9)
        self.assertIsNone(self.meta["frame"])

    def test_wall_orientation_is_the_reference_negative_angle(self):
        arr = np.asarray(self.image)
        gray = (0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2])
        angle = validate_covers.edge_orientation(gray)
        self.assertLessEqual(angle, -14.0,
                             f"wall orientation {angle} deg is not the reference tilt")
        self.assertGreaterEqual(angle, -30.0,
                                f"wall orientation {angle} deg is not the reference tilt")

    def test_wall_covers_the_frame_and_has_no_frame_line(self):
        arr = np.asarray(self.image)
        bg, worst = validate_covers.flat_background_fraction(arr)
        self.assertLess(bg, validate_covers.MAX_BG_FRACTION)
        self.assertLess(worst, validate_covers.MAX_EMPTY_CELL)
        gray = (0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2])
        self.assertLess(validate_covers.frame_line_delta(gray), 10.0)

    def test_logo_is_left_middle(self):
        info = validate_covers.logo_check(np.asarray(self.image))
        self.assertGreater(info["ink_fraction"], 0.001)
        self.assertTrue(0.34 <= info["center_y"] <= 0.68)
        self.assertLess(info["bbox"][0], 320)

    def test_logo_colours_are_authentic_not_tinted(self):
        coloured = Image.new("RGBA", (600, 240), (0, 0, 0, 0))
        from PIL import ImageDraw
        ImageDraw.Draw(coloured).rectangle([10, 10, 590, 230], fill=(220, 20, 30, 255))
        logo, meta = template.prepare_logo(coloured)
        self.assertEqual(meta["mode"], "color")
        rgb = np.asarray(logo)[..., :3]
        alpha = np.asarray(logo)[..., 3] > 128
        self.assertGreater(int(rgb[..., 0][alpha].mean()), 150)
        self.assertLess(int(rgb[..., 1][alpha].mean()), 90)

    def test_dark_mark_uses_the_official_white_inverse(self):
        dark = Image.open(self.logo_path).convert("RGBA")
        dark_arr = np.asarray(dark).copy()
        dark_arr[..., :3] = 0
        logo, meta = template.prepare_logo(Image.fromarray(dark_arr))
        self.assertEqual(meta["mode"], "white")
        rgb = np.asarray(logo)[..., :3]
        alpha = np.asarray(logo)[..., 3] > 128
        self.assertGreater(int(rgb[alpha].min()), 240)

    def test_render_is_deterministic(self):
        again, _ = template.render_cover(
            self.posters, Image.open(self.logo_path).convert("RGBA"))
        self.assertEqual(again.tobytes(), self.image.tobytes())


if __name__ == "__main__":
    unittest.main()
