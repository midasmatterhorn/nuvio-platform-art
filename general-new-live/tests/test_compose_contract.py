"""Composite and independent-verification contract tests (offline)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from general_new_live_integration import compose, paths, verify as verify_module
from general_new_live_integration.geometry import (
    SLOTS,
    load_masks,
    union_mask,
)
from tests.support import make_fixture, proved_rows, sha256


class ComposeContract(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.fixture = make_fixture(self.root, folders=2)
        self.out = self.root / "out"
        self.checks = self.root / "checks"

    def tearDown(self):
        self.temporary.cleanup()

    def _patched(self):
        return (
            mock.patch.object(paths, "COVERS", self.fixture["covers"]),
            mock.patch.object(paths, "COVERS_CONFIG", self.fixture["covers_config"]),
        )

    def _build(self, selection=None, strict=False):
        selection = selection or self.fixture["selection"]
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            compose, "measure_slots", return_value=proved_rows()
        ):
            return compose.build(
                selection,
                output_root=self.out,
                checks_root=self.checks,
                options=compose.BuildOptions(strict_geometry=strict),
            )

    def _verify(self, selection_path=None):
        selection_path = selection_path or self.fixture["selection"]
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            verify_module, "measure_slots", return_value=proved_rows()
        ):
            return verify_module.verify(
                selection_path,
                self.checks / "coverage.json",
                output_root=self.out,
                checks_root=self.checks,
            )

    def test_full_pipeline_changes_only_the_four_masks(self):
        document = self._build()
        summary = document["summary"]
        self.assertEqual(summary["covers"], 2)
        self.assertEqual(summary["slots_applied"], 8)
        self.assertTrue(summary["all_outside_exact"])
        self.assertTrue(summary["all_label_exact"])
        self.assertTrue(summary["all_protected_exact"])
        self.assertTrue(summary["all_fade_exact"])

        masks = load_masks()
        union = union_mask(masks)
        for folder in self.fixture["document"]["folders"]:
            fid = folder["folder_id"]
            source = cv2.imread(str(self.fixture["covers"] / f"{fid}.jpg"))
            output = cv2.imread(str(self.out / "png" / f"{fid}.png"))
            self.assertEqual(output.shape, source.shape)
            self.assertFalse(bool(np.any(output[~union] != source[~union])), fid)
        result = self._verify()
        self.assertEqual(result["summary"]["result"], "PASS", result["summary"]["errors"])

    def test_keep_existing_preserves_the_original_bytes(self):
        document = copy.deepcopy(self.fixture["document"])
        kept = document["folders"][0]
        kept["action"] = "keep_existing"
        kept["reason"] = "no_english_posters"
        kept["posters"] = []
        selection_path = self.root / "selection-keep.json"
        selection_path.write_text(json.dumps(document, indent=2) + "\n")

        result = self._build(selection_path)
        coverage = result["covers"][kept["folder_id"]]
        self.assertEqual(coverage["action"], "keep_existing")
        self.assertEqual(coverage["applied_slots"], [])
        self.assertEqual(coverage["changed_pixels"], 0)
        self.assertTrue(coverage["jpg_byte_identical_to_source"])
        self.assertTrue(coverage["source_pixels_equal"])

        source_path = self.fixture["covers"] / f"{kept['folder_id']}.jpg"
        self.assertEqual(
            sha256(self.out / "jpg" / f"{kept['folder_id']}.jpg"), sha256(source_path)
        )
        result = self._verify(selection_path)
        self.assertEqual(result["summary"]["result"], "PASS", result["summary"]["errors"])

    def test_strict_geometry_preserves_an_outlier_slot(self):
        rows = proved_rows()
        # Four reliable robin edges, one 4 px outlier -> internal_edge_outlier.
        rows["robin"][-1]["delta"] = 4.0
        rows["robin"][-1]["measured"] = rows["robin"][-1]["declared"] + 4.0
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            compose, "measure_slots", return_value=rows
        ):
            document = compose.build(
                self.fixture["selection"],
                output_root=self.out,
                checks_root=self.checks,
                options=compose.BuildOptions(strict_geometry=True),
            )
        for cover in document["covers"].values():
            self.assertNotIn("robin", cover["applied_slots"])
            self.assertEqual(cover["slots"]["robin"]["status"], "internal_edge_outlier")
            self.assertIn("strict", cover["slots"]["robin"]["skip_reason"])

    def test_mask_guard_refusal_preserves_the_slot(self):
        def deny(slot, status):
            if slot == "dracula":
                return False, "synthetic guard refusal"
            return True, None

        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            compose, "measure_slots", return_value=proved_rows()
        ), mock.patch.object(compose, "mask_guard", side_effect=deny):
            document = compose.build(
                self.fixture["selection"],
                output_root=self.out,
                checks_root=self.checks,
            )
        for cover in document["covers"].values():
            self.assertNotIn("dracula", cover["applied_slots"])
            self.assertEqual(cover["slots"]["dracula"]["skip_reason"], "synthetic guard refusal")

    def test_bad_poster_hash_downgrades_the_folder(self):
        document = copy.deepcopy(self.fixture["document"])
        fid = document["folders"][0]["folder_id"]
        document["folders"][0]["posters"][2]["sha256"] = "0" * 64
        selection_path = self.root / "selection-bad-hash.json"
        selection_path.write_text(json.dumps(document, indent=2) + "\n")
        result = self._build(selection_path)
        coverage = result["covers"][fid]
        self.assertEqual(coverage["action"], "keep_existing")
        self.assertEqual(coverage["reason"], "poster_invalid_at_compose_time")
        self.assertEqual(coverage["applied_slots"], [])
        self.assertEqual(coverage["changed_pixels"], 0)

    def test_non_tmdb_poster_downgrades_the_folder(self):
        document = copy.deepcopy(self.fixture["document"])
        fid = document["folders"][0]["folder_id"]
        document["folders"][0]["posters"][0]["url"] = (
            "https://images.metahub.space/poster/large/tt0000001/img"
        )
        selection_path = self.root / "selection-old-art.json"
        selection_path.write_text(json.dumps(document, indent=2) + "\n")
        result = self._build(selection_path)
        coverage = result["covers"][fid]
        self.assertEqual(coverage["action"], "keep_existing")
        self.assertEqual(coverage["applied_slots"], [])
        self.assertEqual(coverage["changed_pixels"], 0)

    def test_selector_keep_cannot_be_turned_into_a_replace(self):
        document = copy.deepcopy(self.fixture["document"])
        document["folders"][0]["selector_status"] = "keep_existing"
        selection_path = self.root / "selection-forbidden-replace.json"
        selection_path.write_text(json.dumps(document, indent=2) + "\n")
        with self.assertRaises(compose.ComposeError):
            self._build(selection_path)

    def test_verify_detects_a_label_tamper(self):
        self._build()
        fid = self.fixture["document"]["folders"][0]["folder_id"]
        png = self.out / "png" / f"{fid}.png"
        image = cv2.imread(str(png))
        image[370, 100] = (0, 0, 0)
        cv2.imwrite(str(png), image)
        result = self._verify()
        self.assertEqual(result["summary"]["result"], "FAIL")
        self.assertTrue(
            any("label" in error for error in result["summary"]["errors"]),
            result["summary"]["errors"],
        )

    def test_verify_detects_an_outside_mask_tamper(self):
        self._build()
        fid = self.fixture["document"]["folders"][0]["folder_id"]
        png = self.out / "png" / f"{fid}.png"
        image = cv2.imread(str(png))
        # Bottom-left corner is outside both poster masks and protected areas.
        image[5, 650] = (1, 2, 3)
        cv2.imwrite(str(png), image)
        result = self._verify()
        self.assertEqual(result["summary"]["result"], "FAIL")
        self.assertTrue(
            any("outside" in error for error in result["summary"]["errors"]),
            result["summary"]["errors"],
        )

    def test_verify_detects_a_kept_cover_tamper(self):
        document = copy.deepcopy(self.fixture["document"])
        kept = document["folders"][0]
        kept["action"] = "keep_existing"
        kept["reason"] = "no_english_posters"
        kept["posters"] = []
        selection_path = self.root / "selection-keep-tamper.json"
        selection_path.write_text(json.dumps(document, indent=2) + "\n")
        self._build(selection_path)
        fid = kept["folder_id"]
        png = self.out / "png" / f"{fid}.png"
        image = cv2.imread(str(png))
        image[10, 100] = (1, 2, 3)
        cv2.imwrite(str(png), image)
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            verify_module, "measure_slots", return_value=proved_rows()
        ):
            result = verify_module.verify(
                selection_path,
                self.checks / "coverage.json",
                output_root=self.out,
                checks_root=self.checks,
            )
        self.assertEqual(result["summary"]["result"], "FAIL")


if __name__ == "__main__":
    unittest.main()
