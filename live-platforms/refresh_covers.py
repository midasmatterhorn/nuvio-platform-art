"""Safely refresh the five shared Nuvio platform collage covers from TMDB.

The layout is the approved New Releases reference wall (700x394, -21.9 degree
tilt, four prominent poster slots, dark left gradient) rendered at 1400x788.
Platform covers replace the reference's bottom-left "New Releases" label with
the authentic platform logo at LEFT MIDDLE, in the brand's own colour. Only
released titles with real TMDB poster artwork are used; no generated art.

Both Nuvio profiles use this one shared English artwork set. Posters must be
explicitly tagged ``en`` by TMDB; untagged (null) and foreign-tagged artwork is
rejected, because TMDB also leaves the language empty for art it has not
catalogued, and such art can contain unverified foreign text.

The script reads its logos from ``assets/`` next to this file and its geometry
from ``layout.py``, so it can run unchanged in a GitHub Actions checkout.
Covers are rendered into a staging directory and committed with a rollback
journal; a source, download, render or validation failure leaves every previous
cover in place.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import time
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import urlopen

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageStat

import layout


BASE_DIR = Path(__file__).resolve().parent
ROOT = BASE_DIR.parent
CONFIG_PATH = BASE_DIR / "sources.json"
DEFAULT_OUTPUT = BASE_DIR / "generated"
EXPECTED_PLATFORMS = {"BBC", "ITV", "Channel 4", "AMC", "FX"}
EXPECTED_PROFILES = {"shared"}
# Twelve is the established minimum for a full-looking wall; twenty unique
# posters keep the visible 1400x788 wall free of obvious repeats. A source that
# cannot supply the minimum leaves the previous cover untouched.
POSTER_MIN = 12
POSTER_TARGET = 20
WIDTH, HEIGHT = 1400, 788
SCALE = WIDTH // layout.CANVAS_W
BRAND_COLOUR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
MAX_DISCOVER_PAGES = 5
REQUEST_ATTEMPTS = 3
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MIN_POSTER_WIDTH = 200
MIN_POSTER_HEIGHT = 300


class CoverRefreshError(RuntimeError):
    """Raised when a complete, safe cover refresh cannot be produced."""


# ---------------------------------------------------------------------------
# Configuration and assets
# ---------------------------------------------------------------------------


def load_source_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load and validate the checked-in platform and profile configuration."""
    path = Path(config_path) if config_path is not None else CONFIG_PATH
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CoverRefreshError("Could not read the platform source configuration.") from exc

    if not isinstance(config, dict):
        raise CoverRefreshError("The platform source configuration must be a JSON object.")
    platforms = config.get("platforms")
    if not isinstance(platforms, dict) or set(platforms) != EXPECTED_PLATFORMS:
        raise CoverRefreshError("Configuration must contain exactly the five supported platforms.")
    for name, platform in platforms.items():
        if (
            not isinstance(platform, dict)
            or not platform.get("logo")
            or not isinstance(platform.get("sources"), list)
        ):
            raise CoverRefreshError(f"Invalid source configuration for {name}.")
        if not platform["sources"]:
            raise CoverRefreshError(f"{name} must have at least one source.")
        colour = platform.get("logo_color")
        if colour not in (None, "original") and not (
            isinstance(colour, str) and BRAND_COLOUR_RE.fullmatch(colour)
        ):
            raise CoverRefreshError(f"{name} needs a #RRGGBB logo colour or original.")
        for source in platform["sources"]:
            if (
                not isinstance(source, dict)
                or source.get("media_type") not in {"tv", "movie"}
                or source.get("selector") not in {"network", "provider", "company"}
                or not isinstance(source.get("id"), int)
            ):
                raise CoverRefreshError(f"Invalid source selector for {name}.")
            if source["media_type"] == "tv" and source["selector"] != "network":
                raise CoverRefreshError(f"TV selectors must use network IDs for {name}.")
            if source["media_type"] == "movie" and source["selector"] == "network":
                raise CoverRefreshError(f"Movie selectors cannot use network IDs for {name}.")
            if source["selector"] == "provider" and not source.get("watch_region"):
                raise CoverRefreshError(f"Provider selectors require a watch region for {name}.")

    profiles = config.get("profiles")
    if not isinstance(profiles, dict) or set(profiles) != EXPECTED_PROFILES:
        raise CoverRefreshError("Configuration must contain exactly the shared profile.")
    for name, profile in profiles.items():
        if not isinstance(profile, dict):
            raise CoverRefreshError(f"Invalid profile configuration for {name}.")
        language = profile.get("language")
        if not isinstance(language, str) or not language:
            raise CoverRefreshError(f"Profile {name} needs a language.")
        languages = profile.get("poster_languages")
        if (
            not isinstance(languages, list)
            or not languages
            or any(not isinstance(code, str) or not code for code in languages)
        ):
            raise CoverRefreshError(f"Profile {name} needs an ordered poster language list.")
        if profile.get("poster_source") not in {"discover", "images"}:
            raise CoverRefreshError(f"Profile {name} has an unknown poster source.")
        if not isinstance(profile.get("allow_untagged"), bool):
            raise CoverRefreshError(f"Profile {name} must declare allow_untagged.")
        subdir = profile.get("subdir", "")
        if not isinstance(subdir, str):
            raise CoverRefreshError(f"Profile {name} has an invalid output subdirectory.")
        if subdir:
            if Path(subdir).is_absolute() or ".." in Path(subdir).parts:
                raise CoverRefreshError(f"Profile {name} output subdirectory must stay inside the output root.")
    shared = profiles["shared"]
    if shared["poster_languages"] != ["en"]:
        raise CoverRefreshError("The shared profile must request English posters only.")
    if shared["allow_untagged"]:
        raise CoverRefreshError("The shared profile must reject untagged (null-language) posters.")
    if shared["poster_source"] != "images":
        raise CoverRefreshError("The shared profile must verify each poster's language via images.")
    if shared["subdir"]:
        raise CoverRefreshError("The shared profile must write directly to the output root.")
    config["_config_dir"] = str(path.parent)
    return config


