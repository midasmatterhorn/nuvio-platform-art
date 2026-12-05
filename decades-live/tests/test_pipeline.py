"""Published-set rendering: fail-safe per decade, layout proof and verification."""
from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live.images import ImageError  # noqa: E402
from decades_live.pipeline import (  # noqa: E402
    DECADE_ORDER,
    PipelineError,
    cover_filename,
    expected_cover_names,
    render_published_set,
    validate_selection,
)
from decades_live.selection import ORIGINALS_DIR, run_selection  # noqa: E402
from decades_live.verify import verify_published_tree  # noqa: E402
from fixtures.fake_tmdb import (  # noqa: E402
    FIXTURE_TODAY,
    FakeTMDBClient,
    FixturePosterSource,
)


def _fresh(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir(parents=True, exist_ok=False)
    return path


class RaisingImageSource:
    def load(self, url):
        raise ImageError("synthetic failure")

    def stats(self):
        return {"kind": "raising"}


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix="decades-live-tests-"))
        cls.client = FakeTMDBClient()
        cls.manifest = run_selection(
            cls.client,
            today=FIXTURE_TODAY,
            max_pages=500,
            max_workers=4,
            min_interval_seconds=0.0,
        )
        cls.main_out = _fresh(cls.base, "main")
        cls.summary = render_published_set(
            cls.manifest,
            staging_dir=cls.main_out,
            image_source=FixturePosterSource(),
            min_posters=12,
        )
        cls.verification = verify_published_tree(
            cls.main_out, originals_dir=ORIGINALS_DIR, summary=cls.summary
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_expected_replace_and_preserve_split(self):
        actions = {decade: self.summary["decades"][decade]["action"] for decade in DECADE_ORDER}
        for decade in ("1930s", "1940s", "1950s"):
            self.assertEqual(actions[decade], "preserved", decade)
        for decade in DECADE_ORDER[3:]:
            self.assertEqual(actions[decade], "replaced", decade)

    def test_preserved_decades_publish_the_original_design_cover(self):
        for decade in ("1930s", "1940s", "1950s"):
            record = self.summary["decades"][decade]
            output = self.main_out / record["output_file"]
            image = cv2.imread(str(output), cv2.IMREAD_COLOR)
            original = cv2.imread(
                str(ORIGINALS_DIR / f"folder-dc-{int(decade[:4])}.jpg"), cv2.IMREAD_COLOR
            )
            self.assertTrue((image == original).all(), decade)
            self.assertEqual(
                record["preserved_from"], "lossless transcode of the original design cover"
            )
            self.assertTrue(record["pixels_identical_to_source"], decade)

    def test_bootstrap_preserve_is_pixel_identical_to_the_original(self):
        out = _fresh(self.base, "bootstrap")
        summary = render_published_set(
            self.manifest,
            staging_dir=out,
            image_source=FixturePosterSource(),
            min_posters=12,
        )
        for decade in ("1930s", "1940s", "1950s"):
            record = summary["decades"][decade]
            image = cv2.imread(str(out / record["output_file"]), cv2.IMREAD_COLOR)
            original = cv2.imread(
                str(ORIGINALS_DIR / f"folder-dc-{int(decade[:4])}.jpg"), cv2.IMREAD_COLOR
            )
            self.assertTrue((image == original).all(), decade)
            self.assertEqual(record["preserved_from"], "lossless transcode of the original design cover")

    def test_replaced_decades_prove_outside_exactness(self):
        replaced = self.summary["validation"]["replaced_decades"]
        self.assertTrue(replaced)
        for decade in replaced:
            record = self.summary["decades"][decade]
            self.assertEqual(record["outside_differing_pixels"], 0, decade)
            self.assertEqual(record["fade_differing_pixels"], 0, decade)
            self.assertEqual(record["title_pixels_in_mask"], 0, decade)
            self.assertEqual(record["output_format"], "png-lossless", decade)
            self.assertEqual(
                [a["slot"] for a in record["assignments"]],
                ["snow", "robin", "dracula", "disney"],
            )
            self.assertTrue(all(a["poster_language"] == "en" for a in record["assignments"]))

    def test_1970_fix_is_applied_in_pipeline(self):
        record = self.summary["decades"]["1970s"]
        self.assertEqual(record["snow_bottom"], 183.0)
        self.assertEqual(record["mask_pixels"], 94_331)
        self.assertEqual(record["slots"]["snow"]["mask_pixels"], 10_577)

    def test_both_profiles_share_the_same_files(self):
        baran = self.summary["profiles"]["baran"]["files"]
        nihal = self.summary["profiles"]["nihal"]["files"]
        self.assertEqual(baran, nihal)
        self.assertEqual(baran, {d: cover_filename(d) for d in DECADE_ORDER})
        self.assertEqual(self.summary["profiles"]["baran"]["image_language"], "en")
        self.assertEqual(self.summary["profiles"]["nihal"]["image_language"], "en")

    def test_summary_has_no_credential_material(self):
        text = json.dumps(self.summary).lower()
        self.assertNotIn("api_key", text)
        self.assertNotIn("bearer ", text)

    def test_independent_verifier_passes(self):
        self.assertTrue(self.verification["ok"], self.verification)
        self.assertGreater(self.verification["replaced_decades"], 0)
        self.assertEqual(self.verification["failed"], 0)

    def test_output_tree_has_only_expected_files(self):
        files = sorted(path.name for path in self.main_out.iterdir() if path.is_file())
        self.assertEqual(files, sorted(expected_cover_names()))

    def test_render_is_deterministic(self):
        second = _fresh(self.base, "deterministic")
        summary = render_published_set(
            self.manifest,
            staging_dir=second,
            image_source=FixturePosterSource(),
            min_posters=12,
        )
        for decade in DECADE_ORDER:
            first_record = self.summary["decades"][decade]
            second_record = summary["decades"][decade]
            self.assertEqual(first_record["action"], second_record["action"], decade)
            self.assertEqual(first_record["output_sha256"], second_record["output_sha256"], decade)

    def test_insufficient_count_preserves_only_that_decade(self):
        truncated = copy.deepcopy(self.manifest)
        block = truncated["profiles"]["baran"]["decades"]["1980s"]
        block["selected"] = block["selected"][:11]
        truncated["profiles"]["nihal"]["decades"]["1980s"]["selected"] = block["selected"]
        out = _fresh(self.base, "insufficient")
        summary = render_published_set(
            truncated,
            staging_dir=out,
            image_source=FixturePosterSource(),
            min_posters=12,
        )
        self.assertEqual(summary["decades"]["1980s"]["action"], "preserved")
        self.assertIn("11", summary["decades"]["1980s"]["reason"])
        self.assertEqual(summary["decades"]["1990s"]["action"], "replaced")

    def test_broken_image_source_preserves_every_decade(self):
        out = _fresh(self.base, "broken")
        summary = render_published_set(
            self.manifest,
            staging_dir=out,
            image_source=RaisingImageSource(),
            min_posters=12,
        )
        for decade in DECADE_ORDER:
            self.assertEqual(summary["decades"][decade]["action"], "preserved", decade)
        report = verify_published_tree(out, originals_dir=ORIGINALS_DIR, summary=summary)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["replaced_decades"], 0)
        self.assertEqual(report["preserved_decades"], 10)

    def test_non_trending_manifest_is_refused(self):
        poisoned = copy.deepcopy(self.manifest)
        poisoned["source"] = "exhibit: verified catalog posters (NOT weekly trending)"
        with self.assertRaises(PipelineError):
            validate_selection(poisoned)

    def test_fallback_manifest_is_refused(self):
        fallback = copy.deepcopy(self.manifest)
        fallback["fallback"] = "popular"
        with self.assertRaises(PipelineError):
            validate_selection(fallback)

    def test_live_key_in_metadata_is_refused(self):
        secret = "SUPER-SECRET-LIVE-KEY"
        poisoned = copy.deepcopy(self.manifest)
        for name in ("baran", "nihal"):
            poisoned["profiles"][name]["decades"]["1960s"]["selected"][0]["title"] = secret
        out = _fresh(self.base, "secret")
        with self.assertRaises(PipelineError):
            render_published_set(
                poisoned,
                staging_dir=out,
                image_source=FixturePosterSource(),
                min_posters=12,
                secret=secret,
            )

    def test_min_posters_floor(self):
        out = self.base / "floor"
        with self.assertRaises(PipelineError):
            render_published_set(
                self.manifest,
                staging_dir=out,
                image_source=FixturePosterSource(),
                min_posters=3,
            )

    def test_verifier_catches_tampering_outside_mask(self):
        tampered = _fresh(self.base, "tampered")
        for name in expected_cover_names():
            shutil.copy2(self.main_out / name, tampered / name)
        record = self.summary["decades"]["1990s"]
        path = tampered / record["output_file"]
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        image[0, 0] = (255, 255, 255)
        cv2.imwrite(str(path), image)
        report = verify_published_tree(tampered, originals_dir=ORIGINALS_DIR, summary=self.summary)
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("outside-mask" in check["name"] for check in report["checks"] if not check["ok"])
        )


if __name__ == "__main__":
    unittest.main()
