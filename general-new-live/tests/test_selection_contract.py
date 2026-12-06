"""Selector integration tests: real filters, English posters, fail-closed."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from general_new_live_integration import paths
from general_new_live_integration.selection import (
    build_integration_selection,
    load_catalog,
    sanitize_selector_manifest,
    selector_provenance,
)
from general_new_live_integration.vendor.new_cover_source_selectors import (
    SelectionOptions,
    VerificationError,
    build_plan,
)
from tests.support import make_fixture, make_poster, sha256


class FakeClient:
    def __init__(self, root: Path, fail_at: int | None = None):
        self.root = root
        self.fail_at = fail_at
        self.calls = 0

    def download_image(self, url: str, destination: str | Path) -> dict:
        self.calls += 1
        if self.fail_at is not None and self.calls == self.fail_at:
            raise VerificationError("simulated download failure")
        path = Path(destination)
        make_poster(path, seed=1000 + self.calls)
        return {
            "path": str(path),
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
            "format": "jpeg",
            "width": 500,
            "height": 750,
            "content_type": "image/jpeg",
        }


class SelectorContract(unittest.TestCase):
    def test_vendored_selector_is_byte_identical(self):
        result = selector_provenance()
        self.assertEqual(result["result"], "PASS", result)
        self.assertGreaterEqual(result["files"], 10)

    def test_source_map_is_exactly_the_83_targets(self):
        catalog = load_catalog()
        self.assertEqual(catalog.collection_counts(), {"Genres": 18, "Themes": 46, "World Cinema": 19})
        self.assertEqual(len(catalog.folders), 83)
        for folder in catalog.folders:
            self.assertEqual({source.media_type for source in folder.sources}, {"movie", "tv"})
            for source in folder.sources:
                self.assertNotIn("popularity", source.sort_by)
                self.assertTrue(source.sort_by.endswith(".desc"))

    def test_offline_plan_uses_only_new_date_sorts_and_real_filters(self):
        catalog = load_catalog()
        options = SelectionOptions(today=date(2026, 12, 6), tiles_per_folder=4)
        plan = build_plan(catalog, options)
        self.assertEqual(plan["summary"], {"folders": 83, "sources": 166})
        for folder in plan["folders"]:
            for source in folder["sources"]:
                self.assertNotIn("popularity", source["sort_by"])
                self.assertEqual(source["params_page1"]["sort_by"], source["sort_by"])
                self.assertNotIn("popularity.desc", json.dumps(source["params_page1"]))
                self.assertEqual(
                    source["params_page1"][
                        (
                            "primary_release_date.lte"
                            if source["media_type"] == "movie"
                            else "first_air_date.lte"
                        )
                    ],
                    "2026-12-06",
                )

    def test_integration_download_maps_rank_to_slot_and_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = make_fixture(root, folders=2)
            document = fixture["document"]
            client = FakeClient(root)
            integration = build_integration_selection(
                document,
                client,
                poster_root=root / "posters-out",
                reuse_existing=False,
            )
            self.assertEqual(integration["summary"]["replace"], 2)
            self.assertEqual(integration["summary"]["posters"], 8)
            self.assertEqual(integration["summary"]["downloaded"], 8)
            for folder in integration["folders"]:
                self.assertEqual(folder["action"], "replace")
                self.assertEqual(
                    [poster["slot"] for poster in folder["posters"]],
                    ["snow", "robin", "dracula", "disney"],
                )
                for poster in folder["posters"]:
                    self.assertEqual(poster["iso_639_1"], "en")
                    path = root / "posters-out" / folder["folder_id"] / Path(poster["file"]).name
                    self.assertTrue(path.is_file(), path)
                    self.assertEqual(len(poster["sha256"]), 64)

    def test_one_failed_download_downgrades_the_whole_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = make_fixture(root, folders=1)
            client = FakeClient(root, fail_at=2)
            integration = build_integration_selection(
                fixture["document"],
                client,
                poster_root=root / "posters-out",
                reuse_existing=False,
            )
            folder = integration["folders"][0]
            self.assertEqual(folder["action"], "keep_existing")
            self.assertEqual(folder["reason"], "poster_download_or_validation_failed")
            self.assertEqual(folder["posters"], [])
            self.assertEqual(integration["summary"]["downgraded_after_download"], 1)

    def test_public_selector_record_never_keeps_absolute_paths(self):
        manifest = {
            "schema": "nuvio-new-cover-source-selection/v1",
            "folders": [
                {
                    "folder_id": "x",
                    "posters": [
                        {
                            "saved": {
                                "path": "/Users/somebody/private/poster.jpg",
                                "sha256": "a" * 64,
                            }
                        }
                    ],
                }
            ],
        }
        cleaned = sanitize_selector_manifest(manifest)
        self.assertEqual(cleaned["folders"][0]["posters"][0]["saved"]["path"], "poster.jpg")
        self.assertNotIn("/Users/", json.dumps(cleaned))


if __name__ == "__main__":
    unittest.main()
