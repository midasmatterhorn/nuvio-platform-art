"""Originals, manifest provenance and a reproducible bootstrap cover set."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live.pipeline import DECADE_ORDER, cover_filename, original_filename  # noqa: E402
from decades_live.selection import COVERS_DIR, ORIGINALS_DIR  # noqa: E402
from decades_live.testing import build_bootstrap_covers  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class OriginalsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix="decades-live-originals-"))
        cls.bootstrap = build_bootstrap_covers(cls.base / "bootstrap")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_manifest_covers_all_ten_decades(self):
        manifest = json.loads((ORIGINALS_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], 1)
        self.assertEqual([row["decade"] for row in manifest["decades"]], list(DECADE_ORDER))

    def test_manifest_hashes_match_the_files(self):
        manifest = json.loads((ORIGINALS_DIR / "manifest.json").read_text(encoding="utf-8"))
        for row in manifest["decades"]:
            original = ORIGINALS_DIR / row["original_file"]
            cover = self.bootstrap / row["cover_file"]
            self.assertEqual(_sha(original), row["original_sha256"], row["decade"])
            self.assertEqual(_sha(cover), row["cover_sha256"], row["decade"])

    def test_bootstrap_covers_are_pixel_identical_to_the_originals(self):
        for decade in DECADE_ORDER:
            original = cv2.imread(
                str(ORIGINALS_DIR / original_filename(decade)), cv2.IMREAD_COLOR
            )
            cover = cv2.imread(str(self.bootstrap / cover_filename(decade)), cv2.IMREAD_COLOR)
            self.assertEqual(original.shape, (394, 700, 3), decade)
            self.assertTrue((original == cover).all(), decade)

    def test_bootstrap_covers_are_distinct(self):
        digests = {_sha(self.bootstrap / cover_filename(d)) for d in DECADE_ORDER}
        self.assertEqual(len(digests), 10)

    def test_live_cover_files_are_png(self):
        for decade in DECADE_ORDER:
            data = (COVERS_DIR / cover_filename(decade)).read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", decade)


if __name__ == "__main__":
    unittest.main()
