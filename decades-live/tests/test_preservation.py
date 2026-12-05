"""Published-cover preservation: repeated runs, partial failure, exact layout.

The refresh must never revert a decade that was successfully refreshed earlier
just because a later trending window is sparse. It keeps the last published
cover byte-for-byte, re-validates the layout, and only falls back to the
original design cover when no valid published cover exists (bootstrap).
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import refresh  # noqa: E402
from decades_live.composition import title_pixels  # noqa: E402
from decades_live.images import ImageError  # noqa: E402
from decades_live.masks import fade_zone_mask, union_mask  # noqa: E402
from decades_live.pipeline import (  # noqa: E402
    DECADE_ORDER,
    PRESERVED_FROM_ORIGINAL,
    PRESERVED_FROM_PUBLISHED,
    cover_filename,
    expected_cover_names,
    render_published_set,
)
from decades_live.publish import PublishError, install_staged  # noqa: E402
from decades_live.selection import ORIGINALS_DIR, run_selection  # noqa: E402
from decades_live.testing import build_bootstrap_covers  # noqa: E402
from decades_live.verify import verify_published_tree  # noqa: E402
from fixtures.fake_tmdb import (  # noqa: E402
    FIXTURE_TODAY,
    FakeTMDBClient,
    FixturePosterSource,
)

SECRET = "preservation-test-key-123"


class RaisingImageSource:
    def load(self, url):
        raise ImageError("synthetic download failure")

    def stats(self):
        return {"kind": "raising"}


def _fresh(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir(parents=True, exist_ok=False)
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _original(decade: str):
    year = int(decade[:4])
    return cv2.imread(str(ORIGINALS_DIR / f"folder-dc-{year}.jpg"), cv2.IMREAD_COLOR)


def _truncate(manifest: dict, decade: str, count: int = 11) -> dict:
    truncated = copy.deepcopy(manifest)
    block = truncated["profiles"]["baran"]["decades"][decade]
    block["selected"] = block["selected"][:count]
    block["action"] = "replace"
    truncated["profiles"]["nihal"]["decades"][decade] = copy.deepcopy(block)
    return truncated


def _preserve_all(manifest: dict) -> dict:
    preserved = copy.deepcopy(manifest)
    for name in ("baran", "nihal"):
        for decade in DECADE_ORDER:
            block = preserved["profiles"][name]["decades"][decade]
            block["action"] = "preserve_existing"
            block["selected"] = []
    return preserved


class PreservationPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix="decades-live-preservation-"))
        cls.client = FakeTMDBClient()
        cls.manifest = run_selection(
            cls.client,
            today=FIXTURE_TODAY,
            max_pages=500,
            max_workers=4,
            min_interval_seconds=0.0,
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="decades-live-preservation-case-", dir=self.base))
        self.covers = build_bootstrap_covers(self.root / "covers")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _render(self, manifest: dict, out: Path, *, published: Path | None = None, source=None):
        return render_published_set(
            manifest,
            staging_dir=out,
            image_source=source or FixturePosterSource(),
            originals_dir=ORIGINALS_DIR,
            published_dir=published,
            min_posters=12,
        )

    def _publish(self, staged: Path) -> None:
        backup = self.root / f"backup-{len(list(self.root.iterdir()))}"
        install_staged(
            staged,
            self.covers,
            expected_names=expected_cover_names(),
            backup_dir=backup,
        )

    def _assert_exact_layout(self, image_path: Path, decade: str) -> None:
        image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        original = _original(decade)
        union = union_mask(decade)
        fade = fade_zone_mask()
        diff = cv2.absdiff(image, original).sum(axis=2)
        self.assertEqual(int((diff[~union] > 0).sum()), 0, f"{decade}: outside mask")
        self.assertEqual(int((diff[fade] > 0).sum()), 0, f"{decade}: fade zone")
        self.assertEqual(int((title_pixels(original) & union).sum()), 0, f"{decade}: title")

    def test_sparse_rerun_keeps_the_last_published_cover_byte_for_byte(self):
        first = _fresh(self.root, "run1")
        first_summary = self._render(self.manifest, first, published=self.covers)
        self.assertEqual(first_summary["decades"]["1990s"]["action"], "replaced")
        self._publish(first)
        published_1990 = _sha(self.covers / cover_filename("1990s"))

        second = _fresh(self.root, "run2")
        second_summary = self._render(
            _truncate(self.manifest, "1990s"), second, published=self.covers
        )

        record = second_summary["decades"]["1990s"]
        self.assertEqual(record["action"], "preserved")
        self.assertEqual(record["preserved_from"], PRESERVED_FROM_PUBLISHED)
        self.assertEqual(record["published_cover_kind"], "replaced-composite")
        self.assertGreater(record["published_cover_changed_mask_pixels"], 0)
        self.assertTrue(record["byte_identical_to_source"])
        self.assertEqual(record["output_sha256"], published_1990)
        self.assertEqual(_sha(second / cover_filename("1990s")), published_1990)
        self._assert_exact_layout(second / cover_filename("1990s"), "1990s")

        report = verify_published_tree(second, originals_dir=ORIGINALS_DIR, summary=second_summary)
        self.assertTrue(report["ok"], report)

    def test_partial_failure_preserves_every_valid_published_cover(self):
        first = _fresh(self.root, "partial-run1")
        self._render(self.manifest, first, published=self.covers)
        self._publish(first)
        before = {d: _sha(self.covers / cover_filename(d)) for d in DECADE_ORDER}

        second = _fresh(self.root, "partial-run2")
        summary = self._render(self.manifest, second, published=self.covers, source=RaisingImageSource())

        for decade in DECADE_ORDER:
            record = summary["decades"][decade]
            self.assertEqual(record["action"], "preserved", decade)
            self.assertEqual(record["preserved_from"], PRESERVED_FROM_PUBLISHED, decade)
            self.assertEqual(_sha(second / cover_filename(decade)), before[decade], decade)
            self._assert_exact_layout(second / cover_filename(decade), decade)

        report = verify_published_tree(second, originals_dir=ORIGINALS_DIR, summary=summary)
        self.assertTrue(report["ok"], report)
        result = install_staged(
            second, self.covers, expected_names=expected_cover_names(), dry_run=True
        )
        self.assertEqual(result["changed"], [])

    def test_missing_published_cover_falls_back_to_original_only(self):
        empty = _fresh(self.root, "bootstrap-empty")
        staged = _fresh(self.root, "bootstrap-run")
        summary = self._render(self.manifest, staged, published=empty, source=RaisingImageSource())

        for decade in DECADE_ORDER:
            record = summary["decades"][decade]
            self.assertEqual(record["preserved_from"], PRESERVED_FROM_ORIGINAL, decade)
            self.assertEqual(_sha(staged / cover_filename(decade)), _sha(self.covers / cover_filename(decade)))
            self.assertFalse(record["byte_identical_to_source"], decade)
        self._assert_exact_layout(staged / cover_filename("1990s"), "1990s")

    def test_published_original_equivalent_is_preserved_verbatim(self):
        staged = _fresh(self.root, "original-equivalent")
        summary = self._render(_preserve_all(self.manifest), staged, published=self.covers)

        for decade in DECADE_ORDER:
            record = summary["decades"][decade]
            self.assertEqual(record["preserved_from"], PRESERVED_FROM_PUBLISHED, decade)
            self.assertEqual(record["published_cover_kind"], "original-equivalent", decade)
            self.assertEqual(record["published_cover_changed_mask_pixels"], 0, decade)
            self.assertEqual(_sha(staged / cover_filename(decade)), _sha(self.covers / cover_filename(decade)))

    def test_tampered_published_cover_is_rejected_and_original_used(self):
        first = _fresh(self.root, "tamper-run1")
        self._render(self.manifest, first, published=self.covers)
        self._publish(first)

        tampered = self.covers / cover_filename("1990s")
        image = cv2.imread(str(tampered), cv2.IMREAD_COLOR)
        image[0, 0] = (255, 255, 255)
        cv2.imwrite(str(tampered), image)

        second = _fresh(self.root, "tamper-run2")
        summary = self._render(_truncate(self.manifest, "1990s"), second, published=self.covers)
        record = summary["decades"]["1990s"]
        self.assertEqual(record["action"], "preserved")
        self.assertEqual(record["preserved_from"], PRESERVED_FROM_ORIGINAL)
        self.assertIn("outside the masks", record["published_cover_rejected"])
        self.assertTrue((cv2.imread(str(second / cover_filename("1990s"))) == _original("1990s")).all())

        report = verify_published_tree(second, originals_dir=ORIGINALS_DIR, summary=summary)
        self.assertTrue(report["ok"], report)

    def test_non_png_published_cover_is_rejected(self):
        target = self.covers / cover_filename("1980s")
        target.write_bytes((ORIGINALS_DIR / "folder-dc-1980.jpg").read_bytes())
        staged = _fresh(self.root, "non-png")
        summary = self._render(_truncate(self.manifest, "1980s"), staged, published=self.covers)
        record = summary["decades"]["1980s"]
        self.assertEqual(record["preserved_from"], PRESERVED_FROM_ORIGINAL)
        self.assertIn("not a PNG", record["published_cover_rejected"])

    def test_concurrent_published_change_aborts_install(self):
        first = _fresh(self.root, "guard-run1")
        self._render(self.manifest, first, published=self.covers)
        self._publish(first)
        observed = _sha(self.covers / cover_filename("1990s"))

        second = _fresh(self.root, "guard-run2")
        summary = self._render(
            _truncate(self.manifest, "1990s"), second, published=self.covers
        )
        self.assertEqual(summary["decades"]["1990s"]["preserved_from"], PRESERVED_FROM_PUBLISHED)

        # Another writer updates the same cover after it was validated.
        original = cv2.imread(str(self.covers / cover_filename("1990s")), cv2.IMREAD_COLOR)
        original[0, 0] = (0, 0, 0)
        cv2.imwrite(str(self.covers / cover_filename("1990s")), original)

        with self.assertRaisesRegex(PublishError, "changed after it was validated"):
            install_staged(
                second,
                self.covers,
                expected_names=expected_cover_names(),
                require_current_sha256={cover_filename("1990s"): observed},
            )


class RefreshPreservationTests(unittest.TestCase):
    """The refresh entry point must actually pass the live covers directory."""

    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix="decades-live-refresh-preservation-"))
        cls.manifest = run_selection(
            FakeTMDBClient(),
            today=FIXTURE_TODAY,
            max_pages=500,
            max_workers=4,
            min_interval_seconds=0.0,
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="decades-live-refresh-case-", dir=self.base))
        self.covers = build_bootstrap_covers(self.root / "covers")
        self.reports = self.root / "reports"
        self.scratch = self.root / "scratch"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _run(self, manifest: dict) -> tuple[int, str]:
        env = dict(os.environ)
        env["TMDB_API_KEY"] = SECRET
        stdout, stderr = io.StringIO(), io.StringIO()
        args = [
            "--covers-dir",
            str(self.covers),
            "--report-dir",
            str(self.reports),
            "--scratch",
            str(self.scratch),
        ]
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(refresh, "run_selection", return_value=manifest):
                with mock.patch.object(refresh, "client_from_env", return_value=FakeTMDBClient()):
                    with mock.patch.object(
                        refresh, "ImageFetcher", side_effect=lambda *a, **k: FixturePosterSource()
                    ):
                        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                            code = refresh.main(args)
        return code, stdout.getvalue() + stderr.getvalue()

    def test_second_refresh_keeps_previous_composite(self):
        code, output = self._run(self.manifest)
        self.assertEqual(code, 0, output)
        published_1990 = _sha(self.covers / cover_filename("1990s"))
        status = json.loads((self.reports / "status.json").read_text())
        self.assertIn("1990s", status["replaced"])

        code, output = self._run(_preserve_all(self.manifest))
        self.assertEqual(code, 0, output)
        status = json.loads((self.reports / "status.json").read_text())
        self.assertIn("1990s", status["preserved_from_published"])
        self.assertNotIn("1990s", status["preserved_from_original"])
        self.assertEqual(_sha(self.covers / cover_filename("1990s")), published_1990)

        summary = json.loads((self.reports / "summary.json").read_text())
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR, summary=summary)
        self.assertTrue(report["ok"], report)


if __name__ == "__main__":
    unittest.main()
