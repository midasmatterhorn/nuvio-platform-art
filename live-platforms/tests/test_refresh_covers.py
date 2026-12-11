"""Source selection, configuration and all-or-nothing failure tests.

The renderer layout is covered by ``test_layout_geometry.py``. This file proves
the live refresh path: newest released titles only, English-tagged posters only,
unique posters, the four newest assigned to the prominent slots, and that any
source, download, render or commit failure leaves every previous cover intact.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw

BASE_DIR = Path(__file__).resolve().parents[1]
FIXTURES = BASE_DIR / "tests" / "fixtures"
sys.path.insert(0, str(BASE_DIR))

import refresh_covers  # noqa: E402
from refresh_covers import (  # noqa: E402
    CoverRefreshError,
    _choose_poster,
    _commit_targets,
    _valid_posters,
    load_source_config,
    refresh_all,
    render_cover,
)

EXPECTED_SERIES_IDS = {
    "BBC": [4, 332, 3, 1155],
    "ITV": [9, 5871],
    "Channel 4": [26],
    "AMC": [174, 4661],
    "FX": [88, 1035],
}
PLATFORM_FILES = {"BBC.jpg", "ITV.jpg", "Channel-4.jpg", "AMC.jpg", "FX.jpg"}
EXPECTED_COLOURS = {
    "BBC": "#FFFFFF",
    "ITV": "#DEEB52",
    "Channel 4": "original",
    "AMC": "#FFC72C",
    "FX": "#FFFFFF",
}


class _TMDBFixture(BaseHTTPRequestHandler):
    fail_on_selector: tuple[str, str] | None = None
    fail_images: bool = False
    forced_status: int | None = None
    corrupt_posters: bool = False
    max_rows: int = 40
    shared_poster_pool: int | None = None
    poster_bytes: bytes = b""
    seen_queries: list[tuple[str, dict[str, list[str]]]] = []
    seen_image_paths: list[str] = []
    seen_images_queries: list[dict[str, list[str]]] = []

    def do_GET(self):
        if self.forced_status is not None:
            self.send_response(self.forced_status)
            self.end_headers()
            return
        parsed = urlparse(self.path)
        if parsed.path.startswith("/3/discover/"):
            self._discover(parsed)
        elif self._is_images_path(parsed.path):
            self._images(parsed)
        elif parsed.path.startswith("/t/p/w342/"):
            self._poster(parsed)
        else:
            self.send_response(404)
            self.end_headers()

    @staticmethod
    def _is_images_path(path: str) -> bool:
        parts = [part for part in path.split("/") if part]
        return len(parts) == 4 and parts[0] == "3" and parts[1] in {"tv", "movie"} and parts[3] == "images"

    def _discover(self, parsed):
        query = parse_qs(parsed.query)
        media = parsed.path.rsplit("/", 1)[-1]
        self.seen_queries.append((media, query))
        selector = next((key for key in ("with_networks", "with_watch_providers", "with_companies") if key in query), None)
        if selector and self.fail_on_selector == (selector, query[selector][0]):
            self.send_response(503)
            self.end_headers()
            return
        date_key = "first_air_date" if media == "tv" else "release_date"
        base = 1_000_000 if media == "tv" else 2_000_000
        rows = []
        for index in range(self.max_rows):
            title_id = base + int(query.get(selector, ["0"])[0]) * 100 + index
            rows.append(
                {
                    "id": title_id,
                    "poster_path": f"/discover-{media}-{int(query.get(selector, ['0'])[0])}-{index}.jpg",
                    "popularity": 1000 - index,
                    date_key: (date.today() + timedelta(days=1)).isoformat()
                    if index == 0
                    else (date.today() - timedelta(days=index)).isoformat(),
                }
            )
        self._send_json({"results": rows, "total_pages": 3})

    def _images(self, parsed):
        if self.fail_images:
            self.send_response(503)
            self.end_headers()
            return
        query = parse_qs(parsed.query)
        parts = [part for part in parsed.path.split("/") if part]
        media, title_id = parts[1], int(parts[2])
        self.seen_images_queries.append({"media": [media], "id": [str(title_id)], **query})
        index = title_id % 100
        languages = _poster_languages(index)
        posters = []
        for language in languages:
            tag = language or "null"
            if self.shared_poster_pool is not None:
                file_path = f"/img-pool-{index % self.shared_poster_pool}-{tag}.jpg"
            else:
                file_path = f"/img-{media}-{title_id}-{tag}.jpg"
            posters.append(
                {
                    "file_path": file_path,
                    "iso_639_1": language,
                    "vote_average": 7.0 if language == "tr" else 5.0,
                    "vote_count": 10,
                    "width": 680,
                    "height": 1020,
                }
            )
        self._send_json({"posters": posters})

    def _poster(self, parsed):
        self.seen_image_paths.append(parsed.path)
        if self.corrupt_posters:
            body = b"not an image"
        else:
            body = self.poster_bytes
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


def _poster_languages(index: int) -> list[str | None]:
    """Most titles have English art; three exercise rejection paths.

    Index 0 is filtered as a future release. 2 has only Russian art, 3 only
    untagged art, and 7 offers German plus English.
    """
    return {2: ["ru"], 3: [None], 7: ["de", "en"]}.get(index, ["en"])


class PlatformCoverRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        image = Image.new("RGB", (342, 513), (17, 49, 83))
        draw = ImageDraw.Draw(image)
        for offset in range(0, 513, 3):
            draw.line((0, offset, 342, 513 - offset), fill=(17 + offset % 200, 49, 83), width=1)
        stream = BytesIO()
        image.save(stream, format="JPEG", quality=95)
        _TMDBFixture.poster_bytes = stream.getvalue()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _TMDBFixture)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.server_base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.api_base = f"{cls.server_base}/3"
        cls.image_base = f"{cls.server_base}/t/p/w342"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server_thread.join(timeout=2)
        cls.server.server_close()

    def setUp(self):
        _TMDBFixture.seen_queries = []
        _TMDBFixture.seen_image_paths = []
        _TMDBFixture.seen_images_queries = []
        _TMDBFixture.fail_on_selector = None
        _TMDBFixture.fail_images = False
        _TMDBFixture.forced_status = None
        _TMDBFixture.corrupt_posters = False
        _TMDBFixture.max_rows = 40
        _TMDBFixture.shared_poster_pool = None

    def _refresh(self, output: Path):
        with patch.dict(os.environ, {"TMDB_API_KEY": "test-key"}):
            return refresh_all(
                output_dir=output,
                api_base=self.api_base,
                image_base=self.image_base,
            )

    # -- configuration ------------------------------------------------------

    def test_config_matches_saved_platform_network_and_movie_sources(self):
        config = load_source_config()
        self.assertEqual(set(config["platforms"]), set(EXPECTED_SERIES_IDS))
        for name, expected_ids in EXPECTED_SERIES_IDS.items():
            network_ids = [
                source["id"] for source in config["platforms"][name]["sources"] if source["media_type"] == "tv"
            ]
            self.assertEqual(network_ids, expected_ids, name)
        self.assertEqual(
            config["platforms"]["BBC"]["sources"][-1],
            {"media_type": "movie", "selector": "provider", "id": 38, "watch_region": "GB"},
        )
        self.assertEqual(
            config["platforms"]["FX"]["sources"][-1],
            {"media_type": "movie", "selector": "company", "id": 15990},
        )

    def test_logo_colours_are_the_real_brand_colours(self):
        config = load_source_config()
        for name, expected in EXPECTED_COLOURS.items():
            self.assertEqual(config["platforms"][name]["logo_color"], expected, name)

    def test_config_rejects_unknown_logo_colour_and_bad_profiles(self):
        original = json.loads((BASE_DIR / "sources.json").read_text(encoding="utf-8"))
        cases = []
        bad = json.loads(json.dumps(original))
        bad["platforms"]["BBC"]["logo_color"] = "white"
        cases.append(bad)
        bad = json.loads(json.dumps(original))
        bad["profiles"]["shared"]["poster_languages"] = ["en", "tr"]
        cases.append(bad)
        bad = json.loads(json.dumps(original))
        bad["profiles"]["shared"]["allow_untagged"] = True
        cases.append(bad)
        bad = json.loads(json.dumps(original))
        bad["profiles"]["shared"]["poster_source"] = "discover"
        cases.append(bad)
        bad = json.loads(json.dumps(original))
        bad["profiles"]["shared"]["subdir"] = "../outside"
        cases.append(bad)
        for candidate in cases:
            with tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "sources.json"
                path.write_text(json.dumps(candidate), encoding="utf-8")
                with self.assertRaises(CoverRefreshError):
                    load_source_config(path)

    # -- source selection ---------------------------------------------------

    def test_refresh_uses_newest_released_english_posters_and_writes_five_covers(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            paths = self._refresh(output)
            self.assertEqual({path.name for path in paths}, PLATFORM_FILES)
            self.assertEqual({path.parent for path in paths}, {output})
            for path in paths:
                with Image.open(path) as image:
                    self.assertEqual(image.size, (1400, 788))
            self.assertTrue(_TMDBFixture.seen_queries)
            self.assertTrue(_TMDBFixture.seen_images_queries)
            for query in _TMDBFixture.seen_images_queries:
                self.assertEqual(query["include_image_language"], ["en"])
            today = date.today().isoformat()
            for media_type, query in _TMDBFixture.seen_queries:
                date_key = "first_air_date.lte" if media_type == "tv" else "primary_release_date.lte"
                sort_key = "first_air_date.desc" if media_type == "tv" else "primary_release_date.desc"
                self.assertEqual(query[date_key], [today])
                self.assertEqual(query["sort_by"], [sort_key])
                self.assertEqual(query["api_key"], ["test-key"])
                self.assertEqual(query["language"], ["en-US"])
                self.assertEqual(query["include_adult"], ["false"])

    def test_refresh_selects_twenty_unique_english_posters_and_skips_rejected_titles(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            self._refresh(output)
        tags = set()
        seen_title_indexes = set()
        for path in _TMDBFixture.seen_image_paths:
            stem, suffix = path.rsplit("-", 1)
            tag = suffix.removesuffix(".jpg")
            tags.add(tag)
            seen_title_indexes.add(int(stem.rsplit("-", 1)[-1]) % 100)
            self.assertEqual(tag, "en", path)
        self.assertEqual(tags, {"en"})
        # Index 2 has only Russian art, 3 only untagged art, 0 is in the future.
        for index in (0, 2, 3):
            self.assertNotIn(index, seen_title_indexes)
        # Exactly five platforms x twenty unique posters.
        self.assertEqual(len(_TMDBFixture.seen_image_paths), 100)
        self.assertEqual(len(set(_TMDBFixture.seen_image_paths)), 100)

    def test_fewer_than_twelve_unique_posters_aborts_and_preserves_previous_covers(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            output.mkdir()
            originals = {}
            for name in PLATFORM_FILES:
                path = output / name
                path.write_bytes(f"previous:{name}".encode())
                originals[name] = path.read_bytes()
            _TMDBFixture.shared_poster_pool = 8
            with self.assertRaises(CoverRefreshError):
                self._refresh(output)
            self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, originals)

    def test_choose_poster_uses_english_and_never_untagged(self):
        posters = [
            {"file_path": "/de.jpg", "iso_639_1": "de", "vote_average": 9},
            {"file_path": "/en.jpg", "iso_639_1": "en", "vote_average": 8},
            {"file_path": "/tr.jpg", "iso_639_1": "tr", "vote_average": 6},
            {"file_path": "/neutral.jpg", "iso_639_1": None, "vote_average": 10},
        ]
        self.assertEqual(_choose_poster(posters, ["en"], False), "/en.jpg")
        self.assertIsNone(_choose_poster([posters[0], posters[2], posters[3]], ["en"], False))

    def test_valid_posters_rejects_future_dates(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        today = date.today().isoformat()
        response = {
            "results": [
                {"id": 1, "poster_path": "/a.jpg", "first_air_date": today},
                {"id": 2, "poster_path": "/b.jpg", "first_air_date": tomorrow},
                {"id": 3, "poster_path": "/c.jpg", "first_air_date": ""},
            ]
        }
        self.assertEqual([item["id"] for item in _valid_posters(response, "tv", date.today())], [1])

    # -- rendered bytes -----------------------------------------------------

    def test_render_cover_uses_distinct_posters_and_rejects_duplicates(self):
        config = load_source_config()
        logo = refresh_covers._logo_path(config["platforms"]["BBC"])
        posters = [FIXTURES / "posters" / "BBC" / f"{index}.jpg" for index in range(12)]
        data = render_cover("BBC", posters, logo, config=config)
        with Image.open(BytesIO(data)) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (1400, 788)))
        with self.assertRaises(CoverRefreshError):
            render_cover("BBC", posters + [posters[0]], logo, config=config)
        with self.assertRaises(CoverRefreshError):
            render_cover("BBC", posters[:11], logo, config=config)

    def test_logo_assets_stay_local(self):
        config = load_source_config()
        for name, platform in config["platforms"].items():
            logo = refresh_covers._resolve_config_asset(platform["logo"], BASE_DIR)
            self.assertEqual(logo.parent, BASE_DIR / "assets", name)
            self.assertTrue(logo.is_file(), name)

    # -- safety and atomicity ----------------------------------------------

    def test_api_failure_leaves_every_existing_cover_unchanged(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            output.mkdir()
            originals = {}
            for name in PLATFORM_FILES:
                path = output / name
                path.write_bytes(f"previous:{name}".encode())
                originals[name] = path.read_bytes()
            _TMDBFixture.fail_on_selector = ("with_networks", "1035")
            with self.assertRaises(CoverRefreshError):
                self._refresh(output)
            self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, originals)

    def test_image_failure_leaves_every_previous_cover_unchanged(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            output.mkdir()
            originals = {}
            for name in PLATFORM_FILES:
                path = output / name
                path.write_bytes(f"previous:{name}".encode())
                originals[name] = path.read_bytes()
            _TMDBFixture.fail_images = True
            with self.assertRaises(CoverRefreshError):
                self._refresh(output)
            self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, originals)

    def test_invalid_poster_download_leaves_previous_covers_unchanged(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            output.mkdir()
            originals = {}
            for name in PLATFORM_FILES:
                path = output / name
                path.write_bytes(f"previous:{name}".encode())
                originals[name] = path.read_bytes()
            _TMDBFixture.corrupt_posters = True
            with self.assertRaises(CoverRefreshError):
                self._refresh(output)
            self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, originals)

    def test_render_failure_leaves_previous_covers_unchanged(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            output.mkdir()
            originals = {}
            for name in PLATFORM_FILES:
                path = output / name
                path.write_bytes(f"previous:{name}".encode())
                originals[name] = path.read_bytes()
            with patch.object(refresh_covers, "render_cover", side_effect=CoverRefreshError("render failed")):
                with self.assertRaises(CoverRefreshError):
                    self._refresh(output)
            self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, originals)

    def test_commit_failure_restores_already_replaced_files(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            root = Path(temporary)
            staged = root / "staged"
            staged.mkdir()
            destination = root / "covers"
            destination.mkdir()
            originals = {}
            for name in PLATFORM_FILES:
                (staged / name).write_bytes(f"new:{name}".encode())
                (destination / name).write_bytes(f"old:{name}".encode())
                originals[name] = (destination / name).read_bytes()

            real_replace = os.replace
            calls = {"count": 0}

            def flaky_replace(source, target):
                calls["count"] += 1
                if calls["count"] == 4:
                    raise OSError("simulated commit failure")
                return real_replace(source, target)

            targets = [{
                "profile": "shared",
                "staged": staged,
                "destination": destination,
                "filenames": sorted(PLATFORM_FILES),
            }]
            with patch.object(refresh_covers.os, "replace", side_effect=flaky_replace):
                with self.assertRaises(CoverRefreshError):
                    _commit_targets(targets, root)
            self.assertEqual({path.name: path.read_bytes() for path in destination.iterdir()}, originals)

    def test_commit_aborts_without_overwriting_a_concurrently_changed_cover(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            root = Path(temporary)
            staged = root / "staged"
            staged.mkdir()
            destination = root / "covers"
            destination.mkdir()
            for name in PLATFORM_FILES:
                (staged / name).write_bytes(f"new:{name}".encode())
                (destination / name).write_bytes(f"old:{name}".encode())
            baseline = {
                destination / name: refresh_covers._stat_signature(destination / name)
                for name in PLATFORM_FILES
            }
            changed = destination / "BBC.jpg"
            changed.write_bytes(b"another worker's newer cover")
            targets = [{
                "profile": "shared",
                "staged": staged,
                "destination": destination,
                "filenames": sorted(PLATFORM_FILES),
            }]
            with self.assertRaises(CoverRefreshError):
                _commit_targets(targets, root, expected=baseline)
            self.assertEqual(changed.read_bytes(), b"another worker's newer cover")
            self.assertEqual((destination / "ITV.jpg").read_bytes(), b"old:ITV.jpg")

    def test_output_path_that_is_a_file_fails_without_partial_writes(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            output.write_bytes(b"not a directory")
            with self.assertRaises(CoverRefreshError):
                self._refresh(output)
            self.assertEqual(output.read_bytes(), b"not a directory")

    def test_symlinked_cover_file_is_refused_before_any_request(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            root = Path(temporary)
            output = root / "covers"
            output.mkdir()
            target = root / "outside.jpg"
            target.write_bytes(b"outside")
            for name in PLATFORM_FILES:
                (output / name).symlink_to(target)
            with self.assertRaises(CoverRefreshError):
                self._refresh(output)
            self.assertFalse(_TMDBFixture.seen_queries)
            for name in PLATFORM_FILES:
                self.assertTrue((output / name).is_symlink())

    def test_errors_never_include_the_api_key(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            output = Path(temporary) / "covers"
            _TMDBFixture.forced_status = 500
            with self.assertRaises(CoverRefreshError) as caught:
                self._refresh(output)
        self.assertNotIn("test-key", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
