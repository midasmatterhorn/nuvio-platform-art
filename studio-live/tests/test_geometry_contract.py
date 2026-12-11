#!/usr/bin/env python3
"""Geometry contract on the collection-cover reference wall.

This replaces the old poster-interior mask contract. The new studio template is
a full-bleed -21.9 deg cascade with no replaceable mask, so the invariants are
the rectification affine, an exact canvas at every render scale, the fitted
mark and a renderer with no network or file-write path.
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import studios
import template
from support import make_logo, make_posters


class GeometryContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.posters = [Image.open(p).convert("RGB")
                       for p in make_posters(cls.tmp.name, count=6, slug="geometry")]
        logo_path = os.path.join(cls.tmp.name, "logo.png")
        make_logo(logo_path, color=(255, 255, 255))
        cls.image, cls.meta = template.render_cover(
            cls.posters, Image.open(logo_path).convert("RGBA"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_rectification_affine_round_trips_source_points(self):
        m, rect_w, rect_h = template.reference_affine()
        inv = template.inverse_affine(m)
        ang = math.radians(template.ROTATION_CV)
        self.assertEqual(rect_w, int(template.REF_H * abs(math.sin(ang))
                                     + template.REF_W * abs(math.cos(ang))))
        self.assertEqual(rect_h, int(template.REF_W * abs(math.sin(ang))
                                     + template.REF_H * abs(math.cos(ang))))
        points = np.array([[0.0, 0.0], [template.REF_W, 0.0],
                           [0.0, template.REF_H],
                           [template.REF_W, template.REF_H],
                           [template.ANCHOR_LEFT, template.ANCHOR_TOP]])
        src = np.column_stack([points, np.ones(len(points))])
        rectified = src @ m.T
        back = np.column_stack([rectified, np.ones(len(rectified))]) @ inv.T
        np.testing.assert_allclose(back, points, atol=1e-9)

    def test_wall_is_exact_and_full_bleed_at_every_render_scale(self):
        for width, height in ((800, 450), (template.W * template.SS,
                                          template.H * template.SS)):
            with self.subTest(size=(width, height)):
                wall = template.build_wall(self.posters, width, height)
                self.assertEqual(wall.size, (width, height))
                alpha = np.asarray(wall)[:, :, 3]
                self.assertTrue(np.all(alpha == 255), "wall must be opaque")

    def test_render_meta_pins_the_new_geometry_and_has_no_frame(self):
        self.assertEqual(self.image.size, (template.W, template.H))
        self.assertEqual(self.meta["rotation_deg"], -21.9)
        self.assertEqual(self.meta["card"], [148.5, 222.8])
        self.assertEqual(self.meta["column_pitch"], 162.3)
        self.assertEqual(self.meta["row_pitch"], 236.7)
        self.assertEqual(self.meta["column_shift"], 63.2)
        self.assertIsNone(self.meta["frame"])

    def test_logo_fit_preserves_aspect_and_respects_caps(self):
        logo = Image.new("RGBA", (900, 300), (0, 0, 0, 0))
        ImageDraw.Draw(logo).rectangle([0, 0, 899, 299], fill=(240, 240, 240, 255))
        fitted = template.fit_logo(logo)
        self.assertLessEqual(fitted.width, template.LOGO_MAX_W)
        self.assertLessEqual(fitted.height, template.LOGO_MAX_H)
        source_ar = logo.width / logo.height
        fitted_ar = fitted.width / fitted.height
        self.assertAlmostEqual(fitted_ar, source_ar, delta=source_ar * 0.02)

    def test_labels_are_pinned_english(self):
        with open(os.path.join(ROOT, "assets", "labels.json")) as f:
            labels = json.load(f)
        self.assertEqual(labels, {s.slug: s.title for s in studios.STUDIOS})
        self.assertEqual(len(labels), 14)
        self.assertEqual(labels["20th-century"], "20th Century Studios")
        self.assertEqual(labels["warner-bros"], "Warner Bros.")

    def test_template_has_no_network_or_write_path(self):
        src = open(os.path.join(ROOT, "template.py")).read()
        self.assertNotIn("urllib", src)
        self.assertNotIn("requests", src)
        self.assertNotIn("save(", src)
        self.assertFalse(hasattr(template, "wall_mask"),
                         "the old mask engine geometry must not return")


if __name__ == "__main__":
    unittest.main(verbosity=2)
