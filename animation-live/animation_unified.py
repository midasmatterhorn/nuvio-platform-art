#!/usr/bin/env python3
"""Unified "New Releases" layout for the 15 live Anime / Cartoon covers.

This module renders every cover with the same design as the Nuvio
``New Releases`` reference (``reference/folder-np-new.png``):

* 700 x 394 canvas (native), optional 2x scaled 1400 x 788 output;
* a four-column poster field rotated -21.9 degrees, rounded tiles
  (radius 8), the canonical slot rectangles proved in
  ``work/decade-mask-proof/checks/edge_geometry.json``;
* a black left-to-right fade over the field (the "dark left gradient");
* the category title at the reference baseline / size with the amber dot;
* the authentic network logo at the left middle for logo-only categories.

Only real, decoded poster bytes go into the poster tiles.  There is no
generated or baked-in poster art, and no reference image is ever used as
a pixel source.  Rendering fails closed: a folder that cannot produce all
visible tiles from distinct released posters, or whose logo / label asset
is missing, raises :class:`CoverError` and writes no file.

The tool is deliberately detached from the live system: it does not write
to Nuvio, change cover URLs, upload, publish, or touch another worker's
files.  Outputs stay inside the directory given with ``--output-dir``.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "sources.json"
ASSET_DIR = BASE_DIR / "assets"
NETWORK_DIR = ASSET_DIR / "networks"
LABEL_DIR = ASSET_DIR / "labels"
REFERENCE_DIR = BASE_DIR / "reference"
TEMPLATE_DIR = BASE_DIR / "template"
GEOMETRY_PATH = TEMPLATE_DIR / "geometry.json"
REFERENCE_EDGE_PATH = REFERENCE_DIR / "edge_geometry.json"
SELECTION_RECORD_PATH = REFERENCE_DIR / "selection-record.json"

# Only used by the macOS-only ``build-labels`` / ``font`` developer paths.
# Checked-in overlays are what Linux CI composites, exactly like the
# original animation pipeline.
FONT_PATH = Path("/System/Library/Fonts/Avenir Next.ttc")
FONT_INDEX = 8

# ---------------------------------------------------------------------------
# Reference design constants (700 x 394).  Every number below is either the
# value from the reference measurement or derived from it; see
# template/geometry.json and the report written by ``verify-layout``.
# ---------------------------------------------------------------------------
WIDTH, HEIGHT = 700, 394
ROTATION_DEG = -21.9
CORNER_RADIUS = 8.0
TILE_W, TILE_H = 148.5, 222.9
COL_X0 = (190.2, 352.5, 514.8, 677.1)
COL_Y0 = (38.1, -35.0, 28.3, 145.0)  # top-row origin per column
ROW_PITCH = 236.7
ROW_RANGE = (-1, 0, 1, 2, 3)

# Left fade, measured in rectified (rotated) space.  The reference keeps
# u < ~165 essentially black and is fully clear at u = 350, matching
# ``left_fade_u`` in the platforms geometry.
FADE_END_U = 350.0
FADE_FULL_U = 230.0

# Title style, measured from the reference: cap ink rows 316..344,
# text ink left 66, "New Releases" width 273 at Avenir Next Heavy 38.
TITLE_FONT_SIZE = 38
TITLE_INK_LEFT = 66
TITLE_BASELINE = 345  # Pillow text baseline (exclusive ink bottom)
TITLE_MAX_WIDTH = 300
TITLE_COLOUR = (255, 255, 255, 255)
DOT_DIAMETER = 12
DOT_RGB = (245, 169, 0, 255)
DOT_CENTRE_X = 44.5
DOT_BASELINE_OFFSET = 14  # dot centre above the first-line baseline

# Logo placement (scaled from the original pipeline: x=75 at 1400 wide).
LOGO_X = 37
LOGO_MAX = (185, 68)
DARK_LOGO_MEAN = 85

JPEG_QUALITY = 92
SUPERSAMPLE = 4

EXPECTED_FOLDER_COUNT = 15
REMOVED_FOLDERS = {"Boomerang", "JETIX"}
POSTER_COUNT = 12  # fetched like the existing pipeline; visible tiles <= 12
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/"
API_BASE = "https://api.themoviedb.org/3/"

# Priority of the visible tiles for poster assignment.  The four canonical
# slots come first, newest poster to the most prominent tile, exactly like
# the platforms compositor (robin, dracula, disney, snow).
TILE_PRIORITY = (
    (1, 1),  # robin
    (2, 1),  # dracula
    (1, 2),  # disney
    (1, 0),  # snow
    (2, 0),
    (0, 1),
    (2, 2),
    (0, 0),
    (3, 0),
    (3, 1),
)

FILTER_PARAMS = {
    "withGenres": "with_genres",
    "withoutGenres": "without_genres",
    "withKeywords": "with_keywords",
    "withoutKeywords": "without_keywords",
    "withNetworks": "with_networks",
    "withCompanies": "with_companies",
    "withoutCompanies": "without_companies",
    "withOriginCountry": "with_origin_country",
    "withOriginalLanguage": "with_original_language",
    "withWatchProviders": "with_watch_providers",
    "withoutWatchProviders": "without_watch_providers",
    "watchRegion": "watch_region",
    "voteCountGte": "vote_count.gte",
    "voteAverageGte": "vote_average.gte",
    "voteAverageLte": "vote_average.lte",
}
DATE_FIELDS = {"movie": "primary_release_date", "tv": "first_air_date"}
YEAR_FIELDS = {"movie": "primary_release_year", "tv": "first_air_date_year"}


class CoverError(RuntimeError):
    """Raised when a cover cannot be produced safely and completely."""


# ---------------------------------------------------------------------------
# Configuration and geometry
# ---------------------------------------------------------------------------


def load_config(path: Path | None = None, *, require_assets: bool = True) -> dict[str, Any]:
    config_path = Path(path) if path is not None else CONFIG_PATH
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CoverError(f"Could not read cover configuration: {config_path.name}") from exc
    validate_config(config, require_assets=require_assets)
    return config


def validate_config(config: Mapping[str, Any], *, require_assets: bool = True) -> None:
    folders = config.get("folders")
    if not isinstance(folders, list) or len(folders) != EXPECTED_FOLDER_COUNT:
        raise CoverError(f"Expected exactly {EXPECTED_FOLDER_COUNT} live folders.")
    seen: set[str] = set()
    for folder in folders:
        if not isinstance(folder, dict):
            raise CoverError("Folder entries must be objects.")
        name = folder.get("folder")
        if not isinstance(name, str) or not name:
            raise CoverError("Every folder needs a name.")
        if name in seen:
            raise CoverError(f"Duplicate folder: {name}")
        seen.add(name)
        if name in REMOVED_FOLDERS:
            raise CoverError(f"{name} is no longer live and must not be refreshed.")
        if not isinstance(folder.get("sources"), list) or not folder["sources"]:
            raise CoverError(f"{name} has no sources.")
        if not isinstance(folder.get("file"), str) or not folder["file"].endswith(".jpg"):
            raise CoverError(f"{name} has an invalid output filename.")
        logo = folder.get("logo_asset")
        if logo is not None and not (BASE_DIR / logo).is_file():
            raise CoverError(f"{name} is missing its checked-in logo asset.")
        if logo is None and require_assets and not label_overlay_path(folder).is_file():
            raise CoverError(f"{name} is missing its checked-in label overlay.")
    files = [str(f["file"]) for f in folders]
    if len(set(files)) != len(files):
        raise CoverError("Output filenames must be unique.")


def folder_by_name(config: Mapping[str, Any], name: str) -> dict[str, Any]:
    for folder in config["folders"]:
        if folder["folder"] == name:
            return folder
    raise CoverError(f"Unknown folder: {name}")


def expected_filenames(config: Mapping[str, Any] | None = None) -> list[str]:
    cfg = config if config is not None else load_config(require_assets=False)
    return [str(folder["file"]) for folder in cfg["folders"]]


@dataclass(frozen=True)
class Affine:
    M: tuple[float, float, float, float, float, float]
    width: int
    height: int


def reference_affine() -> Affine:
    """The exact affine used by the decade/platform proofs (700 x 394).

    Matches ``cv2.getRotationMatrix2D((W/2,H/2), -21.9, 1)`` followed by the
    recentring translation: ``M = [[alpha, beta, tx], [-beta, alpha, ty]]``
    with ``alpha = cos`` and ``beta = sin`` of the angle.
    """
    theta = math.radians(ROTATION_DEG)
    alpha, beta = math.cos(theta), math.sin(theta)
    ca, sa = abs(alpha), abs(beta)
    rw = int(HEIGHT * sa + WIDTH * ca)
    rh = int(WIDTH * sa + HEIGHT * ca)
    cx, cy = WIDTH / 2.0, HEIGHT / 2.0
    tx = cx - alpha * cx - beta * cy + (rw / 2.0 - cx)
    ty = cy + beta * cx - alpha * cy + (rh / 2.0 - cy)
    return Affine((alpha, beta, tx, -beta, alpha, ty), rw, rh)


def tile_rect(col: int, row: int) -> tuple[float, float, float, float]:
    x0 = COL_X0[col]
    y0 = COL_Y0[col] + row * ROW_PITCH
    return (x0, y0, x0 + TILE_W, y0 + TILE_H)


def _canvas_polygon(a: Affine) -> list[tuple[float, float]]:
    """The original canvas rectangle mapped into rectified space."""
    m00, m01, m02, m10, m11, m12 = a.M
    pts = [(0.0, 0.0), (WIDTH, 0.0), (WIDTH, HEIGHT), (0.0, HEIGHT)]
    return [(m00 * x + m01 * y + m02, m10 * x + m11 * y + m12) for x, y in pts]


def _clip_area(subject: list[tuple[float, float]], clip: list[tuple[float, float]]) -> float:
    """Sutherland-Hodgman clipping of a convex/concave subject by a convex clip."""

    def inside(p, a, b):
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) >= 0

    def intersect(s, e, a, b):
        # line s-e with line a-b
        x1, y1, x2, y2 = s[0], s[1], e[0], e[1]
        x3, y3, x4, y4 = a[0], a[1], b[0], b[1]
        den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if den == 0:
            return e
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))

    output = subject
    for i in range(len(clip)):
        a, b = clip[i], clip[(i + 1) % len(clip)]
        if not output:
            break
        inp, output = output, []
        s = inp[-1]
        for e in inp:
            if inside(e, a, b):
                if not inside(s, a, b):
                    output.append(intersect(s, e, a, b))
                output.append(e)
            elif inside(s, a, b):
                output.append(intersect(s, e, a, b))
            s = e
    area = 0.0
    for i in range(len(output)):
        x1, y1 = output[i]
        x2, y2 = output[(i + 1) % len(output)]
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0


def visible_tiles(a: Affine | None = None) -> list[tuple[int, int]]:
    """Tiles whose rectangle overlaps the rotated canvas by a real area."""
    affine = a if a is not None else reference_affine()
    polygon = _canvas_polygon(affine)
    tiles: list[tuple[int, int]] = []
    for col in range(len(COL_X0)):
        for row in ROW_RANGE:
            x0, y0, x1, y1 = tile_rect(col, row)
            area = _clip_area([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], polygon)
            if area >= 1000.0:
                tiles.append((col, row))
    return tiles


def ordered_visible_tiles() -> list[tuple[int, int]]:
    visible = set(visible_tiles())
    ordered = [tile for tile in TILE_PRIORITY if tile in visible]
    ordered.extend(sorted(visible - set(ordered)))
    return ordered


def required_poster_count() -> int:
    return len(visible_tiles())


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def display_label(folder: Mapping[str, Any]) -> str:
    """The live category label, formatted exactly like the current design."""
    return str(folder["folder"]).replace(" cartoons", " Cartoons")


def label_overlay_path(folder: Mapping[str, Any]) -> Path:
    return LABEL_DIR / (Path(str(folder["file"])).stem + ".png")


def _wrap_label(label: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    line = ""
    for word in label.split():
        candidate = (line + " " + word).strip()
        if line and font.getlength(candidate) > max_width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines


def render_title_layer(
    label: str,
    *,
    font_path: Path = FONT_PATH,
    scale: int = 1,
) -> Image.Image:
    """Return a full-canvas RGBA title layer at the genuine reference geometry.

    The last wrapped line sits on the reference baseline, so a one-line title
    is pixel-compatible with the reference; longer labels grow upward at the
    same font size instead of shrinking (the design keeps one text size).
    """
    if not Path(font_path).is_file():
        raise CoverError(
            "Avenir Next is unavailable; a checked-in label overlay is required "
            "on Linux (run build-labels on macOS first)."
        )
    layer = Image.new("RGBA", (WIDTH * scale, HEIGHT * scale), (0, 0, 0, 0))
    font = ImageFont.truetype(str(font_path), TITLE_FONT_SIZE * scale, index=FONT_INDEX)
    lines = _wrap_label(label, font, TITLE_MAX_WIDTH * scale)
    ascent, descent = font.getmetrics()
    # Pillow's multiline_text with spacing=0 advances by the font size.
    line_advance = TITLE_FONT_SIZE * scale
    y_last = TITLE_BASELINE * scale - ascent
    y0 = y_last - (len(lines) - 1) * line_advance
    text = "\n".join(lines)

    # Two-pass horizontal placement: measure the true ink box, then draw at
    # the x that puts the left-most glyph pixel on the reference ink column.
    scratch = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    scratch_draw = ImageDraw.Draw(scratch)
    scratch_draw.multiline_text((0, y0), text, font=font, fill=TITLE_COLOUR, spacing=0)
    ink = scratch.getbbox()
    x = TITLE_INK_LEFT * scale - (ink[0] if ink else 0)
    draw = ImageDraw.Draw(layer)
    draw.multiline_text((x, y0), text, font=font, fill=TITLE_COLOUR, spacing=0)

    first_baseline = TITLE_BASELINE * scale - (len(lines) - 1) * line_advance
    dot_cy = first_baseline - DOT_BASELINE_OFFSET * scale
    dot_r = DOT_DIAMETER * scale / 2.0
    dot_cx = DOT_CENTRE_X * scale
    draw.ellipse(
        (
            round(dot_cx - dot_r),
            round(dot_cy - dot_r),
            round(dot_cx + dot_r),
            round(dot_cy + dot_r),
        ),
        fill=DOT_RGB,
    )
    return layer


def build_label_overlays(
    output_dir: Path | None = None,
    *,
    font_path: Path = FONT_PATH,
    force: bool = False,
    scale: int = 1,
) -> dict[str, Any]:
    """Generate the checked-in RGBA text overlays (macOS development helper)."""
    destination = Path(output_dir) if output_dir is not None else LABEL_DIR
    destination.mkdir(parents=True, exist_ok=True)
    config = load_config(require_assets=False)
    results = []
    for folder in config["folders"]:
        if folder.get("logo_asset"):
            continue
        target = destination / (Path(str(folder["file"])).stem + ".png")
        label = display_label(folder)
        layer = render_title_layer(label, font_path=font_path, scale=scale)
        if target.is_file() and not force:
            try:
                with Image.open(target) as existing:
                    if list(existing.convert("RGBA").getdata()) == list(layer.getdata()):
                        results.append({"folder": folder["folder"], "file": str(target), "written": False})
                        continue
            except OSError:
                pass
        layer.save(target, format="PNG", optimize=True)
        results.append(
            {
                "folder": folder["folder"],
                "file": str(target.relative_to(BASE_DIR)) if target.is_relative_to(BASE_DIR) else str(target),
                "label": label,
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "written": True,
            }
        )
    return {"scale": scale, "font": str(font_path), "font_index": FONT_INDEX, "outputs": results}


def load_label_overlay(folder: Mapping[str, Any], scale: int = 1) -> Image.Image:
    path = label_overlay_path(folder)
    if not path.is_file():
        raise CoverError(f"{folder['folder']} has no checked-in label overlay.")
    try:
        with Image.open(path) as image:
            overlay = image.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise CoverError(f"Invalid label overlay for {folder['folder']}.") from exc
    expected = (WIDTH * scale, HEIGHT * scale)
    if overlay.size != expected:
        if scale != 1:
            overlay = overlay.resize(expected, Image.Resampling.LANCZOS)
        else:
            raise CoverError(f"Label overlay for {folder['folder']} has the wrong size.")
    return overlay


# ---------------------------------------------------------------------------
# Logos
# ---------------------------------------------------------------------------


def load_logo(folder: Mapping[str, Any]) -> Image.Image | None:
    asset = folder.get("logo_asset")
    if not asset:
        return None
    path = BASE_DIR / asset
    if not path.is_file():
        raise CoverError(f"{folder['folder']} is missing its logo asset.")
    return Image.open(path).convert("RGBA")


def _logo_tint(logo: Image.Image) -> Image.Image:
    alpha = logo.getchannel("A")
    mask = alpha.point(lambda value: 255 if value > 128 else 0)
    if mask.getbbox() is None:
        return logo
    mean = sum(ImageStat.Stat(logo.convert("RGB"), mask=mask).mean) / 3
    if mean < DARK_LOGO_MEAN:
        tinted = Image.new("RGBA", logo.size, (245, 245, 245, 255))
        tinted.putalpha(alpha)
        return tinted
    return logo


# ---------------------------------------------------------------------------
# Poster rendering
# ---------------------------------------------------------------------------


def fit_poster(poster: Image.Image, size: tuple[int, int]) -> Image.Image:
    return ImageOps.fit(
        poster.convert("RGB"),
        size,
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.45),
    )


def _round_mask(size: tuple[int, int], radius: float) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255
    )
    return mask


def fade_alpha(u: float) -> float:
    """Black overlay alpha at rectified coordinate ``u`` (1 = black)."""
    if u <= FADE_FULL_U:
        return 1.0
    if u >= FADE_END_U:
        return 0.0
    return (FADE_END_U - u) / (FADE_END_U - FADE_FULL_U)


def build_field(posters: Sequence[Image.Image], *, scale: int = 1) -> Image.Image:
    """Render the rectified poster field *before* the fade and title.

    Exposed for the no-fake-art proof: the field is the only place poster
    pixels enter, and it is built solely from ``posters``.
    """
    ordered = ordered_visible_tiles()
    if len(posters) < len(ordered):
        raise CoverError(
            f"layout needs {len(ordered)} distinct posters, got {len(posters)}."
        )
    a = reference_affine()
    ss = max(1, round(SUPERSAMPLE / scale)) if scale > 1 else SUPERSAMPLE
    field_w, field_h = a.width * scale * ss, a.height * scale * ss
    field = Image.new("RGB", (field_w, field_h), (0, 0, 0))
    for tile, poster in zip(ordered, posters):
        col, row = tile
        x0, y0, x1, y1 = tile_rect(col, row)
        px0 = round(x0 * scale * ss)
        py0 = round(y0 * scale * ss)
        px1 = round(x1 * scale * ss)
        py1 = round(y1 * scale * ss)
        size = (max(1, px1 - px0), max(1, py1 - py0))
        fitted = fit_poster(poster, size)
        mask = _round_mask(size, CORNER_RADIUS * scale * ss)
        field.paste(fitted, (px0, py0), mask)
    return field


def _apply_fade(field: Image.Image, scale: int, ss: int) -> Image.Image:
    width, height = field.size
    ramp = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    alpha = Image.new("L", (width, 1), 0)
    ramp_px = alpha.load()
    for x in range(width):
        u = x / float(scale * ss)
        ramp_px[x, 0] = round(255 * fade_alpha(u))
    ramp.putalpha(alpha.resize((width, height), Image.Resampling.NEAREST))
    return Image.alpha_composite(field.convert("RGBA"), ramp).convert("RGB")


def render_composition(posters: Sequence[Image.Image], *, scale: int = 1) -> Image.Image:
    """Rotated, faded poster field at canvas size (no title / logo)."""
    a = reference_affine()
    ss = max(1, round(SUPERSAMPLE / scale)) if scale > 1 else SUPERSAMPLE
    field = build_field(posters, scale=scale)
    field = _apply_fade(field, scale, ss)
    field = field.resize((a.width * scale, a.height * scale), Image.Resampling.LANCZOS)
    # Map output (original canvas) -> input (rectified field).
    data = (a.M[0], a.M[1], a.M[2] * scale, a.M[3], a.M[4], a.M[5] * scale)
    return field.transform(
        (WIDTH * scale, HEIGHT * scale),
        Image.Transform.AFFINE,
        data,
        resample=Image.Resampling.BICUBIC,
    )


def render_cover(
    folder: Mapping[str, Any],
    posters: Sequence[Image.Image],
    *,
    label_mode: str = "overlay",
    font_path: Path = FONT_PATH,
    scale: int = 1,
) -> Image.Image:
    """Render one cover with the unified New Releases layout."""
    if scale not in (1, 2):
        raise CoverError("scale must be 1 or 2.")
    cover = render_composition(posters, scale=scale).convert("RGBA")
    logo = load_logo(folder)
    if logo is not None:
        cover = Image.alpha_composite(cover, Image.new("RGBA", cover.size, (0, 0, 0, 0)))
        box = (LOGO_MAX[0] * scale, LOGO_MAX[1] * scale)
        logo.thumbnail(box, Image.Resampling.LANCZOS)
        logo = _logo_tint(logo)
        cover.alpha_composite(logo, (LOGO_X * scale, (cover.height - logo.height) // 2))
    else:
        if label_mode == "font":
            title = render_title_layer(display_label(folder), font_path=font_path, scale=scale)
        elif label_mode == "overlay":
            title = load_label_overlay(folder, scale=scale)
        else:
            raise CoverError("Unknown label mode; use overlay or font.")
        cover = Image.alpha_composite(cover, title)
    return cover.convert("RGB")


def encode_cover(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def write_cover_atomic(path: Path, image: Image.Image) -> str:
    data = encode_cover(image)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# TMDB client and newest-released selection (same behaviour as the live tool)
# ---------------------------------------------------------------------------


class TmdbClient:
    def __init__(
        self,
        api_key: str,
        cache_dir: Path | None = None,
        timeout: float = 30.0,
        poster_bytes: Mapping[str, bytes] | None = None,
    ):
        if not api_key and poster_bytes is None and cache_dir is None:
            raise CoverError("A TMDB API key or cache is required.")
        self._api_key = api_key
        self._timeout = timeout
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self._poster_bytes = dict(poster_bytes or {})
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _request(self, url: str, *, attempts: int = 3) -> bytes:
        last: Exception | None = None
        for attempt in range(attempts):
            request = Request(url, headers={"User-Agent": "animation-unified-layout/standalone"})
            try:
                with urlopen(request, timeout=self._timeout) as response:
                    return response.read()
            except (HTTPError, URLError, TimeoutError, OSError) as exc:
                last = exc
                status = getattr(exc, "code", None)
                if status is not None and status not in {429, 500, 502, 503, 504}:
                    break
                if attempt + 1 < attempts:
                    time.sleep(1.0 + attempt)
        raise CoverError("TMDB request failed.") from last

    def get(self, path: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not self._api_key:
            raise CoverError("A TMDB API key is required for live selection.")
        query = urlencode({**dict(params or {}), "api_key": self._api_key})
        url = API_BASE + path.lstrip("/") + "?" + query
        try:
            return json.loads(self._request(url))
        except (CoverError, json.JSONDecodeError) as exc:
            raise CoverError(f"TMDB response was unusable for {path.split('?')[0]}.") from exc

    def poster_bytes_for(self, poster_path: str) -> bytes:
        if not poster_path.startswith("/"):
            raise CoverError("Poster paths must be absolute TMDB paths.")
        if poster_path in self._poster_bytes:
            return self._poster_bytes[poster_path]
        digest = hashlib.sha256(poster_path.encode("utf-8")).hexdigest()
        cache_path = (self.cache_dir / f"{digest}.img") if self.cache_dir else None
        if cache_path and cache_path.is_file():
            return cache_path.read_bytes()
        if not self._api_key:
            raise CoverError("Poster is not cached and no TMDB key is available.")
        data = self._request(TMDB_IMAGE_BASE + "w342" + poster_path)
        if cache_path:
            tmp = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            tmp.replace(cache_path)
        return data


def _read_key_file(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CoverError(f"Could not read TMDB key file: {path}") from exc
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("tmdb_api_key_1="):
            value = line.split("=", 1)[1].strip()
        elif "=" not in line:
            value = line
        else:
            continue
        if value:
            return value
    raise CoverError(f"No TMDB key found in {path}.")


def load_api_key(
    environment: Mapping[str, str] | None = None,
    key_file: Path | None = None,
) -> str:
    env = os.environ if environment is None else environment
    key = env.get("TMDB_API_KEY", "").strip()
    if key:
        return key
    candidate = key_file
    if candidate is None:
        configured = env.get("ANIMATION_UNIFIED_KEY_FILE", "").strip()
        candidate = Path(configured) if configured else None
    if candidate is not None:
        return _read_key_file(Path(candidate))
    raise CoverError("TMDB_API_KEY is not set and no explicit key file was provided.")


def poster_from_bytes(data: bytes, *, source: str = "TMDB") -> Image.Image:
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        image = image.convert("RGB")
    except (OSError, ValueError) as exc:
        raise CoverError(f"Invalid poster data from {source}.") from exc
    if image.width < 200 or image.height < 300:
        raise CoverError(f"Poster from {source} is too small.")
    return image


@dataclass(frozen=True)
class Candidate:
    title: str
    date: str
    poster_path: str
    media_type: str
    tmdb_id: int
    vote_count: int
    popularity: float
    origin: str


def _norm_title(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _valid_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    return value


def build_discover_params(source: Mapping[str, Any], media: str, today: str) -> dict[str, Any]:
    if media not in DATE_FIELDS:
        raise CoverError("Unsupported media type.")
    filters = source.get("filters") or {}
    params: dict[str, Any] = {
        "language": "en-US",
        "include_adult": "false",
        "sort_by": DATE_FIELDS[media] + ".desc",
    }
    for camel, snake in FILTER_PARAMS.items():
        value = filters.get(camel)
        if value not in (None, ""):
            params[snake] = value
    year = filters.get("year")
    if year not in (None, ""):
        params[YEAR_FIELDS[media]] = year
    date_field = DATE_FIELDS[media]
    earliest = filters.get("releaseDateGte")
    latest = filters.get("releaseDateLte")
    if earliest:
        params[date_field + ".gte"] = earliest
    params[date_field + ".lte"] = min(latest, today) if latest else today
    return params


def _candidate(item: Mapping[str, Any], media: str, origin: str) -> Candidate | None:
    title = item.get("name") or item.get("title")
    poster = item.get("poster_path")
    when = _valid_date(item.get("first_air_date")) or _valid_date(item.get("release_date"))
    if not title or not isinstance(poster, str) or not poster.startswith("/") or not when:
        return None
    item_media = item.get("media_type") or media
    if item_media not in {"movie", "tv"}:
        return None
    return Candidate(
        title=str(title),
        date=when,
        poster_path=poster,
        media_type=item_media,
        tmdb_id=int(item.get("id") or 0),
        vote_count=int(item.get("vote_count") or 0),
        popularity=float(item.get("popularity") or 0),
        origin=origin,
    )


def candidates_from_source(client: TmdbClient, source: Mapping[str, Any], today: str) -> list[Candidate]:
    provider = source.get("provider")
    if provider not in (None, "tmdb"):
        raise CoverError(f"Unsupported source provider: {provider}")
    kind = source.get("tmdbSourceType")
    origin = str(source.get("title") or kind or "source")
    media = str(source.get("mediaType") or "").lower()
    if kind == "LIST":
        items: list[Mapping[str, Any]] = []
        for page in (1, 2, 3):
            payload = client.get(f"list/{source['tmdbId']}", {"language": "en-US", "page": page})
            page_items = payload.get("items") or []
            if not isinstance(page_items, list):
                break
            items.extend(page_items)
            if page >= int(payload.get("total_pages") or 1):
                break
    elif kind in {"DISCOVER", "NETWORK", "COMPANY"}:
        if kind == "NETWORK":
            media = "tv"
            params = build_discover_params(source, media, today)
            params["with_networks"] = source.get("tmdbId")
        elif kind == "COMPANY":
            params = build_discover_params(source, media, today)
            params["with_companies"] = source.get("tmdbId")
        else:
            params = build_discover_params(source, media, today)
        items = []
        for page in (1, 2, 3):
            params["page"] = page
            payload = client.get("discover/" + media, params)
            results = payload.get("results") or []
            if not isinstance(results, list):
                break
            items.extend(results)
            if len(items) >= 40 or page >= int(payload.get("total_pages") or 1):
                break
    else:
        raise CoverError(f"Unsupported source type: {kind}")

    output: list[Candidate] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        candidate = _candidate(item, media or "tv", origin)
        if candidate is None or candidate.date > today:
            continue
        output.append(candidate)
    return output


def select_candidates(
    candidates: Iterable[Candidate], today: str, limit: int = POSTER_COUNT
) -> list[Candidate]:
    by_key: dict[tuple[str, int] | str, Candidate] = {}
    for candidate in candidates:
        if candidate.date > today:
            continue
        key: tuple[str, int] | str = (
            (candidate.media_type, candidate.tmdb_id)
            if candidate.tmdb_id
            else _norm_title(candidate.title)
        )
        previous = by_key.get(key)
        if previous is None or (candidate.date, candidate.vote_count) > (
            previous.date,
            previous.vote_count,
        ):
            by_key[key] = candidate
    unique: list[Candidate] = []
    seen_titles: set[str] = set()
    seen_posters: set[str] = set()
    for candidate in sorted(
        by_key.values(), key=lambda c: (c.date, c.vote_count, c.popularity), reverse=True
    ):
        key = _norm_title(candidate.title)
        if key in seen_titles or candidate.poster_path in seen_posters:
            continue
        seen_titles.add(key)
        seen_posters.add(candidate.poster_path)
        unique.append(candidate)
        if len(unique) >= limit:
            break
    return unique


def select_folder_posters(
    client: TmdbClient, folder: Mapping[str, Any], today: str
) -> list[Candidate]:
    collected: list[Candidate] = []
    for source in folder["sources"]:
        collected.extend(candidates_from_source(client, source, today))
    selected = select_candidates(collected, today)
    needed = max(POSTER_COUNT, required_poster_count())
    if len(selected) < needed:
        raise CoverError(
            f"{folder['folder']} only produced {len(selected)} released posters; "
            f"{needed} are required."
        )
    return selected


def candidates_from_selection(folder: Mapping[str, Any], record: Mapping[str, Any]) -> list[Candidate]:
    rows = record["titles"]
    out = []
    for row in rows:
        out.append(
            Candidate(
                title=str(row["title"]),
                date=str(row["date"]),
                poster_path=str(row["poster_path"]),
                media_type=str(row.get("media_type") or "tv"),
                tmdb_id=int(row.get("tmdb_id") or 0),
                vote_count=int(row.get("vote_count") or 0),
                popularity=float(row.get("popularity") or 0),
                origin=str(row.get("origin") or "recorded"),
            )
        )
    return out


# ---------------------------------------------------------------------------
# Offline selection record helpers
# ---------------------------------------------------------------------------


def load_selection_record(path: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Load an offline newest-selection record keyed by folder name.

    Accepts either this project's ``selection-record.json`` (a mapping of
    folder -> titles) or the older animation refresh report (``results``
    with ``folder`` / ``titles``).  ``titles`` rows must carry
    ``title``, ``date``, ``poster_path`` (and optionally media_type).
    """
    source = Path(path) if path is not None else SELECTION_RECORD_PATH
    payload = json.loads(source.read_text(encoding="utf-8"))
    if isinstance(payload.get("folders"), dict):
        return payload["folders"]
    if isinstance(payload.get("results"), list):
        return {row["folder"]: row["titles"] for row in payload["results"]}
    raise CoverError(f"Unrecognised selection record: {source.name}")


