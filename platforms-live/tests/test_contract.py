"""Offline contract tests for the remaining platform refresh.

Run with:  python -m unittest discover -s tests -v
No network and no API key are required.
"""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build  # noqa: E402
import common as C  # noqa: E402
import derive_masks  # noqa: E402
import select_posters as S  # noqa: E402

TODAY = date(2026, 12, 6)


def poster_stub(rank=1, tmdb_id=1, media="movie", path="/x.jpg", sha="a" * 64):
    return {
        "rank": rank,
        "tmdb_id": tmdb_id,
        "media_type": media,
        "title": f"Title {tmdb_id}",
        "date": "2026-12-01",
        "url": "https://image.tmdb.org/t/p/w500/x.jpg",
        "poster_path": "unused.jpg",
        "proof": {"sha256": sha},
        "file_path": path,
    }


class GeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.geometry = C.load_geometry()
        cls.targets = C.load_targets()["targets"]
        cls.a = C.affine(cls.geometry["rotation_deg"])
        cls.masks = C.read_json(C.CHECKS / "masks.json")["masks"]
        cls.protected = C.protected_mask(cls.geometry)
        cls.fade = C.left_fade_mask(cls.geometry, cls.a)

    def mask(self, family, slot):
        return cv2.imread(str(ROOT / self.masks[f"{family}.{slot}"]["png"]), cv2.IMREAD_GRAYSCALE) > 127

    def test_new_release_masks_match_proof(self):
        for slot in self.geometry["slots"]:
            entry = self.masks[f"new-releases.{slot}"]
            self.assertTrue(entry["matches_proof_byte_for_byte"], slot)
            proof = cv2.imread(str(C.SOURCE / "proof-masks" / f"mask_{slot}.png"), cv2.IMREAD_GRAYSCALE)
            self.assertTrue(np.array_equal(self.mask("new-releases", slot).astype(np.uint8) * 255, proof))

    def test_masks_are_disjoint(self):
        for family in ("new-releases", "platform"):
            union = np.zeros((C.IMAGE_H, C.IMAGE_W), dtype=bool)
            for slot in self.geometry["slots"]:
                m = self.mask(family, slot)
                self.assertFalse((m & union).any(), f"{family}.{slot} overlaps")
                union |= m
            self.assertGreater(int(union.sum()), 90000)

    def test_masks_clear_of_protected_and_fade(self):
        for family in ("new-releases", "platform"):
            for slot in self.geometry["slots"]:
                m = self.mask(family, slot)
                self.assertFalse((m & self.protected).any(), f"{family}.{slot} protected")
                self.assertFalse((m & self.fade).any(), f"{family}.{slot} fade")

    def test_platform_calibration_is_reproducible(self):
        platform_targets = [t for t in self.targets if t["family"] == "platform"]
        t1, ev1 = derive_masks.calibrate(platform_targets, self.geometry, self.a)
        t2, ev2 = derive_masks.calibrate(platform_targets, self.geometry, self.a)
        self.assertEqual(t1, t2)
        self.assertEqual(ev1, ev2)
        stored = C.read_json(C.CHECKS / "calibration.json")
        # The mask template is pinned. A live float recalibration can drift in
        # the last 0.001 px between platforms, so allow 0.01 px here instead of
        # demanding bit equality; the masks themselves are SHA-256 pinned and
        # never re-rasterised in CI.
        for slot in self.geometry["slots"]:
            for got, expected in zip(t1[slot], stored["template"][slot]):
                self.assertAlmostEqual(got, expected, delta=0.01, msg=slot)
        # Measured edges must be tight.
        for key, edge in stored["evidence"]["edges"].items():
            if isinstance(edge, dict) and edge.get("kind") == "measured":
                self.assertLessEqual(edge["mad"], 1.0, key)
                self.assertGreaterEqual(edge["n"], 6, key)
        # The platform template differs from the proof template by the known
        # ~2 px growth; it must not be the proof template by accident.
        proof = self.geometry["families"]["new-releases"]["template"]
        self.assertNotEqual(t1["robin"], proof["robin"])

    def test_logo_guards_split_platforms(self):
        allowed = {"apple-tv", "hbo-max", "hulu"}
        for target in self.targets:
            if target["family"] != "platform":
                continue
            guards = C.guard_mask(target["logo_guards"])
            robin = self.mask("platform", "robin")
            for slot in ("snow", "dracula", "disney"):
                self.assertFalse((self.mask("platform", slot) & guards).any(), f"{target['slug']}/{slot}")
            if target["slug"] in allowed:
                self.assertFalse((robin & guards).any(), target["slug"])
            else:
                self.assertGreater(int((robin & guards).sum()), 0, target["slug"])

    def test_fit_poster_shape(self):
        poster = np.zeros((750, 500, 3), np.uint8)
        fitted = C.fit_poster(poster, (0.0, 0.0, 150.0, 225.0))
        self.assertEqual(fitted.shape[0], 225)
        self.assertEqual(fitted.shape[1], 150)


class SourceExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source_map = C.read_json(C.SOURCE / "nuvio-live-cover-source-map.json")
        cls.targets = {t["slug"]: t for t in C.load_targets()["targets"]}

    def test_platform_uses_only_new_sources(self):
        sources = S.extract_sources(self.targets["netflix"], self.source_map, TODAY)
        self.assertEqual([s["title"] for s in sources], ["New Movies", "New Series"])
        self.assertEqual([s["media_type"] for s in sources], ["movie", "tv"])
        self.assertEqual(sources[0]["filters"]["withWatchProviders"], "8")
        self.assertEqual(sources[0]["filters"]["watchRegion"], "US")
        self.assertEqual(sources[0]["filters"]["voteCountGte"], 20)
        self.assertEqual(sources[1]["filters"]["voteCountGte"], 5)

    def test_new_releases_titles(self):
        sources = S.extract_sources(self.targets["new-releases"], self.source_map, TODAY)
        self.assertEqual([s["title"] for s in sources], ["Movies", "Series"])
        self.assertEqual(sources[0]["filters"]["releaseDateGte"], "2020-01-01")

    def test_wrong_sort_fails_closed(self):
        bad = copy.deepcopy(self.source_map)
        folder = next(f for f in bad if f["folder_id"] == "folder-p0")
        for source in folder["sources"]:
            if source.get("title") == "New Movies":
                source["sortBy"] = "popularity.desc"
        with self.assertRaises(S.SelectionError):
            S.extract_sources(self.targets["netflix"], bad, TODAY)

    def test_unknown_filter_fails_closed(self):
        bad = copy.deepcopy(self.source_map)
        folder = next(f for f in bad if f["folder_id"] == "folder-p0")
        for source in folder["sources"]:
            if source.get("title") == "New Movies":
                source["filters"]["mysteryFilter"] = 1
        with self.assertRaises(S.SelectionError):
            S.extract_sources(self.targets["netflix"], bad, TODAY)

    def test_discover_params_clamped_and_mapped(self):
        source = S.extract_sources(self.targets["netflix"], self.source_map, TODAY)[0]
        params = S.discover_params(source, TODAY)
        self.assertEqual(params["sort_by"], "primary_release_date.desc")
        self.assertEqual(params["primary_release_date.lte"], "2026-12-06")
        self.assertEqual(params["with_watch_providers"], "8")
        self.assertEqual(params["watch_region"], "US")
        self.assertEqual(params["vote_count.gte"], "20")
        self.assertEqual(params["include_adult"], "false")
        # A source that declares a later bound is still clamped to today.
        widened = dict(source)
        widened["filters"] = dict(source["filters"])
        widened["filters"]["releaseDateLte"] = "2027-01-01"
        self.assertEqual(
            S.discover_params(widened, TODAY)["primary_release_date.lte"], "2026-12-06"
        )


