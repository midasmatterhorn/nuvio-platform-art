"""Tests for the animation live-refresh prototype.

Offline tests cover configuration, faithful layout, selection rules, safety,
rendering, the checked-in fixture and the vendored byte-for-byte reproduction
proof.  No network or macOS font is needed.  The optional live TMDB check is
opt-in because it reads external artwork::

    ANIMATION_LIVE_INTEGRATION=1 python3 -m unittest discover \
        -s work/animation-live-refresh/tests -v
"""

from __future__ import annotations

import io
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat
from PIL import __version__ as PILLOW_VERSION

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

import animation_covers as ac  # noqa: E402


TODAY = "2026-12-05"


def jpeg_poster(colour: tuple[int, int, int], marker: int = 0) -> bytes:
    image = Image.new("RGB", (342, 513), colour)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, marker * 18, 341, marker * 18 + 40), fill=(250, 250, 250))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def synthetic_poster(seed: int) -> Image.Image:
    image = Image.new("RGB", (342, 513))
    pixels = image.load()
    for y in range(513):
        for x in range(342):
            pixels[x, y] = ((x * 3 + seed * 29) % 256, (y * 2 + seed * 17) % 256, ((x + y) * 2 + seed * 11) % 256)
    return image


class FakeClient:
    """Small TMDB stand-in for offline selection tests."""

    def __init__(self, routes: dict[str, object], posters: dict[str, bytes] | None = None):
        self.routes = routes
        self.posters = posters or {}
        self.calls: list[tuple[str, dict]] = []

    def get(self, path: str, params: dict | None = None) -> dict:
        self.calls.append((path, dict(params or {})))
        value = self.routes.get(path)
        if callable(value):
            return value(params or {})
        if value is None:
            raise ac.CoverError(f"unexpected fake route {path}")
        return value  # type: ignore[return-value]

    def poster_bytes(self, poster_path: str) -> bytes:
        if poster_path not in self.posters:
            raise ac.CoverError("missing fake poster")
        return self.posters[poster_path]


def list_source(folder_id: int = 1) -> dict:
    return {
        "type": None,
        "title": "Test list",
        "sortBy": None,
        "tmdbId": folder_id,
        "provider": "tmdb",
        "mediaType": "TV",
        "tmdbSourceType": "LIST",
        "filters": {},
    }


def test_folder() -> dict:
    return {
        "collection": "Test",
        "folder": "Test folder",
        "folder_id": "folder-test",
        "file": "test-folder.jpg",
        "palette": [20, 30, 40],
        # Use a checked-in network logo so this synthetic folder renders on
        # Linux CI without the macOS-only Avenir Next font (real text folders
        # always carry a checked-in label overlay).
        "logo_asset": "assets/networks/13.png",
        "original_titles": ["A"],
        "sources": [list_source()],
    }


def list_item(index: int, *, date: str = "2026-01-01", poster: bool = True, tmdb_id: int | None = None) -> dict:
    return {
        "name": f"Show {index}",
        "media_type": "tv",
        "id": 1000 + index if tmdb_id is None else tmdb_id,
        "first_air_date": date,
        "poster_path": f"/poster-{index}.jpg" if poster else None,
        "vote_count": 50,
        "popularity": 10 + index,
    }


