from __future__ import annotations

import unittest
from datetime import date

import cv2
import numpy as np

from editorial_live_refresh import geometry
from editorial_live_refresh.config import COVER_BY_ID, SLOT_ORDER, cover_asset
from editorial_live_refresh.stremlist import _parse_installed_urls
from editorial_live_refresh.tmdb import TmdbClient
from editorial_live_refresh.verify import verify_selection


def _posters(seed=3):
    rng = np.random.default_rng(seed)
    return {slot: rng.integers(0, 255, (750, 500, 3), dtype=np.uint8) for slot in SLOT_ORDER}


class IoTests(unittest.TestCase):
    def test_nuvio_escaped_addon_array_parses(self):
        raw = '["https\\://a.example/manifest.json","https\\://b.example/x\\=1/manifest.json"]'
        urls = _parse_installed_urls(raw)
        self.assertEqual(urls, ["https://a.example/manifest.json", "https://b.example/x=1/manifest.json"])

    def test_jpeg_delivery_drift_is_bounded_outside_masks(self):
        cover = COVER_BY_ID["trending-now"]
        current = cv2.imread(str(cover_asset("trending-now")), cv2.IMREAD_COLOR)
        canvas, _ = geometry.compose(current, _posters())
        encoded = geometry.encode_jpeg(canvas, quality=98)
        decoded = geometry.decode_image(encoded)
        outside = ~geometry.union_mask(geometry.masks_for(*cover.canvas))
        delta = np.abs(decoded.astype(np.int16) - canvas.astype(np.int16))
        self.assertLessEqual(int(delta[outside].max()), 12)
        self.assertLessEqual(float(delta[outside].mean()), 0.5)

    def test_png_is_exact_outside_masks(self):
        cover = COVER_BY_ID["top-picks"]
        current = cv2.imread(str(cover_asset("top-picks")), cv2.IMREAD_COLOR)
        canvas, _ = geometry.compose(current, _posters())
        decoded = geometry.decode_image(geometry.encode_png(canvas))
        outside = ~geometry.union_mask(geometry.masks_for(*cover.canvas))
        self.assertEqual(int(np.count_nonzero(np.any(decoded[outside] != canvas[outside], axis=1))), 0)

    def test_tmdb_repr_does_not_contain_the_key(self):
        client = TmdbClient("super-secret-value-123")
        self.assertNotIn("super-secret", repr(client))
        self.assertIn("redacted", repr(client))

    def test_verify_rejects_unsorted_selection(self):
        selection = {
            "as_of": "2026-12-06",
            "covers": {},
        }
        for cid in COVER_BY_ID:
            selection["covers"][cid] = {
                "folder_id": COVER_BY_ID[cid].folder_id,
                "status": "keep_existing",
                "selected": [],
            }
        selection["covers"]["trending-now"] = {
            "folder_id": "folder-np-pop",
            "status": "replace",
            "selected": [
                {
                    "rank": i + 1,
                    "slot": SLOT_ORDER[i],
                    "source_id": f"id{i}",
                    "title": f"Title {i}",
                    "release_date": day,
                    "precision": "day",
                    "poster_url": f"https://x/{i}.jpg",
                    "poster_file": f"{i}.jpg",
                    "poster_sha256": "0" * 64,
                    "source_index": i,
                }
                for i, day in enumerate(["2026-01-01", "2026-04-01", "2026-03-01", "2026-02-01"])
            ],
        }
        problems = verify_selection(selection)
        self.assertTrue(any("newest-first" in p for p in problems))


if __name__ == "__main__":
    unittest.main()


class KeepExistingBuildTests(unittest.TestCase):
    def test_keep_existing_removes_stale_local_outputs_only(self):
        import tempfile
        from pathlib import Path
        from editorial_live_refresh import build

        old_out, old_canonical = build.OUT, build.CANONICAL_DIR
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build.OUT = root / "out"
            build.CANONICAL_DIR = build.OUT / "canonical"
            build.OUT.mkdir(parents=True)
            build.CANONICAL_DIR.mkdir(parents=True)
            delivery = build.OUT / build.COVER_BY_ID["trending-now"].output_name
            canonical = build.CANONICAL_DIR / "trending-now.png"
            delivery.write_bytes(b"stale")
            canonical.write_bytes(b"stale")
            selection = {"covers": {"trending-now": {"status": "keep_existing", "reason": "insufficient"}}}
            result = build.build_cover("trending-now", selection)
            self.assertEqual(result["status"], "keep_existing")
            self.assertFalse(delivery.exists())
            self.assertFalse(canonical.exists())
            self.assertEqual(len(result["removed_local_outputs"]), 2)
        build.OUT, build.CANONICAL_DIR = old_out, old_canonical
