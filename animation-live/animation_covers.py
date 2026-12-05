"""Standalone refresh for the 15 live anime/cartoon Nuvio cover collages.

The current covers were produced by ``work/build_consistent_covers.py``.  This
module keeps that layout byte-for-byte and changes only the twelve poster
tiles.  Posters are real TMDB artwork for recently released titles that match
each folder's live sources (vendored in ``reference/live-folders.json``).

The directory is self-contained: it reads no Nuvio files, macOS-only paths or
fonts at refresh time.  Text labels are checked-in RGBA overlays generated once
from the original ``Avenir Next`` face; compositing them is byte-identical to
drawing the text with the font (proved by ``verify-design``).

Nothing in this module writes to Nuvio, uploads artwork, publishes a
repository, or generates show images.  The only network access is read-only
TMDB API/CDN traffic, and the API key is never printed or written.

Usage::

    python3 work/animation-live-refresh/animation_covers.py verify-reproduction
    python3 work/animation-live-refresh/animation_covers.py refresh
    python3 work/animation-live-refresh/animation_covers.py sample
    python3 work/animation-live-refresh/animation_covers.py verify-design
    python3 work/animation-live-refresh/animation_covers.py build-labels  # macOS dev only

The TMDB key is read from ``TMDB_API_KEY`` or from an explicit file named by
``ANIMATION_TMDB_KEY_FILE`` (or ``--api-key-file``).  There is no implicit
local-settings fallback.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, ImageStat


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "sources.json"
REFERENCE_DIR = BASE_DIR / "reference"
CURRENT_COVERS = REFERENCE_DIR / "current"
VENDORED_LIVE_MAP = REFERENCE_DIR / "live-folders.json"
VENDORED_MANIFEST = REFERENCE_DIR / "original-manifest.json"
CURRENT_COVERS_INDEX = REFERENCE_DIR / "current-covers.json"
ORIGINAL_POSTERS_INDEX = REFERENCE_DIR / "original-posters.json"
LABEL_ASSET_DIR = BASE_DIR / "assets" / "labels"
# Only used by the macOS-only `build-labels` / `verify-design` developer
# commands.  Normal rendering never needs it and Linux CI never touches it.
FONT_PATH = Path("/System/Library/Fonts/Avenir Next.ttc")
FONT_INDEX = 8

WIDTH, HEIGHT = 1400, 788
POSTER_COUNT = 12
TILE_SIZE = (270, 370)
TILE_RADIUS = 14
TILE_ROTATION = 13
TILE_ORIGIN = (290, -110)
TILE_STEP = (300, 340)
TILE_SKEW = 55
JPEG_QUALITY = 92
LOGO_MAX = (370, 135)
LOGO_POSITION_X = 75
DARK_LOGO_MEAN = 85
TEXT_FONT_START = 76
TEXT_FONT_MIN = 44
TEXT_MAX_WIDTH = 500

EXPECTED_FOLDER_COUNT = 15
REMOVED_FOLDERS = {"Boomerang", "JETIX"}
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/"
API_BASE = "https://api.themoviedb.org/3/"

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
# Configuration
# ---------------------------------------------------------------------------


def load_config(path: Path | None = None, *, require_assets: bool = True) -> dict[str, Any]:
    """Load the checked-in 15-folder configuration."""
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
    canvas = config.get("canvas") or {}
    if (canvas.get("width"), canvas.get("height")) != (WIDTH, HEIGHT):
        raise CoverError("Unexpected canvas geometry.")
    if config.get("poster_count") != POSTER_COUNT:
        raise CoverError("Unexpected poster count.")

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
        palette = folder.get("palette")
        if not isinstance(palette, list) or len(palette) != 3 or not all(isinstance(v, int) and 0 <= v <= 255 for v in palette):
            raise CoverError(f"{name} has an invalid palette.")
        asset = folder.get("logo_asset")
        if asset is not None and not (BASE_DIR / asset).is_file():
            raise CoverError(f"{name} is missing its checked-in logo asset.")
        if asset is None and require_assets and not label_asset_path(folder).is_file():
            raise CoverError(f"{name} is missing its checked-in label overlay.")
        titles = folder.get("original_titles")
        if not isinstance(titles, list) or not titles:
            raise CoverError(f"{name} has no original title inputs.")
        if len({t.casefold() for t in titles}) != len(titles):
            raise CoverError(f"{name} original titles contain duplicates.")
        if folder.get("original_selection", "source") not in {"source", "curated"}:
            raise CoverError(f"{name} has an unknown original selection mode.")


def folder_by_name(config: Mapping[str, Any], name: str) -> dict[str, Any]:
    for folder in config["folders"]:
        if folder["folder"] == name:
            return folder
    raise CoverError(f"Unknown folder: {name}")


def live_folder_names() -> set[str]:
    return {folder["folder"] for folder in load_config()["folders"]}


# ---------------------------------------------------------------------------
# TMDB client
# ---------------------------------------------------------------------------


class TmdbClient:
    """Minimal read-only TMDB client with conservative retries."""

    def __init__(self, api_key: str, cache_dir: Path | None = None, timeout: float = 30.0):
        if not api_key:
            raise CoverError("A TMDB API key is required.")
        self._api_key = api_key
        self._timeout = timeout
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _request(self, url: str, *, attempts: int = 3) -> bytes:
        last: Exception | None = None
        for attempt in range(attempts):
            request = Request(url, headers={"User-Agent": "animation-live-refresh/standalone"})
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
        query = urlencode({**dict(params or {}), "api_key": self._api_key})
        url = API_BASE + path.lstrip("/") + "?" + query
        try:
            return json.loads(self._request(url))
        except (CoverError, json.JSONDecodeError) as exc:
            raise CoverError(f"TMDB response was unusable for {path.split('?')[0]}.") from exc

    def poster_bytes(self, poster_path: str) -> bytes:
        if not poster_path.startswith("/"):
            raise CoverError("Poster paths must be absolute TMDB paths.")
        digest = hashlib.sha256(poster_path.encode("utf-8")).hexdigest()
        cache_path = (self.cache_dir / f"{digest}.img") if self.cache_dir else None
        if cache_path and cache_path.is_file():
            return cache_path.read_bytes()
        data = self._request(TMDB_IMAGE_BASE + "w342" + poster_path)
        if cache_path:
            tmp = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            tmp.replace(cache_path)
        return data


def _read_key_file(path: Path) -> str:
    """Accept either a raw key or Nuvio-style ``tmdb_api_key_1=...``."""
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
    """Read the key without exposing it in logs or errors.

    Resolution order: ``TMDB_API_KEY``, an explicit ``key_file`` argument,
    then ``ANIMATION_TMDB_KEY_FILE``.  There is deliberately no implicit
    platform-specific settings path, so Linux CI behaves like a clean machine.
    """
    env = os.environ if environment is None else environment
    key = env.get("TMDB_API_KEY", "").strip()
    if key:
        return key
    candidate = key_file
    if candidate is None:
        configured = env.get("ANIMATION_TMDB_KEY_FILE", "").strip()
        candidate = Path(configured) if configured else None
    if candidate is not None:
        return _read_key_file(Path(candidate))
    raise CoverError("TMDB_API_KEY is not set and no explicit key file was provided.")


# ---------------------------------------------------------------------------
# Rendering: faithful port of build_consistent_covers.py
# ---------------------------------------------------------------------------


def load_logo(folder: Mapping[str, Any]) -> Image.Image | None:
    asset = folder.get("logo_asset")
    if not asset:
        return None
    return Image.open(BASE_DIR / asset).convert("RGBA")


def _logo_tint(logo: Image.Image) -> Image.Image:
    """Apply the original dark-logo tint rule."""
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


def display_label(folder: Mapping[str, Any]) -> str:
    """Reproduce the original label formatting."""
    return str(folder["folder"]).replace(" cartoons", " Cartoons")


def label_asset_path(folder: Mapping[str, Any]) -> Path:
    """Checked-in RGBA overlay for a text-only folder."""
    return LABEL_ASSET_DIR / (Path(str(folder["file"])).stem + ".png")


def _draw_label(base: Image.Image, folder: Mapping[str, Any], font_path: Path = FONT_PATH) -> None:
    """Draw the original amber dot + Avenir Next label onto ``base``."""
    font_path = Path(font_path)
    if not font_path.is_file():
        raise CoverError(
            "This text folder has no checked-in label overlay and the macOS "
            "Avenir Next font is unavailable; run build-labels on macOS first."
        )
    label = display_label(folder)
    font_size = TEXT_FONT_START
    while True:
        font = ImageFont.truetype(str(font_path), font_size, index=FONT_INDEX)
        draw = ImageDraw.Draw(base)
        lines: list[str] = []
        line = ""
        for word in label.split():
            candidate = (line + " " + word).strip()
            if draw.textlength(candidate, font=font) > TEXT_MAX_WIDTH and line:
                lines.append(line)
                line = word
            else:
                line = candidate
        if line:
            lines.append(line)
        if len(lines) <= 2 or font_size <= TEXT_FONT_MIN:
            break
        font_size -= 2
    y = HEIGHT - 165 if len(lines) == 1 else HEIGHT - 220
    draw.ellipse((77, y + 32, 101, y + 56), fill=(245, 169, 0, 255))
    draw.multiline_text((125, y), "\n".join(lines), font=font, fill="white", spacing=0)


def render_label_overlay(folder: Mapping[str, Any], font_path: Path = FONT_PATH) -> Image.Image:
    """Render the label layer once so Linux can composite it without a font."""
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    _draw_label(overlay, folder, font_path)
    return overlay


def load_label_overlay(folder: Mapping[str, Any]) -> Image.Image:
    path = label_asset_path(folder)
    try:
        with Image.open(path) as image:
            overlay = image.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise CoverError(f"Invalid label overlay for {folder['folder']}.") from exc
    if overlay.size != (WIDTH, HEIGHT):
        raise CoverError(f"Label overlay for {folder['folder']} has the wrong size.")
    return overlay


def tile_rectangles() -> list[tuple[int, int, int, int]]:
    """Return the twelve unrotated tile origins used by the original layout."""
    return [
        (TILE_ORIGIN[0] + (index % 4) * TILE_STEP[0], TILE_ORIGIN[1] + (index // 4) * TILE_STEP[1] - (index % 4) * TILE_SKEW)
        for index in range(POSTER_COUNT)
    ]


def render_cover(
    folder: Mapping[str, Any],
    posters: Sequence[Image.Image],
    *,
    label_mode: str = "auto",
) -> Image.Image:
    """Render one cover with the exact original collage geometry and treatment.

    ``label_mode`` is ``auto`` (checked-in overlay when present), ``overlay``
    (require it) or ``font`` (macOS design proof only).
    """
    if label_mode not in {"auto", "overlay", "font"}:
        raise CoverError("Unknown label mode.")
    if len(posters) != POSTER_COUNT:
        raise CoverError(f"{folder['folder']} needs exactly {POSTER_COUNT} poster images.")
    width, height = WIDTH, HEIGHT
    colour = tuple(folder["palette"])
    base = Image.new("RGBA", (width, height), colour + (255,))

    for index, poster in enumerate(posters):
        image = ImageOps.fit(poster.convert("RGB"), TILE_SIZE, method=Image.Resampling.LANCZOS)
        mask = Image.new("L", TILE_SIZE)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, TILE_SIZE[0] - 1, TILE_SIZE[1] - 1), radius=TILE_RADIUS, fill=255)
        tile = image.convert("RGBA")
        tile.putalpha(mask)
        tile = tile.rotate(TILE_ROTATION, resample=Image.Resampling.BICUBIC, expand=True)
        x, y = tile_rectangles()[index]
        base.alpha_composite(tile, (x, y))

    # Original white-to-transparent horizontal scrim.
    layer = Image.new("RGBA", (width, height), colour + (0,))
    alpha = Image.new("L", (width, height))
    draw = ImageDraw.Draw(alpha)
    for x in range(width):
        draw.line((x, 0, x, height), fill=240 if x < 200 else max(35, int(240 - (x - 200) * 0.25)))
    layer.putalpha(alpha)
    base = Image.alpha_composite(base, layer)

    logo = load_logo(folder)
    if logo is not None:
        base = Image.alpha_composite(base, Image.new("RGBA", (width, height), (0, 0, 0, 60)))
        logo.thumbnail(LOGO_MAX, Image.Resampling.LANCZOS)
        logo = _logo_tint(logo)
        base.alpha_composite(logo, (LOGO_POSITION_X, (height - logo.height) // 2))
    else:
        overlay_path = label_asset_path(folder)
        if label_mode == "font":
            _draw_label(base, folder)
        elif label_mode == "overlay" or (label_mode == "auto" and overlay_path.is_file()):
            if not overlay_path.is_file():
                raise CoverError(f"{folder['folder']} has no checked-in label overlay.")
            # Byte-identical to drawing with Avenir Next: the stored RGBA
            # layer is produced by the same text path and composited with
            # Pillow's integer-safe SRC_OVER, which matches direct ink drawing.
            base = Image.alpha_composite(base, load_label_overlay(folder))
        else:
            _draw_label(base, folder)

    return base.convert("RGB")


def encode_cover(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def _proof_posters() -> list[Image.Image]:
    """Deterministic textured posters for the label-equivalence proof."""
    posters: list[Image.Image] = []
    for seed in range(POSTER_COUNT):
        image = Image.new("RGB", (342, 513))
        pixels = image.load()
        for y in range(513):
            for x in range(342):
                pixels[x, y] = (
                    (x * 3 + seed * 29) % 256,
                    (y * 2 + seed * 17) % 256,
                    ((x + y) * 2 + seed * 11) % 256,
                )
        posters.append(image)
    return posters


def build_label_assets(
    output_dir: Path | None = None,
    font_path: Path = FONT_PATH,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Generate the checked-in RGBA label overlays (macOS development helper)."""
    if not Path(font_path).is_file():
        raise CoverError(f"Avenir Next is unavailable at {font_path}.")
    config = load_config(require_assets=False)
    destination = Path(output_dir) if output_dir is not None else LABEL_ASSET_DIR
    destination.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for folder in config["folders"]:
        if folder.get("logo_asset"):
            continue
        target = destination / (Path(str(folder["file"])).stem + ".png")
        try:
            display_path = str(target.relative_to(BASE_DIR))
        except ValueError:
            display_path = str(target)
        if target.is_file() and not force:
            results.append({"folder": folder["folder"], "file": display_path, "written": False})
            continue
        overlay = render_label_overlay(folder, font_path)
        overlay.save(target, format="PNG", optimize=True)
        results.append(
            {
                "folder": folder["folder"],
                "file": display_path,
                "written": True,
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            }
        )
    report = {
        "generated_at": date.today().isoformat(),
        "font": str(font_path),
        "font_index": FONT_INDEX,
        "outputs": results,
    }
    (destination.parent / "labels-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    )
    return report


def verify_design(
    report_path: Path | None = None,
    font_path: Path = FONT_PATH,
) -> dict[str, Any]:
    """Prove overlay rendering is byte-identical to direct Avenir Next text."""
    if not Path(font_path).is_file():
        raise CoverError(f"Avenir Next is unavailable at {font_path}.")
    config = load_config()
    posters = _proof_posters()
    results: list[dict[str, Any]] = []
    for folder in config["folders"]:
        if folder.get("logo_asset"):
            continue
        direct = encode_cover(render_cover(folder, posters, label_mode="font"))
        overlay = encode_cover(render_cover(folder, posters, label_mode="overlay"))
        same = direct == overlay
        entry: dict[str, Any] = {
            "folder": folder["folder"],
            "label_asset": str(label_asset_path(folder).relative_to(BASE_DIR)),
            "label_asset_sha256": hashlib.sha256(label_asset_path(folder).read_bytes()).hexdigest(),
            "font_render_sha256": hashlib.sha256(direct).hexdigest(),
            "overlay_render_sha256": hashlib.sha256(overlay).hexdigest(),
            "byte_identical": same,
        }
        if not same:
            with Image.open(io.BytesIO(direct)) as a, Image.open(io.BytesIO(overlay)) as b:
                difference = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
                entry["difference_extrema"] = difference.getextrema()
                entry["difference_mean"] = ImageStat.Stat(difference).mean
        results.append(entry)
    report = {
        "generated_at": date.today().isoformat(),
        "font": str(font_path),
        "checked": len(results),
        "byte_identical": sum(1 for item in results if item["byte_identical"]),
        "results": results,
    }
    destination = Path(report_path) if report_path is not None else BASE_DIR / "design-proof.json"
    destination.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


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


# ---------------------------------------------------------------------------
# Selection from live folder sources
# ---------------------------------------------------------------------------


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
    """Translate one live source into a newest-first TMDB discover query."""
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
    """Fetch and normalise candidates for one live source."""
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
        if candidate is None:
            continue
        if candidate.date > today:
            continue
        output.append(candidate)
    return output


def select_candidates(candidates: Iterable[Candidate], today: str, limit: int = POSTER_COUNT) -> list[Candidate]:
    """Newest released, unique, poster-bearing titles across all folder sources."""
    by_key: dict[tuple[str, int] | str, Candidate] = {}
    for candidate in candidates:
        if candidate.date > today:
            continue
        key: tuple[str, int] | str = (candidate.media_type, candidate.tmdb_id) if candidate.tmdb_id else _norm_title(candidate.title)
        previous = by_key.get(key)
        if previous is None or (candidate.date, candidate.vote_count) > (previous.date, previous.vote_count):
            by_key[key] = candidate
    unique: list[Candidate] = []
    seen_titles: set[str] = set()
    seen_posters: set[str] = set()
    for candidate in sorted(by_key.values(), key=lambda c: (c.date, c.vote_count, c.popularity), reverse=True):
        key = _norm_title(candidate.title)
        if key in seen_titles or candidate.poster_path in seen_posters:
            continue
        seen_titles.add(key)
        seen_posters.add(candidate.poster_path)
        unique.append(candidate)
        if len(unique) >= limit:
            break
    return unique


def select_folder_posters(client: TmdbClient, folder: Mapping[str, Any], today: str) -> list[Candidate]:
    collected: list[Candidate] = []
    for source in folder["sources"]:
        collected.extend(candidates_from_source(client, source, today))
    selected = select_candidates(collected, today)
    if len(selected) < POSTER_COUNT:
        raise CoverError(f"{folder['folder']} only produced {len(selected)} released posters; 12 are required.")
    return selected


def download_posters(client: TmdbClient, candidates: Sequence[Candidate]) -> list[Image.Image]:
    def fetch(candidate: Candidate) -> Image.Image:
        return poster_from_bytes(client.poster_bytes(candidate.poster_path), source="TMDB")

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(fetch, candidates))


