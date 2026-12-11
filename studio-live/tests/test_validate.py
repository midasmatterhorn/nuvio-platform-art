#!/usr/bin/env python3
"""The independent validator must reject a flipped/empty/framed cover."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import template  # noqa: E402
import validate_covers  # noqa: E402
from support import make_logo, make_posters  # noqa: E402


class ValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        posters = [Image.open(p).convert("RGB")
                   for p in make_posters(cls.tmp.name, count=6)]
        logo_path = os.path.join(cls.tmp.name, "logo.png")
        make_logo(logo_path, color=(255, 255, 255))
        cls.image, _ = template.render_cover(
            posters, Image.open(logo_path).convert("RGBA"))
        cls.good = os.path.join(cls.tmp.name, "good")
        os.makedirs(cls.good)
        cls.image.save(os.path.join(cls.good, "a24.webp"),
                       format="WEBP", lossless=True, quality=100)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_valid_cover_passes(self):
        report = validate_covers.validate(self.good, slugs=["a24"])
        self.assertTrue(report["ok"], report["problems"])
        self.assertLessEqual(report["covers"]["a24"]["orientation_deg"], -14.0)

    def test_flipped_wall_fails_orientation(self):
        flipped = self.image.rotate(-43.8, resample=Image.BICUBIC,
                                    center=(800, 450), fillcolor=(7, 7, 10))
        bad = os.path.join(self.tmp.name, "flipped")
        os.makedirs(bad)
        flipped.save(os.path.join(bad, "a24.webp"),
                     format="WEBP", lossless=True, quality=100)
        report = validate_covers.validate(bad, slugs=["a24"])
        self.assertFalse(report["ok"])
        self.assertTrue(any("orientation" in p for p in report["problems"]))

    def test_empty_wall_fails_coverage(self):
        empty = Image.new("RGB", (1600, 900), (7, 7, 10))
        bad = os.path.join(self.tmp.name, "empty")
        os.makedirs(bad)
        empty.save(os.path.join(bad, "a24.webp"),
                   format="WEBP", lossless=True, quality=100)
        report = validate_covers.validate(bad, slugs=["a24"])
        self.assertFalse(report["ok"])
        self.assertTrue(any("empty" in p or "background" in p for p in report["problems"]))

    def test_frame_line_is_rejected(self):
        framed = self.image.copy()
        from PIL import ImageDraw
        ImageDraw.Draw(framed).rectangle([0, 0, 1599, 899],
                                         outline=(240, 240, 240), width=3)
        bad = os.path.join(self.tmp.name, "framed")
        os.makedirs(bad)
        framed.save(os.path.join(bad, "a24.webp"),
                    format="WEBP", lossless=True, quality=100)
        report = validate_covers.validate(bad, slugs=["a24"])
        self.assertFalse(report["ok"])
        self.assertTrue(any("frame" in p.lower() for p in report["problems"]))


if __name__ == "__main__":
    unittest.main()
