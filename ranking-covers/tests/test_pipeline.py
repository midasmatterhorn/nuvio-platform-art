"""End-to-end tests for reproduction, refresh, validation and verification.

Every test runs against a temporary repository shaped like the public artwork
repository (``verified-catalogs/`` + ``new-popular/``). No sibling project and no
network is used: catalog loading and poster downloads are stubbed where needed,
and the real repository's live catalog path rules are exercised directly.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from PIL import Image

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import ranking_covers as rc  # noqa: E402
import refresh  # noqa: E402


def fake_posters() -> list[Image.Image]:
    return [
        Image.new("RGB", (500, 750), ((30 + index * 9) % 256, 80, 170))
        for index in range(12)
    ]


def fake_catalog(cover: str, count: int = 14) -> list[dict]:
    rows = []
    for index in range(count):
        year = 2026 - (index % 5)
        rows.append(
            {
                "id": f"{cover}-{index}",
                "type": "movie",
                "name": f"{cover} title {index}",
                "poster": f"https://img.example/{cover}/{index}.jpg",
                "released": f"{year}-0{1 + index % 9}-0{1 + index % 8}T00:00:00.000Z",
            }
        )
    return rows


def live_rt_metas(repo: Path) -> list[dict]:
    path = Path(repo) / "verified-catalogs" / "catalog" / "movie" / "rt-top-250.json"
    return json.loads(path.read_text(encoding="utf-8"))["metas"]


def make_repo(root: Path, rt_metas: list[dict] | None = None) -> Path:
    root = Path(root)
    catalog_dir = root / "verified-catalogs" / "catalog" / "movie"
    catalog_dir.mkdir(parents=True, exist_ok=True)
    if rt_metas is None:
        rt_metas = [
            {
                "id": f"tt{index:07d}",
                "type": "movie",
                "name": f"Live title {index}",
                "poster": f"https://img.example/live/{index}.jpg",
                "releaseInfo": str(2026 - index % 17),
            }
            for index in range(120)
        ]
    (catalog_dir / "rt-top-250.json").write_text(
        json.dumps({"metas": rt_metas}, ensure_ascii=False), encoding="utf-8"
    )
    (root / "new-popular").mkdir(parents=True, exist_ok=True)
    return root


def copy_package(destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(HERE, destination, ignore=shutil.ignore_patterns("__pycache__"))


class ReproductionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.reports = self.root / "reports"
        self.scratch = self.root / "scratch"

    def tearDown(self):
        self.temp.cleanup()

    def test_reproduction_passes_and_never_touches_the_shipped_covers(self):
        originals = {cover: HERE / path for cover, path in refresh.SHIPPED.items()}
        before = {cover: hashlib.sha256(path.read_bytes()).hexdigest() for cover, path in originals.items()}
        code = refresh.main(
            [
                "reproduce",
                "--report-dir",
                str(self.reports),
                "--scratch-dir",
                str(self.scratch),
            ]
        )
        self.assertEqual(code, 0)
        report = json.loads((self.reports / "reproduction.json").read_text())
        self.assertTrue(report["passed"])
        self.assertEqual(report["text_mode"], "auto")
        self.assertEqual(report["covers"]["metacritic"]["metrics"]["changed_pixels"], 0)
        self.assertEqual(
            report["covers"]["rotten-tomatoes"]["metrics"]["diff_pixels_outside_tiles"], 0
        )
        after = {cover: hashlib.sha256(path.read_bytes()).hexdigest() for cover, path in originals.items()}
        self.assertEqual(before, after)

    def test_fixture_inputs_are_complete_and_hashed(self):
        fixture = json.loads((HERE / "fixtures" / "inputs.json").read_text())
        for cover in ("rotten-tomatoes", "metacritic"):
            rows = fixture["covers"][cover]["posters"]
            self.assertEqual(len(rows), 12)
            for row in rows:
                path = HERE / row["file"]
                self.assertTrue(path.is_file())
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row["sha256"])


class RefreshPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = make_repo(self.root / "repo")
        self.reports = self.root / "reports"

    def tearDown(self):
        self.temp.cleanup()

    def _patches(self, catalogs=None, download=None):
        catalogs = catalogs or {
            "rotten-tomatoes": live_rt_metas(self.repo),
            "metacritic": fake_catalog("metacritic"),
        }

        def loader(_repo, _folder, binding, **_kwargs):
            cover = binding["cover"]
            return catalogs[cover], {
                "kind": binding["kind"],
                "catalog_id": binding["catalog_id"],
                "catalog_name": "fixture",
            }

        return (
            mock.patch.object(rc, "load_folder_catalog", side_effect=loader),
            mock.patch.object(
                refresh, "_download", side_effect=download or (lambda url: fake_posters()[0])
            ),
        )

    def _run(self, *extra):
        return refresh.main(
            [
                "--repo-root",
                str(self.repo),
                "refresh",
                "--today",
                "2026-12-05",
                "--report-dir",
                str(self.reports),
                *extra,
            ]
        )

    def test_refresh_writes_one_english_set_at_the_published_paths(self):
        catalog_patch, download_patch = self._patches()
        with catalog_patch, download_patch:
            code = self._run()
        self.assertEqual(code, 0)
        covers = self.repo / "new-popular"
        self.assertEqual(
            sorted(path.name for path in covers.iterdir()),
            ["metacritic-v1.jpg", "rotten-tomatoes-v1.jpg"],
        )
        report = json.loads((self.reports / "selection.json").read_text())
        self.assertTrue(report["passed"])
        self.assertEqual(report["language"], "en")
        self.assertEqual(sorted(report["profiles"]), ["1", "2"])
        self.assertEqual(
            report["sources"]["rotten-tomatoes"]["kind"], "repo_verified_catalog"
        )
        self.assertEqual(
            report["sources"]["rotten-tomatoes"]["path"],
            "verified-catalogs/catalog/movie/rt-top-250.json",
        )
        for cover, filename in refresh.OUTPUT_FILES.items():
            self.assertEqual(report["results"][cover], "ok")
            self.assertEqual(
                report["covers"][cover]["output"], f"new-popular/{filename}"
            )
            with Image.open(covers / filename) as rendered:
                self.assertEqual(rendered.size, (1400, 788))

    def test_refresh_does_not_write_secret_urls(self):
        catalog_patch, download_patch = self._patches()
        with catalog_patch, download_patch:
            self._run()
        report = (self.reports / "selection.json").read_text()
        self.assertNotIn("api.stremlist.com", report)
        self.assertIsNone(re.search(r"sl_[A-Za-z0-9]{6,}", report))

    def test_failure_is_all_or_nothing(self):
        covers = self.repo / "new-popular"
        sentinel = covers / "rotten-tomatoes-v1.jpg"
        sentinel.write_bytes(b"previous cover")

        def failing_download(url):
            if "metacritic" in url:
                raise rc.RefreshError("poster download failed")
            return fake_posters()[0]

        catalog_patch, download_patch = self._patches(download=failing_download)
        with catalog_patch, download_patch:
            code = self._run()
        self.assertEqual(code, 1)
        self.assertEqual(sentinel.read_bytes(), b"previous cover")
        self.assertFalse((covers / "metacritic-v1.jpg").exists())
        report = json.loads((self.reports / "selection.json").read_text())
        self.assertFalse(report["passed"])
        self.assertEqual(report["results"]["rotten-tomatoes"], "ready")

    def test_output_outside_new_popular_is_refused(self):
        catalog_patch, download_patch = self._patches()
        outside = self.root / "elsewhere"
        with catalog_patch, download_patch:
            code = self._run("--output-dir", str(outside))
        self.assertEqual(code, 2)
        self.assertFalse(outside.exists())

    def test_reports_inside_the_publish_dir_are_refused(self):
        catalog_patch, download_patch = self._patches()
        with catalog_patch, download_patch:
            code = refresh.main(
                [
                    "--repo-root",
                    str(self.repo),
                    "refresh",
                    "--today",
                    "2026-12-05",
                    "--report-dir",
                    str(self.repo / "new-popular" / "reports"),
                ]
            )
        self.assertEqual(code, 2)
        self.assertFalse((self.repo / "new-popular" / "reports").exists())

    def test_selection_keeps_the_newest_candidates(self):
        catalog_patch, download_patch = self._patches()
        with catalog_patch, download_patch:
            self._run()
        report = json.loads((self.reports / "selection.json").read_text())
        selected = report["covers"]["rotten-tomatoes"]["posters"]
        self.assertEqual(len(selected), 12)
        dates = [row["release"] for row in selected]
        self.assertEqual(dates, sorted(dates, reverse=True))


class LiveSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = make_repo(self.root / "repo")
        self.reports = self.root / "reports"

    def tearDown(self):
        self.temp.cleanup()

    def test_selection_uses_the_live_catalog_file(self):
        live = json.loads(
            (self.repo / "verified-catalogs" / "catalog" / "movie" / "rt-top-250.json").read_text()
        )["metas"]
        selected = rc.select_latest_releases(live, today=date(2026, 12, 5))
        self.assertEqual(len(selected), 12)
        years = [item.release_year for item in selected]
        self.assertEqual(years, sorted(years, reverse=True))

    def test_check_sources_passes_against_the_live_catalog(self):
        code = refresh.main(
            [
                "--repo-root",
                str(self.repo),
                "check-sources",
                "--report-dir",
                str(self.reports),
            ]
        )
        self.assertEqual(code, 0)
        report = json.loads((self.reports / "source-check.json").read_text())
        self.assertTrue(report["passed"])
        self.assertTrue(report["checks"]["live_rt_catalog_has_twelve"]["passed"])

    def test_check_sources_rejects_a_mismatched_folder_map(self):
        external = self.root / "external-map.json"
        folders = json.loads((HERE / refresh.SOURCE_MAP).read_text())
        folders[0]["labels"]["1"] = "Some other label"
        external.write_text(json.dumps(folders))
        code = refresh.main(
            [
                "--repo-root",
                str(self.repo),
                "check-sources",
                "--external-source-map",
                str(external),
                "--report-dir",
                str(self.reports),
            ]
        )
        self.assertEqual(code, 1)
        report = json.loads((self.reports / "source-check.json").read_text())
        self.assertFalse(report["passed"])

    def test_sync_source_map_rejects_a_secret_bearing_map(self):
        original_map = (HERE / refresh.SOURCE_MAP).read_bytes()
        with tempfile.TemporaryDirectory() as temp:
            source_map = Path(temp) / "source-map.json"
            entries = json.loads(original_map)
            token = "SECRETTOKEN"
            entries[0]["leak"] = f"https://api.example/sl_{token}/addon-endpoint"
            source_map.write_text(json.dumps(entries))
            code = refresh.main(
                [
                    "--repo-root",
                    str(self.repo),
                    "sync-source-map",
                    "--external-source-map",
                    str(source_map),
                ]
            )
        self.assertEqual(code, 2)
        self.assertEqual((HERE / refresh.SOURCE_MAP).read_bytes(), original_map)


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = make_repo(self.root / "repo")
        self.reports = self.root / "reports"
        self.scratch = self.root / "scratch"

    def tearDown(self):
        self.temp.cleanup()

    def _refresh_and_reproduce(self):
        def loader(_repo, _folder, binding, **_kwargs):
            if binding["cover"] == "rotten-tomatoes":
                return live_rt_metas(self.repo), {
                    "kind": binding["kind"],
                    "catalog_id": binding["catalog_id"],
                    "catalog_name": "fixture",
                }
            return fake_catalog(binding["cover"]), {
                "kind": binding["kind"],
                "catalog_id": binding["catalog_id"],
                "catalog_name": "fixture",
            }

        with mock.patch.object(rc, "load_folder_catalog", side_effect=loader), mock.patch.object(
            refresh, "_download", return_value=fake_posters()[0]
        ):
            self.assertEqual(
                refresh.main(
                    [
                        "--repo-root",
                        str(self.repo),
                        "refresh",
                        "--today",
                        "2026-12-05",
                        "--report-dir",
                        str(self.reports),
                    ]
                ),
                0,
            )
        self.assertEqual(
            refresh.main(
                [
                    "reproduce",
                    "--report-dir",
                    str(self.reports),
                    "--scratch-dir",
                    str(self.scratch),
                ]
            ),
            0,
        )

    def _verify(self):
        return refresh.main(
            [
                "--repo-root",
                str(self.repo),
                "verify",
                "--report-dir",
                str(self.reports),
            ]
        )

    def test_verify_passes_for_a_fresh_set(self):
        self._refresh_and_reproduce()
        self.assertEqual(self._verify(), 0)
        report = json.loads((self.reports / "verification.json").read_text())
        self.assertTrue(report["passed"])
        self.assertTrue(report["checks"]["rt_catalog_matches_live_file"]["passed"])
        self.assertIn("secret_scan", report["checks"])

    def test_verify_rejects_a_tampered_cover(self):
        self._refresh_and_reproduce()
        cover = self.repo / "new-popular" / "metacritic-v1.jpg"
        cover.write_bytes(cover.read_bytes() + b"tamper")
        self.assertEqual(self._verify(), 1)
        report = json.loads((self.reports / "verification.json").read_text())
        self.assertIn("metacritic_sha256_matches", report["errors"])

    def test_verify_rejects_covers_from_a_stale_catalog(self):
        self._refresh_and_reproduce()
        catalog = self.repo / "verified-catalogs" / "catalog" / "movie" / "rt-top-250.json"
        payload = json.loads(catalog.read_text())
        payload["metas"].append(
            {
                "id": "tt9999999",
                "type": "movie",
                "name": "Brand new",
                "poster": "https://img.example/live/new.jpg",
                "releaseInfo": "2027",
            }
        )
        catalog.write_text(json.dumps(payload))
        self.assertEqual(self._verify(), 1)
        report = json.loads((self.reports / "verification.json").read_text())
        self.assertIn("rt_catalog_matches_live_file", report["errors"])

    def test_validator_rejects_stale_covers_before_publish(self):
        import validate_covers

        self._refresh_and_reproduce()
        self.assertEqual(
            len(validate_covers.validate(self.repo, self.reports)), 2
        )
        catalog = self.repo / "verified-catalogs" / "catalog" / "movie" / "rt-top-250.json"
        catalog.write_text(catalog.read_text() + " ")
        with self.assertRaises(validate_covers.ValidationError):
            validate_covers.validate(self.repo, self.reports)


class StandaloneCopyTests(unittest.TestCase):
    """Prove the package runs from a clean checkout with no sibling projects."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = make_repo(self.root / "repo")
        copy_package(self.repo / "ranking-covers")

    def tearDown(self):
        self.temp.cleanup()

    def test_clean_copy_reproduces_and_checks_sources(self):
        env = dict(os.environ)
        env.pop("NUVIO_STREMLIST_MANIFEST_URL", None)
        reports = self.root / "reports"
        result = subprocess.run(
            [
                sys.executable,
                "ranking-covers/refresh.py",
                "reproduce",
                "--report-dir",
                str(reports),
                "--scratch-dir",
                str(self.root / "scratch"),
            ],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        check = subprocess.run(
            [
                sys.executable,
                "ranking-covers/refresh.py",
                "--repo-root",
                str(self.repo),
                "check-sources",
                "--report-dir",
                str(reports),
            ],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_missing_addon_secret_fails_safely_without_touching_outputs(self):
        catalog = self.repo / "verified-catalogs" / "catalog" / "movie" / "rt-top-250.json"
        catalog.write_text(
            json.dumps(
                {
                    "metas": [
                        {
                            "id": f"x{index}",
                            "name": f"Offline {index}",
                            "poster": "http://127.0.0.1:1/offline.jpg",
                            "releaseInfo": "2020",
                        }
                        for index in range(12)
                    ]
                }
            )
        )
        covers = self.repo / "new-popular"
        sentinel = covers / "rotten-tomatoes-v1.jpg"
        sentinel.write_bytes(b"previous cover")
        env = dict(os.environ)
        env.pop("NUVIO_STREMLIST_MANIFEST_URL", None)
        reports = self.root / "reports"
        result = subprocess.run(
            [
                sys.executable,
                "ranking-covers/refresh.py",
                "--repo-root",
                str(self.repo),
                "refresh",
                "--today",
                "2026-12-05",
                "--report-dir",
                str(reports),
            ],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(sentinel.read_bytes(), b"previous cover")
        self.assertFalse((covers / "metacritic-v1.jpg").exists())
        report = json.loads((reports / "selection.json").read_text())
        self.assertFalse(report["passed"])
        self.assertEqual(report["results"]["metacritic"], "fail")
        self.assertIsNone(re.search(r"sl_[A-Za-z0-9]{6,}", result.stdout + result.stderr))


class SecretHygieneTests(unittest.TestCase):
    def test_no_addon_tokens_are_stored_in_the_package(self):
        pattern = re.compile(r"sl_[A-Za-z0-9]{6,}")
        offenders = []
        for path in HERE.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() not in {".py", ".json", ".md", ".txt", ".yml", ".yaml", ".sh"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if pattern.search(text):
                offenders.append(str(path.relative_to(HERE)))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
