"""Mask geometry must match the vendored verified proof artifacts exactly."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live.masks import (  # noqa: E402
    FADE_ZONE_MAX_U,
    SLOT_ORDER,
    SNOW_FIX_MASK_PIXELS,
    assert_invariants,
    fade_zone_mask,
    mask_report,
    masks_for,
    tile_for,
    union_mask,
)
from decades_live.selection import PROOF_DIR  # noqa: E402

DECADES = [f"{year}s" for year in range(1930, 2030, 10)]


class MaskGeometryTests(unittest.TestCase):
    def test_four_strict_slots_only(self):
        self.assertEqual(SLOT_ORDER, ("snow", "robin", "dracula", "disney"))

    def test_shared_union_count_and_fraction(self):
        for decade in DECADES:
            if decade == "1970s":
                continue
            union = union_mask(decade)
            self.assertEqual(int(union.sum()), 95_058, decade)
            self.assertAlmostEqual(float(union.mean()), 0.344663, places=6)

    def test_1970_verified_fix(self):
        report = assert_invariants("1970s")
        self.assertEqual(report["slots"]["snow"], 10_577)
        self.assertEqual(report["mask_pixels"], SNOW_FIX_MASK_PIXELS)
        self.assertEqual(tile_for("1970s", "snow").y1, 183.0)
        self.assertEqual(tile_for("1980s", "snow").y1, 187.9)

    def test_masks_byte_equal_to_vendored_proof(self):
        proof_masks = PROOF_DIR / "masks"
        self.assertTrue(proof_masks.is_dir(), proof_masks)
        generated = masks_for("1930s")
        for slot in SLOT_ORDER:
            reference = cv2.imread(str(proof_masks / f"mask_{slot}.png"), cv2.IMREAD_GRAYSCALE)
            self.assertIsNotNone(reference, slot)
            self.assertTrue(
                np.array_equal(reference > 0, generated[slot]),
                f"{slot} mask differs from the vendored proof mask",
            )

    def test_fade_zone_never_touched(self):
        fade = fade_zone_mask()
        for decade in DECADES:
            union = union_mask(decade)
            self.assertEqual(int((union & fade).sum()), 0, decade)
            self.assertGreaterEqual(mask_report(decade)["min_rectified_u"], FADE_ZONE_MAX_U)

    def test_each_decade_has_the_four_slot_counts(self):
        expected = {"snow": 11_304, "robin": 33_032, "dracula": 36_294, "disney": 14_428}
        for decade in DECADES:
            report = mask_report(decade)
            expected_snow = 10_577 if decade == "1970s" else expected["snow"]
            self.assertEqual(report["slots"]["snow"], expected_snow, decade)
            for slot in ("robin", "dracula", "disney"):
                self.assertEqual(report["slots"][slot], expected[slot], f"{decade}/{slot}")


if __name__ == "__main__":
    unittest.main()
