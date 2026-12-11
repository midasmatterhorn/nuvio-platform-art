"""Exact renderer and live-poster selection for the two critic ranking covers.

The poster wall follows the audited live collection-cover reference
(``fixtures/reference-contract.json``): 2:3 tiles at 21.9 degrees in a 4x3
staggered grid and a title block whose last baseline sits at 87.3% of the
canvas. The canvas, left scrim, orange dot, Avenir Next Heavy title and JPEG
settings are retained from the previous ranking design. Only the twelve poster
bitmaps are replaceable at run time.
"""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from PIL import Image, ImageDraw, ImageFont, ImageOps

# --- Design contract (reference collection-cover wall) ----------------------
# The poster wall now matches the live "New Releases" / "Trending Now" /
# "Top Rated on IMDb" family: 2:3 cards whose long edges sit at -21.9 degrees
# (PIL rotate +21.9), a 4x3 staggered grid, and a title block anchored by its
# last baseline at 87.3% of the canvas height. The old ranking design used
# 270x370 tiles, +13 degrees and a 75% single-line baseline.
# Measurements and provenance: audit/reference-geometry.json.
CANVAS = (1400, 788)
BACKGROUND = (12, 12, 12, 255)
TILE_SIZE = (297, 446)          # 148.5 x 222.8 at 700w, doubled
TILE_RADIUS = 16                # 8 px at 700w, doubled
TILE_ROTATION = 21.9            # PIL degrees; long tile edges measure -21.9
TILE_COUNT = 12
COLUMNS = 4
ROWS = 3
# Centre-to-centre grid vectors in canvas space. Rows run down the rotated
# tile's long axis; columns keep the reference's ~63 px brick stagger at 700w.
COLUMN_STEP = (348.4, -3.6)
ROW_STEP = (176.6, 439.2)
GRID_ANCHOR = (753.4, 372.8)    # centre of the middle column / middle row
VEIL_SOLID_WIDTH = 200
VEIL_START_ALPHA = 245
VEIL_MIN_ALPHA = 50
VEIL_SLOPE = 0.25
TITLE_X = 125
TITLE_BASELINE_FRACTION = 0.873  # last line's baseline / canvas height
TITLE_BASELINE_Y = round(TITLE_BASELINE_FRACTION * CANVAS[1])  # 688
TITLE_FONT_PATH = "/System/Library/Fonts/Avenir Next.ttc"
TITLE_FONT_SIZE = 70
TITLE_FONT_INDEX = 8
TITLE_SPACING = 0
DOT_CENTRE_X = 89
DOT_RADIUS = 12
DOT_FILL = (245, 169, 0, 255)
JPEG_QUALITY = 93
JPEG_OPTIMIZE = True

TITLES = {
    "rotten-tomatoes": "Rotten Tomatoes",
    "metacritic": "Metacritic",
}

# The title is the only design element that needs the proprietary Avenir Next
# font (macOS only). ``assets/title-<cover>.png`` stores the exact grayscale
# glyph coverage rendered from that font, so the same pixels can be composited
# on Linux without licensing or shipping the font. The masks are proven pixel
# identical to drawing the font directly (tests/test_core.py).
ASSETS = Path(__file__).resolve().parent / "assets"
TITLE_MASKS = {cover: ASSETS / f"title-{cover}.png" for cover in TITLES}
TITLE_MASK_VERSION = 1

POSTERS_PER_COVER = TILE_COUNT
MIN_POSTER_SIDE = 200
MAX_POSTER_BYTES = 20 * 1024 * 1024
USER_AGENT = "nuvio-ranking-live-refresh/1.0"

# TMDB is used only to verify release status/type for titles the source dates
# with a year only. Authentication is read from ``TMDB_API_KEY`` (environment
# or repository secret) and is never accepted as an argument, stored, or
# written to any report. ``TMDB_API_BASE`` exists for compatible mirrors.
TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_TIMEOUT = 15.0
STATS_KEYS = (
    "evaluated",
    "excluded_incomplete",
    "excluded_duplicate",
    "excluded_non_movie_type",
    "excluded_unknown_date",
    "excluded_future",
    "excluded_unverified_same_year",
    "excluded_unresolved_same_year",
    "excluded_non_movie_tmdb",
    "excluded_not_released",
    "excluded_unverified_type",
    "resolved_tmdb",
    "selected",
)