# ---------------------------------------------------------------------------
# Reproduction of the existing covers
# ---------------------------------------------------------------------------


ORIGINAL_FILTER_MAP = {
    "withGenres": "with_genres",
    "withKeywords": "with_keywords",
    "withOriginalLanguage": "with_original_language",
    "withOriginCountry": "with_origin_country",
    "withNetworks": "with_networks",
    "withCompanies": "with_companies",
    "voteCountGte": "vote_count.gte",
    "voteAverageGte": "vote_average.gte",
}


def original_source_pool(client: TmdbClient, folder: Mapping[str, Any]) -> dict[str, str]:
    """Recreate the original popularity pool so ambiguous titles resolve correctly.

    Search-by-title is not faithful for names shared by several series
    (for example the 1991 and 2021 ``Rugrats``).  The original generator read
    the item directly from each live source, so the pool is rebuilt the same
    way and the manifest title is then matched by name.
    """
    items: list[Mapping[str, Any]] = []
    names: set[str] = set()
    for source in folder["sources"]:
        kind = source.get("tmdbSourceType")
        filters = source.get("filters") or {}
        media = str(source.get("mediaType") or "")
        params = {snake: filters[camel] for camel, snake in ORIGINAL_FILTER_MAP.items() if filters.get(camel) is not None}
        params.update({"sort_by": "popularity.desc", "language": "en-US"})
        try:
            if kind == "LIST":
                results = client.get("list/" + str(source["tmdbId"]), {"language": "en-US"}).get("items") or []
            elif kind in {"DISCOVER", "NETWORK", "COMPANY"}:
                if kind == "NETWORK":
                    params["with_networks"] = source["tmdbId"]
                    media = "TV"
                if kind == "COMPANY":
                    params["with_companies"] = source["tmdbId"]
                results = client.get("discover/" + ("movie" if media == "MOVIE" else "tv"), params).get("results") or []
            else:
                continue
        except CoverError:
            continue
        for item in results[:12]:
            if not isinstance(item, Mapping):
                continue
            name = item.get("title") or item.get("name")
            poster = item.get("poster_path")
            if name and isinstance(poster, str) and poster.startswith("/") and name not in names:
                names.add(name)
                items.append({"name": name, "poster": poster})
        if len(items) >= 30:
            break
    return {str(item["name"]).casefold(): str(item["poster"]) for item in items}