class ConfigTests(unittest.TestCase):
    def test_config_is_the_live_fifteen_folder_set(self):
        config = ac.load_config()
        names = {folder["folder"] for folder in config["folders"]}
        self.assertEqual(len(names), 15)
        self.assertNotIn("Boomerang", names)
        self.assertNotIn("JETIX", names)

    def test_config_matches_vendored_live_source_map_and_original_manifest(self):
        config = ac.load_config()
        live = json.loads(ac.VENDORED_LIVE_MAP.read_text(encoding="utf-8"))
        live_by_id = {entry["folder_id"]: entry for entry in live}
        self.assertEqual(set(live_by_id), {folder["folder_id"] for folder in config["folders"]})
        for folder in config["folders"]:
            with self.subTest(folder=folder["folder"]):
                entry = live_by_id[folder["folder_id"]]
                self.assertEqual(folder["sources"], entry["sources"])
                self.assertEqual(folder["folder"], entry["labels"]["1"])

        manifest = json.loads(ac.VENDORED_MANIFEST.read_text(encoding="utf-8"))
        manifest_by_name = {entry["folder"]: entry for entry in manifest if entry["folder"] not in ac.REMOVED_FOLDERS}
        self.assertEqual(set(manifest_by_name), {folder["folder"] for folder in config["folders"]})
        for folder in config["folders"]:
            with self.subTest(folder=folder["folder"], kind="titles"):
                self.assertEqual(folder["original_titles"], manifest_by_name[folder["folder"]]["titles"])
                self.assertEqual(folder["file"], Path(manifest_by_name[folder["folder"]]["file"]).name)

    def test_vendored_current_covers_match_the_recorded_hashes(self):
        index = json.loads(ac.CURRENT_COVERS_INDEX.read_text(encoding="utf-8"))
        self.assertEqual(len(index["files"]), 15)
        for entry in index["files"]:
            with self.subTest(folder=entry["folder"]):
                path = ac.CURRENT_COVERS / entry["file"]
                self.assertTrue(path.is_file())
                self.assertEqual(ac.hashlib.sha256(path.read_bytes()).hexdigest(), entry["sha256"])

    def test_label_overlays_are_checked_in_for_every_text_folder(self):
        config = ac.load_config()
        text_folders = [folder for folder in config["folders"] if not folder.get("logo_asset")]
        self.assertEqual(len(text_folders), 7)
        for folder in text_folders:
            with self.subTest(folder=folder["folder"]):
                path = ac.label_asset_path(folder)
                self.assertTrue(path.is_file())
                with Image.open(path) as image:
                    self.assertEqual(image.format, "PNG")
                    self.assertEqual(image.mode, "RGBA")
                    self.assertEqual(image.size, (ac.WIDTH, ac.HEIGHT))
                    self.assertIsNotNone(image.getchannel("A").getbbox())

    def test_logo_assets_are_checked_in_and_are_transparent_pngs(self):
        config = ac.load_config()
        logos = [folder for folder in config["folders"] if folder["logo_asset"]]
        self.assertEqual(len(logos), 8)
        for folder in logos:
            with self.subTest(folder=folder["folder"]):
                path = BASE / folder["logo_asset"]
                self.assertTrue(path.is_file())
                with Image.open(path) as image:
                    self.assertEqual(image.mode, "RGBA")
                    self.assertEqual(image.format, "PNG")

    def test_original_palette_and_file_names_are_preserved(self):
        expected = {
            "Discover Anime": [20, 38, 48],
            "Shonen & Action Anime": [52, 21, 22],
            "Studio Spotlight": [36, 28, 43],
            "Isekai & Fantasy Sagas": [23, 42, 32],
            "Slice of Life & Romance": [48, 27, 39],
            "Sports & Competition Anime": [28, 34, 49],
            "Morning cartoons": [41, 33, 22],
            "Adult Animation": [35, 25, 38],
            "Disney": [19, 34, 48],
            "Nickolodeon": [55, 31, 16],
            "Cartoon Network": [26, 29, 32],
            "NICKTOONS": [42, 31, 20],
            "DISNEY XD": [19, 37, 28],
            "TV Tokyo": [19, 30, 47],
            "Teletoon": [43, 30, 24],
        }
        config = ac.load_config()
        self.assertEqual({folder["folder"]: folder["palette"] for folder in config["folders"]}, expected)

    def test_removed_folders_are_rejected(self):
        config = ac.load_config()
        broken = dict(config)
        broken["folders"] = list(config["folders"]) + [dict(config["folders"][0], folder="JETIX")]
        with self.assertRaises(ac.CoverError):
            ac.validate_config(broken)


