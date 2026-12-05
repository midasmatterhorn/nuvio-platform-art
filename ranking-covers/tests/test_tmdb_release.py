"""TMDB release verification transport and selection tests.

The TMDB client is exercised against a loopback HTTP server that requires an
API key. The key is deliberately fake and must never appear in an error, a
report, or a rendered file.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import ranking_covers as rc  # noqa: E402
import refresh  # noqa: E402
import validate_covers  # noqa: E402

API_KEY = "FAKE_TMDB_KEY_1234567890"
TODAY = date(2026, 12, 5)


class LoopbackTMDB:
    """A tiny TMDB-shaped server: /3/find/{imdb} and /3/movie/{id}."""

    MOVIES = {
        "tt-release0001": {
            "id": 101,
            "status": "Released",
            "release_date": "2026-06-01",
        },
        "tt-future0002": {
            "id": 102,
            "status": "Released",
            "release_date": "2027-01-15",
        },
        "tt-post0003": {
            "id": 103,
            "status": "Post Production",
            "release_date": "2026-11-01",
        },
        "tt-nodate0004": {
            "id": 104,
            "status": "Released",
            "release_date": "",
        },
    }

    def __init__(self, api_key: str = API_KEY):
        self.api_key = api_key
        self.requests: list[str] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                from urllib.parse import parse_qs, urlsplit

                split = urlsplit(self.path)
                owner.requests.append(split.path)
                query = parse_qs(split.query)
                if query.get("api_key", [""])[0] != owner.api_key:
                    self.send_error(401)
                    return
                parts = split.path.strip("/").split("/")
                payload = None
                if len(parts) == 3 and parts[0] == "3" and parts[1] == "find":
                    identifier = parts[2]
                    if identifier in owner.MOVIES:
                        movie = dict(owner.MOVIES[identifier])
                        payload = {
                            "movie_results": [movie],
                            "tv_results": [],
                            "person_results": [],
                        }
                    elif identifier == "tt-tv000005":
                        payload = {
                            "movie_results": [],
                            "tv_results": [{"id": 505, "name": "A Series"}],
                            "person_results": [],
                        }
                elif (
                    len(parts) == 3
                    and parts[0] == "3"
                    and parts[1] == "movie"
                    and parts[2].isdigit()
                ):
                    for movie in owner.MOVIES.values():
                        if movie["id"] == int(parts[2]):
                            payload = dict(movie)
                            break
                if payload is None:
                    self.send_error(404)
                    return
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/3"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TMDBClientTests(unittest.TestCase):
    def setUp(self):
        self.addon = LoopbackTMDB()

    def tearDown(self):
        self.addon.close()

    def test_resolves_a_released_movie_with_exact_date(self):
        resolver = rc.TMDBResolver(API_KEY, api_base=self.addon.base)
        movie = resolver.resolve("tt-release0001")
        self.assertIsNotNone(movie)
        self.assertEqual(movie.media_type, "movie")
        self.assertEqual(movie.tmdb_id, 101)
        self.assertEqual(movie.release_date, date(2026, 6, 1))
        self.assertTrue(movie.released)
        self.assertEqual(resolver.lookups, 1)
        self.assertNotIn(API_KEY, repr(resolver))
        self.assertEqual(len(self.addon.requests), 2)

    def test_tv_only_match_is_not_a_movie(self):
        resolver = rc.TMDBResolver(API_KEY, api_base=self.addon.base)
        self.assertIsNone(resolver.resolve("tt-tv000005"))

    def test_bad_key_is_redacted(self):
        resolver = rc.TMDBResolver("WRONG_KEY", api_base=self.addon.base)
        self.assertIsNone(resolver.resolve("tt-release0001"))
        self.assertEqual(resolver.errors, 1)
        with self.assertRaises(rc.RefreshError) as caught:
            resolver._get("find/tt-release0001", {"external_source": "imdb_id"})
        message = str(caught.exception)
        self.assertNotIn("WRONG_KEY", message)
        self.assertNotIn("127.0.0.1", message)
        self.assertNotIn("api_key", message)

    def test_missing_env_key_fails_without_a_value(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TMDB_API_KEY", None)
            with self.assertRaises(rc.RefreshError) as caught:
                rc.TMDBResolver.from_env()
        self.assertNotIn(API_KEY, str(caught.exception))

    def test_status_must_be_released(self):
        resolver = rc.TMDBResolver(API_KEY, api_base=self.addon.base)
        movie = resolver.resolve("tt-post0003")
        self.assertIsNotNone(movie)
        self.assertFalse(movie.released)
        self.assertIsNone(resolver.resolve("tt-nodate0004").release_date)


class TMDBSelectionTests(unittest.TestCase):
    def setUp(self):
        self.addon = LoopbackTMDB()

    def tearDown(self):
        self.addon.close()

    def test_selection_uses_resolved_dates_and_excludes_unreleased(self):
        resolver = rc.TMDBResolver(API_KEY, api_base=self.addon.base)
        metas = [
            {"id": "tt-release0001", "type": "movie", "name": "Released", "poster": "https://i/a.jpg", "releaseInfo": "2026"},
            {"id": "tt-future0002", "type": "movie", "name": "Future", "poster": "https://i/b.jpg", "releaseInfo": "2026"},
            {"id": "tt-post0003", "type": "movie", "name": "Post", "poster": "https://i/c.jpg", "releaseInfo": "2026"},
            {"id": "tt-nodate0004", "type": "movie", "name": "No date", "poster": "https://i/d.jpg", "releaseInfo": "2026"},
            {"id": "tt-old000006", "type": "movie", "name": "Old", "poster": "https://i/e.jpg", "releaseInfo": "2024"},
        ]
        stats = {}
        selected = rc.select_latest_releases(
            metas, today=TODAY, count=2, resolver=resolver, stats=stats
        )
        self.assertEqual([item.name for item in selected], ["Released", "Old"])
        self.assertEqual(selected[0].release_date, date(2026, 6, 1))
        self.assertEqual(selected[0].date_source, "tmdb")
        self.assertEqual(stats["resolved_tmdb"], 1)
        self.assertEqual(stats["excluded_not_released"], 1)
        self.assertEqual(stats["excluded_future"], 1)
        self.assertEqual(stats["excluded_unresolved_same_year"], 1)


class RefreshWithTMDBTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.reports = self.root / "reports"
        self.addon = LoopbackTMDB()
        catalog_dir = self.repo / "verified-catalogs" / "catalog" / "movie"
        catalog_dir.mkdir(parents=True)
        self.catalog = catalog_dir / "rt-top-250.json"
        rows = [
            {
                "id": "tt-release0001",
                "type": "movie",
                "name": "Released 2026",
                "poster": "https://img.example/a.jpg",
                "releaseInfo": "2026",
            }
        ]
        for index in range(14):
            rows.append(
                {
                    "id": f"tt-old{index:07d}",
                    "type": "movie",
                    "name": f"Old {index}",
                    "poster": f"https://img.example/old-{index}.jpg",
                    "releaseInfo": str(2025 - index % 3),
                }
            )
        self.catalog.write_text(json.dumps({"metas": rows}), encoding="utf-8")
        (self.repo / "new-popular").mkdir(parents=True)

    def tearDown(self):
        self.addon.close()
        self.temp.cleanup()

    def test_end_to_end_report_uses_tmdb_and_never_leaks_the_key(self):
        live = json.loads(self.catalog.read_text(encoding="utf-8"))["metas"]
        metacritic = [
            {
                "id": f"tt-mc{index:07d}",
                "type": "movie",
                "name": f"MC {index}",
                "poster": f"https://img.example/mc-{index}.jpg",
                "released": f"{2025 - index % 3}-01-01T00:00:00.000Z",
            }
            for index in range(14)
        ]

        def loader(_repo, _folder, binding, **_kwargs):
            metas = live if binding["cover"] == "rotten-tomatoes" else metacritic
            return metas, {
                "kind": binding["kind"],
                "catalog_id": binding["catalog_id"],
                "catalog_name": "fixture",
            }

        env = {
            "TMDB_API_KEY": API_KEY,
            "TMDB_API_BASE": self.addon.base,
            "NUVIO_STREMLIST_MANIFEST_URL": "",
        }
        image = Image.new("RGB", (500, 750), (40, 80, 120))
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
            rc, "load_folder_catalog", side_effect=loader
        ), mock.patch.object(refresh, "_download", return_value=image):
            code = refresh.main(
                [
                    "--repo-root",
                    str(self.repo),
                    "refresh",
                    "--today",
                    "2026-12-05",
                    "--report-dir",
                    str(self.reports),
                ]
            )
        self.assertEqual(code, 0)
        report_text = (self.reports / "selection.json").read_text()
        self.assertNotIn(API_KEY, report_text)
        self.assertNotIn("api_key", report_text)
        report = json.loads(report_text)
        self.assertTrue(report["tmdb_metadata"]["available"])
        self.assertGreater(report["tmdb_metadata"]["lookups"], 0)
        rt = report["covers"]["rotten-tomatoes"]
        self.assertEqual(rt["posters"][0]["release"], "2026-06-01")
        self.assertEqual(rt["posters"][0]["release_source"], "tmdb")
        self.assertEqual(rt["selection_stats"]["resolved_tmdb"], 1)
        self.assertTrue(rt["posters"][0]["verified_release"])
        self.assertEqual(
            len(validate_covers.validate(self.repo, self.reports)), 2
        )
        self.assertIsNone(re.search(r"sl_[A-Za-z0-9]{6,}", report_text))


if __name__ == "__main__":
    unittest.main()