def find_original_poster(client: TmdbClient, title: str, pool: Mapping[str, str] | None = None) -> str:
    """Resolve the canonical poster used for a recorded original title."""
    if pool and title.casefold() in pool:
        return pool[title.casefold()]
    payload = client.get("search/multi", {"query": title, "language": "en-US"})
    results = [item for item in payload.get("results") or [] if isinstance(item, Mapping) and item.get("poster_path")]
    exact = next(
        (item for item in results if (item.get("name") or item.get("title") or "").casefold() == title.casefold()),
        None,
    )
    chosen = exact or (results[0] if results else None)
    if not chosen or not str(chosen["poster_path"]).startswith("/"):
        raise CoverError(f"No original poster found for {title}.")
    return str(chosen["poster_path"])


def original_poster_paths(client: TmdbClient, folder: Mapping[str, Any]) -> list[str]:
    # Three anime folders were curated by title search in the original script;
    # the rest read the item straight from the live source results.
    pool = {} if folder.get("original_selection") == "curated" else original_source_pool(client, folder)
    with ThreadPoolExecutor(max_workers=6) as executor:
        return list(executor.map(lambda title: find_original_poster(client, title, pool), folder["original_titles"]))


def original_posters(client: TmdbClient, folder: Mapping[str, Any]) -> list[Image.Image]:
    paths = original_poster_paths(client, folder)
    with ThreadPoolExecutor(max_workers=6) as executor:
        images = list(executor.map(lambda path: poster_from_bytes(client.poster_bytes(path), source="TMDB"), paths))
    # The original renderer filled twelve tiles by cycling the recorded titles.
    return [images[index % len(images)] for index in range(POSTER_COUNT)]


