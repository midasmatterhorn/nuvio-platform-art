"""Composition: four slots change, every other pixel stays byte-identical."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live.composition import (  # noqa: E402
    CompositionError,
    PosterValidationError,
    compose_cover,
    validate_poster,
)
from decades_live.masks import SLOT_ORDER, union_mask  # noqa: E402
from decades_live.selection import ORIGINALS_DIR, PROOF_DIR  # noqa: E402
from fixtures.fake_tmdb import FixturePosterSource, ensure_fixture_posters  # noqa: E402

DECADES = [f"{year}s" for year in range(1930, 2030, 10)]


class CompositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_fixture_posters()
        cls.source = FixturePosterSource()
        cls.posters = {}
        for index in range(4):
            url = f"https://image.tmdb.org/t/p/original/fixture-{100000 + index}.jpg"
            cls.posters[SLOT_ORDER[index]] = cls.source.load(url)

    def _cover(self, decade):
        path = ORIGINALS_DIR / f"folder-dc-{int(decade[:4])}.jpg"
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image, path)
        return image

    def test_all_ten_covers_preserve_outside_and_fade(self):
        for decade in DECADES:
            source = self._cover(decade)
            result = compose_cover(source, self.posters, decade)
            report = result.report
            self.assertEqual(result.composite.shape, (394, 700, 3), decade)
            self.assertEqual(report["outside_differing_pixels"], 0, decade)
            self.assertTrue(report["outside_equal"], decade)
            self.assertEqual(report["fade_differing_pixels"], 0, decade)
            self.assertTrue(report["fade_equal"], decade)
            self.assertEqual(report["title_pixels_in_mask"], 0, decade)
            self.assertEqual(report["mask_pixels"], 94_331 if decade == "1970s" else 95_058, decade)
            self.assertGreater(report["changed_inside_mask"], 0, decade)
            if decade == "1970s":
                self.assertEqual(report["snow_bottom"], 183.0)
                self.assertEqual(report["slots"]["snow"]["mask_pixels"], 10_577)
            else:
                self.assertEqual(report["snow_bottom"], 187.9)

    def test_source_covers_are_the_english_originals(self):
        import hashlib

        reference = PROOF_DIR / "source" / "decades-1930s.reference.jpg"
        source_1930 = ORIGINALS_DIR / "folder-dc-1930.jpg"
        digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(digest(source_1930), digest(reference))
        seen = set()
        for decade in DECADES:
            cover = self._cover(decade)
            self.assertEqual(cover.shape, (394, 700, 3), decade)
            seen.add(hashlib.sha256(cover.tobytes()).hexdigest())
        self.assertEqual(len(seen), 10)

    def test_outside_pixels_are_literally_unchanged(self):
        source = self._cover("1980s")
        result = compose_cover(source, self.posters, "1980s")
        union = union_mask("1980s")
        self.assertTrue(np.array_equal(source[~union], result.composite[~union]))
        self.assertFalse(np.array_equal(source[union], result.composite[union]))

    def test_deterministic_output(self):
        source = self._cover("2010s")
        first = compose_cover(source, self.posters, "2010s").report["composite_sha256"]
        second = compose_cover(source, self.posters, "2010s").report["composite_sha256"]
        self.assertEqual(first, second)

    def test_rejects_missing_slot(self):
        source = self._cover("1990s")
        incomplete = dict(self.posters)
        incomplete.pop("dracula")
        with self.assertRaises(CompositionError):
            compose_cover(source, incomplete, "1990s")

    def test_rejects_blank_and_wrong_shape_posters(self):
        blank = np.zeros((750, 500, 3), np.uint8)
        with self.assertRaises(PosterValidationError):
            validate_poster(blank)
        tiny = np.full((150, 100, 3), 128, np.uint8)
        with self.assertRaises(PosterValidationError):
            validate_poster(tiny)
        landscape = np.full((500, 750, 3), 128, np.uint8)
        with self.assertRaises(PosterValidationError):
            validate_poster(landscape)


if __name__ == "__main__":
    unittest.main()
