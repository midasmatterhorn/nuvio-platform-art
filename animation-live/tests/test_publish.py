"""Offline tests for the render -> validate -> install publisher."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

import animation_unified as U  # noqa: E402
import publish_covers as P  # noqa: E402
import validate_covers as V  # noqa: E402


def make_cache(root: Path, folders: list[str]) -> dict[str, list[dict]]:
    """Write 12 distinct decodable posters per folder into a sha256 cache."""
    root.mkdir(parents=True, exist_ok=True)
    selection: dict[str, list[dict]] = {}
    for folder_index, folder in enumerate(folders):
        titles = []
        for index in range(12):
            poster_path = f"/unified/{folder_index}-{index}.jpg"
            image = Image.new("RGB", (228, 342))
            px = image.load()
            for y in range(0, 342, 2):
                for x in range(0, 228, 2):
                    px[x, y] = ((folder_index * 13 + index * 7 + x) % 256,
                                (folder_index * 29 + y) % 256,
                                (index * 31 + x + y) % 256)
            buffer = root / (hashlib.sha256(poster_path.encode()).hexdigest() + ".img")
            image.save(buffer, format="JPEG", quality=90)
            titles.append(
                {
                    "title": f"{folder} title {index}",
                    "date": f"2026-{(index % 12) + 1:02d}-01",
                    "media_type": "tv",
                    "poster_path": poster_path,
                    "origin": "test",
                }
            )
        selection[folder] = titles
    return selection


class PublishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = U.load_config()
        cls.folders = [folder["folder"] for folder in cls.config["folders"]]
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.cache = cls.root / "cache"
        cls.selection = cls.root / "selection.json"
        cls.selection.write_text(
            json.dumps({"folders": make_cache(cls.cache, cls.folders)}), encoding="utf-8"
        )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _publish(self, destination: Path, *extra: str) -> int:
        return P.main(
            [
                "--output-dir",
                str(destination),
                "--selection",
                str(self.selection),
                "--poster-cache",
                str(self.cache),
                "--report",
                str(self.root / "report.json"),
                "--status",
                str(self.root / "status.json"),
                *extra,
            ]
        )

    def test_offline_publish_renders_all_fifteen(self):
        destination = self.root / "covers-ok"
        code = self._publish(destination, "--require-all")
        self.assertEqual(code, 0)
        self.assertEqual(len(list(destination.glob("*.jpg"))), 15)
        report = V.validate_directory(destination)
        self.assertEqual(report["valid"], 15)
        status = json.loads((self.root / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["succeeded"], 15)
        self.assertEqual(status["failed"], 0)
        self.assertEqual(len(status["installed"]), 15)

    def test_dry_run_installs_nothing(self):
        destination = self.root / "covers-dry"
        code = self._publish(destination, "--check")
        self.assertEqual(code, 0)
        self.assertFalse(destination.exists() and any(destination.iterdir()))
        status = json.loads((self.root / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(len(status["would_install"]), 15)

    def test_failure_keeps_existing_file(self):
        destination = self.root / "covers-fail"
        destination.mkdir()
        # Seed one valid old cover that must survive a failed refresh.
        old = destination / "cartoons-disney.jpg"
        U.write_cover_atomic(
            old,
            U.render_cover(
                U.folder_by_name(self.config, "Disney"),
                [Image.new("RGB", (342, 513), (10, 20, 30))] * 10,
            ),
        )
        before = old.read_bytes()

        # Corrupt one poster in the cache so Disney fails.
        damaged_path = "/unified/1-0.jpg"
        damaged = self.cache / (hashlib.sha256(damaged_path.encode()).hexdigest() + ".img")
        original = damaged.read_bytes()
        damaged.write_bytes(b"not an image")
        try:
            code = self._publish(destination, "--require-all")
        finally:
            damaged.write_bytes(original)

        self.assertNotEqual(code, 0)
        self.assertEqual(old.read_bytes(), before)
        status = json.loads((self.root / "status.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(status["failed"], 1)
        self.assertNotIn("cartoons-disney.jpg", status["installed"])

    def test_install_refuses_unexpected_files(self):
        destination = self.root / "covers-extra"
        destination.mkdir()
        (destination / "rogue.png").write_bytes(b"x")
        with self.assertRaises(U.CoverError):
            P._install(self.root / "does-not-exist", destination, ["cartoons-disney.jpg"])

    def test_publish_shell_is_safe(self):
        script = (BASE / "publish_covers.sh").read_text(encoding="utf-8")
        self.assertIn("set -euo pipefail", script)
        self.assertIn("never force-pushes", script)
        self.assertNotIn("push --force", script)
        self.assertNotIn("push -f", script)
        self.assertIn("git rebase", script)
        self.assertIn("Refusing", script)


if __name__ == "__main__":
    unittest.main(verbosity=2)
