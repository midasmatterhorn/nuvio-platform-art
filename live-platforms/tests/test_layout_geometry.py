"""Geometry, wall coverage, logo and label proof for the unified layout.

These are runtime image tests over the real renderer, not just constant checks.
They pin the four prominent slots to the New Releases reference masks, prove a
poster is actually painted in each slot, prove the wall reaches the right and
bottom edges, and prove the platform logo replaces the reference label.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

import layout  # noqa: E402
import refresh_covers as R  # noqa: E402

FIXTURES = BASE_DIR / "tests" / "fixtures"
MASKS = FIXTURES / "masks"
REFERENCE_MASKS = {
    slot: MASKS / f"new-releases-{slot}.png" for slot in layout.SLOT_ORDER
}

# Four unmistakable marker hues for the four prominent slots, then neutral
# fillers. Robin (rank 1) is red, dracula (2) green, disney (3) blue, snow (4)
# yellow, matching layout.SLOT_PROMINENCE.
MARKERS = {
    "robin": (215, 32, 32),
    "dracula": (28, 190, 52),
    "disney": (40, 62, 210),
    "snow": (214, 190, 36),
}


def _marker_posters(directory: Path) -> list[Path]:
    paths = []
    order = list(layout.SLOT_PROMINENCE) + [None] * 8
    for index, slot in enumerate(order):
        colour = MARKERS[slot] if slot else (40 + index * 7, 40 + index * 7, 44 + index * 7)
        image = Image.new("RGB", (342, 513), colour)
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 20, 322, 120), outline=(250, 250, 250), width=4)
        path = directory / f"poster-{index}.jpg"
        image.save(path, format="JPEG", quality=95)
        paths.append(path)
    return paths


def _load_gray(path: Path) -> Image.Image:
    return Image.open(path).convert("L").point(lambda value: 255 if value >= 128 else 0)


def _overlap(first: Image.Image, second: Image.Image) -> tuple[float, int]:
    a = list(first.getdata())
    b = list(second.getdata())
    inter = sum(1 for left, right in zip(a, b) if left and right)
    union = sum(1 for left, right in zip(a, b) if left or right)
    return (inter / union if union else 0.0), inter


class LayoutGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = R.load_source_config()
        cls.geo = layout.geometry(R.SCALE)

    def test_reference_constants_are_the_pinned_new_releases_geometry(self):
        self.assertEqual((layout.CANVAS_W, layout.CANVAS_H), (700, 394))
        self.assertEqual(layout.ROTATION_DEG, -21.9)
        self.assertEqual(layout.CORNER_RADIUS, 8.0)
        self.assertEqual(layout.SLOT_RECTS["snow"], (352.3, -35.0, 500.9, 187.9))
        self.assertEqual(layout.SLOT_RECTS["robin"], (352.5, 201.7, 501.0, 424.5))
        self.assertEqual(layout.SLOT_RECTS["dracula"], (514.8, 265.0, 677.5, 488.4))
        self.assertEqual(layout.SLOT_RECTS["disney"], (352.5, 439.0, 501.0, 685.0))
        self.assertEqual((R.WIDTH, R.HEIGHT), (1400, 788))

    def test_double_scale_affine_maps_the_whole_canvas_onto_the_rectified_wall(self):
        # Regression for the double-scaled affine: the canvas centre must map
        # to the rectified centre and all four corners must stay inside the
        # rectified canvas, so no edge is sampled outside the wall.
        geo = layout.geometry(2)
        a, b, c, d, e, f = geo.matrix

        def project(x, y):
            return a * x + b * y + c, d * x + e * y + f

        centre = project(R.WIDTH / 2, R.HEIGHT / 2)
        self.assertAlmostEqual(centre[0], geo.rectified_width / 2, delta=1)
        self.assertAlmostEqual(centre[1], geo.rectified_height / 2, delta=1)
        corners = [(0, 0), (R.WIDTH, 0), (R.WIDTH, R.HEIGHT), (0, R.HEIGHT)]
        points = [project(x, y) for x, y in corners]
        self.assertGreaterEqual(min(u for u, _ in points), -1)
        self.assertGreaterEqual(min(v for _, v in points), -1)
        self.assertLessEqual(max(u for u, _ in points), geo.rectified_width + 1)
        self.assertLessEqual(max(v for _, v in points), geo.rectified_height + 1)
        for slot in layout.SLOT_ORDER:
            one = layout.geometry(1).slot_rect(slot)
            two = geo.slot_rect(slot)
            for small, large in zip(one, two):
                self.assertAlmostEqual(large, small * 2, places=6)

    def test_slot_masks_match_the_reference_masks_within_one_pixel(self):
        masks = layout.slot_masks(layout.geometry(1))
        for slot, path in REFERENCE_MASKS.items():
            reference = _load_gray(path)
            iou, inter = _overlap(masks[slot], reference)
            self.assertGreater(inter, 10_000, slot)
            self.assertGreaterEqual(iou, 0.97, f"{slot} IoU {iou}")
            ours = masks[slot].getbbox()
            theirs = reference.getbbox()
            for got, want in zip(ours, theirs):
                self.assertLessEqual(abs(got - want), 1, f"{slot} bbox {ours} vs {theirs}")

    def test_four_slots_are_pinned_and_paint_their_ranked_posters(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            posters = _marker_posters(Path(temporary))
            image, meta = R.render_cover_image(
                "BBC",
                posters,
                R._logo_path(self.config["platforms"]["BBC"]),
                config=self.config,
            )
        self.assertEqual(image.size, (R.WIDTH, R.HEIGHT))
        masks = layout.slot_masks(self.geo)
        for rank, slot in enumerate(layout.SLOT_PROMINENCE, start=1):
            self.assertEqual(meta["slots"][slot]["rank"], rank)
            colour = MARKERS[slot]
            crop = image.crop(masks[slot].getbbox())
            mask = masks[slot].crop(masks[slot].getbbox())
            pixels = list(crop.getdata())
            mask_pixels = list(mask.getdata())
            total = sum(1 for value in mask_pixels if value)
            hits = 0
            for pixel, inside in zip(pixels, mask_pixels):
                if not inside:
                    continue
                red, green, blue = pixel
                # Compare channel ratios, not absolute values: the left scrim
                # darkens the near slots but never changes their hue.
                if slot == "robin":
                    ok = red > green * 1.4 and red > blue * 1.4
                elif slot == "dracula":
                    ok = green > red * 1.4 and green > blue * 1.4
                elif slot == "disney":
                    ok = blue > red * 1.25 and blue > green * 1.25
                else:
                    ok = (
                        red > blue * 1.5
                        and green > blue * 1.5
                        and abs(red - green) <= max(red, green) * 0.5
                    )
                hits += 1 if ok else 0
            self.assertGreater(total, 5_000, slot)
            self.assertGreaterEqual(hits / total, 0.90, f"{slot} marker coverage")

    def test_wall_reaches_right_and_bottom_edges(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            posters = _marker_posters(Path(temporary))
            image, _ = R.render_cover_image(
                "FX",
                posters,
                R._logo_path(self.config["platforms"]["FX"]),
                config=self.config,
            )
        right_mean, right_lit = R._strip_stats(
            image, (int(R.WIDTH * 0.72), 0, R.WIDTH, R.HEIGHT)
        )
        bottom_mean, bottom_lit = R._strip_stats(
            image, (0, int(R.HEIGHT * 0.82), R.WIDTH, R.HEIGHT)
        )
        self.assertGreater(right_mean, 25)
        self.assertGreater(bottom_mean, 20)
        self.assertGreaterEqual(right_lit, 0.45)
        self.assertGreaterEqual(bottom_lit, 0.35)

    def test_blacked_out_right_or_bottom_canvas_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            posters = _marker_posters(Path(temporary))
            image, meta = R.render_cover_image(
                "BBC",
                posters,
                R._logo_path(self.config["platforms"]["BBC"]),
                config=self.config,
            )
        R._validate_layout_pixels(image, "BBC", meta)
        broken = image.copy()
        ImageDraw.Draw(broken).rectangle(
            (int(R.WIDTH * 0.55), 0, R.WIDTH, R.HEIGHT), fill=(0, 0, 0)
        )
        with self.assertRaises(R.CoverRefreshError):
            R._validate_layout_pixels(broken, "BBC", meta)
        broken = image.copy()
        ImageDraw.Draw(broken).rectangle(
            (0, int(R.HEIGHT * 0.6), R.WIDTH, R.HEIGHT), fill=(0, 0, 0)
        )
        with self.assertRaises(R.CoverRefreshError):
            R._validate_layout_pixels(broken, "BBC", meta)

    def test_logo_is_left_middle_in_brand_colour_for_every_platform(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            posters = _marker_posters(Path(temporary))
            for platform in sorted(R.EXPECTED_PLATFORMS):
                platform_config = self.config["platforms"][platform]
                image, meta = R.render_cover_image(
                    platform,
                    posters,
                    R._logo_path(platform_config),
                    logo_color=platform_config["logo_color"],
                    config=self.config,
                )
                bbox = meta["logo"]["bbox"]
                self.assertEqual(bbox[0], layout.LOGO_X * R.SCALE, platform)
                self.assertLessEqual(abs((bbox[1] + bbox[3]) / 2 - R.HEIGHT / 2), 2)
                R._validate_logo_pixels(image, platform, meta)

    def test_reference_label_is_absent_and_the_detector_would_catch_it(self):
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as temporary:
            posters = _marker_posters(Path(temporary))
            image, meta = R.render_cover_image(
                "BBC",
                posters,
                R._logo_path(self.config["platforms"]["BBC"]),
                config=self.config,
            )
        R._validate_layout_pixels(image, "BBC", meta)

        labelled = image.copy()
        draw = ImageDraw.Draw(labelled)
        draw.ellipse(
            (34 * R.SCALE - 5 * R.SCALE, 357 * R.SCALE - 5 * R.SCALE,
             34 * R.SCALE + 5 * R.SCALE, 357 * R.SCALE + 5 * R.SCALE),
            fill=(245, 169, 0),
        )
        with self.assertRaises(R.CoverRefreshError):
            R._validate_layout_pixels(labelled, "BBC", meta)

        text = image.copy()
        draw = ImageDraw.Draw(text)
        draw.rectangle((56 * R.SCALE, 345 * R.SCALE, 340 * R.SCALE, 372 * R.SCALE), fill=(244, 244, 245))
        with self.assertRaises(R.CoverRefreshError):
            R._validate_layout_pixels(text, "BBC", meta)


if __name__ == "__main__":
    unittest.main()
