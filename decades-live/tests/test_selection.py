"""Selection integration: weekly trending only, both profiles English and equal."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live.selection import (  # noqa: E402
    PINNED_CONFIG_SHA256,
    PINNED_SELECTOR_SHA256,
    IntegrationError,
    assert_shared_english,
    client_from_env,
    load_config,
    run_selection,
    vendor_info,
    vendor_module,
)
from fixtures.fake_tmdb import FIXTURE_TODAY, FakeTMDBClient  # noqa: E402


class SelectionIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = FakeTMDBClient()
        cls.manifest = run_selection(
            cls.client,
            today=FIXTURE_TODAY,
            max_pages=500,
            max_workers=4,
            min_interval_seconds=0.0,
        )

    def test_vendored_selector_and_config_are_pinned(self):
        info = vendor_info()
        self.assertEqual(info["vendor_selector_sha256"], PINNED_SELECTOR_SHA256)
        self.assertEqual(info["config_sha256"], PINNED_CONFIG_SHA256)
        self.assertTrue(info["selector_matches_pin"], info)
        self.assertTrue(info["config_matches_pin"], info)

    def test_vendored_selector_has_no_fallback_endpoint(self):
        selector = vendor_module()
        public = {
            name
            for name in dir(selector.TMDBClient)
            if not name.startswith("_")
        }
        self.assertEqual(public, {"from_env", "poster_images", "weekly_trending"})
        for forbidden in ("popular", "discover", "top_rated", "now_playing", "upcoming", "new_releases"):
            self.assertFalse(hasattr(selector.TMDBClient, forbidden), forbidden)
        source = (Path(__file__).resolve().parents[1] / "vendor" / "decades_selection.py").read_text()
        for path in ('"/movie/popular"', '"/tv/popular"', '"/discover', '"/movie/now_playing"', '"/movie/upcoming"'):
            self.assertNotIn(path, source)

    def test_config_overrides_both_profiles_to_english(self):
        config = load_config()
        self.assertEqual(config["profiles"]["baran"]["poster_languages"], ["en"])
        self.assertEqual(config["profiles"]["nihal"]["poster_languages"], ["en"])
        self.assertFalse(config["profiles"]["nihal"]["allow_untagged"])
        self.assertEqual(
            config["_integration"]["original_profile_languages"],
            {"baran": ["en"], "nihal": ["tr", "en"]},
        )

    def test_source_is_weekly_trending_without_fallback(self):
        self.assertEqual(self.manifest["source"], "tmdb /trending/all/week")
        self.assertEqual(self.manifest["fallback"], "none")
        self.assertEqual(self.manifest["integration"]["selection_source"], "tmdb /trending/all/week")
        self.assertEqual(self.manifest["integration"]["fallback"], "none")

    def test_profiles_are_identical_and_english(self):
        self.assertEqual(
            self.manifest["profiles"]["baran"]["decades"],
            self.manifest["profiles"]["nihal"]["decades"],
        )
        assert_shared_english(self.manifest)
        for profile in self.manifest["profiles"].values():
            for block in profile["decades"].values():
                for poster in block["selected"]:
                    self.assertEqual(poster["poster_language"], "en")

    def test_sparse_decades_preserve_existing_art(self):
        decades = self.manifest["profiles"]["baran"]["decades"]
        for decade in ("1930s", "1940s", "1950s"):
            self.assertEqual(decades[decade]["status"], "insufficient", decade)
            self.assertEqual(decades[decade]["action"], "preserve_existing", decade)
            self.assertLess(len(decades[decade]["selected"]), 12, decade)
        for decade in ("1960s", "1970s", "1980s", "1990s", "2000s", "2010s", "2020s"):
            self.assertEqual(decades[decade]["status"], "ok", decade)
            self.assertEqual(decades[decade]["action"], "replace", decade)
            self.assertEqual(len(decades[decade]["selected"]), 12, decade)

    def test_only_allowed_client_methods_were_called(self):
        self.assertTrue(self.client.calls["weekly_trending"])
        self.assertTrue(self.client.calls["poster_images"])
        # These raise AssertionError inside the fake if selection ever calls them.
        for method in ("popular", "discover", "top_rated", "now_playing", "upcoming", "new_releases"):
            with self.assertRaises(AssertionError):
                getattr(self.client, method)()

    def test_manifest_contains_no_credential_material(self):
        text = json.dumps(self.manifest).lower()
        self.assertNotIn("api_key", text)
        self.assertNotIn("bearer ", text)

    def test_client_repr_and_errors_do_not_leak_key(self):
        selector = vendor_module()
        secret = "SECRET-FIXTURE-KEY-123"
        client = selector.TMDBClient(secret)
        self.assertNotIn(secret, repr(client))
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(IntegrationError) as caught:
                client_from_env()
        self.assertNotIn(secret, str(caught.exception))

    def test_missing_key_fails_before_any_request(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(IntegrationError):
                client_from_env()


if __name__ == "__main__":
    unittest.main()
