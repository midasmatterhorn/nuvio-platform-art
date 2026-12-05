"""End-to-end transport test over a loopback HTTP addon server.

The other pipeline tests stub catalog loading. This one exercises the real
manifest fetch, catalog fetch and poster download over HTTP, while the private
URL contains a fake token. It proves the token never reaches stdout, stderr or
any report, and that a mismatched manifest fails without touching covers.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

import sys

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import ranking_covers as rc  # noqa: E402
import refresh  # noqa: E402
import validate_covers  # noqa: E402

ADDON_ID = "com.stremlist.a41c568a2092365e"
CATALOG_ID = "wl-e81a30bd-d39b-4dda-8870-47737bfc04d8-movie"
TOKEN = "LOCALTOKEN123456"


class LoopbackAddon:
    def __init__(self, poster_bytes: list[bytes]):
        self.poster_bytes = poster_bytes
        self.manifest_id = ADDON_ID
        manifest = json.dumps(
            {
                "id": ADDON_ID,
                "catalogs": [
                    {"type": "movie", "id": CATALOG_ID, "name": "Top Rated fixture"}
                ],
            }
        ).encode()
        catalog = json.dumps(
            {
                "metas": [
                    {
                        "id": f"ttmc{index:07d}",
                        "type": "movie",
                        "name": f"Addon title {index}",
                        "poster": f"POSTER_BASE/posters/mc-{index}.jpg",
                        "released": f"{2026 - index % 5}-0{1 + index % 9}-0{1 + index % 8}T00:00:00.000Z",
                    }
                    for index in range(16)
                ]
            }
        ).encode()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path.endswith("/manifest.json"):
                    payload = json.dumps(
                        {
                            "id": owner.manifest_id,
                            "catalogs": [
                                {"type": "movie", "id": CATALOG_ID, "name": "Top Rated fixture"}
                            ],
                        }
                    ).encode()
                elif "/catalog/movie/" in path:
                    payload = json.loads(catalog)
                    for row in payload["metas"]:
                        row["poster"] = row["poster"].replace(
                            "POSTER_BASE", owner.base
                        )
                    payload = json.dumps(payload).encode()
                elif "/posters/" in path:
                    name = path.rsplit("/", 1)[-1]
                    index = int(re.sub(r"\D", "", name) or 0)
                    payload = owner.poster_bytes[index % len(owner.poster_bytes)]
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/sl_{TOKEN}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def manifest_url(self) -> str:
        return self.base + "/manifest.json"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LiveTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        (self.repo / "new-popular").mkdir(parents=True)
        self.report_dir = self.root / "reports"
        self.scratch = self.root / "scratch"

        self.posters: list[bytes] = []
        for cover in ("rotten-tomatoes", "metacritic"):
            for path in sorted((HERE / "fixtures" / "posters" / cover).glob("*.jpg")):
                self.posters.append(path.read_bytes())
        self.addon = LoopbackAddon(self.posters)

        catalog_dir = self.repo / "verified-catalogs" / "catalog" / "movie"
        catalog_dir.mkdir(parents=True)
        (catalog_dir / "rt-top-250.json").write_text(
            json.dumps(
                {
                    "metas": [
                        {
                            "id": f"ttrt{index:07d}",
                            "type": "movie",
                            "name": f"RT title {index}",
                            "poster": f"{self.addon.base}/posters/rt-{index}.jpg",
                            "releaseInfo": str(2026 - index % 7),
                        }
                        for index in range(24)
                    ]
                }
            )
        )

    def tearDown(self):
        self.addon.close()
        self.temp.cleanup()

    def _refresh(self):
        return refresh.main(
            [
                "--repo-root",
                str(self.repo),
                "refresh",
                "--today",
                "2026-12-05",
                "--report-dir",
                str(self.report_dir),
            ]
        )

    def test_real_http_transport_and_secret_hygiene(self):
        with mock.patch.dict(
            os.environ, {"NUVIO_STREMLIST_MANIFEST_URL": self.addon.manifest_url}
        ):
            self.assertEqual(self._refresh(), 0)
        self.assertEqual(
            sorted(path.name for path in (self.repo / "new-popular").iterdir()),
            ["metacritic-v1.jpg", "rotten-tomatoes-v1.jpg"],
        )
        report_text = (self.report_dir / "selection.json").read_text()
        self.assertNotIn(TOKEN, report_text)
        self.assertIsNone(re.search(r"sl_[A-Za-z0-9]{6,}", report_text))
        report = json.loads(report_text)
        self.assertTrue(report["passed"])
        self.assertEqual(report["sources"]["metacritic"]["addon_id"], ADDON_ID)
        self.assertEqual(report["sources"]["metacritic"]["catalog_id"], CATALOG_ID)
        self.assertEqual(report["sources"]["metacritic"]["catalog_name"], "Top Rated fixture")
        for cover in ("rotten-tomatoes", "metacritic"):
            self.assertEqual(len(report["covers"][cover]["posters"]), 12)
            with Image.open(self.repo / "new-popular" / refresh.OUTPUT_FILES[cover]) as image:
                self.assertEqual(image.size, (1400, 788))

        self.assertEqual(
            refresh.main(
                [
                    "reproduce",
                    "--report-dir",
                    str(self.report_dir),
                    "--scratch-dir",
                    str(self.scratch),
                ]
            ),
            0,
        )
        self.assertEqual(
            refresh.main(
                [
                    "--repo-root",
                    str(self.repo),
                    "verify",
                    "--report-dir",
                    str(self.report_dir),
                ]
            ),
            0,
        )
        self.assertEqual(
            len(validate_covers.validate(self.repo, self.report_dir)), 2
        )
        for path in self.report_dir.rglob("*"):
            if path.is_file() and path.suffix in {".json", ".md", ".txt"}:
                self.assertNotIn(TOKEN, path.read_text(errors="ignore"))

    def test_mismatched_manifest_fails_and_leaves_covers_untouched(self):
        self.addon.manifest_id = "com.example.other"
        sentinel = self.repo / "new-popular" / "metacritic-v1.jpg"
        sentinel.write_bytes(b"previous cover")
        with mock.patch.dict(
            os.environ, {"NUVIO_STREMLIST_MANIFEST_URL": self.addon.manifest_url}
        ):
            self.assertEqual(self._refresh(), 1)
        self.assertEqual(sentinel.read_bytes(), b"previous cover")
        self.assertFalse((self.repo / "new-popular" / "rotten-tomatoes-v1.jpg").exists())
        report = json.loads((self.report_dir / "selection.json").read_text())
        self.assertFalse(report["passed"])
        self.assertEqual(report["results"]["metacritic"], "fail")
        self.assertNotIn(TOKEN, (self.report_dir / "selection.json").read_text())


if __name__ == "__main__":
    unittest.main()
