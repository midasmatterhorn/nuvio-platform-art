"""Independent verifier: bootstrap set, tampering, missing/extra/symlink covers."""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live.pipeline import DECADE_ORDER, cover_filename  # noqa: E402
from decades_live.selection import ORIGINALS_DIR  # noqa: E402
from decades_live.testing import build_bootstrap_covers  # noqa: E402
from decades_live.verify import verify_published_tree  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class VerifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix="decades-live-verify-"))
        cls.bootstrap = build_bootstrap_covers(cls.base / "bootstrap")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        self.covers = self.base / "covers"
        shutil.copytree(self.bootstrap, self.covers)

    def tearDown(self):
        shutil.rmtree(self.covers, ignore_errors=True)

    def preserved_summary(self) -> dict:
        return {
            "version": 1,
            "selection_source": "tmdb /trending/all/week",
            "fallback": "none",
            "profiles": {
                "baran": {
                    "image_language": "en",
                    "files": {d: cover_filename(d) for d in DECADE_ORDER},
                },
                "nihal": {
                    "image_language": "en",
                    "files": {d: cover_filename(d) for d in DECADE_ORDER},
                },
            },
            "decades": {
                d: {
                    "action": "preserved",
                    "output_file": cover_filename(d),
                    "output_sha256": _sha(self.bootstrap / cover_filename(d)),
                    "assignments": [],
                }
                for d in DECADE_ORDER
            },
        }

    def test_bootstrap_set_is_valid_without_a_summary(self):
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["preserved_decades"], 10)
        self.assertEqual(report["replaced_decades"], 0)
        self.assertGreater(report["passed"], 90)

    def test_summary_actions_must_match_disk(self):
        summary = self.preserved_summary()
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR, summary=summary)
        self.assertTrue(report["ok"], report)

        summary["decades"]["1990s"]["action"] = "replaced"
        summary["decades"]["1990s"]["assignments"] = []
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR, summary=summary)
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("action matches file content" in c["name"] for c in report["checks"] if not c["ok"])
        )

    def test_non_trending_summary_is_rejected(self):
        summary = self.preserved_summary()
        summary["selection_source"] = "exhibit: not trending"
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR, summary=summary)
        self.assertFalse(report["ok"])

    def test_missing_cover_is_rejected(self):
        (self.covers / cover_filename("1930s")).unlink()
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR)
        self.assertFalse(report["ok"])
        self.assertTrue(any("exists" in c["name"] and not c["ok"] for c in report["checks"]))

    def test_extra_file_is_rejected(self):
        (self.covers / "notes.txt").write_text("extra")
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR)
        self.assertFalse(report["ok"])

    def test_symlinked_cover_is_rejected(self):
        path = self.covers / cover_filename("1990s")
        target = self.base / "elsewhere.png"
        shutil.copy2(path, target)
        path.unlink()
        path.symlink_to(target)
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR)
        self.assertFalse(report["ok"])
        self.assertTrue(any("symlink" in c["name"] and not c["ok"] for c in report["checks"]))

    def test_wrong_dimensions_are_rejected(self):
        path = self.covers / cover_filename("2010s")
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        cv2.imwrite(str(path), cv2.resize(image, (350, 197)))
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR)
        self.assertFalse(report["ok"])

    def test_fade_zone_tampering_is_rejected(self):
        path = self.covers / cover_filename("2020s")
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        image[100, 10] = (1, 2, 3)
        cv2.imwrite(str(path), image)
        report = verify_published_tree(self.covers, originals_dir=ORIGINALS_DIR)
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("fade" in c["name"] and not c["ok"] for c in report["checks"])
        )


if __name__ == "__main__":
    unittest.main()
