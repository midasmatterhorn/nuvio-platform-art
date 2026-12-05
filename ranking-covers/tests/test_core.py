"""Core tests: design contract, renderer geometry, selection, source safety."""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from PIL import Image, ImageChops

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import ranking_covers as rc  # noqa: E402
import refresh  # noqa: E402


def make_posters(count: int = 12) -> list[Image.Image]:
    images = []
    for index in range(count):
        images.append(
            Image.new(
                "RGB",
                (500, 750),
                ((40 + index * 17) % 256, (90 + index * 11) % 256, (150 + index * 7) % 256),
            )
        )
    return images


def meta(
    identifier: str,
    name: str,
    *,
    released: str | None = None,
    release_info: str | None = None,
    poster: str | None = None,
) -> dict:
    payload = {
        "id": identifier,
        "name": name,
        "poster": poster if poster is not None else f"https://img.example/{identifier}.jpg",
    }
    if released is not None:
        payload["released"] = released
    if release_info is not None:
        payload["releaseInfo"] = release_info
    return payload


class DesignContractTests(unittest.TestCase):
    """The portable renderer may not drift from the shipped generator."""

    original = HERE / "fixtures" / "design-contract.txt"

    def normalized(self, text: str) -> str:
        return re.sub(r"\s+", "", text)

    @unittest.skipUnless(original.is_file(), "shipped generator not available")
    def test_generator_literals_match_renderer_contract(self):
        text = self.normalized(self.original.read_text(encoding="utf-8"))
        expected = [
            "W,H=1400,788",
            "ImageOps.fit(imgs[i%len(imgs)],(270,370),method=Image.Resampling.LANCZOS)",
            "rounded_rectangle((0,0,269,369),radius=14,fill=255)",
            ".rotate(13,resample=Image.Resampling.BICUBIC,expand=True)",
            "alpha_composite(tile,(290+(i%4)*300,-110+(i//4)*340-(i%4)*55))",
            "fill=245ifx<200elsemax(50,int(245-(x-200)*.25))",
            "ImageFont.truetype('/System/Library/Fonts/AvenirNext.ttc',70,index=8)",
            "d.ellipse((77,554,101,578),fill=(245,169,0,255))",
            "d.multiline_text((125,520),lines,font=font,fill='white',spacing=0)",
            "quality=93,optimize=True",
        ]
        for literal in expected:
            self.assertIn(self.normalized(literal), text)

    def test_constants_follow_the_contract(self):
        self.assertEqual(rc.CANVAS, (1400, 788))
        self.assertEqual(rc.TILE_SIZE, (270, 370))
        self.assertEqual(rc.TILE_RADIUS, 14)
        self.assertEqual(rc.TILE_ROTATION, 13)
        self.assertEqual(rc.TILE_COUNT, 12)
        self.assertEqual(rc.TITLE_FONT_SIZE, 70)
        self.assertEqual(rc.TITLE_FONT_INDEX, 8)
        self.assertEqual(rc.DOT_FILL, (245, 169, 0, 255))
        self.assertEqual(rc.JPEG_QUALITY, 93)
        self.assertTrue(rc.JPEG_OPTIMIZE)

    def test_tile_grid_positions(self):
        self.assertEqual(rc.tile_position(0), (290, -110))
        self.assertEqual(rc.tile_position(1), (590, -165))
        self.assertEqual(rc.tile_position(3), (1190, -275))
        self.assertEqual(rc.tile_position(4), (290, 230))
        self.assertEqual(rc.tile_position(8), (290, 570))
        self.assertEqual(rc.tile_position(11), (1190, 405))

    def test_scrim_alpha_curve(self):
        self.assertEqual(rc.veil_alpha(0), 245)
        self.assertEqual(rc.veil_alpha(199), 245)
        self.assertEqual(rc.veil_alpha(200), 245)
        self.assertEqual(rc.veil_alpha(201), 244)
        self.assertEqual(rc.veil_alpha(600), 145)
        self.assertEqual(rc.veil_alpha(1000), 50)
        self.assertEqual(rc.veil_alpha(1399), 50)