def _resolve_config_asset(value: str, config_dir: Path) -> Path:
    """Resolve an asset path relative to the config, this directory or the repo."""
    candidate = Path(value)
    if candidate.is_absolute():
        return candidate
    for base in (config_dir, BASE_DIR, ROOT):
        resolved = base / candidate
        if resolved.exists():
            return resolved
    return config_dir / candidate


def _logo_path(platform: dict[str, Any], config_dir: Path = BASE_DIR) -> Path:
    """Return a usable original logo path, failing before any output is touched."""
    path = _resolve_config_asset(str(platform["logo"]), config_dir)
    try:
        with Image.open(path) as image:
            image.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise CoverRefreshError(f"Could not open the original platform logo: {path.name}.") from exc
    return path


# ---------------------------------------------------------------------------
# Rendering: New Releases reference wall with a platform brand layer
# ---------------------------------------------------------------------------


def _hex_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[index : index + 2], 16) for index in (0, 2, 4))


def _poster_image(path: Path, platform_name: str) -> Image.Image:
    try:
        with Image.open(path) as source:
            return source.convert("RGB")
    except (OSError, ValueError) as exc:
        raise CoverRefreshError(
            f"Could not open a {platform_name} poster input: {Path(path).name}."
        ) from exc


def _card(poster: Image.Image, size: tuple[int, int], scale: int) -> Image.Image:
    """Cover-fitted rounded poster card."""
    width, height = max(1, size[0]), max(1, size[1])
    card = ImageOps.fit(
        poster,
        (width, height),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.4),
    ).convert("RGBA")
    card.putalpha(layout.rounded_mask((width, height), layout.CORNER_RADIUS, scale=scale))
    return card


def brand_logo(
    logo_path: Path,
    colour: str | None,
    box: tuple[int, int],
) -> Image.Image:
    """The authentic logo silhouette, in the brand's own colour or original art."""
    try:
        with Image.open(logo_path) as source_logo:
            logo = source_logo.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise CoverRefreshError(
            f"Could not open the original platform logo: {Path(logo_path).name}."
        ) from exc

    alpha = logo.getchannel("A")
    if alpha.getextrema() == (255, 255):
        # Opaque black-on-white artwork: use its luminance as the silhouette.
        alpha = ImageOps.invert(ImageOps.grayscale(logo.convert("RGB")))
    bbox = alpha.getbbox()
    if bbox is None:
        raise CoverRefreshError(f"The platform logo is empty: {Path(logo_path).name}.")
    logo = logo.crop(bbox)
    alpha = alpha.crop(bbox)

    scale = min(box[0] / alpha.width, box[1] / alpha.height)
    size = (max(1, round(alpha.width * scale)), max(1, round(alpha.height * scale)))
    alpha = alpha.resize(size, Image.Resampling.LANCZOS)

    if colour in (None, "original"):
        rgb = logo.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    else:
        rgb = Image.new("RGB", size, _hex_rgb(str(colour)))
    result = rgb.convert("RGBA")
    result.putalpha(alpha)
    return result


