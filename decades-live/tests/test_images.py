"""Image URL policy, scratch selection, cache hits and secret-free errors."""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live.images import (  # noqa: E402
    ImageError,
    ImageFetcher,
    MappedImageSource,
    resolve_scratch_dir,
    validate_image_url,
)
from fixtures.fake_tmdb import ensure_fixture_posters  # noqa: E402


class ImageTests(unittest.TestCase):
    def test_url_policy(self):
        good = "https://image.tmdb.org/t/p/w500/abc.jpg"
        self.assertEqual(validate_image_url(good), good)
        for bad in (
            "http://image.tmdb.org/t/p/w500/abc.jpg",
            "https://example.com/t/p/w500/abc.jpg",
            "https://user:pass@image.tmdb.org/t/p/w500/abc.jpg",
            "https://image.tmdb.org:8443/t/p/w500/abc.jpg",
            "https://image.tmdb.org/not-a-poster.jpg",
        ):
            with self.assertRaises(ImageError, msg=bad):
                validate_image_url(bad)

    def test_explicit_scratch_is_used(self):
        base = Path(tempfile.mkdtemp(prefix="decades-live-scratch-test-"))
        try:
            path, reason = resolve_scratch_dir(base)
            self.assertEqual(path, base)
            self.assertEqual(reason, "explicit")
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_environment_scratch_is_used(self):
        base = Path(tempfile.mkdtemp(prefix="decades-live-env-scratch-"))
        try:
            with mock.patch.dict(os.environ, {"DECADES_LIVE_CACHE_DIR": str(base)}):
                path, reason = resolve_scratch_dir()
            self.assertEqual(path, base)
            self.assertEqual(reason, "environment")
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_cache_hit_never_opens_the_network(self):
        base = Path(tempfile.mkdtemp(prefix="decades-live-cache-test-"))
        try:
            fetcher = ImageFetcher(base)
            url = "https://image.tmdb.org/t/p/w500/cached.jpg"
            cache = fetcher.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".img")
            cache.write_bytes(b"x" * 1024)
            self.assertEqual(fetcher.fetch_bytes(url), b"x" * 1024)
            self.assertEqual(fetcher.hits, 1)
            self.assertEqual(fetcher.misses, 0)
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_mapped_source_reads_fixture_and_rejects_missing(self):
        paths = ensure_fixture_posters()
        url = "https://image.tmdb.org/t/p/original/fixture-123.jpg"
        source = MappedImageSource({url: paths[0]})
        image = source.load(url)
        self.assertEqual(image.shape[2], 3)
        with self.assertRaises(ImageError):
            source.load("https://image.tmdb.org/t/p/original/missing.jpg")


if __name__ == "__main__":
    unittest.main()
