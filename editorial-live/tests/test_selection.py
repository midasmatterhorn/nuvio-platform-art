from __future__ import annotations

import unittest
from datetime import date

from editorial_live_refresh.config import SLOT_ORDER
from editorial_live_refresh.selection import (
    assert_selection_is_membership,
    fetch_and_validate,
    filter_candidates,
    selection_record,
)
from editorial_live_refresh.sources import Candidate
from editorial_live_refresh.config import COVER_BY_ID
from editorial_live_refresh.transport import HttpError

from .support import candidate, downloader_for, poster_bytes

TODAY = date(2026, 12, 6)


class SelectionTests(unittest.TestCase):
    def test_newest_first_and_popularity_ignored(self):
        rows = [
            candidate("Popular Old", "2019-01-01", popularity=9999, index=0),
            candidate("Middle", "2024-05-01", popularity=1, index=1),
            candidate("Newest", "2026-11-01", popularity=0.1, index=2),
            candidate("Tie A", "2025-03-01", index=3),
            candidate("Tie B", "2025-03-01", index=4),
        ]
        kept, rejected = filter_candidates(rows, TODAY)
        self.assertEqual([c.title for c in kept], ["Newest", "Tie A", "Tie B", "Middle", "Popular Old"])
        self.assertEqual(rejected["future"], 0)

    def test_future_undated_and_year_only_are_rejected(self):
        rows = [
            candidate("Future", "2027-01-01"),
            candidate("No Date", None),
            candidate("This Year Year Only", "2026-01-01", precision="year"),
            candidate("Past Year Only", "2024-01-01", precision="year"),
        ]
        kept, rejected = filter_candidates(rows, TODAY)
        self.assertEqual([c.title for c in kept], ["Past Year Only"])
        self.assertEqual(rejected["future"], 1)
        self.assertEqual(rejected["undated"], 1)
        self.assertEqual(rejected["ambiguous_year_only"], 1)

    def test_duplicate_id_or_poster_is_collapsed(self):
        rows = [
            candidate("One", "2026-01-01", source_id="movie:1", poster="https://x/1.jpg"),
            candidate("One duplicate id", "2026-02-01", source_id="movie:1", poster="https://x/2.jpg"),
            candidate("Two", "2026-01-02", source_id="movie:2", poster="https://x/1.jpg"),
            candidate("Three", "2026-01-03", source_id="movie:3", poster="https://x/3.jpg"),
        ]
        kept, rejected = filter_candidates(rows, TODAY)
        self.assertEqual([c.title for c in kept], ["Three", "One"])
        self.assertEqual(rejected["duplicate"], 2)

    def test_posters_are_validated_and_bad_ones_skipped(self):
        rows = [
            candidate("Good One", "2026-11-01", source_id="1", poster="https://x/1.jpg"),
            candidate("Broken", "2026-10-01", source_id="2", poster="https://x/2.jpg"),
            candidate("Flat", "2026-09-01", source_id="3", poster="https://x/3.jpg"),
            candidate("Good Two", "2026-08-01", source_id="4", poster="https://x/4.jpg"),
            candidate("Good Three", "2026-07-01", source_id="5", poster="https://x/5.jpg"),
            candidate("Good Four", "2026-06-01", source_id="6", poster="https://x/6.jpg"),
        ]
        from io import BytesIO
        import numpy as np
        import cv2

        flat = np.full((750, 500, 3), 120, dtype=np.uint8)
        ok, flat_buf = cv2.imencode(".jpg", flat)
        self.assertTrue(ok)
        mapping = {
            "https://x/1.jpg": poster_bytes(seed=1),
            "https://x/2.jpg": b"not an image",
            "https://x/3.jpg": flat_buf.tobytes(),
            "https://x/4.jpg": poster_bytes(seed=4),
            "https://x/5.jpg": poster_bytes(seed=5),
            "https://x/6.jpg": poster_bytes(seed=6),
        }
        chosen, skipped = fetch_and_validate(rows, poster_dir=None, today=TODAY, downloader=downloader_for(mapping))
        self.assertEqual([p.candidate.title for p in chosen], ["Good One", "Good Two", "Good Three", "Good Four"])
        self.assertEqual([p.slot for p in chosen], list(SLOT_ORDER))
        self.assertEqual({s["reason"] for s in skipped}, {"not_an_image", "flat_placeholder"})

    def test_download_failure_is_skipped(self):
        rows = [
            candidate("A", "2026-01-01", poster="https://x/a.jpg"),
            candidate("B", "2026-01-02", poster="https://x/b.jpg"),
        ]
        mapping = {
            "https://x/a.jpg": HttpError("request failed (HTTP 500)"),
            "https://x/b.jpg": poster_bytes(seed=2),
        }
        chosen, skipped = fetch_and_validate(rows, poster_dir=None, today=TODAY, downloader=downloader_for(mapping))
        self.assertEqual([p.candidate.title for p in chosen], ["B"])
        self.assertTrue(skipped[0]["reason"].startswith("download:"))

    def test_insufficient_posters_keep_existing(self):
        rows = [candidate("Only", "2026-01-01", poster="https://x/1.jpg")]
        mapping = {"https://x/1.jpg": poster_bytes(seed=1)}
        chosen, _ = fetch_and_validate(rows, poster_dir=None, today=TODAY, downloader=downloader_for(mapping))
        record = selection_record(COVER_BY_ID["trending-now"], chosen, {}, {}, [], TODAY)
        self.assertEqual(record["status"], "keep_existing")
        self.assertIn("insufficient", record["reason"])

    def test_fabricated_title_is_rejected(self):
        member = candidate("Real", "2026-01-01", poster="https://x/1.jpg")
        mapping = {"https://x/1.jpg": poster_bytes(seed=1)}
        chosen, _ = fetch_and_validate([member], poster_dir=None, today=TODAY, downloader=downloader_for(mapping))
        record = selection_record(COVER_BY_ID["trending-now"], chosen, {}, {}, [], TODAY)
        record["selected"][0]["title"] = "Invented"
        with self.assertRaises(Exception):
            assert_selection_is_membership(record, [member])

    def test_collection_membership_uses_newest_part_date(self):
        rows = [
            candidate("Older Collection", "2025-01-01", media="collection"),
            candidate("Newer Collection", "2026-11-01", media="collection"),
        ]
        kept, _ = filter_candidates(rows, TODAY)
        self.assertEqual(kept[0].title, "Newer Collection")


if __name__ == "__main__":
    unittest.main()