def _wall(
    posters: Sequence[Image.Image], geo: layout.Geometry
) -> Image.Image:
    """The tilted poster wall in rectified space, with the four pinned slots."""
    wall = Image.new(
        "RGBA", (geo.rectified_width, geo.rectified_height), (8, 8, 9, 255)
    )
    cells = layout.grid_cells(geo)
    hero = layout.hero_cells()
    hero_by_cell = {cell: slot for slot, cell in hero.items()}

    # One shared soft shadow pass for the whole wall keeps the render cheap.
    shadow = Image.new("L", wall.size, 0)
    shadow_draw = ImageDraw.Draw(shadow)
    for _col, _row, x, y, width, height in cells:
        offset_x, offset_y = 6 * geo.scale, 10 * geo.scale
        shadow_draw.rounded_rectangle(
            (x + offset_x, y + offset_y, x + width + offset_x, y + height + offset_y),
            radius=round(layout.CORNER_RADIUS * geo.scale),
            fill=120,
        )
    shadow = shadow.filter(ImageFilter.GaussianBlur(9 * geo.scale))
    shade = Image.new("RGBA", wall.size, (0, 0, 0, 255))
    shade.putalpha(shadow)
    wall = Image.alpha_composite(wall, shade)

    # Background cards first; the four hero slots are pinned exactly to the
    # reference rectangles and painted last so they are never obstructed.
    background = list(posters[len(layout.SLOT_PROMINENCE) :]) or list(posters)
    cell_index = 0
    for col, row, x, y, width, height in cells:
        if (col, row) in hero_by_cell:
            continue
        poster = background[(cell_index * 5 + 2) % len(background)]
        cell_index += 1
        wall.alpha_composite(_card(poster, (width, height), geo.scale), (x, y))

    for rank, slot in enumerate(layout.SLOT_PROMINENCE):
        x0, y0, x1, y1 = geo.slot_rect(slot)
        width = max(1, round(x1 - x0))
        height = min(max(1, round(y1 - y0)), round(layout.TILE_H * geo.scale))
        wall.alpha_composite(
            _card(posters[rank % len(posters)], (width, height), geo.scale),
            (round(x0), round(y0)),
        )
    return wall


