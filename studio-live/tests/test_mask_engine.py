#!/usr/bin/env python3
"""Mask engine contract on synthetic posters: exact artwork stays exact."""
from __future__ import annotations

import json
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

import independent_masks as im
import refresh
import studios
import studio_masks
from support import make_posters
from validate_covers import validate

PINS = json.load(open(os.path.join(ROOT, "assets", "mask_pins.json")))["covers"]
LOGOS = json.load(open(os.path.join(ROOT, "assets", "logos.json")))
REPRESENTATIVE = ["a24", "warner-bros", "universal", "blumhouse"]


class MaskEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cov = studio_masks.tile_coverage()

    def render(self, slug: str, root: str) -> tuple[str, dict, np.ndarray]:
        poster_dir = os.path.join(root, slug, "posters")
        records = make_posters(poster_dir, slug, 18)
        dest = os.path.join(root, slug, slug + ".webp")
        report = refresh.render_studio(
            studios.BY_SLUG[slug], records, poster_dir, LOGOS, self.cov, dest
        )
        return dest, report, np.asarray(Image.open(dest).convert("RGB"))

    def test_masks_are_conservative_and_pinned(self):
        for slug in REPRESENTATIVE:
            with self.subTest(slug=slug), tempfile.TemporaryDirectory() as root:
                dest, report, final = self.render(slug, root)
                self.assertEqual(report["replaced_px"], PINS[slug]["replaced_px"])
                self.assertEqual(report["changed_outside_mask"], 0)
                self.assertEqual(report["changed_under_mark"], 0)
                self.assertEqual(report["changed_shadow_outside_poster"], 0)
                self.assertGreater(report["changed_px"], 500_000)
                report_check = validate(os.path.dirname(dest), slugs=[slug])
                self.assertTrue(report_check["ok"], report_check["problems"])

    def test_render_is_deterministic(self):
        slug = "a24"
        with tempfile.TemporaryDirectory() as root:
            dest1, _, final1 = self.render(slug, root + "/one")
            dest2, _, final2 = self.render(slug, root + "/two")
            np.testing.assert_array_equal(final1, final2)
            self.assertEqual(refresh.sha_file(dest1), refresh.sha_file(dest2))

    def test_logo_label_frame_and_gaps_are_bit_identical(self):
        for slug in REPRESENTATIVE:
            with self.subTest(slug=slug), tempfile.TemporaryDirectory() as root:
                _, _, final = self.render(slug, root)
                orig = im.load_orig(slug)
                mm = im.mark_masks(LOGOS[slug])
                geom = im.geometry()
                protected = (mm["ink_d1"] | geom["frame4"] | geom["gap"]
                             | geom["aa_plus1"])
                diff = np.abs(final.astype(np.int16) - orig.astype(np.int16)).max(2)
                self.assertEqual(int(diff[protected].max()), 0)

    def test_labels_are_pinned_english(self):
        labels = im.load_labels()
        self.assertEqual(labels, {s.slug: s.title for s in studios.STUDIOS})
        self.assertEqual(len(labels), 14)
        self.assertEqual(labels["20th-century"], "20th Century Studios")
        self.assertEqual(labels["warner-bros"], "Warner Bros.")

    def test_mask_engine_has_no_network_or_write_path(self):
        src = open(os.path.join(ROOT, "studio_masks.py")).read()
        self.assertNotIn("urllib", src)
        self.assertNotIn("requests", src)
        self.assertNotIn("save(", src)
        self.assertEqual(studio_masks.ERODE_PX, 3)
        self.assertEqual(studio_masks.FRAME_PX, 4)
        self.assertEqual(studio_masks.INK_DILATE_PX, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