class LayoutTests(unittest.TestCase):
    def test_tile_geometry_is_exact(self):
        self.assertEqual(ac.WIDTH, 1400)
        self.assertEqual(ac.HEIGHT, 788)
        self.assertEqual(ac.TILE_SIZE, (270, 370))
        self.assertEqual(ac.TILE_RADIUS, 14)
        self.assertEqual(ac.TILE_ROTATION, 13)
        self.assertEqual(ac.TILE_ORIGIN, (290, -110))
        self.assertEqual(ac.TILE_STEP, (300, 340))
        self.assertEqual(ac.TILE_SKEW, 55)
        self.assertEqual(ac.LOGO_MAX, (370, 135))
        self.assertEqual(ac.LOGO_POSITION_X, 75)
        self.assertEqual(ac.JPEG_QUALITY, 92)
        self.assertEqual(
            ac.tile_rectangles(),
            [
                (290, -110),
                (590, -165),
                (890, -220),
                (1190, -275),
                (290, 230),
                (590, 175),
                (890, 120),
                (1190, 65),
                (290, 570),
                (590, 515),
                (890, 460),
                (1190, 405),
            ],
        )

    def test_label_formatting_matches_original(self):
        config = ac.load_config()
        self.assertEqual(ac.display_label(ac.folder_by_name(config, "Morning cartoons")), "Morning Cartoons")
        self.assertEqual(ac.display_label(ac.folder_by_name(config, "Discover Anime")), "Discover Anime")

    def test_render_is_deterministic_and_1400x788(self):
        config = ac.load_config()
        folder = ac.folder_by_name(config, "Discover Anime")
        posters = [synthetic_poster(index) for index in range(12)]
        first = ac.encode_cover(ac.render_cover(folder, posters))
        second = ac.encode_cover(ac.render_cover(folder, posters))
        self.assertEqual(first, second)
        with Image.open(io.BytesIO(first)) as image:
            self.assertEqual(image.size, (1400, 788))
            self.assertEqual(image.format, "JPEG")

    def test_render_rejects_wrong_poster_count(self):
        config = ac.load_config()
        folder = ac.folder_by_name(config, "Discover Anime")
        with self.assertRaises(ac.CoverError):
            ac.render_cover(folder, [synthetic_poster(0)] * 11)

    def test_render_works_without_macos_font(self):
        """Linux CI has no Avenir Next; text folders must use the overlay."""
        config = ac.load_config()
        folder = ac.folder_by_name(config, "Discover Anime")
        posters = [synthetic_poster(index) for index in range(12)]
        with mock.patch.object(ac, "FONT_PATH", Path("/definitely-not-a-font.ttc")):
            payload = ac.encode_cover(ac.render_cover(folder, posters))
        with Image.open(io.BytesIO(payload)) as image:
            self.assertEqual(image.size, (ac.WIDTH, ac.HEIGHT))

    @unittest.skipUnless(ac.FONT_PATH.is_file(), "macOS Avenir Next is unavailable")
    def test_overlay_render_is_byte_identical_to_font_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = ac.verify_design(Path(tmp) / "design.json")
        self.assertEqual(report["checked"], 7)
        self.assertEqual(report["byte_identical"], 7, json.dumps(report, indent=2))

    def test_only_poster_tiles_change_between_poster_sets(self):
        """Background, scrim, label and logo must be independent of poster art."""
        config = ac.load_config()
        for name in ("Morning cartoons", "Disney"):
            with self.subTest(folder=name):
                folder = ac.folder_by_name(config, name)
                first = ac.render_cover(folder, [synthetic_poster(index) for index in range(12)])
                second = ac.render_cover(folder, [synthetic_poster(index + 100) for index in range(12)])
                union = Image.new("L", (ac.WIDTH, ac.HEIGHT), 0)
                for x, y in ac.tile_rectangles():
                    mask = Image.new("L", ac.TILE_SIZE, 0)
                    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 269, 369), radius=14, fill=255)
                    rotated = mask.rotate(13, resample=Image.Resampling.BICUBIC, expand=True)
                    union.paste(255, (x, y), rotated)
                outside = ImageChops.subtract(Image.new("L", union.size, 255), union.filter(ImageFilter.MaxFilter(5)))
                difference = ImageChops.difference(first, second).convert("L")
                leaked = ImageChops.multiply(difference, outside)
                self.assertIsNone(leaked.getbbox(), "non-poster pixels changed between poster sets")

    def test_logo_tint_rule(self):
        dark = Image.new("RGBA", (10, 10), (0, 0, 0, 255))
        light = Image.new("RGBA", (10, 10), (200, 200, 200, 255))
        self.assertEqual(ac._logo_tint(dark).getpixel((0, 0))[:3], (245, 245, 245))
        self.assertEqual(ac._logo_tint(light).getpixel((0, 0))[:3], (200, 200, 200))