def load_original_poster_index() -> dict[str, Any] | None:
    if not ORIGINAL_POSTERS_INDEX.is_file():
        return None
    try:
        index = json.loads(ORIGINAL_POSTERS_INDEX.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CoverError("Could not read the vendored original-poster index.") from exc
    if not isinstance(index.get("folders"), dict):
        raise CoverError("The vendored original-poster index is malformed.")
    return index


def vendored_original_posters(folder: Mapping[str, Any]) -> list[Image.Image]:
    """Load the exact bytes that reproduce the baseline, with no network."""
    index = load_original_poster_index()
    if index is None:
        raise CoverError("No vendored original-poster index is available.")
    entries = index["folders"].get(folder["folder"])
    if not isinstance(entries, list) or not entries:
        raise CoverError(f"No vendored original posters for {folder['folder']}.")
    titles = [entry.get("title") for entry in entries]
    if titles != list(folder["original_titles"]):
        raise CoverError(f"Vendored original titles for {folder['folder']} are out of sync.")
    images: list[Image.Image] = []
    for entry in entries:
        relative = entry.get("file")
        expected = entry.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected, str):
            raise CoverError(f"Malformed vendored poster entry for {folder['folder']}.")
        path = BASE_DIR / relative
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise CoverError(f"Missing vendored poster for {folder['folder']}.") from exc
        if hashlib.sha256(data).hexdigest() != expected:
            raise CoverError(f"Vendored poster checksum mismatch for {folder['folder']}.")
        images.append(poster_from_bytes(data, source="vendored reference"))
    return [images[index % len(images)] for index in range(POSTER_COUNT)]