# The Rotten Tomatoes source is the public repository's live verified catalog,
# refreshed by the catalog job in the same repository. It is never a vendored
# snapshot: every run reads the file in the checkout so a newer catalog is used
# automatically. Only files inside this directory are accepted.
REPO_VERIFIED_CATALOG_DIR = ("verified-catalogs", "catalog", "movie")


# --- Errors ------------------------------------------------------------------
class RefreshError(RuntimeError):
    """A failure whose message is safe to print (no URLs, no credentials)."""


# --- Rendering ---------------------------------------------------------------
def tile_center(index: int) -> tuple[float, float]:
    """Centre of one tile on the canvas, in the reference staggered grid."""
    column = index % COLUMNS
    row = index // COLUMNS
    return (
        GRID_ANCHOR[0] + (column - 1) * COLUMN_STEP[0] + (row - 1) * ROW_STEP[0],
        GRID_ANCHOR[1] + (column - 1) * COLUMN_STEP[1] + (row - 1) * ROW_STEP[1],
    )


def tile_paste_position(index: int, rotated_size: tuple[int, int]) -> tuple[int, int]:
    """Top-left destination for a rotated tile whose centre is ``tile_center``."""
    centre_x, centre_y = tile_center(index)
    return (
        round(centre_x - rotated_size[0] / 2),
        round(centre_y - rotated_size[1] / 2),
    )


def veil_alpha(x: int) -> int:
    """The left-to-right scrim alpha used by the original cover."""
    if x < VEIL_SOLID_WIDTH:
        return VEIL_START_ALPHA
    return max(VEIL_MIN_ALPHA, int(VEIL_START_ALPHA - (x - VEIL_SOLID_WIDTH) * VEIL_SLOPE))


def _title_lines(cover: str) -> str:
    if cover == "rotten-tomatoes":
        return "Rotten\nTomatoes"
    return TITLES[cover]


def title_mask_from_font(
    cover: str,
    *,
    font_path: str | Path = TITLE_FONT_PATH,
    font_size: int = TITLE_FONT_SIZE,
    font_index: int = TITLE_FONT_INDEX,
    spacing: int = TITLE_SPACING,
) -> Image.Image:
    """Render a title mask anchored by its last line's baseline.

    The reference design bottom-anchors the title block: the last line sits on
    ``TITLE_BASELINE_Y`` (87.3% of the canvas). Drawing at the top and measuring
    the glyph box makes single-line and two-line titles share that baseline.
    """
    if cover not in TITLES:
        raise RefreshError(f"unknown cover: {cover}")
    path = Path(font_path)
    if not path.is_file():
        raise RefreshError(
            "the Avenir Next title font is missing; title masks can only be "
            "generated on a machine with the licensed font"
        )
    scratch = Image.new("L", CANVAS, 0)
    try:
        font = ImageFont.truetype(str(path), font_size, index=font_index)
        ImageDraw.Draw(scratch).multiline_text(
            (0, 0),
            _title_lines(cover),
            font=font,
            fill=255,
            spacing=spacing,
        )
    except Exception:
        raise RefreshError("the title font could not be loaded or rendered") from None
    box = scratch.getbbox()
    if box is None:
        raise RefreshError("the title font rendered no visible glyphs")
    glyphs = scratch.crop(box)
    mask = Image.new("L", CANVAS, 0)
    mask.paste(glyphs, (TITLE_X, TITLE_BASELINE_Y - glyphs.height))
    return mask


def render_title_mask(cover: str, **kwargs: Any) -> Image.Image:
    """Exact grayscale glyph coverage for one cover's title.

    This is the only operation that needs Avenir Next. It runs on macOS or any
    machine where a licensed copy of the font is available; the resulting mask
    is committed under ``assets/`` and used by Linux/CI at runtime.
    """
    return title_mask_from_font(cover, **kwargs)


def first_line_band(mask: Image.Image) -> tuple[int, int]:
    """Vertical band (top, bottom) of the first text line in a title mask."""
    box = mask.getbbox()
    if box is None:
        raise RefreshError("the title mask is empty")
    left, top, right, bottom = box
    inside = False
    band_top = top
    for y in range(top, bottom):
        row_has_ink = mask.crop((left, y, right, y + 1)).getbbox() is not None
        if row_has_ink and not inside:
            inside = True
            band_top = y
        elif not row_has_ink and inside:
            return band_top, y
    return band_top, bottom