def render_cover_image(
    platform_name: str,
    poster_paths: Sequence[Path],
    logo_path: Path,
    *,
    logo_color: str | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[Image.Image, dict[str, Any]]:
    """Render one platform cover and return the image plus its proof metadata."""
    if platform_name not in EXPECTED_PLATFORMS:
        raise CoverRefreshError(f"Unsupported platform: {platform_name}.")
    if len(poster_paths) < POSTER_MIN:
        raise CoverRefreshError(
            f"{platform_name} needs at least {POSTER_MIN} distinct posters; "
            f"got {len(poster_paths)}."
        )
    if len({Path(path) for path in poster_paths}) != len(poster_paths):
        raise CoverRefreshError(f"{platform_name} poster inputs contain duplicate paths.")
    chosen = list(poster_paths[:POSTER_TARGET])

    if logo_color is None:
        active_config = config or load_source_config()
        logo_color = active_config["platforms"][platform_name].get("logo_color", "original")

    geo = layout.geometry(SCALE)
    posters = [_poster_image(path, platform_name) for path in chosen]
    wall = _wall(posters, geo)
    canvas = layout.to_canvas(wall, geo)
    canvas = Image.alpha_composite(
        canvas, layout.scrim((geo.width, geo.height), geo.scale)
    )

    logo = brand_logo(logo_path, logo_color, geo.logo_box())
    lx, ly = geo.logo_origin(logo.height)
    canvas.alpha_composite(logo, (lx, ly))

    meta = {
        "platform": platform_name,
        "canvas": [geo.width, geo.height],
        "scale": geo.scale,
        "rotation_deg": layout.ROTATION_DEG,
        "label_drawn": False,
        "logo": {
            "asset": Path(logo_path).name,
            "colour": logo_color,
            "anchor": "left-middle",
            "box": [layout.LOGO_BOX_W, layout.LOGO_BOX_H],
            "bbox": [lx, ly, lx + logo.width, ly + logo.height],
            "size": [logo.width, logo.height],
        },
        "slot_rects": {
            slot: [round(value, 3) for value in geo.slot_rect(slot)]
            for slot in layout.SLOT_ORDER
        },
        "slots": {
            slot: {
                "rank": rank + 1,
                "poster": Path(chosen[rank % len(chosen)]).name,
            }
            for rank, slot in enumerate(layout.SLOT_PROMINENCE)
        },
        "poster_count": len(chosen),
    }
    return canvas.convert("RGB"), meta


def render_cover(
    platform_name: str,
    poster_paths: Sequence[Path],
    logo_path: Path,
    *,
    logo_color: str | None = None,
    config: dict[str, Any] | None = None,
) -> bytes:
    """Render one cover to validated JPEG bytes."""
    image, meta = render_cover_image(
        platform_name,
        poster_paths,
        logo_path,
        logo_color=logo_color,
        config=config,
    )
    result = BytesIO()
    image.save(result, format="JPEG", quality=92, optimize=True)
    data = result.getvalue()
    _validate_rendered_cover(data, platform_name, meta)
    return data


def _validate_rendered_cover(
    data: bytes, platform_name: str, meta: dict[str, Any] | None = None
) -> None:
    """Reject empty or wrong-sized rendered output before it can be committed."""
    if len(data) < 8_000:
        raise CoverRefreshError(f"Rendered {platform_name} cover is suspiciously small.")
    try:
        with Image.open(BytesIO(data)) as image:
            image.load()
            if image.format != "JPEG" or image.size != (WIDTH, HEIGHT):
                raise CoverRefreshError(f"Invalid rendered dimensions for {platform_name}.")
            if len(image.getcolors(maxcolors=WIDTH * HEIGHT) or []) < 256:
                raise CoverRefreshError(f"Rendered {platform_name} cover is missing detail.")
            if meta is not None:
                _validate_layout_pixels(image.convert("RGB"), platform_name, meta)
    except CoverRefreshError:
        raise
    except (OSError, ValueError) as exc:
        raise CoverRefreshError(f"Could not validate the rendered {platform_name} cover.") from exc


def _strip_stats(image: Image.Image, box: tuple[int, int, int, int]) -> tuple[float, float]:
    crop = image.crop(box)
    pixels = list(crop.getdata())
    if not pixels:
        return 0.0, 0.0
    luminance = [(r * 299 + g * 587 + b * 114) / 1000.0 for r, g, b in pixels]
    mean = sum(luminance) / len(luminance)
    lit = sum(1 for value in luminance if value > 20) / len(luminance)
    return mean, lit


def _validate_layout_pixels(
    image: Image.Image, platform_name: str, meta: dict[str, Any]
) -> None:
    """Prove the wall fills the canvas, every slot holds a poster, and the logo is visible."""
    width, height = image.size
    # The wall must reach the right and bottom edges. A transform or scaling
    # regression previously collapsed all posters into a small central patch.
    right = (int(width * 0.72), 0, width, height)
    bottom = (0, int(height * 0.82), width, height)
    right_mean, right_lit = _strip_stats(image, right)
    bottom_mean, bottom_lit = _strip_stats(image, bottom)
    if right_mean < 25 or right_lit < 0.45:
        raise CoverRefreshError(f"{platform_name} wall does not reach the right edge.")
    if bottom_mean < 20 or bottom_lit < 0.35:
        raise CoverRefreshError(f"{platform_name} wall does not reach the bottom edge.")

    geo = layout.geometry(SCALE)
    masks = layout.slot_masks(geo)
    for slot in layout.SLOT_ORDER:
        mask = masks[slot]
        if mask.getbbox() is None:
            raise CoverRefreshError(f"{platform_name} slot {slot} rendered outside the canvas.")
        stats = ImageStat.Stat(image, mask=mask)
        if min(stats.stddev) < 4:
            raise CoverRefreshError(f"{platform_name} slot {slot} is blank or flat.")
        mean = sum(stats.mean) / 3.0
        if mean < 8 or mean > 250:
            raise CoverRefreshError(f"{platform_name} slot {slot} is not a visible poster.")

    # No "New Releases" accent dot: its exact reference position must stay dark.
    dot = (28 * SCALE, 344 * SCALE, 46 * SCALE, 372 * SCALE)
    dot_mean, dot_lit = _strip_stats(image, dot)
    if dot_lit > 0.02:
        raise CoverRefreshError(f"{platform_name} unexpectedly contains a label accent dot.")

    # The reference label sits in the bottom-left. A platform card must not draw
    # near-white text there (the scrim keeps this band far below white).
    band_crop = image.crop((50 * SCALE, 340 * SCALE, 210 * SCALE, 380 * SCALE))
    bright = sum(1 for r, g, b in band_crop.getdata() if min(r, g, b) >= 200)
    if bright > band_crop.width * band_crop.height * 0.001:
        raise CoverRefreshError(f"{platform_name} contains an unexpected text label.")

    _validate_logo_pixels(image, platform_name, meta)


def _validate_logo_pixels(
    image: Image.Image, platform_name: str, meta: dict[str, Any]
) -> None:
    """Prove the authentic brand logo is present at left middle in brand colour."""
    logo = meta["logo"]
    x0, y0, x1, y1 = logo["bbox"]
    if x0 != layout.LOGO_X * SCALE:
        raise CoverRefreshError(f"{platform_name} logo is not anchored at the left edge.")
    centre = (y0 + y1) / 2.0
    if abs(centre - image.height / 2.0) > 2.0:
        raise CoverRefreshError(f"{platform_name} logo is not vertically centred.")

    reference = _logo_asset_for(logo, platform_name)
    alpha_pixels = list(reference.getchannel("A").getdata())
    expected_pixels = list(reference.convert("RGB").getdata())
    crop = image.crop((x0, y0, x1, y1))

    logo_pixels = 0
    matched = 0
    for index, (r, g, b) in enumerate(crop.getdata()):
        if alpha_pixels[index] < 128:
            continue
        logo_pixels += 1
        er, eg, eb = expected_pixels[index]
        if abs(r - er) <= 48 and abs(g - eg) <= 48 and abs(b - eb) <= 48:
            matched += 1
    if logo_pixels < 1_000:
        raise CoverRefreshError(f"{platform_name} logo is missing.")
    if matched < logo_pixels * 0.70:
        raise CoverRefreshError(f"{platform_name} logo is not in its brand colour.")


def _logo_asset_for(logo: dict[str, Any], platform_name: str) -> Image.Image:
    """Resolve the logo file beside this module and rebuild the placed logo."""
    path = Path(logo["asset"])
    if not path.is_absolute():
        path = BASE_DIR / "assets" / path.name
    return brand_logo(
        path, logo["colour"], (logo["box"][0] * SCALE, logo["box"][1] * SCALE)
    )


# ---------------------------------------------------------------------------
# TMDB access
# ---------------------------------------------------------------------------


def _retry_delay(attempt: int, headers: Any = None) -> float:
    if headers is not None:
        value = headers.get("Retry-After")
        if value:
            try:
                return max(0.0, min(30.0, float(value)))
            except (TypeError, ValueError):
                pass
    return min(8.0, float(2 ** (attempt - 1)))


def _request_json(url: str, list_key: str = "results") -> dict[str, Any]:
    """Make a TMDB request, retrying transient failures without leaking the key."""
    last_error: Exception | None = None
    for attempt in range(1, REQUEST_ATTEMPTS + 1):
        try:
            with urlopen(url, timeout=30) as response:
                payload = json.load(response)
            break
        except HTTPError as exc:
            code = exc.code
            headers = exc.headers
            exc.close()
            if code in RETRYABLE_STATUS and attempt < REQUEST_ATTEMPTS:
                time.sleep(_retry_delay(attempt, headers))
                last_error = exc
                continue
            raise CoverRefreshError(f"TMDB request failed with HTTP {code}.") from exc
        except (OSError, URLError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < REQUEST_ATTEMPTS:
                time.sleep(_retry_delay(attempt))
                continue
            raise CoverRefreshError("TMDB request failed or returned invalid JSON.") from exc
    else:  # pragma: no cover - loop always breaks or raises
        raise CoverRefreshError("TMDB request failed.") from last_error
    if not isinstance(payload, dict) or not isinstance(payload.get(list_key), list):
        raise CoverRefreshError("TMDB returned an unexpected response.")
    return payload


def _validate_poster_bytes(data: bytes) -> None:
    if len(data) < 5_000:
        raise CoverRefreshError("TMDB returned an invalid poster image.")
    try:
        with Image.open(BytesIO(data)) as image:
            image.load()
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise CoverRefreshError("TMDB returned an unsupported poster format.")
            if image.width < MIN_POSTER_WIDTH or image.height < MIN_POSTER_HEIGHT:
                raise CoverRefreshError("TMDB returned a poster image that is too small.")
    except CoverRefreshError:
        raise
    except (OSError, ValueError) as exc:
        raise CoverRefreshError("TMDB returned an invalid poster image.") from exc


def _request_image(url: str, destination: Path) -> None:
    """Download and validate one official poster before writing it to staging."""
    data = b""
    for attempt in range(1, REQUEST_ATTEMPTS + 1):
        try:
            with urlopen(url, timeout=30) as response:
                data = response.read()
            _validate_poster_bytes(data)
            break
        except HTTPError as exc:
            code = exc.code
            headers = exc.headers
            exc.close()
            if code in RETRYABLE_STATUS and attempt < REQUEST_ATTEMPTS:
                time.sleep(_retry_delay(attempt, headers))
                continue
            raise CoverRefreshError(f"TMDB poster download failed with HTTP {code}.") from exc
        except CoverRefreshError:
            raise
        except (OSError, URLError) as exc:
            if attempt < REQUEST_ATTEMPTS:
                time.sleep(_retry_delay(attempt))
                continue
            raise CoverRefreshError("TMDB returned an invalid poster image.") from exc
    destination.write_bytes(data)


def _query_url(
    api_base: str,
    source: dict[str, Any],
    api_key: str,
    today: date,
    page: int,
    language: str,
) -> str:
    media_type = source["media_type"]
    selector = source["selector"]
    params: dict[str, str | int] = {
        "api_key": api_key,
        "page": page,
        "language": language,
        "include_adult": "false",
    }
    if media_type == "tv":
        params.update(sort_by="first_air_date.desc", **{"first_air_date.lte": today.isoformat()})
        params["with_networks"] = source["id"]
    else:
        params.update(sort_by="primary_release_date.desc", **{"primary_release_date.lte": today.isoformat()})
        if selector == "provider":
            params["with_watch_providers"] = source["id"]
            params["watch_region"] = source["watch_region"]
        else:
            params["with_companies"] = source["id"]
    return f"{api_base.rstrip('/')}/discover/{media_type}?{urlencode(params)}"


def _release_date(entry: dict[str, Any], media_type: str) -> date | None:
    value = entry.get("first_air_date" if media_type == "tv" else "release_date")
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _valid_posters(
    response: dict[str, Any],
    media_type: str,
    today: date,
    *,
    require_poster: bool = True,
) -> list[dict[str, Any]]:
    candidates = []
    for entry in response["results"]:
        if not isinstance(entry, dict):
            continue
        poster_path = entry.get("poster_path")
        title_id = entry.get("id")
        aired = _release_date(entry, media_type)
        if not isinstance(title_id, int) or aired is None or aired > today:
            continue
        if require_poster and (
            not isinstance(poster_path, str) or not poster_path.startswith("/")
        ):
            continue
        candidates.append(
            {
                "id": title_id,
                "media_type": media_type,
                "poster_path": poster_path if isinstance(poster_path, str) else None,
                "release_date": aired,
                "popularity": float(entry.get("popularity") or 0),
            }
        )
    return candidates


def _collect_candidates(
    platform: dict[str, Any],
    api_key: str,
    api_base: str,
    today: date,
    language: str,
) -> list[dict[str, Any]]:
    """Collect released titles from every source, newest first, without future dates."""
    states: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    seen_titles: set[tuple[str, int]] = set()

    page = 1
    while page <= MAX_DISCOVER_PAGES:
        if page == 1:
            pending = list(platform["sources"])
        else:
            pending = [state["source"] for state in states if state["total_pages"] >= page]
        if not pending:
            break
        for source in pending:
            response = _request_json(_query_url(api_base, source, api_key, today, page, language))
            if page == 1:
                states.append(
                    {
                        "source": source,
                        "total_pages": min(int(response.get("total_pages") or 1), MAX_DISCOVER_PAGES),
                    }
                )
            for item in _valid_posters(
                response,
                source["media_type"],
                today,
                require_poster=False,
            ):
                key = (item["media_type"], item["id"])
                if key in seen_titles:
                    continue
                seen_titles.add(key)
                candidates.append(item)
        page += 1

    candidates.sort(key=lambda item: (item["release_date"], item["popularity"]), reverse=True)
    return candidates


def _choose_poster(
    posters: Sequence[dict[str, Any]],
    languages: Sequence[str],
    allow_untagged: bool,
) -> str | None:
    """Pick a poster in the requested language order; never use another language.

    Untagged (``None``/empty) posters are used only when ``allow_untagged`` is
    true. The shared profile always sets it false, so null-language artwork that
    may contain unverified foreign text is never selected.
    """
    valid = [
        poster
        for poster in posters
        if isinstance(poster, dict)
        and isinstance(poster.get("file_path"), str)
        and poster["file_path"].startswith("/")
    ]
    for language in languages:
        matches = [poster for poster in valid if poster.get("iso_639_1") == language]
        if matches:
            return _best_poster(matches)
    if allow_untagged:
        neutral = [poster for poster in valid if poster.get("iso_639_1") in (None, "")]
        if neutral:
            return _best_poster(neutral)
    return None


def _best_poster(posters: Sequence[dict[str, Any]]) -> str:
    ranked = sorted(
        posters,
        key=lambda poster: (
            float(poster.get("vote_average") or 0),
            int(poster.get("vote_count") or 0),
            int(poster.get("width") or 0) * int(poster.get("height") or 0),
        ),
        reverse=True,
    )
    return str(ranked[0]["file_path"])


def _poster_for_title(
    api_base: str,
    api_key: str,
    item: dict[str, Any],
    languages: Sequence[str],
    allow_untagged: bool,
) -> str | None:
    include = list(languages) + (["null"] if allow_untagged else [])
    params = {"api_key": api_key, "include_image_language": ",".join(include)}
    url = (
        f"{api_base.rstrip('/')}/{item['media_type']}/{item['id']}/images?"
        f"{urlencode(params)}"
    )
    payload = _request_json(url, list_key="posters")
    return _choose_poster(payload["posters"], languages, allow_untagged)


def _latest_unique_posters(
    platform_name: str,
    platform: dict[str, Any],
    api_key: str,
    api_base: str,
    today: date,
    profile: dict[str, Any],
) -> list[str]:
    """Return the newest released, unique, English-tagged poster paths."""
    candidates = _collect_candidates(
        platform,
        api_key,
        api_base,
        today,
        str(profile["language"]),
    )
    if not candidates:
        raise CoverRefreshError(f"{platform_name} returned no released titles.")

    languages = [str(code) for code in profile["poster_languages"]]
    allow_untagged = bool(profile["allow_untagged"])
    resolved: dict[tuple[str, int], str | None] = {}
    chosen: dict[str, dict[str, Any]] = {}

    for item in candidates:
        key = (item["media_type"], item["id"])
        if key not in resolved:
            resolved[key] = _poster_for_title(api_base, api_key, item, languages, allow_untagged)
        poster_path = resolved[key]
        if not poster_path:
            continue
        existing = chosen.get(poster_path)
        if existing is None or (item["release_date"], item["popularity"]) > (
            existing["release_date"],
            existing["popularity"],
        ):
            chosen[poster_path] = item
        if len(chosen) >= POSTER_TARGET:
            break

    if len(chosen) < POSTER_MIN:
        raise CoverRefreshError(
            f"{platform_name} returned only {len(chosen)} unique, dated posters; "
            f"need at least {POSTER_MIN}."
        )
    ordered = sorted(
        chosen.values(),
        key=lambda item: (item["release_date"], item["popularity"]),
        reverse=True,
    )
    poster_paths: list[str] = []
    for item in ordered[:POSTER_TARGET]:
        selected = resolved[(item["media_type"], item["id"])]
        if not selected:  # pragma: no cover - chosen only contains resolved paths
            continue
        poster_paths.append(selected)
    return poster_paths


# ---------------------------------------------------------------------------
# All-or-nothing commit
# ---------------------------------------------------------------------------


def _missing_directories(path: Path) -> list[Path]:
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    return list(reversed(missing))


def _stat_signature(path: Path) -> tuple[int, int] | None:
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    return (status.st_mtime_ns, status.st_size)


def _reject_symlink_targets(targets: Sequence[dict[str, Any]]) -> None:
    """Refuse symlinked cover files or output directories without following them."""
    for target in targets:
        destination_dir = Path(target["destination"])
        if destination_dir.is_symlink():
            raise CoverRefreshError("A cover output directory must not be a symlink.")
        for filename in target["filenames"]:
            if (destination_dir / filename).is_symlink():
                raise CoverRefreshError(
                    f"Refusing to replace a symlinked cover: {filename}."
                )


def _commit_targets(
    targets: Sequence[dict[str, Any]],
    transaction: Path,
    expected: dict[Path, tuple[int, int] | None] | None = None,
) -> list[Path]:
    """Install all staged files, rolling every target back on any failure.

    ``expected`` is an optional snapshot of the destination files taken before
    rendering. If a file changed in the meantime, the commit aborts without
    replacing anything, so a concurrent worker's output is never overwritten.
    """
    _reject_symlink_targets(targets)
    for target in targets:
        for filename in target["filenames"]:
            staged_file = Path(target["staged"]) / filename
            if not staged_file.is_file() or staged_file.stat().st_size == 0:
                raise CoverRefreshError(f"Staged cover is missing or empty: {filename}.")
    if expected is not None:
        for destination, signature in expected.items():
            if _stat_signature(destination) != signature:
                raise CoverRefreshError(
                    "An existing cover changed during the refresh; nothing was replaced."
                )

    backup_root = transaction / "backup"
    backup_root.mkdir()
    installed: list[Path] = []
    backups: list[tuple[Path, Path]] = []
    created_dirs: list[Path] = []
    try:
        for index, target in enumerate(targets):
            destination_dir = Path(target["destination"])
            if destination_dir.exists() and not destination_dir.is_dir():
                raise CoverRefreshError("Output path exists and is not a directory.")
            for directory in _missing_directories(destination_dir):
                directory.mkdir()
                created_dirs.append(directory)
            backup_dir = backup_root / str(index)
            backup_dir.mkdir()
            for filename in target["filenames"]:
                destination = destination_dir / filename
                staged_file = Path(target["staged"]) / filename
                if destination.exists():
                    backup = backup_dir / filename
                    os.replace(destination, backup)
                    backups.append((destination, backup))
                os.replace(staged_file, destination)
                installed.append(destination)
    except (OSError, CoverRefreshError) as exc:
        for destination in reversed(installed):
            destination.unlink(missing_ok=True)
        for destination, backup in reversed(backups):
            if backup.exists():
                try:
                    os.replace(backup, destination)
                except OSError:
                    pass
        for directory in reversed(created_dirs):
            try:
                if directory.exists() and not any(directory.iterdir()):
                    directory.rmdir()
            except OSError:
                pass
        if isinstance(exc, CoverRefreshError):
            raise
        raise CoverRefreshError("Could not commit all covers; previous files were restored.") from exc
    return installed


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _profile_targets(
    output_root: Path,
    config: dict[str, Any],
    profile_names: Sequence[str],
) -> list[dict[str, Any]]:
    targets = []
    used: set[Path] = set()
    for name in profile_names:
        profile = config["profiles"][name]
        destination = output_root / profile.get("subdir", "")
        resolved = destination.resolve()
        if resolved in used:
            raise CoverRefreshError("Profiles resolve to the same output directory.")
        used.add(resolved)
        targets.append(
            {
                "profile": name,
                "destination": destination,
                "filenames": [f"{platform.replace(' ', '-')}.jpg" for platform in config["platforms"]],
            }
        )
    return targets


def refresh_all(
    output_dir: Path,
    config_path: Path | None = None,
    api_base: str = "https://api.themoviedb.org/3",
    image_base: str = "https://image.tmdb.org/t/p/w342",
) -> list[Path]:
    """Fetch current source-filtered releases and atomically replace cover files.

    The shared English set is rendered first and then committed, so one failure
    leaves every previous cover untouched.
    """
    key = os.environ.get("TMDB_API_KEY")
    if not key:
        raise CoverRefreshError("Set TMDB_API_KEY before refreshing covers.")
    config = load_source_config(config_path)
    config_dir = Path(config["_config_dir"])

    for platform in config["platforms"].values():
        _logo_path(platform, config_dir)

    output_root = Path(output_dir)
    if output_root.is_symlink():
        raise CoverRefreshError("The cover output directory must not be a symlink.")
    if not output_root.parent.exists() or not output_root.parent.is_dir():
        raise CoverRefreshError("The output parent directory must already exist.")

    profile_names = list(config["profiles"])
    targets = _profile_targets(output_root, config, profile_names)
    _reject_symlink_targets(targets)
    for target in targets:
        destination = Path(target["destination"])
        if destination.exists() and not destination.is_dir():
            raise CoverRefreshError("Output path exists and is not a directory.")
    baseline = {
        Path(target["destination"]) / filename: _stat_signature(Path(target["destination"]) / filename)
        for target in targets
        for filename in target["filenames"]
    }
    today = date.today()
    platform_names = list(config["platforms"])
    installed: list[Path] = []

    with tempfile.TemporaryDirectory(prefix=".nuvio-platform-refresh-", dir=output_root.parent) as temporary:
        transaction = Path(temporary)
        for target in targets:
            name = target["profile"]
            profile_config = config["profiles"][name]
            staged = transaction / "staged" / name
            posters_dir = transaction / "posters" / name
            staged.mkdir(parents=True)
            posters_dir.mkdir(parents=True)
            target["staged"] = staged
            for platform_name in platform_names:
                platform = config["platforms"][platform_name]
                poster_paths = _latest_unique_posters(
                    platform_name,
                    platform,
                    key,
                    api_base,
                    today,
                    profile_config,
                )
                downloaded: list[Path] = []
                for index, poster_path in enumerate(poster_paths):
                    destination = posters_dir / f"{platform_name.replace(' ', '-')}-{index}.jpg"
                    escaped_path = quote(poster_path.lstrip("/"), safe="/")
                    _request_image(f"{image_base.rstrip('/')}/{escaped_path}", destination)
                    downloaded.append(destination)
                output_name = f"{platform_name.replace(' ', '-')}.jpg"
                image = render_cover(
                    platform_name,
                    downloaded,
                    _logo_path(platform, config_dir),
                    logo_color=platform.get("logo_color"),
                    config=config,
                )
                (staged / output_name).write_bytes(image)

        installed = _commit_targets(targets, transaction, expected=baseline)
    return installed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    try:
        outputs = refresh_all(args.output_dir)
    except CoverRefreshError as exc:
        parser.error(str(exc))
    for path in outputs:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