class RendererTests(unittest.TestCase):
    def test_canvas_size_mode_and_determinism(self):
        first = rc.render_cover(make_posters(), "rotten-tomatoes")
        second = rc.render_cover(make_posters(), "rotten-tomatoes")
        self.assertEqual(first.size, (1400, 788))
        self.assertEqual(first.mode, "RGB")
        self.assertEqual(rc.jpeg_bytes(first), rc.jpeg_bytes(second))

    def test_committed_masks_exist_for_both_covers(self):
        for cover in ("rotten-tomatoes", "metacritic"):
            mask = rc.load_title_mask(cover)
            self.assertEqual(mask.mode, "L")
            self.assertEqual(mask.size, rc.CANVAS)
            self.assertIsNotNone(mask.getbbox(), cover)

    @unittest.skipUnless(Path(rc.TITLE_FONT_PATH).is_file(), "Avenir Next is macOS-only")
    def test_mask_rendering_matches_font_rendering_exactly(self):
        for cover in ("rotten-tomatoes", "metacritic"):
            for seed in (1, 2, 3):
                posters = [
                    Image.new(
                        "RGB",
                        (500, 750),
                        (
                            (seed * 13 + index * 29) % 256,
                            (seed * 7 + index * 41) % 256,
                            (seed * 3 + index * 53) % 256,
                        ),
                    )
                    for index in range(12)
                ]
                masked = rc.render_cover(posters, cover, text_mode="mask")
                fonted = rc.render_cover(posters, cover, text_mode="font")
                self.assertIsNone(
                    ImageChops.difference(masked, fonted).getbbox(),
                    f"{cover} seed {seed}: mask and font rendering differ",
                )

    def test_render_works_without_the_font(self):
        with mock.patch.object(rc, "TITLE_FONT_PATH", "/nonexistent/Avenir Next.ttc"):
            image = rc.render_cover(make_posters(), "metacritic", text_mode="auto")
        self.assertEqual(image.size, rc.CANVAS)
        self.assertEqual(image.mode, "RGB")

    def test_missing_mask_and_font_fails_safely(self):
        with mock.patch.dict(rc.TITLE_MASKS, {"metacritic": Path("/nonexistent/title.png")}):
            with mock.patch.object(rc, "TITLE_FONT_PATH", "/nonexistent/Avenir Next.ttc"):
                with self.assertRaises(rc.RefreshError):
                    rc.render_cover(make_posters(), "metacritic", text_mode="auto")
                with self.assertRaises(rc.RefreshError):
                    rc.render_cover(make_posters(), "metacritic", text_mode="mask")

    def test_requires_twelve_posters(self):
        with self.assertRaises(ValueError):
            rc.render_cover(make_posters(11), "metacritic")
        with self.assertRaises(ValueError):
            rc.render_cover(make_posters(), "unknown-cover")

    def test_orange_dot_is_exact_and_singular(self):
        image = rc.render_cover(make_posters(), "metacritic")
        self.assertEqual(image.getpixel((89, 566)), (245, 169, 0))
        self.assertNotEqual(image.getpixel((70, 566)), (245, 169, 0))
        self.assertNotEqual(image.getpixel((105, 566)), (245, 169, 0))

    def test_left_scrim_is_dark_and_right_side_keeps_posters(self):
        white = [Image.new("RGB", (500, 750), (255, 255, 255)) for _ in range(12)]
        image = rc.render_cover(white, "rotten-tomatoes")
        for point in ((10, 10), (150, 400), (199, 700)):
            self.assertLessEqual(max(image.getpixel(point)), 3, point)
        # Right edge: scrim minimum alpha still leaves the poster visible.
        self.assertGreater(image.getpixel((1390, 700))[0], 150)

    def test_title_text_differs_between_covers(self):
        rt = rc.render_cover(make_posters(), "rotten-tomatoes")
        mc = rc.render_cover(make_posters(), "metacritic")
        diff = ImageChops.difference(rt, mc)
        box = (110, 500, 560, 720)
        changed = sum(diff.crop(box).convert("L").histogram()[1:])
        self.assertGreater(changed, 500)

    def test_each_tile_uses_its_own_poster(self):
        base = rc.render_cover(make_posters(), "metacritic")
        for index in (0, 3, 7, 11):
            posters = make_posters()
            posters[index] = Image.new("RGB", (500, 750), (255, 255, 255))
            variant = rc.render_cover(posters, "metacritic")
            diff = ImageChops.difference(base, variant).convert("L")
            self.assertIsNotNone(diff.getbbox(), index)
            tile = Image.new("L", rc.CANVAS, 0)
            isolated = Image.new("L", rc.TILE_SIZE, 0)
            from PIL import ImageDraw

            ImageDraw.Draw(isolated).rounded_rectangle(
                (0, 0, rc.TILE_SIZE[0] - 1, rc.TILE_SIZE[1] - 1),
                radius=rc.TILE_RADIUS,
                fill=255,
            )
            isolated = isolated.rotate(
                rc.TILE_ROTATION, resample=Image.Resampling.BICUBIC, expand=True
            )
            tile.paste(255, rc.tile_position(index), isolated.point(lambda v: 255 if v else 0))
            outside = ImageChops.multiply(diff, ImageChops.invert(tile))
            self.assertEqual(sum(outside.histogram()[1:]), 0, index)

    def test_save_cover_is_1400x788_jpeg_and_atomic(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "cover.jpg"
            target.write_bytes(b"old")
            rc.save_cover(rc.render_cover(make_posters(), "metacritic"), target)
            with Image.open(target) as saved:
                self.assertEqual(saved.format, "JPEG")
                self.assertEqual(saved.size, (1400, 788))
            leftovers = [p.name for p in Path(temp).iterdir() if p.name != "cover.jpg"]
            self.assertEqual(leftovers, [])


class SelectionTests(unittest.TestCase):
    today = date(2026, 12, 5)

    class FakeResolver:
        def __init__(self, mapping):
            self.mapping = mapping
            self.calls = []

        def resolve(self, imdb_id):
            self.calls.append(imdb_id)
            return self.mapping.get(imdb_id)

    def test_newest_released_first(self):
        metas = [
            meta("a", "Old", released="2001-01-01"),
            meta("b", "Newest", released="2026-11-20"),
            meta("c", "Middle", released="2019-05-05"),
        ]
        selected = rc.select_latest_releases(metas, today=self.today, count=3)
        self.assertEqual([item.name for item in selected], ["Newest", "Middle", "Old"])

    def test_future_release_is_rejected(self):
        metas = [
            meta("a", "Released", released="2026-12-05"),
            meta("b", "Tomorrow", released="2026-12-06"),
            meta("c", "Future", released="2027-01-01"),
        ]
        selected = rc.select_latest_releases(metas, today=self.today, count=1)
        self.assertEqual([item.name for item in selected], ["Released"])

    def test_year_only_rules(self):
        metas = [
            meta("a", "Current year", release_info="2026"),
            meta("b", "Next year", release_info="2027"),
            meta("c", "Older", release_info="2020"),
        ]
        stats = {}
        selected = rc.select_latest_releases(
            metas, today=self.today, count=1, stats=stats
        )
        # A current-year year-only title is not proof of release and is excluded
        # conservatively when no TMDB resolver is supplied.
        self.assertEqual([item.name for item in selected], ["Older"])
        self.assertEqual(selected[0].precision, "year")
        self.assertEqual(stats["excluded_unverified_same_year"], 1)

    def test_current_year_with_tmdb_release_proof_is_kept(self):
        resolver = self.FakeResolver(
            {"a": rc.TMDBMovie(1, "movie", date(2026, 11, 20), True)}
        )
        metas = [
            meta("a", "New", release_info="2026"),
            meta("b", "Old", released="2020-01-01"),
        ]
        metas[1]["type"] = "movie"
        selected = rc.select_latest_releases(
            metas, today=self.today, count=2, resolver=resolver
        )
        self.assertEqual([item.name for item in selected], ["New", "Old"])
        self.assertEqual(selected[0].precision, "day")
        self.assertEqual(selected[0].release_date, date(2026, 11, 20))
        self.assertEqual(selected[0].date_source, "tmdb")
        self.assertEqual(selected[0].tmdb_id, 1)

    def test_current_year_without_release_proof_is_excluded(self):
        cases = {
            "future": rc.TMDBMovie(1, "movie", date(2026, 12, 20), True),
            "not released": rc.TMDBMovie(1, "movie", date(2026, 1, 1), False),
            "no date": rc.TMDBMovie(1, "movie", None, True),
            "not found": None,
        }
        for label, resolution in cases.items():
            with self.subTest(label=label):
                resolver = self.FakeResolver({"a": resolution} if resolution else {})
                metas = [
                    meta("a", "Maybe new", release_info="2026"),
                    meta("b", "Old", released="2020-01-01"),
                ]
                metas[1]["type"] = "movie"
                selected = rc.select_latest_releases(
                    metas, today=self.today, count=1, resolver=resolver
                )
                self.assertEqual([item.name for item in selected], ["Old"])

    def test_tmdb_tv_match_is_rejected(self):
        resolver = self.FakeResolver(
            {"a": rc.TMDBMovie(9, "tv", date(2026, 5, 1), True)}
        )
        metas = [
            meta("a", "A series", release_info="2026"),
            meta("b", "A movie", released="2020-01-01"),
        ]
        metas[1]["type"] = "movie"
        stats = {}
        selected = rc.select_latest_releases(
            metas, today=self.today, count=1, resolver=resolver, stats=stats
        )
        self.assertEqual([item.name for item in selected], ["A movie"])
        self.assertEqual(stats["excluded_non_movie_tmdb"], 1)

    def test_explicit_series_type_is_rejected(self):
        series = meta("a", "Series", released="2026-01-01")
        series["type"] = "series"
        movie = meta("b", "Movie", released="2020-01-01")
        movie["type"] = "movie"
        stats = {}
        selected = rc.select_latest_releases(
            [series, movie], today=self.today, count=1, stats=stats
        )
        self.assertEqual([item.name for item in selected], ["Movie"])
        self.assertEqual(stats["excluded_non_movie_type"], 1)

    def test_title_year_is_never_release_evidence(self):
        stats = {}
        metas = [
            meta("a", "Blade Runner 2049"),
            meta("b", "2001: A Space Odyssey"),
            meta("c", "Older", release_info="2020"),
        ]
        selected = rc.select_latest_releases(
            metas, today=self.today, count=1, stats=stats
        )
        self.assertEqual([item.name for item in selected], ["Older"])
        self.assertEqual(stats["excluded_unknown_date"], 2)

    def test_selected_untyped_entry_is_type_verified_by_tmdb(self):
        resolver = self.FakeResolver(
            {"a": rc.TMDBMovie(7, "tv", None, True)}
        )
        untitled = meta("a", "Untyped series", release_info="2025")
        typed = meta("b", "Typed movie", release_info="2024")
        typed["type"] = "movie"
        stats = {}
        selected = rc.select_latest_releases(
            [untitled, typed], today=self.today, count=1, resolver=resolver, stats=stats
        )
        self.assertEqual([item.name for item in selected], ["Typed movie"])
        self.assertEqual(stats["excluded_unverified_type"], 1)

    def test_past_year_only_entries_are_released(self):
        metas = [meta("a", "Past", release_info="2025")]
        selected = rc.select_latest_releases(metas, today=self.today, count=1)
        self.assertEqual(selected[0].precision, "year")
        self.assertEqual(selected[0].release_year, 2025)

    def test_duplicate_ids_and_posters_are_rejected(self):
        shared = "https://img.example/shared.jpg"
        metas = [
            meta("a", "A", released="2026-01-01", poster=shared),
            meta("a", "A again", released="2025-01-01"),
            meta("b", "B reuses poster", released="2024-01-01", poster=shared),
            meta("c", "C", released="2023-01-01"),
            meta("d", "D", released="2022-01-01"),
        ]
        selected = rc.select_latest_releases(metas, today=self.today, count=3)
        self.assertEqual([item.name for item in selected], ["A", "C", "D"])

    def test_ties_keep_source_order(self):
        metas = [
            meta("a", "First", released="2025-01-01"),
            meta("b", "Second", released="2025-01-01"),
        ]
        selected = rc.select_latest_releases(metas, today=self.today, count=2)
        self.assertEqual([item.name for item in selected], ["First", "Second"])

    def test_invalid_day_falls_back_to_year(self):
        metas = [meta("a", "Bad date", released="not-a-date", release_info="2024")]
        selected = rc.select_latest_releases(metas, today=self.today, count=1)
        self.assertEqual(selected[0].precision, "year")

    def test_short_source_is_an_error(self):
        metas = [meta(str(index), f"Title {index}", released="2020-01-01") for index in range(5)]
        with self.assertRaises(rc.RefreshError) as caught:
            rc.select_latest_releases(metas, today=self.today)
        self.assertIn("only 5", str(caught.exception))
        self.assertNotIn("http", str(caught.exception))


class SourceSafetyTests(unittest.TestCase):
    def test_bindings_cover_the_two_ranking_folders(self):
        bindings = rc.load_bindings(HERE / "bindings.json")
        self.assertEqual(len(bindings), 2)
        self.assertEqual(
            {binding["cover"] for binding in bindings.values()},
            {"rotten-tomatoes", "metacritic"},
        )

    @unittest.skipUnless((HERE / refresh.SOURCE_MAP).is_file(), "source map missing")
    def test_bindings_match_the_live_source_map(self):
        folders = rc.load_source_map(HERE / refresh.SOURCE_MAP)
        bindings = rc.load_bindings(HERE / "bindings.json")
        for folder_id, binding in bindings.items():
            self.assertIn(folder_id, folders)
            rc.validate_binding(folders[folder_id], binding)
            folder = folders[folder_id]
            self.assertEqual(folder["labels"]["1"], binding["label"])
            addons = [source.get("addonId") for source in folder["sources"]]
            self.assertIn(binding["addon_id"], addons)

    def test_vendored_source_map_matches_bindings(self):
        source_map = json.loads((HERE / refresh.SOURCE_MAP).read_text())
        folders = {str(entry["folder_id"]): entry for entry in source_map}
        for folder_id, binding in rc.load_bindings(HERE / "bindings.json").items():
            self.assertIn(folder_id, folders)
            rc.validate_binding(folders[folder_id], binding)

    def test_repo_catalog_path_is_restricted_to_the_live_catalog(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "verified-catalogs" / "catalog" / "movie"
            target.mkdir(parents=True)
            catalog = target / "rt-top-250.json"
            catalog.write_text(json.dumps({"metas": []}))
            resolved = rc.resolve_repo_catalog_path(
                root, "verified-catalogs/catalog/movie/rt-top-250.json"
            )
            self.assertEqual(resolved, catalog.resolve())
            for bad in (
                "verified-catalogs/catalog/movie/../../../../etc/passwd",
                "../rt-top-250.json",
                "/etc/passwd",
                "verified-catalogs/catalog/movie/rt-top-250.txt",
            ):
                with self.assertRaises(rc.RefreshError, msg=bad):
                    rc.resolve_repo_catalog_path(root, bad)

    def test_repo_catalog_rejects_a_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "verified-catalogs" / "catalog" / "movie"
            target.mkdir(parents=True)
            real = target / "real.json"
            real.write_text(json.dumps({"metas": []}))
            link = target / "rt-top-250.json"
            link.symlink_to(real)
            with self.assertRaises(rc.RefreshError):
                rc.resolve_repo_catalog_path(
                    root, "verified-catalogs/catalog/movie/rt-top-250.json"
                )

    def test_workflow_template_is_credential_free(self):
        workflow = HERE.parent / ".github" / "workflows" / "ranking-covers.yml"
        if not workflow.is_file():
            self.skipTest("workflow is only present once the package is staged")
        text = workflow.read_text()
        self.assertIn("secrets.NUVIO_STREMLIST_MANIFEST_URL", text)
        self.assertIn("secrets.NUVIO_TMDB_API_KEY", text)
        self.assertIsNone(re.search(r"sl_[A-Za-z0-9]{6,}", text))
        self.assertIn("runs-on: ubuntu-latest", text)
        self.assertIn("nuvio-public-art-writes", text)
        self.assertNotIn("--force", text)
        self.assertNotIn("push -f", text)

    def test_stale_binding_is_rejected(self):
        folder = {
            "folder_id": "f",
            "labels": {"1": "Top Rated on Metacritic"},
            "sources": [{"addonId": "com.example", "catalogId": "cat"}],
        }
        good = {"label": "Top Rated on Metacritic", "addon_id": "com.example", "catalog_id": "cat"}
        rc.validate_binding(folder, good)
        with self.assertRaises(rc.RefreshError):
            rc.validate_binding(folder, dict(good, label="Other label"))
        with self.assertRaises(rc.RefreshError):
            rc.validate_binding(folder, dict(good, addon_id="com.other"))
        with self.assertRaises(rc.RefreshError):
            rc.validate_binding(folder, dict(good, catalog_id="stale"))

    def test_redaction_removes_addon_tokens_and_queries(self):
        token = "SECRETTOKEN"
        text = f"failed https://api.stremlist.com/sl_{token}/manifest.json now"
        cleaned = rc.redact(text)
        self.assertNotIn("SECRETTOKEN", cleaned)
        self.assertIn("[redacted]", cleaned)
        self.assertNotIn("api_key", rc.redact("https://x.example/c?api_key=SECRET"))
        self.assertNotIn("SECRET", rc.redact("https://x.example/c?api_key=SECRET"))
        self.assertNotIn("SECRET", rc.redact("https://x.example/c?token=SECRET&x=1"))
        self.assertNotIn("SECRET", rc.redact("https://x.example/c?secret=SECRET"))

    def test_poster_download_errors_do_not_leak_urls(self):
        with mock.patch(
            "ranking_covers.urllib.request.urlopen", side_effect=OSError("boom")
        ):
            with self.assertRaises(rc.RefreshError) as caught:
                rc.fetch_poster("https://private.example/secret?api_key=TOKEN")
        message = str(caught.exception)
        self.assertIn("private.example", message)
        self.assertNotIn("TOKEN", message)
        self.assertNotIn("/secret", message)

    def test_addon_url_is_secret_only_and_never_leaks(self):
        # No environment value and no explicit URL: the local file must not be
        # consulted, even if one exists.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "outputs").mkdir()
            secret_url = "https://addon.example/PRIVATE/manifest.json"
            (root / "outputs" / "x-addons.json").write_text(
                json.dumps([{"url": secret_url}]), encoding="utf-8"
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NUVIO_STREMLIST_MANIFEST_URL", None)
                with self.assertRaises(rc.RefreshError) as caught:
                    rc.resolve_addon_manifest_url("com.example", root)
            self.assertNotIn("addon.example", str(caught.exception))
            self.assertNotIn("PRIVATE", str(caught.exception))

    def test_env_addon_url_is_validated_without_leaking(self):
        secret_url = "https://addon.example/PRIVATE/manifest.json"
        with mock.patch.dict(
            os.environ, {"NUVIO_STREMLIST_MANIFEST_URL": secret_url}
        ):
            resolved = rc.resolve_addon_manifest_url(
                "com.example", HERE, manifest_loader=lambda url: {"id": "com.example"}
            )
            self.assertEqual(resolved, secret_url)
            with self.assertRaises(rc.RefreshError) as caught:
                rc.resolve_addon_manifest_url(
                    "com.missing", HERE, manifest_loader=lambda url: {"id": "com.other"}
                )
            self.assertNotIn("addon.example", str(caught.exception))
            self.assertNotIn("PRIVATE", str(caught.exception))

    def test_explicit_addon_url_is_validated(self):
        with self.assertRaises(rc.RefreshError):
            rc.resolve_addon_manifest_url(
                "com.example",
                HERE,
                explicit_url="https://addon.example/PRIVATE/manifest.json",
                manifest_loader=lambda url: {"id": "com.other"},
            )

    def test_missing_local_catalog_is_safe(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(rc.RefreshError):
                rc.load_local_catalog(Path(temp) / "nope.json")

    def test_catalog_base(self):
        self.assertEqual(
            rc._catalog_base("https://addon.example/sl_KEY/manifest.json"),
            "https://addon.example/sl_KEY/",
        )
        self.assertEqual(
            rc._catalog_base("https://addon.example/addon/manifest.json"),
            "https://addon.example/addon/",
        )

    def test_addon_catalog_reader_validates_catalog(self):
        manifest = {
            "id": "com.example",
            "catalogs": [
                {"type": "movie", "name": "Top", "id": "cat-movie"},
                {"type": "series", "name": "Top TV", "id": "cat-series"},
            ],
        }
        payload = json.dumps({"metas": [{"id": "tt1", "name": "One", "poster": "https://i/x.jpg"}]}).encode()

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch("ranking_covers._request_manifest", return_value=manifest):
            with mock.patch(
                "ranking_covers.urllib.request.urlopen", return_value=Response(payload)
            ):
                metas, catalog = rc.load_addon_catalog(
                    "https://addon.example/sl_KEY/manifest.json", "cat-movie"
                )
        self.assertEqual(len(metas), 1)
        self.assertEqual(catalog["catalog_name"], "Top")

        with mock.patch("ranking_covers._request_manifest", return_value=manifest):
            with self.assertRaises(rc.RefreshError):
                rc.load_addon_catalog(
                    "https://addon.example/sl_KEY/manifest.json", "missing"
                )


if __name__ == "__main__":
    unittest.main()