def verify_reproduction(
    client: TmdbClient | None = None,
    report_path: Path | None = None,
    *,
    use_vendored: bool = True,
) -> dict[str, Any]:
    """Re-render every current cover and compare bytes.

    By default this uses the vendored original-poster bytes, so it is
    deterministic, offline and works on Linux.  ``use_vendored=False`` fetches
    live TMDB artwork instead; TMDB's CDN can return visually identical images
    with different compression, so live mode is a drift check, not the proof.
    """
    config = load_config()
    if use_vendored:
        index = load_original_poster_index()
        if index is None:
            raise CoverError("Vendored original posters are missing; run with --live.")
    else:
        if client is None:
            raise CoverError("A TMDB client is required for live reproduction.")
    results: list[dict[str, Any]] = []
    for folder in config["folders"]:
        current = CURRENT_COVERS / folder["file"]
        if not current.is_file():
            results.append({"folder": folder["folder"], "ok": False, "error": "current cover missing"})
            continue
        try:
            images = vendored_original_posters(folder) if use_vendored else original_posters(client, folder)  # type: ignore[arg-type]
            rendered = encode_cover(render_cover(folder, images))
            current_bytes = current.read_bytes()
            same = rendered == current_bytes
            entry: dict[str, Any] = {
                "folder": folder["folder"],
                "file": folder["file"],
                "ok": same,
                "byte_identical": same,
                "rendered_sha256": hashlib.sha256(rendered).hexdigest(),
                "current_sha256": hashlib.sha256(current_bytes).hexdigest(),
            }
            if not same:
                with Image.open(io.BytesIO(rendered)) as produced, Image.open(io.BytesIO(current_bytes)) as existing:
                    difference = ImageChops.difference(produced.convert("RGB"), existing.convert("RGB"))
                    entry["difference_extrema"] = difference.getextrema()
            results.append(entry)
        except CoverError as exc:
            results.append({"folder": folder["folder"], "ok": False, "error": str(exc)})
    report = {
        "generated_at": date.today().isoformat(),
        "source": "vendored" if use_vendored else "live-tmdb",
        "checked": len(results),
        "byte_identical": sum(1 for item in results if item.get("byte_identical")),
        "results": results,
    }
    destination = Path(report_path) if report_path is not None else BASE_DIR / "reproduction-report.json"
    destination.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


