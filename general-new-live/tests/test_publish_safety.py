"""Publication safety tests: no secrets, no profile data, no local paths."""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from general_new_live_integration import paths, publish


def _png(path: Path, value: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.full((394, 700, 3), value, dtype=np.uint8)
    cv2.imwrite(str(path), image)


def _jpg(path: Path, value: int = 20) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.full((394, 700, 3), value, dtype=np.uint8)
    cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 95])


def _safe_publication() -> dict:
    return {
        "schema": "nuvio-general-new-live-integration/publication-v1",
        "safety": {
            "secrets_included": False,
            "profile_data_included": False,
            "uploads_performed": False,
            "profiles_changed": False,
        },
    }


class PublicationSafety(unittest.TestCase):
    def test_audit_rejects_a_secret(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "PUBLICATION.json").write_text(json.dumps(_safe_publication()))
            (root / "notes.txt").write_text("key=0123456789abcdef0123456789abcdef\n")
            result = publish.audit_tree(root, allow_partial=True)
            self.assertEqual(result["result"], "FAIL")
            self.assertTrue(any("0-9a-f" in item["pattern"] or "api_key" in item["pattern"] for item in result["findings"]))

    def test_audit_rejects_profile_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "PUBLICATION.json").write_text(json.dumps(_safe_publication()))
            (root / "nuvio_profiles.properties").write_text("profile_name=Private\n")
            result = publish.audit_tree(root, allow_partial=True)
            self.assertEqual(result["result"], "FAIL")
            self.assertTrue(any("profile" in item["pattern"] for item in result["findings"]))

    def test_audit_accepts_a_safe_tree_with_sha256(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "PUBLICATION.json").write_text(json.dumps(_safe_publication()))
            (root / "covers" / "png").mkdir(parents=True)
            _png(root / "covers" / "png" / "x.png")
            (root / "checks").mkdir()
            (root / "checks" / "hashes.json").write_text(
                json.dumps({"sha256": "a" * 64})
            )
            result = publish.audit_tree(root, allow_partial=True)
            self.assertEqual(result["result"], "PASS", result["findings"])

    def test_public_selection_removes_local_paths(self):
        selection = {
            "folders": [
                {
                    "folder_id": "x",
                    "posters": [
                        {"file": "/Users/private/poster.jpg", "url": "https://image.tmdb.org/x.jpg"}
                    ],
                }
            ]
        }
        cleaned = publish._public_selection(selection)
        self.assertNotIn("file", cleaned["folders"][0]["posters"][0])
        self.assertNotIn("/Users/", json.dumps(cleaned))

    def test_public_coverage_removes_poster_paths(self):
        coverage = {
            "covers": {
                "x": {"slots": {"snow": {"poster_file": "work/posters/x/01-snow.jpg"}}}
            }
        }
        cleaned = publish._public_coverage(coverage)
        self.assertNotIn(
            "poster_file", cleaned["covers"]["x"]["slots"]["snow"]
        )

    def test_build_bundle_refuses_failed_verification(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checks = root / "checks"
            checks.mkdir()
            (checks / "verify.json").write_text(json.dumps({"summary": {"result": "FAIL"}}))
            with mock.patch.object(paths, "CHECKS", checks), mock.patch.object(
                paths, "DIST", root / "dist"
            ):
                with self.assertRaises(RuntimeError):
                    publish.build_bundle(allow_partial=True)

    def test_build_bundle_contains_only_public_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            out = root / "out"
            checks = root / "checks"
            dist = root / "dist"
            _png(out / "png" / "folder-test.png")
            _jpg(out / "jpg" / "folder-test.jpg")
            checks.mkdir()
            (checks / "verify.json").write_text(
                json.dumps({"summary": {"result": "PASS"}})
            )
            (checks / "selection.json").write_text(
                json.dumps(
                    {
                        "today": "2026-12-06",
                        "folders": [
                            {
                                "folder_id": "folder-test",
                                "posters": [
                                    {"file": "work/posters/folder-test/01-snow.jpg", "url": "https://image.tmdb.org/x.jpg"}
                                ],
                            }
                        ],
                        "selector": {"source_map": {"sha256": "b" * 64}},
                    }
                )
            )
            (checks / "coverage.json").write_text(
                json.dumps(
                    {
                        "summary": {
                            "covers": 1,
                            "selector_replace": 1,
                            "selector_keep_existing": 0,
                            "action_replace": 1,
                            "action_keep_existing": 0,
                            "slots_total": 4,
                            "slots_applied": 4,
                            "slots_preserved": 0,
                            "slot_coverage_of_all_slots": 1.0,
                            "posters_selected_available": 4,
                            "posters_applied": 4,
                            "poster_coverage_of_selected_posters": 1.0,
                            "covers_all_four": 1,
                            "covers_zero_change": 0,
                            "by_collection": {
                                "Genres": {"covers": 1},
                                "Themes": {"covers": 0},
                                "World Cinema": {"covers": 0},
                            },
                            "all_outside_exact": True,
                            "all_protected_exact": True,
                            "all_label_exact": True,
                            "all_fade_exact": True,
                        },
                        "covers": {
                            "folder-test": {
                                "slots": {"snow": {"poster_file": "work/posters/x.jpg"}}
                            }
                        },
                    }
                )
            )
            (checks / "coverage.csv").write_text("folder_id\nfolder-test\n")
            with mock.patch.object(paths, "OUT", out), mock.patch.object(
                paths, "CHECKS", checks
            ), mock.patch.object(paths, "DIST", dist):
                result = publish.build_bundle(
                    output_dir=dist, bundle_date="2026-12-06", allow_partial=True
                )
            self.assertTrue(Path(result["bundle"]).is_file())
            self.assertEqual(result["audit"]["result"], "PASS", result["audit"])
            with zipfile.ZipFile(result["bundle"]) as archive:
                names = archive.namelist()
            self.assertIn("covers/png/folder-test.png", names)
            self.assertIn("covers/jpg/folder-test.jpg", names)
            self.assertIn("checks/selection.json", names)
            self.assertIn("PUBLICATION.json", names)
            self.assertIn("SHA256SUMS.txt", names)
            joined = "\n".join(names)
            self.assertNotIn("work/posters", joined)
            self.assertNotIn("assets/source-map", joined)
            self.assertNotIn("nuvio_", joined)
            with zipfile.ZipFile(result["bundle"]) as archive:
                selection = json.loads(archive.read("checks/selection.json"))
            self.assertNotIn("file", selection["folders"][0]["posters"][0])
            with zipfile.ZipFile(result["bundle"]) as archive:
                coverage = json.loads(archive.read("checks/coverage.json"))
            self.assertNotIn(
                "poster_file", coverage["covers"]["folder-test"]["slots"]["snow"]
            )


if __name__ == "__main__":
    unittest.main()
