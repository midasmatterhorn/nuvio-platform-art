"""Selected-poster pixel-binding tests (offline, temporary fixtures).

These tests exist because the upstream verifier proved masks and poster file
hashes but never proved that the composited pixels came from the selected
poster.  The most important test is the swapped-tile one: it is forged so the
*upstream* verifier still passes, while the bound verifier fails.
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from general_new_live_integration import compose, paths
from general_new_live_integration import verify as bound_verify
from general_new_live_integration import verify_baseline
from general_new_live_integration.geometry import (
    SLOTS,
    TILES,
    load_masks,
    render_slot,
    sha256_file,
)
from tests.support import make_fixture, make_poster, proved_rows, sha256


class SelectedPixelBinding(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.fixture = make_fixture(self.root, folders=2)
        self.out = self.root / "out"
        self.checks = self.root / "checks"
        self.baseline_checks = self.root / "checks-baseline"

    def tearDown(self):
        self.temporary.cleanup()

    # ---------------------------------------------------------------- helpers
    def _patched(self):
        return (
            mock.patch.object(paths, "COVERS", self.fixture["covers"]),
            mock.patch.object(paths, "COVERS_CONFIG", self.fixture["covers_config"]),
        )

    def _build(self, selection=None, rows=None):
        selection = selection or self.fixture["selection"]
        rows = rows or proved_rows()
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            compose, "measure_slots", return_value=rows
        ):
            return compose.build(
                selection,
                output_root=self.out,
                checks_root=self.checks,
            )

    def _verify(self, module, selection_path, checks_root=None):
        checks_root = checks_root or self.checks
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            module, "measure_slots", return_value=proved_rows()
        ):
            return module.verify(
                selection_path,
                self.checks / "coverage.json",
                output_root=self.out,
                checks_root=checks_root,
            )

    def _write_selection(self, document, name):
        path = self.root / name
        path.write_text(json.dumps(document, indent=2) + "\n")
        return path

    def _load_coverage(self):
        return json.loads((self.checks / "coverage.json").read_text())

    def _write_coverage(self, document):
        (self.checks / "coverage.json").write_text(json.dumps(document, indent=2) + "\n")

    def _poster(self, slot, folder_index=0):
        return {
            poster["slot"]: poster
            for poster in self.fixture["document"]["folders"][folder_index]["posters"]
        }[slot]

    # ------------------------------------------------------------------ tests
    def test_patched_verifier_binds_every_masked_pixel(self):
        self._build()
        result = self._verify(bound_verify, self.fixture["selection"])
        summary = result["summary"]
        self.assertEqual(summary["result"], "PASS", summary["errors"])
        self.assertEqual(summary["masked_mismatch_pixels"], 0)
        self.assertTrue(summary["all_masked_pixels_match_selected"])
        self.assertTrue(summary["all_expected_render_exact"])
        self.assertEqual(summary["pixel_proof_media"], "png")
        self.assertGreater(summary["masked_pixels_checked"], 0)

        masks = load_masks(erode=1)
        for folder in self.fixture["document"]["folders"]:
            fid = folder["folder_id"]
            cover = result["covers"][fid]
            self.assertEqual(cover["masked_mismatch_pixels"], 0)
            self.assertEqual(
                sorted(cover["mask_evidence"]), sorted(SLOTS)
            )
            for slot, evidence in cover["mask_evidence"].items():
                self.assertEqual(evidence["pixels"], int(masks[slot].sum()))
                self.assertTrue(evidence["match"])
                self.assertEqual(
                    evidence["output_sha256"], evidence["expected_sha256"]
                )
                output = cv2.imread(str(self.out / "png" / f"{fid}.png"))
                self.assertEqual(
                    evidence["output_sha256"],
                    bound_verify.sha256_bytes(output[masks[slot]]),
                )

    def test_swapped_tile_passes_upstream_but_fails_bound_verifier(self):
        """The exact vulnerability: a tile swapped inside the mask.

        Coverage is re-signed for the tampered PNG (hash + changed count), so
        the upstream verifier has nothing left to object to.  It still passes.
        The bound verifier fails because the snow pixels are the robin poster.
        """
        self._build()
        fid = self.fixture["document"]["folders"][0]["folder_id"]
        png_path = self.out / "png" / f"{fid}.png"
        image = cv2.imread(str(png_path))

        coverage = self._load_coverage()
        snow_status = coverage["covers"][fid]["slots"]["snow"]["status"]
        erode = 1 if snow_status == "proved" else 2
        robin = self._poster("robin")
        robin_image = cv2.imread(str(robin["file"]))
        mask = load_masks(erode=erode)["snow"]
        painted = render_slot(image, mask, TILES["snow"], robin_image)
        self.assertEqual(painted, int(mask.sum()))
        self.assertTrue(cv2.imwrite(str(png_path), image))

        # Re-sign the coverage document so the tamper is not caught by the
        # upstream PNG hash/changed-count checks.  Poster fields stay honest.
        coverage["covers"][fid]["png_sha256"] = sha256_file(png_path)
        coverage["covers"][fid]["changed_pixels"] = int(
            np.any(image != cv2.imread(str(self.fixture["covers"] / f"{fid}.jpg")), axis=2).sum()
        )
        self._write_coverage(coverage)

        upstream = self._verify(
            verify_baseline,
            self.fixture["selection"],
            checks_root=self.baseline_checks,
        )
        self.assertEqual(
            upstream["summary"]["result"],
            "PASS",
            "upstream verifier unexpectedly caught the swapped tile: "
            f"{upstream['summary']['errors']}",
        )

        bound = self._verify(bound_verify, self.fixture["selection"])
        self.assertEqual(bound["summary"]["result"], "FAIL")
        self.assertGreater(bound["summary"]["masked_mismatch_pixels"], 0)
        self.assertTrue(
            any(
                "masked pixels do not match the selected poster" in error
                or "deterministic selected-poster render" in error
                for error in bound["summary"]["errors"]
            ),
            bound["summary"]["errors"],
        )

    def test_stale_output_after_selection_change_fails(self):
        """Output not rebuilt after selection picks a different poster."""
        self._build()
        document = copy.deepcopy(self.fixture["document"])
        folder = document["folders"][0]
        snow = next(poster for poster in folder["posters"] if poster["slot"] == "snow")
        new_poster = self.root / "posters" / "new-snow.jpg"
        make_poster(new_poster, seed=999)
        snow["file"] = str(new_poster)
        snow["sha256"] = sha256(new_poster)
        snow["url"] = "https://image.tmdb.org/t/p/w500/new-snow.jpg"
        snow["tmdb_id"] = 424242
        snow["title"] = "New Snow"
        selection_path = self._write_selection(document, "selection-stale.json")

        upstream = self._verify(
            verify_baseline, selection_path, checks_root=self.baseline_checks
        )
        self.assertEqual(
            upstream["summary"]["result"],
            "PASS",
            "upstream verifier unexpectedly caught the stale output: "
            f"{upstream['summary']['errors']}",
        )

        bound = self._verify(bound_verify, selection_path)
        self.assertEqual(bound["summary"]["result"], "FAIL")
        self.assertGreater(bound["summary"]["masked_mismatch_pixels"], 0)

    def test_forged_coverage_poster_hash_is_rejected(self):
        """coverage.json cannot claim a poster the selection did not choose."""
        self._build()
        fid = self.fixture["document"]["folders"][0]["folder_id"]
        coverage = self._load_coverage()
        robin_digest = self._poster("robin")["sha256"]
        coverage["covers"][fid]["slots"]["snow"]["poster_sha256"] = robin_digest
        self._write_coverage(coverage)

        upstream = self._verify(
            verify_baseline,
            self.fixture["selection"],
            checks_root=self.baseline_checks,
        )
        self.assertEqual(upstream["summary"]["result"], "PASS")

        bound = self._verify(bound_verify, self.fixture["selection"])
        self.assertEqual(bound["summary"]["result"], "FAIL")
        self.assertTrue(
            any(
                "coverage poster_sha256" in error and "does not match selected" in error
                for error in bound["summary"]["errors"]
            ),
            bound["summary"]["errors"],
        )

    def test_forged_coverage_poster_file_is_rejected(self):
        self._build()
        fid = self.fixture["document"]["folders"][0]["folder_id"]
        coverage = self._load_coverage()
        coverage["covers"][fid]["slots"]["snow"]["poster_file"] = self._poster("robin")["file"]
        self._write_coverage(coverage)
        bound = self._verify(bound_verify, self.fixture["selection"])
        self.assertEqual(bound["summary"]["result"], "FAIL")
        self.assertTrue(
            any("coverage poster_file" in error for error in bound["summary"]["errors"]),
            bound["summary"]["errors"],
        )

    def test_selection_binding_digest_changes_with_selection(self):
        base = bound_verify.selection_binding_sha256(self.fixture["document"])
        changed = copy.deepcopy(self.fixture["document"])
        changed["folders"][0]["posters"][0]["sha256"] = "f" * 64
        mutated = bound_verify.selection_binding_sha256(changed)
        self.assertNotEqual(base, mutated)
        self.assertEqual(base, bound_verify.selection_binding_sha256(self.fixture["document"]))

    def test_proved_weak_slot_uses_the_two_pixel_erosion_in_proof(self):
        """Erosion is part of the proof, not a cosmetic detail."""
        rows = proved_rows()
        rows["snow"] = [row for row in rows["snow"] if row["edge"] != "right"]
        # Keep the fixture's selection, but let snow classify as proved_weak.
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            compose, "measure_slots", return_value=rows
        ):
            compose.build(
                self.fixture["selection"],
                output_root=self.out,
                checks_root=self.checks,
            )
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            bound_verify, "measure_slots", return_value=rows
        ):
            result = bound_verify.verify(
                self.fixture["selection"],
                self.checks / "coverage.json",
                output_root=self.out,
                checks_root=self.checks,
            )
        self.assertEqual(result["summary"]["result"], "PASS", result["summary"]["errors"])
        fid = self.fixture["document"]["folders"][0]["folder_id"]
        evidence = result["covers"][fid]["mask_evidence"]["snow"]
        self.assertEqual(evidence["pixels"], int(load_masks(erode=2)["snow"].sum()))

    def test_unproved_slot_cannot_be_painted_and_is_not_expected(self):
        rows = proved_rows()
        rows["disney"][0]["delta"] = 9.0
        rows["disney"][0]["measured"] = rows["disney"][0]["declared"] + 9.0
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            compose, "measure_slots", return_value=rows
        ):
            document = compose.build(
                self.fixture["selection"],
                output_root=self.out,
                checks_root=self.checks,
            )
        for cover in document["covers"].values():
            self.assertNotIn("disney", cover["applied_slots"])
        patches = self._patched()
        with patches[0], patches[1], mock.patch.object(
            bound_verify, "measure_slots", return_value=rows
        ):
            result = bound_verify.verify(
                self.fixture["selection"],
                self.checks / "coverage.json",
                output_root=self.out,
                checks_root=self.checks,
            )
        self.assertEqual(result["summary"]["result"], "PASS", result["summary"]["errors"])
        for cover in result["covers"].values():
            self.assertNotIn("disney", cover["mask_evidence"])
            self.assertEqual(cover["masked_mismatch_pixels"], 0)


if __name__ == "__main__":
    unittest.main()
