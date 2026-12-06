"""Geometry and pixel-mask contract tests."""

from __future__ import annotations

import unittest

import numpy as np

from general_new_live_integration.geometry import (
    IMAGE_H,
    IMAGE_W,
    SLOTS,
    TILES,
    fit_poster,
    label_mask,
    left_fade_mask,
    load_masks,
    mask_guard,
    protected_mask,
    render_slot,
    sha256_bytes,
    slot_status,
    union_mask,
    validate_geometry,
)
from tests.support import make_poster


class GeometryContract(unittest.TestCase):
    def test_geometry_assets_match_the_proof(self):
        result = validate_geometry()
        self.assertEqual(result["result"], "PASS", result["errors"])
        self.assertEqual(result["mask_pixels"]["snow"], 11304)
        self.assertEqual(result["mask_pixels"]["robin"], 33032)
        self.assertEqual(result["mask_pixels"]["dracula"], 36294)
        self.assertEqual(result["mask_pixels"]["disney"], 14428)
        self.assertEqual(result["mask_union_pixels"], 95058)
        self.assertTrue(result["masks_disjoint"])

    def test_masks_never_touch_label_or_fade(self):
        masks = load_masks()
        protected = protected_mask()
        label = label_mask()
        fade = left_fade_mask()
        for slot in SLOTS:
            self.assertEqual(int((masks[slot] & protected).sum()), 0, slot)
            self.assertEqual(int((masks[slot] & label).sum()), 0, slot)
            self.assertEqual(int((masks[slot] & fade).sum()), 0, slot)

    def test_mask_guard_accepts_every_paintable_status(self):
        for slot in SLOTS:
            for status in ("proved", "proved_weak", "internal_edge_outlier"):
                allowed, reason = mask_guard(slot, status)
                self.assertTrue(allowed, f"{slot}/{status}: {reason}")

    def test_slot_status_thresholds(self):
        def rows(*deltas, weak=()):
            return [
                {
                    "edge": str(index),
                    "declared": 0.0,
                    "measured": float(delta),
                    "delta": float(delta),
                    "snr": 0.5 if index in weak else 8.0,
                    "peak": 1.0,
                    "weak": index in weak,
                }
                for index, delta in enumerate(deltas)
            ]

        self.assertEqual(slot_status(rows(0, 0, 0))[0], "proved")
        self.assertEqual(slot_status(rows(0, 0))[0], "proved_weak")
        self.assertEqual(slot_status(rows(0, 4))[0], "internal_edge_outlier")
        self.assertEqual(slot_status(rows(0, 9))[0], "unproved")
        self.assertEqual(slot_status(rows(0, 0, 6))[0], "unproved")
        self.assertEqual(slot_status(rows(0, 0, 0, 0, weak=(0, 1)))[0], "proved_weak")

    def test_render_changes_only_masked_pixels(self):
        rng = np.random.default_rng(3)
        source = rng.integers(0, 256, size=(IMAGE_H, IMAGE_W, 3), dtype=np.uint8)
        working = source.copy()
        mask = load_masks(erode=1)["robin"]
        poster = make_poster_image()
        changed = render_slot(working, mask, TILES["robin"], poster)
        self.assertEqual(changed, int(mask.sum()))
        diff = np.any(working != source, axis=2)
        self.assertFalse(bool((diff & ~mask).any()))
        self.assertTrue(diff.any())
        self.assertEqual(
            sha256_bytes(working[~mask]),
            sha256_bytes(source[~mask]),
        )
        # Protected areas are untouched even if the mask were maliciously wide.
        self.assertFalse(bool(diff[label_mask()].any()))
        self.assertFalse(bool(diff[left_fade_mask()].any()))

    def test_render_is_deterministic(self):
        rng = np.random.default_rng(4)
        source = rng.integers(0, 256, size=(IMAGE_H, IMAGE_W, 3), dtype=np.uint8)
        poster = make_poster_image()
        a, b = source.copy(), source.copy()
        mask = load_masks(erode=2)["dracula"]
        render_slot(a, mask, TILES["dracula"], poster)
        render_slot(b, mask, TILES["dracula"], poster)
        self.assertTrue(np.array_equal(a, b))

    def test_fit_poster_returns_tile_shape(self):
        poster = make_poster_image()
        for slot in SLOTS:
            fitted = fit_poster(poster, TILES[slot])
            self.assertEqual(
                fitted.shape[:2],
                (int(round(TILES[slot].height)), int(round(TILES[slot].width))),
            )

    def test_union_is_disjoint(self):
        masks = load_masks()
        total = sum(int(masks[slot].sum()) for slot in SLOTS)
        self.assertEqual(int(union_mask(masks).sum()), total)


def make_poster_image() -> np.ndarray:
    import cv2
    import tempfile
    from pathlib import Path

    path = Path(tempfile.mkdtemp()) / "poster.jpg"
    from tests.support import make_poster

    make_poster(path, seed=1)
    return cv2.imread(str(path), cv2.IMREAD_COLOR)


if __name__ == "__main__":
    unittest.main()
