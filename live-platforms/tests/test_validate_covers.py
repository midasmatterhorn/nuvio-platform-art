from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

from validate_covers import (  # noqa: E402
    CoverValidationError,
    HEIGHT,
    PLATFORM_FILES,
    WIDTH,
    validate_all,
)


def _write_covers(root: Path, *, omit: str | None = None, size: tuple[int, int] | None = None):
    root.mkdir(parents=True, exist_ok=True)
    for filename in PLATFORM_FILES:
        if filename == omit:
            continue
        image = Image.effect_noise(size or (WIDTH, HEIGHT), 64).convert("RGB")
        image.save(root / filename, format="JPEG", quality=85)


class ValidateCoversTests(unittest.TestCase):
    def test_accepts_all_five_shared_covers(self):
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


if __name__ == "__main__":
    unittest.main()