def load_title_mask(cover: str, path: str | Path | None = None) -> Image.Image:
    """Load a committed title coverage mask, validating canvas and mode."""
    if cover not in TITLES:
        raise RefreshError(f"unknown cover: {cover}")
    mask_path = Path(path) if path is not None else TITLE_MASKS[cover]
    if not mask_path.is_file():
        raise RefreshError(
            "title mask is missing; regenerate it with the licensed font on macOS "
            "(python refresh.py build-masks)"
        )
    try:
        with Image.open(mask_path) as source:
            if source.mode != "L" or source.size != CANVAS:
                raise RefreshError("title mask has the wrong mode or canvas size")
            return source.copy()
    except RefreshError:
        raise
    except Exception:
        raise RefreshError("title mask is not a readable image") from None


def _apply_title_mask(canvas: Image.Image, mask: Image.Image) -> Image.Image:
    """Composite the committed mask exactly as the font would have drawn it.

    ``Image.composite`` reproduces Pillow's source-over rounding for text, so
    this is byte-identical to ``multiline_text`` on the same canvas.
    """
    if mask.mode != "L" or mask.size != CANVAS:
        raise RefreshError("title mask has the wrong mode or canvas size")
    target = canvas.convert("RGB")
    white = Image.new("RGB", CANVAS, (255, 255, 255))
    return Image.composite(white, target, mask)


def render_cover(
    posters: Sequence[Image.Image],
    cover: str,
    *,
    text_mask: Image.Image | None = None,
    text_mode: str = "auto",
    font_path: str | Path | None = None,
) -> Image.Image:
    """Compose one 1400x788 cover from twelve RGB/any-mode posters.

    The wall uses the reference collection-cover geometry (21.9-degree 2:3
    cards in a 4x3 staggered grid). The title is bottom-anchored at 87.3% and
    the orange dot is centred on its first line, as in the live reference.

    Title text is drawn from the committed coverage mask by default. Passing
    ``text_mode="font"`` renders the same anchored mask from Avenir Next; both
    paths are pixel-identical and are covered by tests.
    """
    if cover not in TITLES:
        raise ValueError(f"unknown cover: {cover}")
    if len(posters) < POSTERS_PER_COVER:
        raise ValueError(
            f"{cover} needs {POSTERS_PER_COVER} posters, got {len(posters)}"
        )
    if text_mode not in {"auto", "mask", "font"}:
        raise ValueError(f"unknown text mode: {text_mode}")

    width, height = CANVAS
    canvas = Image.new("RGBA", (width, height), BACKGROUND)

    for index in range(TILE_COUNT):
        fitted = ImageOps.fit(
            posters[index].convert("RGB"),
            TILE_SIZE,
            method=Image.Resampling.LANCZOS,
        )
        mask = Image.new("L", fitted.size)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, TILE_SIZE[0] - 1, TILE_SIZE[1] - 1),
            radius=TILE_RADIUS,
            fill=255,
        )
        tile = fitted.convert("RGBA")
        tile.putalpha(mask)
        tile = tile.rotate(
            TILE_ROTATION,
            resample=Image.Resampling.BICUBIC,
            expand=True,
        )
        canvas.alpha_composite(tile, tile_paste_position(index, tile.size))

    veil = Image.new("RGBA", CANVAS, (0, 0, 0, 0))
    veil_mask = Image.new("L", CANVAS)
    mask_draw = ImageDraw.Draw(veil_mask)
    for x in range(width):
        mask_draw.line((x, 0, x, height), fill=veil_alpha(x))
    veil.putalpha(veil_mask)
    canvas = Image.alpha_composite(canvas, veil)

    mask = text_mask
    if mask is None:
        if text_mode != "font":
            try:
                mask = load_title_mask(cover)
            except RefreshError:
                if text_mode == "mask":
                    raise
                if font_path is None and not Path(TITLE_FONT_PATH).is_file():
                    raise
        if mask is None:
            mask = title_mask_from_font(
                cover, font_path=font_path or TITLE_FONT_PATH
            )

    band_top, band_bottom = first_line_band(mask)
    dot_centre_y = round((band_top + band_bottom) / 2)
    draw = ImageDraw.Draw(canvas)
    draw.ellipse(
        (
            DOT_CENTRE_X - DOT_RADIUS,
            dot_centre_y - DOT_RADIUS,
            DOT_CENTRE_X + DOT_RADIUS,
            dot_centre_y + DOT_RADIUS,
        ),
        fill=DOT_FILL,
    )
    return _apply_title_mask(canvas, mask)


