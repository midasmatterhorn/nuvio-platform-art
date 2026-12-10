from __future__ import annotations

import unittest

import cv2
import numpy as np

from editorial_live_refresh import geometry
from editorial_live_refresh.config import COVER_BY_ID, SLOT_ORDER, cover_asset


def solid_posters(seed: int = 0) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    return {
        slot: rng.integers(0, 255, size=(750, 500, 3), dtype=np.uint8)
        for slot in SLOT_ORDER
    }


class ComposeTests(unittest.TestCase):
    def _compose(self, cover_id: str):
        cover = COVER_BY_ID[cover_id]
        current = cv2.imread(str(cover_asset(cover_id)), cv2.IMREAD_COLOR)
        self.assertIsNotNone(current)
        composed, stats = geometry.compose(current, solid_posters())
        return cover, current, composed, stats

    def test_outside_masks_is_byte_exact_700(self):
        cover, current, composed, stats = self._compose("trending-now")
        masks = geometry.masks_for(*cover.canvas)
        outside = ~geometry.union_mask(masks)
        self.assertEqual(int(np.count_nonzero(np.any(composed[outside] != current[outside], axis=1))), 0)
        self.assertEqual(stats["outside_mask_differing_pixels"], 0)

    def test_outside_masks_is_byte_exact_1400(self):
        cover, current, composed, stats = self._compose("top-picks")
        self.assertEqual(cover.canvas, (1400, 788))
        masks = geometry.masks_for(*cover.canvas)
        outside = ~geometry.union_mask(masks)
        self.assertEqual(int(np.count_nonzero(np.any(composed[outside] != current[outside], axis=1))), 0)

    def test_safe_area_title_pixels_are_never_touched(self):
        for cid in ("trending-now", "top-picks", "top-rated", "movie-series"):
            cover, current, composed, _ = self._compose(cid)
            masks = geometry.masks_for(*cover.canvas)
            labels = geometry.label_mask(current)
            self.assertEqual(int((geometry.union_mask(masks) & labels).sum()), 0)

    def test_render_is_deterministic(self):
        cover = COVER_BY_ID["trending-now"]
        current = cv2.imread(str(cover_asset("trending-now")), cv2.IMREAD_COLOR)
        first, _ = geometry.compose(current, solid_posters(1))
        second, _ = geometry.compose(current, solid_posters(1))
        self.assertEqual(first.tobytes(), second.tobytes())

    def test_missing_slot_fails(self):
        current = cv2.imread(str(cover_asset("trending-now")), cv2.IMREAD_COLOR)
        posters = solid_posters()
        posters.pop("robin")
        with self.assertRaises(Exception):
            geometry.compose(current, posters)

    def test_each_mask_changes_pixels(self):
        cover = COVER_BY_ID["trending-now"]
        current = cv2.imread(str(cover_asset("trending-now")), cv2.IMREAD_COLOR)
        _, stats = geometry.compose(current, solid_posters())
        for slot in SLOT_ORDER:
            self.assertGreater(stats[slot]["changed_pixels"], 0)


if __name__ == "__main__":
    unittest.main()