class SelectionTests(unittest.TestCase):
    def test_discover_params_use_newest_first_and_bound_today(self):
        source = {
            "tmdbSourceType": "DISCOVER",
            "mediaType": "TV",
            "filters": {
                "withGenres": "16,10759",
                "withoutKeywords": "1|2",
                "withOriginCountry": "JP",
                "withWatchProviders": "8",
                "watchRegion": "TR",
                "voteCountGte": 5,
                "voteAverageGte": 7.2,
                "voteAverageLte": 9.9,
                "releaseDateGte": "2025-01-01",
                "releaseDateLte": "2027-01-01",
            },
        }
        params = ac.build_discover_params(source, "tv", TODAY)
        self.assertEqual(params["sort_by"], "first_air_date.desc")
        self.assertEqual(params["first_air_date.lte"], TODAY)
        self.assertEqual(params["first_air_date.gte"], "2025-01-01")
        self.assertEqual(params["with_genres"], "16,10759")
        self.assertEqual(params["without_keywords"], "1|2")
        self.assertEqual(params["with_origin_country"], "JP")
        self.assertEqual(params["with_watch_providers"], "8")
        self.assertEqual(params["watch_region"], "TR")
        self.assertEqual(params["vote_count.gte"], 5)
        self.assertEqual(params["vote_average.gte"], 7.2)
        self.assertEqual(params["vote_average.lte"], 9.9)
        self.assertEqual(params["language"], "en-US")

    def test_network_and_company_sources_use_their_ids(self):
        results = {"results": [list_item(1, date="2026-01-01")], "total_pages": 1}
        network_client = FakeClient({"discover/tv": results})
        ac.candidates_from_source(
            network_client,
            {"tmdbSourceType": "NETWORK", "mediaType": "TV", "tmdbId": 224, "filters": {}},
            TODAY,
        )
        self.assertEqual(network_client.calls[0][1]["with_networks"], 224)
        self.assertEqual(network_client.calls[0][1]["sort_by"], "first_air_date.desc")

        company_client = FakeClient({"discover/movie": {"results": [], "total_pages": 1}})
        ac.candidates_from_source(
            company_client,
            {"tmdbSourceType": "COMPANY", "mediaType": "MOVIE", "tmdbId": 10342, "filters": {}},
            TODAY,
        )
        self.assertEqual(company_client.calls[0][1]["with_companies"], 10342)
        self.assertEqual(company_client.calls[0][1]["sort_by"], "primary_release_date.desc")

    def test_discover_filters_future_undated_and_posterless(self):
        results = [
            list_item(1, date="2026-11-01"),
            list_item(2, date="2026-12-05"),
            list_item(3, date="2026-12-06"),
            list_item(4, date=""),
            list_item(5, date="2026-01-01", poster=False),
        ]
        client = FakeClient({"discover/tv": {"results": results, "total_pages": 1}})
        source = {"tmdbSourceType": "DISCOVER", "mediaType": "TV", "filters": {}}
        candidates = ac.candidates_from_source(client, source, TODAY)
        self.assertEqual([candidate.title for candidate in candidates], ["Show 1", "Show 2"])
        self.assertTrue(all(candidate.poster_path.startswith("/") for candidate in candidates))

    def test_list_source_is_read_and_normalised(self):
        items = [list_item(1, date="2026-03-01"), list_item(2, date="2025-03-01", poster=False)]
        client = FakeClient({"list/7": {"items": items, "total_pages": 1}})
        candidates = ac.candidates_from_source(client, list_source(7), TODAY)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].media_type, "tv")

    def test_selection_merges_sources_dedupes_and_sorts_newest(self):
        candidates = [
            ac.Candidate("Old", "2024-01-01", "/a.jpg", "tv", 1, 10, 1, "one"),
            ac.Candidate("New", "2026-11-01", "/b.jpg", "tv", 2, 10, 1, "two"),
            ac.Candidate("New", "2026-12-01", "/c.jpg", "tv", 2, 10, 1, "three"),
            ac.Candidate("Same name", "2026-10-01", "/d.jpg", "tv", 3, 1, 1, "one"),
            ac.Candidate("same name", "2026-09-01", "/e.jpg", "tv", 4, 1, 1, "two"),
            ac.Candidate("Future", "2027-01-01", "/f.jpg", "tv", 5, 1, 1, "two"),
        ]
        selected = ac.select_candidates(candidates, TODAY)
        self.assertEqual([candidate.title for candidate in selected], ["New", "Same name", "Old"])
        self.assertEqual(selected[0].poster_path, "/c.jpg")

    def test_selection_skips_titles_that_share_a_poster_path(self):
        candidates = [
            ac.Candidate("One", "2026-11-01", "/same.jpg", "tv", 1, 10, 1, "one"),
            ac.Candidate("Two", "2026-10-01", "/same.jpg", "tv", 2, 10, 1, "two"),
            ac.Candidate("Three", "2026-09-01", "/other.jpg", "tv", 3, 10, 1, "three"),
        ]
        selected = ac.select_candidates(candidates, TODAY)
        self.assertEqual([candidate.title for candidate in selected], ["One", "Three"])

    def test_select_folder_requires_twelve_released_posters(self):
        items = [list_item(index, date="2026-01-01") for index in range(5)]
        client = FakeClient({"list/1": {"items": items, "total_pages": 1}})
        with self.assertRaises(ac.CoverError):
            ac.select_folder_posters(client, test_folder(), TODAY)

    def test_original_source_pool_resolves_ambiguous_titles_before_search(self):
        first = {"name": "Rugrats", "poster_path": "/classic.jpg", "popularity": 10}
        second = {"name": "Rugrats", "poster_path": "/reboot.jpg", "popularity": 99}
        client = FakeClient({"discover/tv": {"results": [first, second], "total_pages": 1}})
        folder = {
            "folder": "Test",
            "sources": [
                {
                    "tmdbSourceType": "DISCOVER",
                    "mediaType": "TV",
                    "tmdbId": None,
                    "filters": {},
                }
            ],
        }
        pool = ac.original_source_pool(client, folder)
        self.assertEqual(pool, {"rugrats": "/classic.jpg"})
        self.assertEqual(ac.find_original_poster(client, "Rugrats", pool), "/classic.jpg")