# ---------------------------------------------------------------------------
# Refresh and sample output
# ---------------------------------------------------------------------------


def refresh_folder(client: TmdbClient, folder: Mapping[str, Any], today: str, output_dir: Path) -> dict[str, Any]:
    selected = select_folder_posters(client, folder, today)
    images = download_posters(client, selected)
    payload = encode_cover(render_cover(folder, images))
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / folder["file"]
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)
    return {
        "folder": folder["folder"],
        "file": str(target),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "titles": [
            {
                "title": candidate.title,
                "date": candidate.date,
                "media_type": candidate.media_type,
                "poster_path": candidate.poster_path,
                "origin": candidate.origin,
            }
            for candidate in selected
        ],
    }


def refresh_all(
    client: TmdbClient,
    output_dir: Path,
    only: Sequence[str] | None = None,
    *,
    today: str | None = None,
    report_path: Path | None = None,
) -> dict[str, Any]:
    config = load_config()
    today = today or date.today().isoformat()
    folders = [f for f in config["folders"] if not only or f["folder"] in set(only)]
    if only:
        unknown = set(only) - {f["folder"] for f in config["folders"]}
        if unknown:
            raise CoverError("Unknown folder(s): " + ", ".join(sorted(unknown)))
    results: list[dict[str, Any]] = []
    for folder in folders:
        try:
            results.append(refresh_folder(client, folder, today, output_dir))
            print(f"ok   {folder['folder']}", flush=True)
        except CoverError as exc:
            results.append({"folder": folder["folder"], "ok": False, "error": str(exc)})
            print(f"fail {folder['folder']}: {exc}", flush=True)
    report = {
        "generated_at": today,
        "requested": len(folders),
        "succeeded": sum(1 for item in results if "error" not in item),
        "failed": sum(1 for item in results if "error" in item),
        "results": results,
    }
    destination = Path(report_path) if report_path is not None else BASE_DIR / "refresh-report.json"
    destination.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def build_contact_sheet(images: Sequence[tuple[str, Image.Image]], output: Path, columns: int = 2) -> None:
    thumb_width = 700
    thumb_height = 394
    rows = (len(images) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * thumb_width, rows * thumb_height), (12, 14, 16))
    for index, (_label, image) in enumerate(images):
        thumb = ImageOps.fit(image.convert("RGB"), (thumb_width, thumb_height), method=Image.Resampling.LANCZOS)
        sheet.paste(thumb, ((index % columns) * thumb_width, (index // columns) * thumb_height))
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output, quality=90, optimize=True)


def make_sample(
    client: TmdbClient,
    names: Sequence[str],
    output_dir: Path,
    *,
    today: str | None = None,
    report_path: Path | None = None,
) -> dict[str, Any]:
    config = load_config()
    today = today or date.today().isoformat()
    output_dir.mkdir(parents=True, exist_ok=True)
    produced: list[tuple[str, Image.Image]] = []
    details: list[dict[str, Any]] = []
    for name in names:
        folder = folder_by_name(config, name)
        selected = select_folder_posters(client, folder, today)
        images = download_posters(client, selected)
        cover = render_cover(folder, images)
        path = output_dir / folder["file"]
        path.write_bytes(encode_cover(cover))
        produced.append((name, cover))
        details.append({"folder": name, "file": str(path), "titles": [c.title for c in selected]})
        print(f"sample {name}", flush=True)
    if produced:
        build_contact_sheet(produced, output_dir / "contact-sheet.jpg", columns=1 if len(produced) == 1 else 2)
    report = {"generated_at": today, "samples": details}
    destination = Path(report_path) if report_path is not None else output_dir / "sample-report.json"
    destination.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def default_cache_dir() -> Path:
    """Portable cache: explicit env override, XDG cache, then temp."""
    override = os.environ.get("ANIMATION_LIVE_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    root = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    candidate = root / "animation-live-refresh"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
    except OSError:
        return Path(tempfile.gettempdir()) / "animation-live-refresh-cache"
    return candidate


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Standalone animation cover live-refresh prototype.")
    parser.add_argument("--cache-dir", type=Path, default=default_cache_dir(), help="Poster download cache")
    parser.add_argument(
        "--api-key-file",
        type=Path,
        default=None,
        help="Explicit TMDB key file (raw key or tmdb_api_key_1=...); prefer TMDB_API_KEY",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    verify = sub.add_parser("verify-reproduction", help="Prove the current 15 covers re-render byte-for-byte")
    verify.add_argument("--report", type=Path, default=BASE_DIR / "reproduction-report.json")
    verify.add_argument("--live", action="store_true", help="Use live TMDB bytes instead of the vendored baseline")

    refresh = sub.add_parser("refresh", help="Render refreshed covers from live folder sources")
    refresh.add_argument("--output-dir", type=Path, default=BASE_DIR / "generated")
    refresh.add_argument("--only", nargs="+", default=None)

    sample = sub.add_parser("sample", help="Render a small sample set and contact sheet")
    sample.add_argument("--output-dir", type=Path, default=BASE_DIR / "samples")
    sample.add_argument("--only", nargs="+", default=["Discover Anime", "Disney", "Morning cartoons"])

    labels = sub.add_parser("build-labels", help="Regenerate label overlays from macOS Avenir Next")
    labels.add_argument("--output-dir", type=Path, default=LABEL_ASSET_DIR)
    labels.add_argument("--font", type=Path, default=FONT_PATH)
    labels.add_argument("--force", action="store_true")

    design = sub.add_parser("verify-design", help="Prove overlay rendering equals direct font rendering")
    design.add_argument("--report", type=Path, default=BASE_DIR / "design-proof.json")
    design.add_argument("--font", type=Path, default=FONT_PATH)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "build-labels":
            report = build_label_assets(args.output_dir, args.font, force=args.force)
            print(f"labels {sum(1 for item in report['outputs'] if item.get('written'))} written")
            return 0
        if args.command == "verify-design":
            report = verify_design(args.report, args.font)
            print(f"design {report['byte_identical']}/{report['checked']} byte-identical")
            return 0 if report["byte_identical"] == report["checked"] else 1

        if args.command == "verify-reproduction":
            use_vendored = not args.live
            client = None
            if not use_vendored:
                client = TmdbClient(
                    load_api_key(key_file=args.api_key_file),
                    cache_dir=None,
                )
            report = verify_reproduction(client, args.report, use_vendored=use_vendored)
            print(
                f"reproduced {report['byte_identical']}/{report['checked']} byte-identical "
                f"({report['source']})"
            )
            if use_vendored:
                return 0 if report["byte_identical"] == report["checked"] else 1
            errors = sum(1 for item in report["results"] if "error" in item)
            return 0 if errors == 0 else 1

        key = load_api_key(key_file=args.api_key_file)
        client = TmdbClient(key, cache_dir=args.cache_dir)
        if args.command == "refresh":
            report = refresh_all(client, args.output_dir, args.only)
            print(f"refreshed {report['succeeded']}/{report['requested']} ({report['failed']} failed)")
            return 0 if report["failed"] == 0 else 1
        if args.command == "sample":
            make_sample(client, args.only, args.output_dir)
            return 0
    except CoverError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