def render_folder_offline(
    folder: Mapping[str, Any],
    titles: Sequence[Mapping[str, Any]],
    *,
    poster_cache: Path | None,
    poster_bytes: Mapping[str, bytes] | None = None,
    label_mode: str = "overlay",
    scale: int = 1,
) -> tuple[Image.Image, list[dict[str, Any]]]:
    """Render from a recorded selection without any network access."""
    client = TmdbClient("", cache_dir=poster_cache, poster_bytes=poster_bytes)
    ordered = ordered_visible_tiles()
    if len(titles) < len(ordered):
        raise CoverError(
            f"{folder['folder']} selection has {len(titles)} titles; "
            f"{len(ordered)} are required."
        )
    posters: list[Image.Image] = []
    used: list[dict[str, Any]] = []
    seen_posters: set[str] = set()
    for tile, row in zip(ordered, titles):
        poster_path = str(row["poster_path"])
        if poster_path in seen_posters:
            raise CoverError(f"{folder['folder']} selection reuses a poster path.")
        seen_posters.add(poster_path)
        data = client.poster_bytes_for(poster_path)
        posters.append(poster_from_bytes(data, source=f"{folder['folder']} poster"))
        used.append(
            {
                "tile": list(tile),
                "title": row["title"],
                "date": row["date"],
                "media_type": row.get("media_type"),
                "poster_path": poster_path,
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    return (
        render_cover(folder, posters, label_mode=label_mode, scale=scale),
        used,
    )


# ---------------------------------------------------------------------------
# Report helpers
# ---------------------------------------------------------------------------


def geometry_report() -> dict[str, Any]:
    a = reference_affine()
    canvas = _canvas_polygon(a)
    visible = visible_tiles(a)
    ordered = ordered_visible_tiles()
    tiles = []
    for col, row in ordered:
        rect = tile_rect(col, row)
        area = _clip_area(
            [(rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])],
            canvas,
        )
        tiles.append({"col": col, "row": row, "rect": list(rect), "visible_area": round(area, 2)})
    reference_edges = json.loads(REFERENCE_EDGE_PATH.read_text(encoding="utf-8"))
    template = json.loads(GEOMETRY_PATH.read_text(encoding="utf-8")) if GEOMETRY_PATH.is_file() else {}
    canonical = {
        "snow": tile_rect(1, 0),
        "robin": tile_rect(1, 1),
        "dracula": tile_rect(2, 1),
        "disney": tile_rect(1, 2),
    }
    proof_values = template.get("edge_proof_values", {})
    edge_deltas = {}
    for slot, rect in canonical.items():
        x0, y0, x1, y1 = rect
        computed = {"left": x0, "top": y0, "right": x1, "bottom": y1}
        row = {}
        for edge, declared in proof_values.get(slot, {}).items():
            row[edge] = {
                "declared": declared,
                "computed": round(computed[edge], 3),
                "delta": round(computed[edge] - declared, 3),
            }
        edge_deltas[slot] = row
    return {
        "canvas": [WIDTH, HEIGHT],
        "rotation_deg": ROTATION_DEG,
        "corner_radius": CORNER_RADIUS,
        "tile": [TILE_W, TILE_H],
        "row_pitch": ROW_PITCH,
        "columns_x0": list(COL_X0),
        "columns_y0": list(COL_Y0),
        "rectified": [a.width, a.height],
        "canvas_polygon_rectified": [[round(x, 3), round(y, 3)] for x, y in canvas],
        "canonical_slots": {slot: list(rect) for slot, rect in canonical.items()},
        "visible_tiles": tiles,
        "required_posters": len(visible),
        "fade": {"full_u": FADE_FULL_U, "end_u": FADE_END_U},
        "title": {
            "font_size": TITLE_FONT_SIZE,
            "ink_left": TITLE_INK_LEFT,
            "baseline": TITLE_BASELINE,
            "dot_diameter": DOT_DIAMETER,
            "dot_rgb": list(DOT_RGB[:3]),
        },
        "reference_edges_deltas": edge_deltas,
        "annotations": template.get("annotations", {}),
        "edge_proof_tolerance_px": template.get("edge_proof_tolerance_px", 0.75),
    }


def _json_write(path: Path, payload: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    render = sub.add_parser("render", help="render all 15 covers (live TMDB)")
    render.add_argument("--output-dir", type=Path, required=True)
    render.add_argument("--report", type=Path)
    render.add_argument("--cache-dir", type=Path)
    render.add_argument("--api-key-file", type=Path)
    render.add_argument("--label-mode", choices=["overlay", "font"], default="overlay")
    render.add_argument("--scale", type=int, choices=[1, 2], default=1)
    render.add_argument("--require-all", action="store_true")
    render.add_argument("--today", default=None)
    render.add_argument("--only", default=None, help="comma-separated folder names")

    offline = sub.add_parser("render-offline", help="render from a recorded selection + poster cache")
    offline.add_argument("--selection", type=Path, default=SELECTION_RECORD_PATH)
    offline.add_argument("--poster-cache", type=Path)
    offline.add_argument("--output-dir", type=Path, required=True)
    offline.add_argument("--report", type=Path)
    offline.add_argument("--label-mode", choices=["overlay", "font"], default="overlay")
    offline.add_argument("--scale", type=int, choices=[1, 2], default=1)
    offline.add_argument("--only", default=None, help="comma-separated folder names")
    offline.add_argument("--require-all", action="store_true")

    labels = sub.add_parser("build-labels", help="generate checked-in text overlays (macOS)")
    labels.add_argument("--output-dir", type=Path)
    labels.add_argument("--force", action="store_true")
    labels.add_argument("--scale", type=int, choices=[1, 2], default=1)

    verify = sub.add_parser("verify-layout", help="write the geometry report and samples")
    verify.add_argument("--report", type=Path, default=BASE_DIR / "reports" / "geometry.json")
    verify.add_argument("--proof-image", type=Path)

    sample = sub.add_parser("sample", help="render samples + contact sheet")
    sample.add_argument("--selection", type=Path, default=SELECTION_RECORD_PATH)
    sample.add_argument("--poster-cache", type=Path)
    sample.add_argument("--output-dir", type=Path, default=BASE_DIR / "samples")
    sample.add_argument("--live", action="store_true", help="select the current newest releases from TMDB")
    sample.add_argument("--api-key-file", type=Path)
    sample.add_argument("--cache-dir", type=Path)

    fake = sub.add_parser("proof-no-fake-art", help="prove tiles contain only supplied posters")
    fake.add_argument("--report", type=Path, default=BASE_DIR / "proof" / "no_fake_art.json")
    fake.add_argument("--image", type=Path, default=BASE_DIR / "proof" / "synthetic_tiles.png")

    validate = sub.add_parser("validate", help="validate rendered covers")
    validate.add_argument("directory", type=Path)
    validate.add_argument("--allow-missing", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "build-labels":
            result = build_label_overlays(
                args.output_dir, force=args.force, scale=args.scale
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "verify-layout":
            report = geometry_report()
            _json_write(args.report, report)
            print(f"wrote {args.report} ({report['required_posters']} visible tiles)")
            return 0
        if args.command in {"render", "render-offline"}:
            return _run_render(args)
        if args.command == "sample":
            return _run_sample(args)
        if args.command == "proof-no-fake-art":
            return _run_fake_art_proof(args)
        if args.command == "validate":
            return _run_validate(args)
    except CoverError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    parser.error("unknown command")
    return 2


def _run_render(args) -> int:
    config = load_config()
    scale = getattr(args, "scale", 1)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    today = getattr(args, "today", None) or date.today().isoformat()
    only = None
    if getattr(args, "only", None):
        only = {part.strip() for part in str(args.only).split(",") if part.strip()}

    if args.command == "render-offline":
        selection = load_selection_record(args.selection)
        poster_cache = Path(getattr(args, "poster_cache", None)) if getattr(args, "poster_cache", None) else None
        for folder in config["folders"]:
            name = folder["folder"]
            if only and name not in only:
                continue
            try:
                if name not in selection:
                    raise CoverError(f"{name} is absent from the selection record.")
                image, used = render_folder_offline(
                    folder,
                    selection[name],
                    poster_cache=poster_cache,
                    label_mode=args.label_mode,
                    scale=scale,
                )
                target = output_dir / str(folder["file"])
                digest = write_cover_atomic(target, image)
                results.append(
                    {
                        "folder": name,
                        "file": str(target),
                        "sha256": digest,
                        "posters": used,
                    }
                )
                print(f"{name}: {target.name} ({len(used)} posters)")
            except (CoverError, OSError) as exc:
                failures.append({"folder": name, "error": str(exc)})
                print(f"{name}: FAILED - {exc}", file=sys.stderr)
    else:
        key = load_api_key(key_file=getattr(args, "api_key_file", None))
        cache = getattr(args, "cache_dir", None)
        if cache is None:
            cache = BASE_DIR / ".cache"
        client = TmdbClient(key, cache_dir=Path(cache))
        for folder in config["folders"]:
            name = folder["folder"]
            if only and name not in only:
                continue
            try:
                selected = select_folder_posters(client, folder, today)
                needed = required_poster_count()
                posters = [
                    poster_from_bytes(client.poster_bytes_for(c.poster_path), source=name)
                    for c in selected[:needed]
                ]
                image = render_cover(folder, posters, label_mode=args.label_mode, scale=scale)
                target = output_dir / str(folder["file"])
                digest = write_cover_atomic(target, image)
                results.append(
                    {
                        "folder": name,
                        "file": str(target),
                        "sha256": digest,
                        "newest": selected[0].title,
                        "newest_date": selected[0].date,
                        "posters": [
                            {
                                "tile": list(tile),
                                "title": c.title,
                                "date": c.date,
                                "media_type": c.media_type,
                                "poster_path": c.poster_path,
                            }
                            for tile, c in zip(ordered_visible_tiles(), selected)
                        ],
                    }
                )
                print(f"{name}: {target.name} newest={selected[0].title} ({selected[0].date})")
            except (CoverError, OSError) as exc:
                failures.append({"folder": name, "error": str(exc)})
                print(f"{name}: FAILED - {exc}", file=sys.stderr)

    report = {
        "generated_at": today,
        "scale": scale,
        "requested": len(config["folders"]),
        "succeeded": len(results),
        "failed": len(failures),
        "results": results,
        "failures": failures,
    }
    if getattr(args, "report", None):
        _json_write(args.report, report)
    if failures and getattr(args, "require_all", False):
        return 1
    return 0


def validate_cover(path: Path, *, scale: int = 1) -> dict[str, Any]:
    if not path.is_file():
        raise CoverError(f"missing cover: {path.name}")
    try:
        with Image.open(path) as image:
            image.load()
            fmt = image.format
            size = image.size
            mode = image.mode
    except (OSError, ValueError) as exc:
        raise CoverError(f"unreadable cover: {path.name}") from exc
    if fmt != "JPEG":
        raise CoverError(f"{path.name} is not JPEG")
    if size != (WIDTH * scale, HEIGHT * scale):
        raise CoverError(f"{path.name} has size {size}, expected {(WIDTH * scale, HEIGHT * scale)}")
    if mode not in {"RGB", "L"}:
        raise CoverError(f"{path.name} is not RGB")
    return {"file": path.name, "size": list(size), "mode": mode, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _run_validate(args) -> int:
    config = load_config(require_assets=False)
    directory = Path(args.directory)
    results = []
    missing = []
    for folder in config["folders"]:
        path = directory / str(folder["file"])
        try:
            results.append(validate_cover(path))
        except CoverError as exc:
            missing.append(str(exc))
    report = {
        "directory": str(directory),
        "expected": len(config["folders"]),
        "valid": len(results),
        "missing": missing,
        "files": results,
    }
    _json_write(directory.parent / "validation.json", report)
    print(json.dumps(report, indent=2))
    if missing and not args.allow_missing:
        return 1
    return 0


def _run_sample(args) -> int:
    config = load_config()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    images: list[tuple[str, Image.Image]] = []
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    today = date.today().isoformat()

    if getattr(args, "live", False):
        key = load_api_key(key_file=getattr(args, "api_key_file", None))
        cache = Path(args.cache_dir) if getattr(args, "cache_dir", None) else None
        client = TmdbClient(key, cache_dir=cache)
        for folder in config["folders"]:
            name = folder["folder"]
            try:
                selected = select_folder_posters(client, folder, today)
                posters = [
                    poster_from_bytes(client.poster_bytes_for(c.poster_path), source=name)
                    for c in selected[: required_poster_count()]
                ]
                image = render_cover(folder, posters)
                digest = write_cover_atomic(output_dir / str(folder["file"]), image)
                images.append((name, image))
                results.append(
                    {
                        "folder": name,
                        "file": folder["file"],
                        "sha256": digest,
                        "newest": selected[0].title,
                        "newest_date": selected[0].date,
                        "posters": [
                            {
                                "tile": list(tile),
                                "title": c.title,
                                "date": c.date,
                                "media_type": c.media_type,
                                "poster_path": c.poster_path,
                            }
                            for tile, c in zip(ordered_visible_tiles(), selected)
                        ],
                    }
                )
                print(f"{name}: {folder['file']} newest={selected[0].title} ({selected[0].date})")
            except (CoverError, OSError) as exc:
                failures.append({"folder": name, "error": str(exc)})
                print(f"{name}: FAILED - {exc}", file=sys.stderr)
    else:
        selection = load_selection_record(args.selection)
        poster_cache = Path(args.poster_cache) if args.poster_cache else None
        for folder in config["folders"]:
            name = folder["folder"]
            try:
                if name not in selection:
                    raise CoverError(f"{name} is absent from the selection record.")
                image, used = render_folder_offline(
                    folder,
                    selection[name],
                    poster_cache=poster_cache,
                    label_mode="overlay",
                    scale=1,
                )
                digest = write_cover_atomic(output_dir / str(folder["file"]), image)
                images.append((name, image))
                results.append(
                    {"folder": name, "file": folder["file"], "sha256": digest, "posters": used}
                )
                print(f"{name}: {folder['file']}")
            except (CoverError, OSError) as exc:
                failures.append({"folder": name, "error": str(exc)})
                print(f"{name}: FAILED - {exc}", file=sys.stderr)

    if images:
        contact = _contact_sheet(images, columns=5, thumb=(280, 158))
        contact.save(output_dir / "contact-sheet.jpg", format="JPEG", quality=90, optimize=True)

        reference_path = REFERENCE_DIR / "folder-np-new.png"
        if reference_path.is_file():
            reference = Image.open(reference_path).convert("RGB")
            sample_name, sample = images[0]
            canvas = Image.new("RGB", (WIDTH, HEIGHT * 2 + 12), (24, 24, 24))
            canvas.paste(reference, (0, 0))
            canvas.paste(sample, (0, HEIGHT + 12))
            canvas.save(output_dir / "reference-vs-output.jpg", format="JPEG", quality=92)

    report = {
        "generated_at": today,
        "mode": "live" if getattr(args, "live", False) else "recorded-selection",
        "requested": len(config["folders"]),
        "succeeded": len(results),
        "failed": len(failures),
        "results": results,
        "failures": failures,
    }
    _json_write(output_dir / "sample-report.json", report)
    print(f"samples: {len(results)} rendered, {len(failures)} failed")
    return 0 if not failures else 1


def _contact_sheet(
    images: Sequence[tuple[str, Image.Image]],
    *,
    columns: int = 5,
    thumb: tuple[int, int] = (280, 158),
    pad: int = 8,
) -> Image.Image:
    rows = math.ceil(len(images) / columns)
    width = columns * thumb[0] + (columns + 1) * pad
    height = rows * thumb[1] + (rows + 1) * pad
    sheet = Image.new("RGB", (width, height), (16, 16, 16))
    for index, (_, image) in enumerate(images):
        col = index % columns
        row = index // columns
        x = pad + col * (thumb[0] + pad)
        y = pad + row * (thumb[1] + pad)
        sheet.paste(image.resize(thumb, Image.Resampling.LANCZOS), (x, y))
    return sheet


def _run_fake_art_proof(args) -> int:
    # Ten visually distinct synthetic posters (test fixtures only).
    posters = []
    for index in range(required_poster_count()):
        image = Image.new("RGB", (342, 513))
        px = image.load()
        for y in range(513):
            for x in range(342):
                px[x, y] = (
                    (index * 37 + x) % 256,
                    (index * 53 + y) % 256,
                    (index * 71 + x + y) % 256,
                )
        posters.append(image)
    field = build_field(posters, scale=1)
    field.save(args.image)
    # Compare each visible tile interior against the exact fitted poster.
    tiles = []
    ok = True
    for tile, poster in zip(ordered_visible_tiles(), posters):
        col, row = tile
        x0, y0, x1, y1 = tile_rect(col, row)
        ss = SUPERSAMPLE
        px0, py0 = round(x0 * ss), round(y0 * ss)
        px1, py1 = round(x1 * ss), round(y1 * ss)
        size = (max(1, px1 - px0), max(1, py1 - py0))
        expected = fit_poster(poster, size)
        fx0 = max(0, px0)
        fy0 = max(0, py0)
        fx1 = min(field.width, px0 + size[0])
        fy1 = min(field.height, py0 + size[1])
        crop = field.crop((fx0, fy0, fx1, fy1))
        expected = expected.crop(
            (fx0 - px0, fy0 - py0, fx0 - px0 + crop.width, fy0 - py0 + crop.height)
        )
        size = crop.size
        # Ignore rounded-corner pixels: compare the central 80% box.
        m = int(min(size) * 0.1)
        a = crop.crop((m, m, size[0] - m, size[1] - m))
        b = expected.crop((m, m, size[0] - m, size[1] - m))
        pa, pb = a.load(), b.load()
        max_delta = 0
        for yy in range(a.size[1]):
            for xx in range(a.size[0]):
                for c in range(3):
                    max_delta = max(max_delta, abs(pa[xx, yy][c] - pb[xx, yy][c]))
        good = max_delta <= 2
        ok = ok and good
        tiles.append({"tile": list(tile), "max_channel_delta": max_delta, "within_2": good})
    report = {
        "fixture": "synthetic (test only; never part of a cover build)",
        "tiles_checked": len(tiles),
        "all_tiles_are_supplied_posters": ok,
        "tiles": tiles,
        "note": (
            "The only code path that writes poster pixels pastes the supplied "
            "poster image into its tile; no reference or baked-in art is read."
        ),
    }
    _json_write(args.report, report)
    print(json.dumps({k: report[k] for k in ("tiles_checked", "all_tiles_are_supplied_posters")}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
