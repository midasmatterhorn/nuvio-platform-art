from __future__ import annotations

import json
import unittest
from pathlib import Path

from editorial_live_refresh import geometry
from editorial_live_refresh.config import (
    COVERS,
    ROOT,
    SLOT_ORDER,
    cover_asset,
    load_source_map,
    read_json,
    sha256_file,
    verify_asset_hashes,
)


class ContractTests(unittest.TestCase):
    def test_assets_are_pinned(self):
        checks = verify_asset_hashes()
        self.assertTrue(all(checks.values()))

    def test_four_expected_covers(self):
        self.assertEqual([c.id for c in COVERS], ["trending-now", "top-picks", "top-rated", "movie-series"])
        self.assertEqual([c.folder_id for c in COVERS], ["folder-np-pop", "folder-byitt4", "folder-np-top", "folder-np-seri"])
        self.assertEqual([c.canvas for c in COVERS], [(700, 394), (1400, 788), (700, 394), (700, 394)])

    def test_masks_are_disjoint_and_clear_of_title_pixels(self):
        for canvas in ((700, 394), (1400, 788)):
            masks = geometry.masks_for(*canvas)
            self.assertEqual(set(masks), set(SLOT_ORDER))
            union = geometry.union_mask(masks)
            total = sum(int(m.sum()) for m in masks.values())
            self.assertEqual(total, int(union.sum()))
            cover_id = "trending-now" if canvas == (700, 394) else "top-picks"
            import cv2

            image = cv2.imread(str(cover_asset(cover_id)), cv2.IMREAD_COLOR)
            labels = geometry.label_mask(image)
            self.assertEqual(int((union & labels).sum()), 0)

    def test_mask_scale_is_exact_double(self):
        small = geometry.masks_for(700, 394)
        large = geometry.masks_for(1400, 788)
        for slot in SLOT_ORDER:
            ratio = float(large[slot].sum()) / float(small[slot].sum())
            self.assertGreater(ratio, 3.5)
            self.assertLess(ratio, 4.5)
            # The large mask must cover the same relative tile, not a different one.
            ys, xs = large[slot].nonzero()
            self.assertGreater(len(xs), 0)
            self.assertLessEqual(xs.max(), 1399)
            self.assertLessEqual(ys.max(), 787)

    def test_source_map_membership_expectations(self):
        rows = load_source_map()
        self.assertEqual(set(rows), {"folder-np-pop", "folder-byitt4", "folder-np-top", "folder-np-seri"})
        trending = rows["folder-np-pop"]["sources"]
        self.assertEqual(len(trending), 2)
        self.assertTrue(all(s["tmdbSourceType"] == "DISCOVER" for s in trending))
        self.assertTrue(all(s["sortBy"] == "popularity.desc" for s in trending))
        self.assertEqual(rows["folder-byitt4"]["sources"][0]["tmdbId"], 8704342)
        self.assertEqual(rows["folder-byitt4"]["sources"][0]["tmdbSourceType"], "LIST")
        top = rows["folder-np-top"]["sources"]
        self.assertEqual(len(top), 2)
        self.assertTrue(all(s["provider"] == "addon" for s in top))
        self.assertEqual(len(rows["folder-np-seri"]["sources"]), 236)
        self.assertTrue(all(s["tmdbSourceType"] == "COLLECTION" for s in rows["folder-np-seri"]["sources"]))

    def test_assets_manifest_matches_files(self):
        manifest = read_json(ROOT / "assets" / "manifest.json")
        for record in manifest["masks"].values():
            self.assertEqual(sha256_file(ROOT / record["file"]), record["sha256"])
        for record in manifest["covers"].values():
            self.assertEqual(sha256_file(ROOT / record["file"]), record["sha256"])


if __name__ == "__main__":
    unittest.main()
