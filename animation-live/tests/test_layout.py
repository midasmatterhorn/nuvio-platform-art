"""Offline tests for the unified New Releases animation layout.

Everything here is deterministic and needs only Pillow.  Real poster art is
never required: layout, title and fade tests use synthetic fixtures.  The
no-fake-art test deliberately proves that tile pixels come only from the
supplied poster objects.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

import animation_unified as U  # noqa: E402

EXPECTED_FILES = {
    "anime-discover-anime.jpg",
    "anime-isekai-fantasy-sagas.jpg",
    "anime-shonen-action-anime.jpg",
    "anime-slice-of-life-romance.jpg",
    "anime-sports-competition-anime.jpg",
    "anime-studio-spotlight.jpg",
    "cartoons-adult-animation.jpg",
    "cartoons-cartoon-network.jpg",
    "cartoons-disney-xd.jpg",
    "cartoons-disney.jpg",
    "cartoons-morning-cartoons.jpg",
    "cartoons-nickolodeon.jpg",
    "cartoons-nicktoons.jpg",
    "cartoons-teletoon.jpg",
    "cartoons-tv-tokyo.jpg",
}


def solid_posters(count: int, value: int = 255) -> list[Image.Image]:
    return [Image.new("RGB", (342, 513), (value, value, value)) for _ in range(count)]


def distinct_posters(count: int) -> list[Image.Image]:
    posters = []
    for index in range(count):
        image = Image.new("RGB", (342, 513))
        px = image.load()
        for y in range(0, 513, 3):
            for x in range(0, 342, 3):
                colour = ((index * 37 + x) % 256, (index * 53 + y) % 256, (index * 71 + x + y) % 256)
                px[x, y] = colour
        posters.append(image)
    return posters


def alpha_bbox(image: Image.Image) -> tuple[int, int, int, int]:
    return image.getchannel("A").point(lambda v: 255 if v > 128 else 0).getbbox()


def text_bbox(image: Image.Image) -> tuple[int, int, int, int] | None:
    px = image.convert("RGBA").load()
    xs, ys = [], []
    for y in range(image.height):
        for x in range(60, image.width):
            r, g, b, a = px[x, y]
            if a > 200 and r > 240 and g > 240 and b > 240:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def dot_pixels(image: Image.Image) -> list[tuple[int, int]]:
    px = image.convert("RGBA").load()
    found = []
    for y in range(image.height):
        for x in range(0, 60):
            r, g, b, a = px[x, y]
            if a > 200 and r > 200 and 120 < g < 210 and b < 110:
                found.append((x, y))
    return found


class ConfigTests(unittest.TestCase):
    def test_fifteen_live_folders_keep_filenames(self):
        config = U.load_config()
        self.assertEqual(len(config["folders"]), 15)
        self.assertEqual(set(U.expected_filenames(config)), EXPECTED_FILES)

    def test_removed_folders_absent(self):
        names = {folder["folder"] for folder in U.load_config()["folders"]}
        self.assertNotIn("Boomerang", names)
        self.assertNotIn("JETIX", names)

    def test_sources_are_real_tmdb_sources(self):
        config = U.load_config()
        for folder in config["folders"]:
            self.assertTrue(folder["sources"], folder["folder"])
            for source in folder["sources"]:
                self.assertIn(source.get("provider"), (None, "tmdb"))
                self.assertIn(source.get("tmdbSourceType"), {"LIST", "DISCOVER", "NETWORK", "COMPANY"})

    def test_logo_and_label_assets_exist(self):
        for folder in U.load_config()["folders"]:
            if folder.get("logo_asset"):
                self.assertTrue((BASE / folder["logo_asset"]).is_file(), folder["folder"])
            else:
                self.assertTrue(U.label_overlay_path(folder).is_file(), folder["folder"])

    def test_missing_asset_fails_closed(self):
        config = json.loads((BASE / "sources.json").read_text(encoding="utf-8"))
        config["folders"][0]["logo_asset"] = "assets/networks/does-not-exist.png"
        with self.assertRaises(U.CoverError):
            U.validate_config(config, require_assets=True)


class GeometryTests(unittest.TestCase):
    def test_affine_matches_reference_values(self):
        affine = U.reference_affine()
        expected = (
            0.92783625389892,
            -0.3729877825758089,
            146.73590430281237,
            0.3729877825758089,
            0.92783625389892,
            -0.3294659196203611,
        )
        for got, want in zip(affine.M, expected):
            self.assertAlmostEqual(got, want, places=9)
        self.assertEqual((affine.width, affine.height), (796, 626))

    def test_canonical_slots_match_edge_geometry(self):
        template = json.loads((BASE / "template" / "geometry.json").read_text(encoding="utf-8"))
        tolerance = template["edge_proof_tolerance_px"]
        canonical = template["canonical_slots"]
        proof = template["edge_proof_values"]
        for slot in ("snow", "robin", "disney"):
            x0, y0, x1, y1 = canonical[slot]
            computed = {"left": x0, "top": y0, "right": x1, "bottom": y1}
            for edge, declared in proof[slot].items():
                self.assertLessEqual(
                    abs(computed[edge] - declared),
                    tolerance,
                    f"{slot}.{edge}: {computed[edge]} vs {declared}",
                )
        # dracula: left/top/bottom are poster edges; the JSON's right edge is
        # the adjacent column's left edge, documented in the template.
        x0, y0, x1, y1 = canonical["dracula"]
        self.assertLessEqual(abs(x0 - proof["dracula"]["left"]), tolerance)
        self.assertLessEqual(abs(y0 - proof["dracula"]["top"]), tolerance)
        self.assertLessEqual(abs(y1 - proof["dracula"]["bottom"]), tolerance)
        self.assertAlmostEqual(x1, 514.8 + 148.5, places=2)
        self.assertAlmostEqual(proof["dracula"]["right"], U.COL_X0[3], delta=0.5)
        self.assertIn("dracula_right", template["annotations"])

    def test_visible_tile_priority(self):
        self.assertEqual(U.required_poster_count(), 10)
        ordered = U.ordered_visible_tiles()
        self.assertEqual(ordered[:4], [(1, 1), (2, 1), (1, 2), (1, 0)])
        self.assertEqual(len(set(ordered)), 10)

    def test_rotation_and_radius(self):
        template = json.loads((BASE / "template" / "geometry.json").read_text(encoding="utf-8"))
        self.assertEqual(template["rotation_deg"], -21.9)
        self.assertEqual(template["corner_radius"], 8.0)
        self.assertEqual(template["canvas"], {"width": 700, "height": 394})


class TitleTests(unittest.TestCase):
    @unittest.skipUnless(U.FONT_PATH.is_file(), "Avenir required only for rebuilding label overlays")
    def test_single_line_matches_reference(self):
        layer = U.render_title_layer("New Releases")
        text = text_bbox(layer)
        self.assertIsNotNone(text)
        left, top, right, bottom = text
        self.assertLessEqual(abs(left - 66), 1)
        self.assertLessEqual(abs(top - 316), 1)
        self.assertLessEqual(abs(bottom - 344), 2)
        self.assertLessEqual(abs(right - 338), 5)

        dots = dot_pixels(layer)
        self.assertGreater(len(dots), 80)
        xs = [x for x, _ in dots]
        ys = [y for _, y in dots]
        self.assertLessEqual(abs(min(xs) - 39), 1)
        self.assertLessEqual(abs(min(ys) - 326), 1)
        self.assertLessEqual(abs(max(xs) - 50), 1)
        self.assertLessEqual(abs(max(ys) - 337), 1)

    def test_every_text_overlay_is_anchored(self):
        for folder in U.load_config()["folders"]:
            if folder.get("logo_asset"):
                continue
            with self.subTest(folder=folder["folder"]):
                overlay = U.load_label_overlay(folder)
                text = text_bbox(overlay)
                self.assertIsNotNone(text, folder["folder"])
                left, top, right, bottom = text
                self.assertLessEqual(abs(left - 66), 1)
                self.assertGreaterEqual(bottom, 343)
                self.assertLessEqual(bottom, 356)
                self.assertLessEqual(right, 350)
                self.assertGreater(len(dot_pixels(overlay)), 80)

    def test_title_size_and_dot_colour_constants(self):
        self.assertEqual(U.TITLE_FONT_SIZE, 38)
        self.assertEqual(U.TITLE_BASELINE, 345)
        self.assertEqual(U.DOT_RGB[:3], (245, 169, 0))

    @unittest.skipUnless(U.FONT_PATH.is_file(), "Avenir required only for rebuilding label overlays")
    def test_two_line_label_keeps_bottom_baseline(self):
        layer = U.render_title_layer("Discover Anime")
        text = text_bbox(layer)
        self.assertLessEqual(abs(text[3] - 344), 2)
        self.assertLess(text[1], 300)  # block grows upward, same size


class FadeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cover = U.render_composition(solid_posters(10), scale=1)

    def test_fade_is_monotonic(self):
        self.assertEqual(U.fade_alpha(0), 1.0)
        self.assertEqual(U.fade_alpha(165), 1.0)
        self.assertGreater(U.fade_alpha(200), U.fade_alpha(300))
        self.assertEqual(U.fade_alpha(350), 0.0)

    def test_left_is_black_and_right_is_clear(self):
        px = self.cover.load()
        self.assertLess(sum(px[150, 150]), 8)
        self.assertLess(sum(px[150, 300]), 8)
        self.assertEqual(px[350, 200], (255, 255, 255))
        mid = px[250, 200][0]
        self.assertGreater(mid, 40)
        self.assertLess(mid, 240)


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = U.load_config()
        cls.folder = U.folder_by_name(cls.config, "Discover Anime")
        cls.logo_folder = U.folder_by_name(cls.config, "Disney")
        cls.posters = distinct_posters(10)

    def test_output_format_and_size(self):
        image = U.render_cover(self.folder, self.posters)
        self.assertEqual(image.size, (700, 394))
        self.assertEqual(image.mode, "RGB")
        payload = U.encode_cover(image)
        self.assertTrue(payload.startswith(b"\xff\xd8"))

    def test_scale_two(self):
        image = U.render_cover(self.folder, self.posters, scale=2)
        self.assertEqual(image.size, (1400, 788))

    def test_deterministic_bytes(self):
        first = U.encode_cover(U.render_cover(self.folder, self.posters))
        second = U.encode_cover(U.render_cover(self.folder, self.posters))
        self.assertEqual(first, second)

    def test_text_category_has_title(self):
        image = U.render_cover(self.folder, self.posters)
        white = [
            (x, y)
            for y in range(300, 390)
            for x in range(60, 350)
            if sum(image.getpixel((x, y))) > 720
        ]
        self.assertGreater(len(white), 200)

    def test_logo_category_has_no_title_and_has_logo(self):
        image = U.render_cover(self.logo_folder, self.posters)
        white_title = [
            (x, y)
            for y in range(310, 390)
            for x in range(60, 350)
            if sum(image.getpixel((x, y))) > 720
        ]
        self.assertLess(len(white_title), 30)
        logo_pixels = [
            (x, y)
            for y in range(150, 250)
            for x in range(20, 220)
            if sum(image.getpixel((x, y))) > 600
        ]
        self.assertGreater(len(logo_pixels), 200)

    def test_posters_are_required(self):
        with self.assertRaises(U.CoverError):
            U.render_cover(self.folder, self.posters[:5])


class NoFakeArtTests(unittest.TestCase):
    def test_every_tile_is_the_supplied_poster(self):
        posters = distinct_posters(U.required_poster_count())
        field = U.build_field(posters, scale=1)
        ss = U.SUPERSAMPLE
        for tile, poster in zip(U.ordered_visible_tiles(), posters):
            col, row = tile
            x0, y0, x1, y1 = U.tile_rect(col, row)
            px0, py0 = round(x0 * ss), round(y0 * ss)
            px1, py1 = round(x1 * ss), round(y1 * ss)
            size = (px1 - px0, py1 - py0)
            expected = U.fit_poster(poster, size)
            fx0, fy0 = max(0, px0), max(0, py0)
            fx1 = min(field.width, px0 + size[0])
            fy1 = min(field.height, py0 + size[1])
            crop = field.crop((fx0, fy0, fx1, fy1)).convert("RGB")
            expected = expected.crop(
                (fx0 - px0, fy0 - py0, fx0 - px0 + crop.width, fy0 - py0 + crop.height)
            )
            m = int(min(crop.size) * 0.1)
            a = crop.crop((m, m, crop.width - m, crop.height - m)).load()
            b = expected.crop((m, m, crop.width - m, crop.height - m)).load()
            for yy in range(crop.height - 2 * m):
                for xx in range(crop.width - 2 * m):
                    for channel in range(3):
                        self.assertLessEqual(abs(a[xx, yy][channel] - b[xx, yy][channel]), 2)

    def test_no_reference_image_is_read_by_renderer(self):
        import inspect

        for func in (U.build_field, U.render_composition, U.render_cover, U.fit_poster):
            source = inspect.getsource(func)
            self.assertNotIn("folder-np-new", source, func.__name__)
            self.assertNotIn("REFERENCE_DIR", source, func.__name__)
            self.assertNotIn("new-releases", source, func.__name__)


class FailClosedTests(unittest.TestCase):
    def test_missing_poster_cache_fails_and_writes_nothing(self):
        config = U.load_config()
        folder = U.folder_by_name(config, "Discover Anime")
        selection = [{"title": "x", "date": "2026-01-01", "poster_path": "/none.jpg"}] * 10
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "cover.jpg"
            with self.assertRaises(U.CoverError):
                image, _ = U.render_folder_offline(
                    folder, selection, poster_cache=Path(tmp) / "empty-cache"
                )
                U.write_cover_atomic(target, image)
            self.assertFalse(target.exists())

    def test_too_few_titles_fails(self):
        folder = U.folder_by_name(U.load_config(), "Discover Anime")
        with self.assertRaises(U.CoverError):
            U.render_folder_offline(folder, [], poster_cache=None)

    def test_validator_rejects_bad_files(self):
        import validate_covers as V

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cartoons-disney.jpg"
            Image.new("RGB", (100, 100), (10, 10, 10)).save(path, format="JPEG")
            with self.assertRaises(V.ValidationError):
                V.validate_cover(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