class PosterChoiceTests(unittest.TestCase):
    def test_english_only_and_best_score(self):
        images = {
            "posters": [
                {"iso_639_1": None, "file_path": "/null.jpg", "width": 2000, "height": 3000, "vote_average": 9},
                {"iso_639_1": "de", "file_path": "/de.jpg", "width": 2000, "height": 3000, "vote_average": 9},
                {"iso_639_1": "ru", "file_path": "/ru.jpg", "width": 2000, "height": 3000, "vote_average": 9},
                {"iso_639_1": "en", "file_path": "/small.jpg", "width": 400, "height": 600, "vote_average": 9},
                {"iso_639_1": "en", "file_path": "/wide.jpg", "width": 900, "height": 500, "vote_average": 9},
                {"iso_639_1": "en", "file_path": "/a.jpg", "width": 1000, "height": 1500, "vote_average": 5},
                {"iso_639_1": "en", "file_path": "/b.jpg", "width": 2000, "height": 3000, "vote_average": 7},
            ]
        }
        chosen = S.pick_english_poster(images)
        self.assertEqual(chosen["file_path"], "/b.jpg")
        self.assertEqual(chosen["iso_639_1"], "en")

    def test_no_english_returns_none(self):
        images = {"posters": [{"iso_639_1": "fr", "file_path": "/fr.jpg", "width": 1000, "height": 1500}]}
        self.assertIsNone(S.pick_english_poster(images))

    def test_image_headers(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + (500).to_bytes(4, "big") + (750).to_bytes(4, "big")
        self.assertEqual(S.image_dimensions(png), ("png", 500, 750))
        self.assertIsNone(S.image_dimensions(b"not an image"))

    def test_redaction(self):
        url = "https://api.themoviedb.org/3/discover/movie?with_watch_providers=8&api_key=SECRET"
        redacted = S.redact_url(url)
        self.assertNotIn("SECRET", redacted)
        self.assertIn("api_key=<redacted>", redacted)


class SelectionFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source_map = C.read_json(C.SOURCE / "nuvio-live-cover-source-map.json")
        cls.targets = {t["slug"]: t for t in C.load_targets()["targets"]}

    def _fake_world(self, images_by_key, saved):
        def fake_json(url, key):
            if "/discover/" in url:
                media = "movie" if "/movie?" in url else "tv"
                page = int(url.rsplit("page=", 1)[1])
                results = []
                if page == 1:
                    for i in range(1, 5):
                        results.append(
                            {
                                "id": i if media == "movie" else 100 + i,
                                "title" if media == "movie" else "name": f"{media}{i}",
                                "release_date" if media == "movie" else "first_air_date": f"2026-12-0{5 - i}",
                                "vote_count": 10,
                                "adult": False,
                                "original_language": "en",
                                "poster_path": f"/{media}{i}.jpg",
                            }
                        )
                return {"results": results, "total_pages": 1}
            # images endpoint
            tmdb_id = int(url.split("/")[-2])
            return images_by_key.get(tmdb_id, {"posters": []})

        def fake_save(url, destination):
            if "bad" in url:
                raise S.SelectionError("poster payload is not a real image")
            saved.append(url)
            return destination, {"format": "jpeg", "width": 500, "height": 750, "bytes": 10, "sha256": "b" * 64}

        return fake_json, fake_save

    def test_exactly_four_newest_replace(self):
        saved = []
        images = {
            i: {"posters": [{"iso_639_1": "en", "file_path": f"/e{i}.jpg", "width": 1000,
                             "height": 1500, "vote_average": 5}]}
            for i in list(range(1, 5)) + list(range(101, 105))
        }
        fake_json, fake_save = self._fake_world(images, saved)
        target = self.targets["netflix"]
        sources = S.extract_sources(target, self.source_map, TODAY)
        with mock.patch.object(S, "json_request", fake_json), mock.patch.object(S, "save_poster", fake_save):
            record, stats = S.select_target(target, sources, "key", TODAY, 2, 30, 4)
        self.assertEqual(record["status"], "replace")
        self.assertEqual(len(record["posters"]), 4)
        dates = [p["date"] for p in record["posters"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertTrue(all(p["iso_639_1"] == "en" for p in record["posters"]))

    def test_insufficient_keeps_existing(self):
        saved = []
        images = {1: {"posters": [{"iso_639_1": "en", "file_path": "/e1.jpg", "width": 1000,
                                   "height": 1500, "vote_average": 5}]}}
        fake_json, fake_save = self._fake_world(images, saved)
        target = self.targets["netflix"]
        sources = S.extract_sources(target, self.source_map, TODAY)
        with mock.patch.object(S, "json_request", fake_json), mock.patch.object(S, "save_poster", fake_save):
            record, _ = S.select_target(target, sources, "key", TODAY, 2, 30, 4)
        self.assertEqual(record["status"], "keep_existing")
        self.assertEqual(record["posters"], [])

    def test_foreign_only_keeps_existing(self):
        saved = []
        images = {
            i: {"posters": [{"iso_639_1": "fr", "file_path": f"/f{i}.jpg", "width": 1000,
                             "height": 1500, "vote_average": 5}]}
            for i in list(range(1, 5)) + list(range(101, 105))
        }
        fake_json, fake_save = self._fake_world(images, saved)
        target = self.targets["netflix"]
        sources = S.extract_sources(target, self.source_map, TODAY)
        with mock.patch.object(S, "json_request", fake_json), mock.patch.object(S, "save_poster", fake_save):
            record, _ = S.select_target(target, sources, "key", TODAY, 2, 30, 4)
        self.assertEqual(record["status"], "keep_existing")
        self.assertEqual(saved, [])


class CompositeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.geometry = C.load_geometry()
        cls.a = C.affine(cls.geometry["rotation_deg"])
        cls.masks = C.read_json(C.CHECKS / "masks.json")["masks"]
        cls.protected = C.protected_mask(cls.geometry)
        cls.fade = C.left_fade_mask(cls.geometry, cls.a)
        cls.targets = {t["slug"]: t for t in C.load_targets()["targets"]}

    def record(self, slug, applied=True):
        return {
            "slug": slug,
            "status": "replace" if applied else "keep_existing",
            "posters": [poster_stub(rank=i, tmdb_id=i) for i in range(1, 5)] if applied else [],
        }

    def test_netflix_logo_preserved_and_outside_exact(self):
        target = self.targets["netflix"]
        gradient = np.tile(np.linspace(0, 255, 500, dtype=np.uint8), (750, 1))
        poster = np.dstack([gradient, gradient[::-1], gradient])
        out, report = build.compose_cover(
            target, self.record("netflix"), self.geometry, self.masks, self.a,
            self.protected, self.fade, poster_loader=lambda _: poster,
        )
        self.assertEqual(report["applied_slots"], ["disney", "dracula", "snow"])
        self.assertIn("robin", report["preserved_slots"])
        self.assertEqual(report["outside_mask_changed_pixels"], 0)
        self.assertEqual(report["protected_changed_pixels"], 0)
        self.assertEqual(report["fade_changed_pixels"], 0)
        self.assertEqual(report["logo_guard_changed_pixels"], 0)
        self.assertTrue(report["outside_sha256_equal"])
        self.assertGreater(report["changed_pixels"], 0)

    def test_keep_existing_is_pixel_identical(self):
        target = self.targets["peacock"]
        out, report = build.compose_cover(
            target, self.record("peacock", applied=False), self.geometry, self.masks, self.a,
            self.protected, self.fade, poster_loader=lambda _: np.zeros((750, 500, 3), np.uint8),
        )
        src = C.load_cover("peacock")
        self.assertTrue(np.array_equal(out, src))
        self.assertEqual(report["applied_slots"], [])
        self.assertEqual(report["outside_mask_changed_pixels"], 0)

    def test_deterministic(self):
        target = self.targets["new-releases"]
        gradient = np.tile(np.linspace(0, 255, 500, dtype=np.uint8), (750, 1))
        poster = np.dstack([gradient, gradient, gradient])
        a1, _ = build.compose_cover(target, self.record("new-releases"), self.geometry, self.masks,
                                    self.a, self.protected, self.fade, poster_loader=lambda _: poster)
        a2, _ = build.compose_cover(target, self.record("new-releases"), self.geometry, self.masks,
                                    self.a, self.protected, self.fade, poster_loader=lambda _: poster)
        self.assertTrue(np.array_equal(a1, a2))

    def test_erosion_shrinks_mask(self):
        base = cv2.imread(str(ROOT / self.masks["platform.robin"]["png"]), cv2.IMREAD_GRAYSCALE) > 127
        self.assertLess(int(C.erode_mask(base, 1).sum()), int(base.sum()))
        self.assertLess(int(C.erode_mask(base, 2).sum()), int(C.erode_mask(base, 1).sum()))


if __name__ == "__main__":
    unittest.main()
