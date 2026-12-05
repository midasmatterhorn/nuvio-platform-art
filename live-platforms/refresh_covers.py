"""Safely refresh the five shared Nuvio platform collage covers from TMDB.

The layout, logo treatment, colours and left-hand scrim are the original BBC,
ITV, Channel 4, AMC and FX covers. Only the poster tiles change, and only
released titles with real TMDB poster artwork are used.

Both Nuvio profiles use this one shared English artwork set. Posters must be
explicitly tagged ``en`` by TMDB; untagged (null) and foreign-tagged artwork is
rejected, because TMDB also leaves the language empty for art it has not
catalogued, and such art can contain unverified foreign text.

The script has no project imports and reads its logos from ``assets/`` next to
this file, so it can run unchanged in a GitHub Actions checkout. Covers are
rendered into a staging directory and committed with a rollback journal; a
source, download, render or validation failure leaves every previous cover in
place.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import urlopen

from PIL import Image, ImageDraw, ImageOps


BASE_DIR = Path(__file__).resolve().parent
ROOT = BASE_DIR.parent
CONFIG_PATH = BASE_DIR / "sources.json"
DEFAULT_OUTPUT = BASE_DIR / "generated"
EXPECTED_PLATFORMS = {"BBC", "ITV", "Channel 4", "AMC", "FX"}
EXPECTED_PROFILES = {"shared"}
POSTER_COUNT = 12
WIDTH, HEIGHT = 1400, 788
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
# Rendering: the original five cover layouts
# ---------------------------------------------------------------------------


def render_cover(
    platform_name: str,
    poster_paths: Sequence[Path],
    logo_path: Path,
    *,
    logo_tint: str | None = None,
    config: dict[str, Any] | None = None,
) -> bytes:
    """Render the original collage layout, preserving its background and logo treatment."""
    if platform_name not in EXPECTED_PLATFORMS:
        raise CoverRefreshError(f"Unsupported platform: {platform_name}.")
    if len(poster_paths) < POSTER_COUNT:
        raise CoverRefreshError(
            f"{platform_name} needs {POSTER_COUNT} distinct posters; got {len(poster_paths)}."
        )
    if len({Path(path) for path in poster_paths}) != len(poster_paths):
        raise CoverRefreshError(f"{platform_name} poster inputs contain duplicate paths.")
    chosen = list(poster_paths[:POSTER_COUNT])

    if logo_tint is None:
        active_config = config or load_source_config()
        logo_tint = active_config["platforms"][platform_name].get("logo_tint", "original")
    base = Image.new("RGBA", (WIDTH, HEIGHT), (8, 9, 12, 255))

    for index, poster_path in enumerate(chosen):
        try:
            with Image.open(poster_path) as source:
                image = ImageOps.fit(source.convert("RGB"), (230, 345), method=Image.Resampling.LANCZOS)
        except (OSError, ValueError) as exc:
            raise CoverRefreshError(
                f"Could not open a {platform_name} poster input: {Path(poster_path).name}."
            ) from exc
        mask = Image.new("L", (230, 345))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 229, 344), radius=14, fill=255)
        tile = image.convert("RGBA")
        tile.putalpha(mask)
        tile = tile.rotate(13, resample=Image.Resampling.BICUBIC, expand=True)
        col = index % 4
        row = index // 4
        x = 520 + col * 255
        y = -125 + row * 330 - col * 65
        base.alpha_composite(tile, (x, y))

    # Keep the original left-to-right dark scrim and brand logo position.
    scrim = Image.new("RGBA", (WIDTH, HEIGHT))
    alpha = Image.new("L", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(alpha)
    for x in range(WIDTH):
        value = 225 if x < 420 else max(20, int(225 - (x - 420) * 0.29))
        draw.line((x, 0, x, HEIGHT), fill=value)
    scrim.putalpha(alpha)
    base = Image.alpha_composite(base, scrim)

    try:
        with Image.open(logo_path) as source_logo:
            logo = source_logo.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise CoverRefreshError(f"Could not open the original platform logo: {Path(logo_path).name}.") from exc
    logo_alpha = logo.getchannel("A")
    if logo_tint in {"white", "itv-lime"}:
        color = (255, 255, 255, 0) if logo_tint == "white" else (215, 255, 0, 0)
        logo = Image.new("RGBA", logo.size, color)
        logo.putalpha(logo_alpha)
    elif logo_tint != "original":
        raise CoverRefreshError(f"Unknown logo treatment for {platform_name}.")
    logo.thumbnail((430, 190), Image.Resampling.LANCZOS)
    base.alpha_composite(logo, (75, (HEIGHT - logo.height) // 2))

    result = BytesIO()
    base.convert("RGB").save(result, format="JPEG", quality=92, optimize=True)
    data = result.getvalue()
    _validate_rendered_cover(data, platform_name)
    return data


def _validate_rendered_cover(data: bytes, platform_name: str) -> None:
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
    except CoverRefreshError:
        raise
    except (OSError, ValueError) as exc:
        raise CoverRefreshError(f"Could not validate the rendered {platform_name} cover.") from exc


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
        if len(chosen) >= POSTER_COUNT:
            break

    if len(chosen) < POSTER_COUNT:
        raise CoverRefreshError(
            f"{platform_name} returned only {len(chosen)} unique, dated posters; need {POSTER_COUNT}."
        )
    ordered = sorted(
        chosen.values(),
        key=lambda item: (item["release_date"], item["popularity"]),
        reverse=True,
    )
    poster_paths: list[str] = []
    for item in ordered[:POSTER_COUNT]:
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
                    logo_tint=platform.get("logo_tint"),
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