class RefreshTests(unittest.TestCase):
    def make_client(self, count: int = 12) -> FakeClient:
        items = [list_item(index, date=f"2026-{1 + index % 12:02d}-01") for index in range(count)]
        posters = {item["poster_path"]: jpeg_poster((index * 17 % 256, 40, 90), index) for index, item in enumerate(items)}
        return FakeClient({"list/1": {"items": items, "total_pages": 1}}, posters)

    def test_refresh_folder_writes_one_valid_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client()
            report = ac.refresh_folder(client, test_folder(), TODAY, Path(tmp))
            target = Path(tmp) / "test-folder.jpg"
            self.assertTrue(target.is_file())
            self.assertEqual(report["titles"].__len__(), 12)
            self.assertTrue(all(item["poster_path"].startswith("/") for item in report["titles"]))
            with Image.open(target) as image:
                self.assertEqual(image.size, (1400, 788))

    def test_refresh_folder_fails_closed_with_too_few_posters(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client(count=5)
            with self.assertRaises(ac.CoverError):
                ac.refresh_folder(client, test_folder(), TODAY, Path(tmp))
            self.assertFalse((Path(tmp) / "test-folder.jpg").exists())


class OfflineEndToEndTests(unittest.TestCase):
    """Exercise the real JPEG pipeline with checked-in data and no network."""

    fixture = BASE / "tests" / "fixtures" / "demo"

    def client(self) -> FakeClient:
        responses = json.loads((self.fixture / "responses.json").read_text(encoding="utf-8"))
        posters = {
            f"/fixture-{index:02d}.jpg": (self.fixture / "posters" / f"{index:02d}.jpg").read_bytes()
            for index in range(1, 13)
        }
        return FakeClient(responses, posters)

    def folder(self) -> dict:
        config = ac.load_config()
        folder = dict(ac.folder_by_name(config, "Discover Anime"))
        folder["sources"] = [list_source(900001)]
        return folder

    def test_checked_in_fixture_renders_the_expected_cover(self):
        expected = json.loads((self.fixture / "expected.json").read_text(encoding="utf-8"))
        client = self.client()
        folder = self.folder()
        selected = ac.select_folder_posters(client, folder, TODAY)
        images = ac.download_posters(client, selected)
        rendered = ac.render_cover(folder, images)
        with Image.open(self.fixture / "expected-cover.png") as reference:
            self.assertEqual(rendered.size, reference.size)
            difference = ImageChops.difference(rendered.convert("RGB"), reference.convert("RGB"))
            extrema = difference.getextrema()
            self.assertLessEqual(
                max(channel[1] for channel in extrema),
                2,
                f"rendered pixels differ from the checked-in reference: {extrema}",
            )
            self.assertLess(max(ImageStat.Stat(difference).mean), 0.05)
        with tempfile.TemporaryDirectory() as tmp:
            report = ac.refresh_folder(client, folder, TODAY, Path(tmp))
            self.assertTrue((Path(tmp) / "anime-discover-anime.jpg").is_file())
        self.assertEqual([item["title"] for item in report["titles"]], expected["titles"])
        # JPEG bytes can vary by platform/libjpeg; keep the exact hash guard
        # for the environment that produced the fixture.
        if sys.platform == "darwin" and PILLOW_VERSION == expected.get("pillow"):
            self.assertEqual(report["sha256"], expected["sha256"])

    def test_refresh_all_writes_one_report_at_the_requested_path(self):
        config = {
            "canvas": {"width": ac.WIDTH, "height": ac.HEIGHT, "jpeg_quality": ac.JPEG_QUALITY},
            "poster_count": ac.POSTER_COUNT,
            "folders": [self.folder()],
        }
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            report_path = Path(tmp) / "report.json"
            with mock.patch.object(ac, "load_config", return_value=config):
                report = ac.refresh_all(
                    self.client(), output, today=TODAY, report_path=report_path
                )
            self.assertEqual((report["requested"], report["succeeded"], report["failed"]), (1, 1, 0))
            self.assertTrue((output / "anime-discover-anime.jpg").is_file())
            written = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(written["succeeded"], 1)

    def test_fixture_refresh_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = ac.refresh_folder(self.client(), self.folder(), TODAY, Path(tmp))
            second = ac.refresh_folder(self.client(), self.folder(), TODAY, Path(tmp))
        self.assertEqual(first["sha256"], second["sha256"])


class SafetyTests(unittest.TestCase):
    def test_poster_validation_rejects_corrupt_and_small_images(self):
        with self.assertRaises(ac.CoverError):
            ac.poster_from_bytes(b"not an image")
        tiny = Image.new("RGB", (10, 10), (0, 0, 0))
        buffer = io.BytesIO()
        tiny.save(buffer, format="PNG")
        with self.assertRaises(ac.CoverError):
            ac.poster_from_bytes(buffer.getvalue())
        good = Image.new("RGB", (342, 513), (10, 20, 30))
        buffer = io.BytesIO()
        good.save(buffer, format="JPEG")
        self.assertEqual(ac.poster_from_bytes(buffer.getvalue()).size, (342, 513))

    def test_api_key_resolution_is_explicit_and_never_logged(self):
        secret = "super-secret-token-value"
        client = ac.TmdbClient(secret)

        def boom(_url, attempts=3):
            raise ac.CoverError("TMDB request failed.")

        client._request = boom  # type: ignore[method-assign]
        with self.assertRaises(ac.CoverError) as caught:
            client.get("discover/tv", {"page": 1})
        self.assertNotIn(secret, str(caught.exception))

    def test_load_api_key_precedence_and_explicit_key_file(self):
        self.assertEqual(ac.load_api_key({"TMDB_API_KEY": "env-key"}), "env-key")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.properties"
            path.write_text("other=1\ntmdb_api_key_1=file-key\n", encoding="utf-8")
            self.assertEqual(ac.load_api_key({}, path), "file-key")
            raw = Path(tmp) / "raw.txt"
            raw.write_text("raw-key\n", encoding="utf-8")
            self.assertEqual(ac.load_api_key({"ANIMATION_TMDB_KEY_FILE": str(raw)}), "raw-key")
        with self.assertRaises(ac.CoverError):
            ac.load_api_key({})
        with self.assertRaises(ac.CoverError):
            ac.load_api_key({}, Path("/definitely-not-here"))

    def test_contact_sheet_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "sheet.jpg"
            ac.build_contact_sheet([("a", synthetic_poster(0)), ("b", synthetic_poster(1))], output, columns=2)
            with Image.open(output) as image:
                self.assertEqual(image.size, (1400, 394))


class ReproductionTests(unittest.TestCase):
    def test_vendored_original_posters_reproduce_all_fifteen_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = ac.verify_reproduction(report_path=Path(tmp) / "reproduction.json")
        self.assertEqual(report["checked"], 15)
        self.assertEqual(report["byte_identical"], 15, json.dumps(report, indent=2))

    def test_vendored_original_poster_index_is_complete_and_hashed(self):
        index = json.loads(ac.ORIGINAL_POSTERS_INDEX.read_text(encoding="utf-8"))
        config = ac.load_config()
        self.assertEqual(set(index["folders"]), {folder["folder"] for folder in config["folders"]})
        for folder in config["folders"]:
            entries = index["folders"][folder["folder"]]
            self.assertEqual([entry["title"] for entry in entries], folder["original_titles"])
            for entry in entries:
                data = (ac.BASE_DIR / entry["file"]).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])


class LiveReproductionTests(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("ANIMATION_LIVE_INTEGRATION") == "1",
        "set ANIMATION_LIVE_INTEGRATION=1 to check live TMDB original posters",
    )
    def test_live_tmdb_originals_still_resolve_for_all_fifteen(self):
        key = ac.load_api_key()
        client = ac.TmdbClient(key, cache_dir=ac.default_cache_dir())
        with tempfile.TemporaryDirectory() as tmp:
            report = ac.verify_reproduction(
                client, Path(tmp) / "reproduction.json", use_vendored=False
            )
        self.assertEqual(report["checked"], 15)
        self.assertEqual(
            sum(1 for item in report["results"] if "error" not in item),
            15,
            json.dumps(report, indent=2),
        )
        # Live byte equality is not required: TMDB's CDN can serve visually
        # identical posters with different compression.  The offline vendored
        # test above is the deterministic proof.
        print(f"live byte-identical: {report['byte_identical']}/15 (drift check only)")


if __name__ == "__main__":
    unittest.main()