def save_cover(image: Image.Image, destination: Path) -> None:
    """Save with the original encoder settings, atomically."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=destination.name + ".", suffix=".tmp", dir=str(destination.parent)
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        image.save(temp_path, format="JPEG", quality=JPEG_QUALITY, optimize=JPEG_OPTIMIZE)
        os.replace(temp_path, destination)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def jpeg_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=JPEG_OPTIMIZE)
    return buffer.getvalue()


# --- Selection ---------------------------------------------------------------
@dataclass(frozen=True)
class Selection:
    index: int
    meta: Mapping[str, Any]
    release_date: date | None
    release_year: int
    precision: str  # "day" or "year"
    date_source: str = "source"  # "source" or "tmdb"
    type_source: str = "catalog"  # "catalog" or "tmdb"
    tmdb_id: int | None = None

    @property
    def identifier(self) -> str:
        return str(self.meta.get("id") or "")

    @property
    def name(self) -> str:
        return str(self.meta.get("name") or "")

    @property
    def poster_url(self) -> str:
        return str(self.meta.get("poster") or "")


@dataclass(frozen=True)
class TMDBMovie:
    """A resolved TMDB movie record; never contains credentials."""

    tmdb_id: int | None
    media_type: str
    release_date: date | None
    released: bool


def _parse_day(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_year(value: Any) -> int | None:
    """Read a year from a source date field only (never from the title)."""
    match = re.search(r"\b((?:18|19|20|21)\d{2})\b", str(value or ""))
    if match:
        return int(match.group(1))
    return None


def describe_release(meta: Mapping[str, Any]) -> tuple[date | None, int | None, str]:
    """Return (full date, year, precision) using the source's own date fields.

    The title is deliberately never inspected: a year in a movie name (for
    example "Blade Runner 2049") is not release evidence.
    """
    released = _parse_day(meta.get("released"))
    if released is not None:
        return released, released.year, "day"
    info_day = _parse_day(meta.get("releaseInfo"))
    if info_day is not None:
        return info_day, info_day.year, "day"
    year = _parse_year(meta.get("releaseInfo"))
    if year is None:
        year = _parse_year(meta.get("released"))
    if year is not None:
        return None, year, "year"
    return None, None, "unknown"


class TMDBResolver:
    """Read-only TMDB lookup by IMDb id. The key is never logged or reported.

    A title is only accepted when TMDB returns exactly one movie (and no TV
    record), the movie's status is ``Released``, and it has a parseable release
    date. Transient or ambiguous lookups return ``None`` so the caller can
    conservatively exclude the title instead of guessing.
    """

    def __init__(
        self,
        api_key: str,
        *,
        api_base: str | None = None,
        timeout: float = TMDB_TIMEOUT,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise RefreshError("TMDB_API_KEY is missing or empty")
        self._api_key = api_key.strip()
        self._api_base = str(api_base or TMDB_API_BASE).rstrip("/")
        self._timeout = float(timeout)
        self.lookups = 0
        self.errors = 0

    def __repr__(self) -> str:  # never include the key or the full URL
        return "TMDBResolver()"

    @classmethod
    def from_env(cls, **kwargs: Any) -> "TMDBResolver":
        key = os.environ.get("TMDB_API_KEY")
        if not key or not key.strip():
            raise RefreshError("TMDB_API_KEY is not set in the environment")
        api_base = os.environ.get("TMDB_API_BASE") or kwargs.pop("api_base", None)
        return cls(key, api_base=api_base, **kwargs)

    def _get(self, path: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        query = dict(params)
        query["api_key"] = self._api_key
        url = (
            f"{self._api_base}/{path.lstrip('/')}?"
            + urllib.parse.urlencode(query)
        )
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                payload = json.loads(response.read(4 * 1024 * 1024))
        except Exception as exc:  # noqa: BLE001 - the URL carries the key
            self.errors += 1
            raise RefreshError(f"TMDB request failed ({type(exc).__name__})") from None
        if not isinstance(payload, Mapping):
            self.errors += 1
            raise RefreshError("TMDB returned an unexpected response")
        return payload

    def resolve(self, imdb_id: str) -> TMDBMovie | None:
        identifier = str(imdb_id or "").strip()
        if not identifier.startswith("tt"):
            return None
        self.lookups += 1
        try:
            found = self._get(
                f"find/{urllib.parse.quote(identifier, safe='')}",
                {"external_source": "imdb_id", "language": "en-US"},
            )
            movies = found.get("movie_results") or []
            series = found.get("tv_results") or []
            if not isinstance(movies, list) or not isinstance(series, list):
                return None
            if len(movies) != 1 or series:
                return None
            tmdb_id = movies[0].get("id") if isinstance(movies[0], Mapping) else None
            if isinstance(tmdb_id, bool) or not isinstance(tmdb_id, int) or tmdb_id <= 0:
                return None
            detail = self._get(
                f"movie/{tmdb_id}",
                {"language": "en-US"},
            )
        except RefreshError:
            return None
        if detail.get("id") not in (None, tmdb_id):
            return None
        release = _parse_day(detail.get("release_date"))
        if release is None:
            release = _parse_day(movies[0].get("release_date"))
        released = str(detail.get("status") or "").strip().lower() == "released"
        return TMDBMovie(
            tmdb_id=tmdb_id,
            media_type="movie",
            release_date=release,
            released=released,
        )


def _resolve_tmdb(resolver: Any, identifier: str) -> TMDBMovie | None:
    """Call a resolver defensively; a lookup failure is not a release."""
    if resolver is None:
        return None
    try:
        resolve = getattr(resolver, "resolve", None)
        if not callable(resolve):
            return None
        result = resolve(identifier)
    except Exception:  # noqa: BLE001 - never let a lookup leak or abort a cover
        return None
    return result if isinstance(result, TMDBMovie) else None


def _sort_key(item: tuple[int, Selection]) -> tuple[int, int]:
    order, selection = item
    if selection.release_date is not None:
        stamp = selection.release_date.toordinal()
    else:
        stamp = date(selection.release_year, 1, 1).toordinal()
    return (-stamp, order)


def select_latest_releases(
    metas: Iterable[Mapping[str, Any]],
    *,
    today: date,
    count: int = POSTERS_PER_COVER,
    resolver: Any = None,
    stats: dict[str, int] | None = None,
) -> list[Selection]:
    """Newest genuinely released movies from one folder's own source.

    Rules:
    * the title is never used as date evidence; only ``released`` /
      ``releaseInfo`` identify a date;
    * a source-provided day is accepted only when it is not in the future;
    * a year-only entry from a past year is necessarily released;
    * a year-only entry from the current year is ambiguous: it is kept only
      when an authenticated TMDB lookup proves it is a released movie with an
      exact date not in the future. Without TMDB (or without a match) it is
      excluded — never assumed released;
    * entries explicitly typed as anything but ``movie`` are rejected, and a
      TMDB match must be a movie, never a TV/series record;
    * one entry per source id and one entry per poster URL;
    * newest first, then original source order;
    * fewer than ``count`` usable titles is an error, never a padded cover.
    """
    if count < 1:
        raise ValueError("count must be positive")

    counters = stats if stats is not None else {}
    for key in STATS_KEYS:
        counters.setdefault(key, 0)

    seen_ids: set[str] = set()
    seen_posters: set[str] = set()
    picked: list[tuple[int, Selection]] = []

    for index, meta in enumerate(metas):
        counters["evaluated"] += 1
        if not isinstance(meta, Mapping):
            counters["excluded_incomplete"] += 1
            continue
        identifier = str(meta.get("id") or "").strip()
        poster = str(meta.get("poster") or "").strip()
        if not identifier or not str(meta.get("name") or "").strip():
            counters["excluded_incomplete"] += 1
            continue
        if not poster.lower().startswith(("https://", "http://")):
            counters["excluded_incomplete"] += 1
            continue
        if identifier in seen_ids or poster in seen_posters:
            counters["excluded_duplicate"] += 1
            continue

        type_value = meta.get("type")
        has_explicit_type = bool(str(type_value or "").strip())
        if has_explicit_type and str(type_value).strip().lower() != "movie":
            counters["excluded_non_movie_type"] += 1
            continue

        release, year, precision = describe_release(meta)
        if precision == "unknown" or year is None:
            counters["excluded_unknown_date"] += 1
            continue

        date_source = "source"
        type_source = "catalog" if has_explicit_type else "unverified"
        tmdb_id: int | None = None
        if precision == "day":
            assert release is not None
            if release > today:
                counters["excluded_future"] += 1
                continue
        else:
            if year > today.year:
                counters["excluded_future"] += 1
                continue
            if year == today.year:
                if resolver is None:
                    counters["excluded_unverified_same_year"] += 1
                    continue
                resolution = _resolve_tmdb(resolver, identifier)
                if resolution is None:
                    counters["excluded_unresolved_same_year"] += 1
                    continue
                if resolution.media_type != "movie":
                    counters["excluded_non_movie_tmdb"] += 1
                    continue
                if not resolution.released:
                    counters["excluded_not_released"] += 1
                    continue
                if resolution.release_date is None:
                    counters["excluded_unresolved_same_year"] += 1
                    continue
                if resolution.release_date > today:
                    counters["excluded_future"] += 1
                    continue
                release = resolution.release_date
                year = release.year
                precision = "day"
                date_source = "tmdb"
                type_source = "tmdb"
                tmdb_id = resolution.tmdb_id
                counters["resolved_tmdb"] += 1

        seen_ids.add(identifier)
        seen_posters.add(poster)
        picked.append(
            (
                index,
                Selection(
                    index=index,
                    meta=meta,
                    release_date=release,
                    release_year=year,
                    precision=precision,
                    date_source=date_source,
                    type_source=type_source,
                    tmdb_id=tmdb_id,
                ),
            )
        )

    picked.sort(key=_sort_key)

    selected: list[Selection] = []
    for _, selection in picked:
        if selection.type_source == "unverified" and resolver is not None:
            resolution = _resolve_tmdb(resolver, selection.identifier)
            if resolution is None or resolution.media_type != "movie":
                counters["excluded_unverified_type"] += 1
                continue
            selection = replace(selection, type_source="tmdb", tmdb_id=resolution.tmdb_id)
        selected.append(selection)
        if len(selected) == count:
            break

    counters["selected"] = len(selected)
    if len(selected) < count:
        raise RefreshError(
            f"source returned only {len(selected)} usable released posters; "
            f"{count} are required"
        )
    return selected



# --- Poster transport --------------------------------------------------------
def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).netloc
    except ValueError:
        return "(invalid host)"


def _read_limited(response: Any) -> bytes:
    data = response.read(MAX_POSTER_BYTES + 1)
    if len(data) > MAX_POSTER_BYTES:
        raise RefreshError("poster payload exceeds the size limit")
    return data


def fetch_poster_payload(url: str, *, timeout: float = 20.0) -> bytes:
    """Download a poster payload and validate that it is a real bitmap."""
    if not url.lower().startswith(("https://", "http://")):
        raise RefreshError("poster URL is not http(s)")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = _read_limited(response)
    except RefreshError:
        raise
    except Exception as exc:  # noqa: BLE001 - redacted intentionally
        raise RefreshError(
            f"poster download failed from {_host(url)} ({type(exc).__name__})"
        ) from None

    try:
        image = Image.open(io.BytesIO(payload))
        image.load()
    except Exception:
        raise RefreshError(f"poster from {_host(url)} is not a decodable image") from None

    if image.format not in {"JPEG", "PNG", "WEBP"}:
        raise RefreshError(f"poster from {_host(url)} uses unsupported format")
    if image.width < MIN_POSTER_SIDE or image.height < MIN_POSTER_SIDE:
        raise RefreshError(
            f"poster from {_host(url)} is too small ({image.width}x{image.height})"
        )
    return payload


def fetch_poster(url: str, *, timeout: float = 20.0) -> Image.Image:
    """Download a validated poster and return it as RGB pixels."""
    payload = fetch_poster_payload(url, timeout=timeout)
    return Image.open(io.BytesIO(payload)).convert("RGB")


# --- Sources -----------------------------------------------------------------
def load_bindings(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    bindings = data.get("bindings")
    if isinstance(bindings, dict):
        return {str(key): dict(value) for key, value in bindings.items()}
    if isinstance(bindings, list):
        result: dict[str, dict[str, Any]] = {}
        for entry in bindings:
            folder_id = str(entry.get("folder_id") or "")
            if not folder_id:
                raise RefreshError("binding without folder_id")
            result[folder_id] = dict(entry)
        return result
    raise RefreshError("bindings file has no bindings")


def load_source_map(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise RefreshError("source map is not a list of folders")
    return {str(folder.get("folder_id")): folder for folder in data}


def _source_entries(folder: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    sources = folder.get("sources")
    return [s for s in sources if isinstance(s, Mapping)] if isinstance(sources, list) else []


def validate_binding(folder: Mapping[str, Any], binding: Mapping[str, Any]) -> None:
    """Fail when a binding no longer describes the live folder source."""
    folder_id = str(folder.get("folder_id"))
    labels = folder.get("labels") if isinstance(folder.get("labels"), Mapping) else {}
    live_labels = {str(value).lower() for value in labels.values()}
    expected_label = binding.get("label")
    if expected_label and live_labels and str(expected_label).lower() not in live_labels:
        raise RefreshError(f"{folder_id}: binding label does not match the folder")

    entries = _source_entries(folder)
    addon_matches = [
        entry for entry in entries if str(entry.get("addonId") or "") == binding.get("addon_id")
    ]
    if not addon_matches:
        raise RefreshError(f"{folder_id}: bound addon is not a live source")

    wanted_catalog = binding.get("catalog_id")
    if wanted_catalog:
        live_catalog = next(
            (str(entry.get("catalogId")) for entry in addon_matches if entry.get("catalogId")),
            None,
        )
        if live_catalog is not None and live_catalog != wanted_catalog:
            raise RefreshError(f"{folder_id}: bound catalog id is stale")


def load_local_catalog(
    path: Path, *, expected_catalog_id: str | None = None
) -> tuple[list[Mapping[str, Any]], dict[str, Any]]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RefreshError("verified catalog is missing") from None
    except ValueError:
        raise RefreshError("verified catalog is not valid JSON") from None
    metas = payload.get("metas")
    if not isinstance(metas, list):
        raise RefreshError("verified catalog has no metas")
    catalog_id = Path(path).stem
    if expected_catalog_id is not None and catalog_id != expected_catalog_id:
        raise RefreshError("verified catalog id does not match the binding")
    return metas, {"kind": "repo_verified_catalog", "catalog_id": catalog_id}


# --- Addon transport (credential-safe) --------------------------------------
_SECRET_PATTERNS = (
    re.compile(r"https?://[^\s\"']*(?:/sl_[A-Za-z0-9]+|apikey=|api_key=)[^\s\"']*"),
    re.compile(
        r"(?i)([?&](?:token|key|apikey|api_key|password|secret|auth)=)[^\s&#\"']+"
    ),
)


def redact(text: str) -> str:
    """Remove anything that could carry an addon or API credential."""
    cleaned = str(text)
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            cleaned = pattern.sub(r"\1[redacted]", cleaned)
        else:
            cleaned = pattern.sub("[redacted]", cleaned)
    return cleaned


def _request_manifest(url: str, timeout: float = 8.0) -> Mapping[str, Any] | None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read(2 * 1024 * 1024))
    except Exception:
        return None
    return payload if isinstance(payload, Mapping) else None


def resolve_addon_manifest_url(
    addon_id: str,
    repo_root: Path | None = None,
    *,
    explicit_url: str | None = None,
    manifest_loader: Any = _request_manifest,
) -> str:
    """Resolve the private manifest URL for an addon id, without logging it.

    Only an in-memory explicit URL or the ``NUVIO_STREMLIST_MANIFEST_URL``
    environment variable is accepted. Local configuration files are never
    scanned: in the published repository this value exists only as the GitHub
    secret of the same name. The URL may carry a private key, so it is never
    written to reports, fixtures, logs, or error messages.
    """
    url = explicit_url or os.environ.get("NUVIO_STREMLIST_MANIFEST_URL")
    if not url:
        raise RefreshError(
            "the private addon URL is not configured; set NUVIO_STREMLIST_MANIFEST_URL"
        )
    manifest = manifest_loader(url)
    if not isinstance(manifest, Mapping) or manifest.get("id") != addon_id:
        raise RefreshError("the configured addon URL does not match the addon id")
    return url


def _catalog_base(manifest_url: str) -> str:
    base = manifest_url.rsplit("manifest.json", 1)[0]
    return base if base.endswith("/") else base + "/"


def load_addon_catalog(
    manifest_url: str,
    catalog_id: str,
    *,
    timeout: float = 30.0,
) -> tuple[list[Mapping[str, Any]], dict[str, Any]]:
    """Load one movie catalog through its addon manifest."""
    manifest = _request_manifest(manifest_url, timeout=timeout)
    if not manifest:
        raise RefreshError("addon manifest could not be read")
    catalogs = manifest.get("catalogs")
    catalog = next(
        (
            entry
            for entry in catalogs or []
            if isinstance(entry, Mapping) and str(entry.get("id")) == catalog_id
        ),
        None,
    )
    if catalog is None:
        raise RefreshError("addon does not expose the bound catalog")
    if catalog.get("type") not in {None, "movie"}:
        raise RefreshError("bound catalog is not a movie catalog")

    url = _catalog_base(manifest_url) + "catalog/movie/" + catalog_id + ".json"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read(20 * 1024 * 1024))
    except Exception as exc:
        raise RefreshError(
            f"addon catalog request failed ({type(exc).__name__})"
        ) from None
    metas = payload.get("metas") if isinstance(payload, Mapping) else None
    if not isinstance(metas, list):
        raise RefreshError("addon catalog response has no metas")
    return metas, {
        "kind": "addon_catalog",
        "catalog_id": catalog_id,
        "catalog_name": str(catalog.get("name") or ""),
    }


def resolve_repo_catalog_path(repo_root: Path, relative: str | Path) -> Path:
    """Resolve a binding path inside the repository's verified catalog dir.

    Refuses absolute paths, ``..`` traversal, symlinks, and any catalog outside
    ``verified-catalogs/catalog/movie``. The file is read from the checkout, so
    the newest catalog published by the catalog job is what gets selected.
    """
    base = Path(repo_root).resolve()
    catalog_dir = base.joinpath(*REPO_VERIFIED_CATALOG_DIR)
    candidate = Path(relative)
    if candidate.is_absolute():
        raise RefreshError("verified catalog binding must be repository-relative")
    if ".." in candidate.parts:
        raise RefreshError("verified catalog binding must not traverse directories")
    unresolved = base / candidate
    if unresolved.is_symlink():
        raise RefreshError("verified catalog file is missing or a symlink")
    resolved = unresolved.resolve()
    try:
        resolved.relative_to(catalog_dir.resolve())
    except ValueError:
        raise RefreshError("verified catalog binding is outside the verified catalog") from None
    if resolved.suffix.lower() != ".json":
        raise RefreshError("verified catalog binding is not a JSON file")
    if not resolved.is_file():
        raise RefreshError("verified catalog file is missing or a symlink")
    return resolved


def load_folder_catalog(
    repo_root: Path,
    folder: Mapping[str, Any],
    binding: Mapping[str, Any],
    *,
    explicit_addon_url: str | None = None,
    local_root: Path | None = None,
) -> tuple[list[Mapping[str, Any]], dict[str, Any]]:
    validate_binding(folder, binding)
    kind = binding.get("kind")
    if kind == "repo_verified_catalog":
        base = Path(repo_root) if local_root is None else Path(local_root)
        path = resolve_repo_catalog_path(base, str(binding["path"]))
        return load_local_catalog(path, expected_catalog_id=str(binding.get("catalog_id") or "") or None)
    if kind == "addon_catalog":
        url = resolve_addon_manifest_url(
            str(binding["addon_id"]),
            Path(repo_root),
            explicit_url=explicit_addon_url,
        )
        return load_addon_catalog(url, str(binding["catalog_id"]))
    raise RefreshError("binding uses an unknown source kind")


# --- Reporting ---------------------------------------------------------------
def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def selection_record(selection: Selection, position: int) -> dict[str, Any]:
    return {
        "position": position,
        "id": selection.identifier,
        "name": selection.name,
        "type": "movie",
        "release": (
            selection.release_date.isoformat()
            if selection.release_date is not None
            else str(selection.release_year)
        ),
        "release_precision": selection.precision,
        "release_year": selection.release_year,
        "release_source": selection.date_source,
        "verified_release": True,
        "type_source": selection.type_source,
        "tmdb_id": selection.tmdb_id,
        "source_index": selection.index,
    }


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, path)
