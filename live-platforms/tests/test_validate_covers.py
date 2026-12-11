"""Independent on-disk gate tests for the unified platform covers."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

from validate_covers import (  # noqa: E402
    CoverValidationError,
    HEIGHT,
    PLATFORM_FILES,
    WIDTH,
    validate_all,
)

VALID = BASE_DIR / "tests" / "fixtures" / "valid"


def _write_covers(root: Path, *, omit: str | None = None, size=None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for filename in PLATFORM_FILES:
        if filename == omit:
            continue
        with Image.open(VALID / filename) as source:
            image = source.convert("RGB")
            if size is not None:
                image = image.resize(size, Image.Resampling.LANCZOS)
            image.save(root / filename, format="JPEG", quality=88)


class ValidateCoversTests(unittest.TestCase):
    def test_accepts_all_five_unified_covers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root)
            checked = validate_all(root)
            self.assertEqual(len(checked), 5)
            self.assertEqual({path.parent for path in checked}, {root})

    def test_rejects_a_missing_cover(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root, omit="FX.jpg")
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            self.assertIn("FX.jpg", str(caught.exception))

    def test_rejects_wrong_dimensions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root, size=(WIDTH, HEIGHT - 1))
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            self.assertIn("wrong dimensions", str(caught.exception))

    def test_rejects_a_symlinked_cover(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root)
            target = root / "outside.jpg"
            target.write_bytes((root / "BBC.jpg").read_bytes())
            (root / "BBC.jpg").unlink()
            (root / "BBC.jpg").symlink_to(target)
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            self.assertIn("symlink", str(caught.exception))

    def test_rejects_a_black_right_edge(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root)
            with Image.open(root / "BBC.jpg") as source:
                image = source.convert("RGB")
            ImageDraw.Draw(image).rectangle((int(WIDTH * 0.6), 0, WIDTH, HEIGHT), fill=(0, 0, 0))
            image.save(root / "BBC.jpg", format="JPEG", quality=88)
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            self.assertIn("right edge", str(caught.exception))

    def test_rejects_a_black_bottom_edge(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root)
            with Image.open(root / "ITV.jpg") as source:
                image = source.convert("RGB")
            ImageDraw.Draw(image).rectangle((0, int(HEIGHT * 0.65), WIDTH, HEIGHT), fill=(0, 0, 0))
            image.save(root / "ITV.jpg", format="JPEG", quality=88)
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            self.assertIn("wall does not reach", str(caught.exception))

    def test_rejects_a_new_releases_label_dot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root)
            with Image.open(root / "Channel-4.jpg") as source:
                image = source.convert("RGB")
            draw = ImageDraw.Draw(image)
            draw.ellipse((58, 704, 78, 724), fill=(245, 169, 0))
            image.save(root / "Channel-4.jpg", format="JPEG", quality=88)
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            self.assertIn("accent dot", str(caught.exception))

    def test_rejects_a_missing_logo(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root)
            with Image.open(root / "AMC.jpg") as source:
                image = source.convert("RGB")
            ImageDraw.Draw(image).rectangle((60, 280, 440, 510), fill=(0, 0, 0))
            image.save(root / "AMC.jpg", format="JPEG", quality=88)
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            self.assertIn("logo", str(caught.exception))

    def test_rejects_a_flat_prominent_slot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _write_covers(root)
            with Image.open(root / "FX.jpg") as source:
                image = source.convert("RGB")
            ImageDraw.Draw(image).rectangle((520, 120, 960, 620), fill=(60, 60, 60))
            image.save(root / "FX.jpg", format="JPEG", quality=88)
            with self.assertRaises(CoverValidationError) as caught:
                validate_all(root)
            message = str(caught.exception)
            self.assertTrue("flat" in message or "not a visible poster" in message, message)


if __name__ == "__main__":
    unittest.main()
