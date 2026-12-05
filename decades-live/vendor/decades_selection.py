"""Select decade-filtered weekly TMDB trending posters for the Nuvio decade covers.

Scope: selection only. This module never downloads images, never renders a
cover, never writes a Nuvio profile and never publishes anything. It emits a
manifest of real TMDB ids and poster paths in weekly-trending order, which a
separate (not yet approved) renderer could consume.

Rules enforced here:

* Source is TMDB ``/trending/all/week`` - the real weekly trending list, in the
  order TMDB returns it. No popularity, discover or new-release endpoint is
  used as a substitute.
* The scan is adaptive up to 500 pages, fetched once and shared by every
  decade and profile. It continues while any profile/decade still has fewer
  than 12 posters *after* strict language-tagged image filtering. Pages are
  fetched in ordered windows with bounded worker concurrency and one shared
  minimum request interval; each title's images payload is fetched once and
  reused by both profiles.
* Only items released inside the requested decade and no later than today are
  eligible. Undated and future-dated items are skipped.
* The decade definitions, per-decade media types and vote-count floors are the
  existing ``collection-10lar`` filters (see ``decades.json``).
* A poster must be language tagged ``tr`` then ``en`` for Nihal, and ``en`` for
  Baran. Untagged and foreign-language posters are skipped, never substituted.
* If fewer than the requested number of posters qualify, that decade alone is
  marked ``insufficient`` with ``action: preserve_existing``. Its existing
  artwork is left alone; no other decade is affected and nothing is backfilled.
* ``TMDB_API_KEY`` is read from the environment only. It is never accepted as a
  CLI argument, written to a file, or included in an error message.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "decades.json"
DEFAULT_API_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p/original"
TRENDING_MEDIA = "all"
TRENDING_WINDOW = "week"
MEDIA_TYPES = ("movie", "tv")
PROFILE_NAMES = ("baran", "nihal")
MAX_PAGE_LIMIT = 500
MAX_WORKERS_LIMIT = 16
MAX_PACING_INTERVAL = 5.0

# The exact filters requested by the existing decade folders. Config loading
# fails if decades.json drifts from this table rather than silently selecting
# a different set of titles.
EXPECTED_FILTERS: tuple[tuple[str, int, tuple[str, ...], dict[str, int]], ...] = (
    ("1930s", 1930, ("movie",), {"movie": 20}),
    ("1940s", 1940, ("movie",), {"movie": 20}),
    ("1950s", 1950, ("movie", "tv"), {"movie": 20, "tv": 5}),
    ("1960s", 1960, ("movie", "tv"), {"movie": 20, "tv": 5}),
    ("1970s", 1970, ("movie", "tv"), {"movie": 20, "tv": 5}),
    ("1980s", 1980, ("movie", "tv"), {"movie": 20, "tv": 10}),
    ("1990s", 1990, ("movie", "tv"), {"movie": 20, "tv": 10}),
    ("2000s", 2000, ("movie", "tv"), {"movie": 20, "tv": 20}),
    ("2010s", 2010, ("movie", "tv"), {"movie": 20, "tv": 20}),
    ("2020s", 2020, ("movie", "tv"), {"movie": 20, "tv": 20}),
)


class SelectionError(RuntimeError):
    """Raised when the selection cannot be produced safely."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Decade:
    key: str
    start: date
    end: date
    media_types: tuple[str, ...]
    vote_count_min: Mapping[str, int]
    source_folder: str

    def includes_date(self, released: date, today: date) -> bool:
        """Released inside the decade and not in the future."""
        return self.start <= released <= min(self.end, today)

    def includes_media(self, media_type: str) -> bool:
        return media_type in self.media_types

    def meets_floor(self, media_type: str, vote_count: int) -> bool:
        return vote_count >= self.vote_count_min.get(media_type, 0)


def _parse_date(value: Any, *, what: str) -> date:
    if not isinstance(value, str):
        raise SelectionError(f"{what} must be an ISO date string.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SelectionError(f"{what} is not a valid ISO date.") from exc


def _require_int(value: Any, *, what: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise SelectionError(f"{what} must be an integer >= {minimum}.")
    return value


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load and strictly validate the checked-in decade configuration."""
    path = Path(config_path) if config_path is not None else CONFIG_PATH
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SelectionError("Could not read the decade configuration.") from exc
    if not isinstance(config, dict):
        raise SelectionError("The decade configuration must be a JSON object.")
    if config.get("version") != 1:
        raise SelectionError("Unsupported decade configuration version.")

    targets = config.get("targets")
    if not isinstance(targets, dict):
        raise SelectionError("Configuration needs a targets object.")
    target = _require_int(
        targets.get("posters_per_decade"), what="targets.posters_per_decade", minimum=1
    )

    trending = config.get("trending")
    if not isinstance(trending, dict):
        raise SelectionError("Configuration needs a trending object.")
    if trending.get("media") != TRENDING_MEDIA or trending.get("window") != TRENDING_WINDOW:
        raise SelectionError("Only the all/week trending list is supported.")
    max_pages = _require_int(
        trending.get("max_pages"), what="trending.max_pages", minimum=1
    )
    if max_pages > MAX_PAGE_LIMIT:
        raise SelectionError(f"trending.max_pages must be {MAX_PAGE_LIMIT} or fewer.")

    policy = config.get("request_policy")
    if not isinstance(policy, dict):
        raise SelectionError("Configuration needs a request_policy object.")
    max_workers = _require_int(
        policy.get("max_workers"), what="request_policy.max_workers", minimum=1
    )
    if max_workers > MAX_WORKERS_LIMIT:
        raise SelectionError(f"request_policy.max_workers must be {MAX_WORKERS_LIMIT} or fewer.")
    try:
        min_interval = float(policy.get("min_interval_seconds"))
    except (TypeError, ValueError) as exc:
        raise SelectionError("request_policy.min_interval_seconds must be a number.") from exc
    if not 0.0 <= min_interval <= MAX_PACING_INTERVAL:
        raise SelectionError(
            f"request_policy.min_interval_seconds must be between 0 and {MAX_PACING_INTERVAL}."
        )

    profiles = config.get("profiles")
    if not isinstance(profiles, dict) or set(profiles) != set(PROFILE_NAMES):
        raise SelectionError("Configuration must contain exactly the baran and nihal profiles.")
    expected_languages = {"baran": ["en"], "nihal": ["tr", "en"]}
    subdirs: set[str] = set()
    for name in PROFILE_NAMES:
        profile = profiles[name]
        if not isinstance(profile, dict):
            raise SelectionError(f"Profile {name} must be an object.")
        if profile.get("poster_languages") != expected_languages[name]:
            raise SelectionError(f"Profile {name} has the wrong poster language order.")
        if profile.get("allow_untagged") is not False:
            raise SelectionError(f"Profile {name} must not allow untagged posters.")
        subdir = profile.get("subdir")
        if not isinstance(subdir, str):
            raise SelectionError(f"Profile {name} needs a subdir string.")
        if subdir:
            if Path(subdir).is_absolute() or ".." in Path(subdir).parts:
                raise SelectionError(f"Profile {name} subdir must stay inside the output root.")
            if subdir in subdirs:
                raise SelectionError("Profiles must not share an output directory.")
        subdirs.add(subdir)
    if profiles["nihal"]["subdir"] == "":
        raise SelectionError("The nihal profile must use a separate output subdirectory.")

    raw_decades = config.get("decades")
    if not isinstance(raw_decades, list) or len(raw_decades) != len(EXPECTED_FILTERS):
        raise SelectionError("Configuration must contain all ten requested decades.")
    decades: list[Decade] = []
    for entry, (key, year, media_types, floors) in zip(raw_decades, EXPECTED_FILTERS):
        if not isinstance(entry, dict) or entry.get("key") != key:
            raise SelectionError(f"Decade {key} is missing or out of order.")
        start = _parse_date(entry.get("start"), what=f"{key}.start")
        end = _parse_date(entry.get("end"), what=f"{key}.end")
        if start != date(year, 1, 1) or end != date(year + 9, 12, 31):
            raise SelectionError(f"Decade {key} does not use its requested year bounds.")
        if entry.get("media_types") != list(media_types):
            raise SelectionError(f"Decade {key} does not use its requested media types.")
        if entry.get("vote_count_min") != floors:
            raise SelectionError(f"Decade {key} does not use its requested vote-count floor.")
        if entry.get("source_folder") != f"folder-dc-{year}":
            raise SelectionError(f"Decade {key} has the wrong source folder id.")
        decades.append(
            Decade(
                key=key,
                start=start,
                end=end,
                media_types=media_types,
                vote_count_min=dict(floors),
                source_folder=f"folder-dc-{year}",
            )
        )

    config["_decades"] = tuple(decades)
    config["_target"] = target
    config["_max_pages"] = max_pages
    config["_request_policy"] = {
        "max_workers": max_workers,
        "min_interval_seconds": min_interval,
    }
    config["_config_path"] = str(path)
    return config


# ---------------------------------------------------------------------------
# Trending collection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrendingItem:
    tmdb_id: int
    media_type: str
    title: str
    release_date: date
    vote_count: int
    trending_rank: int


def _release_date(entry: Mapping[str, Any], media_type: str) -> date | None:
    key = "first_air_date" if media_type == "tv" else "release_date"
    value = entry.get(key)
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _vote_count(entry: Mapping[str, Any]) -> int:
    value = entry.get("vote_count")
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


class RequestPacer:
    """Global minimum spacing between request starts, safe across workers."""

    def __init__(
        self,
        min_interval_seconds: float,
        *,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        try:
            interval = float(min_interval_seconds)
        except (TypeError, ValueError) as exc:
            raise SelectionError("Request pacing interval must be a number.") from exc
        if not 0.0 <= interval <= MAX_PACING_INTERVAL:
            raise SelectionError(
                f"Request pacing interval must be between 0 and {MAX_PACING_INTERVAL}."
            )
        self._interval = interval
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        if self._interval <= 0:
            return
        with self._lock:
            now = self._clock()
            delay = self._next_at - now
            if delay > 0:
                self._sleep(delay)
                now = self._clock()
            self._next_at = max(now, self._next_at) + self._interval


def _validate_payload(payload: Any) -> tuple[list[Any], int]:
    if not isinstance(payload, Mapping):
        raise SelectionError("TMDB trending response was not an object.")
    results = payload.get("results")
    if not isinstance(results, list):
        raise SelectionError("TMDB trending response had no results list.")
    total_pages = payload.get("total_pages", 1)
    if isinstance(total_pages, bool) or not isinstance(total_pages, int):
        total_pages = 1
    return results, max(1, total_pages)


def _consume_page(
    payload: Any,
    rank: int,
    seen: set[tuple[str, int]],
) -> tuple[list[TrendingItem], int, bool]:
    """Turn one page into ranked candidates while preserving provider order."""
    results, _ = _validate_payload(payload)
    items: list[TrendingItem] = []
    for entry in results:
        rank += 1
        if not isinstance(entry, Mapping):
            continue
        media_type = entry.get("media_type")
        if media_type not in MEDIA_TYPES:
            continue
        tmdb_id = entry.get("id")
        if isinstance(tmdb_id, bool) or not isinstance(tmdb_id, int) or tmdb_id <= 0:
            continue
        released = _release_date(entry, media_type)
        if released is None:
            continue
        if (media_type, tmdb_id) in seen:
            continue
        seen.add((media_type, tmdb_id))
        title = entry.get("original_title") or entry.get("original_name") or ""
        items.append(
            TrendingItem(
                tmdb_id=tmdb_id,
                media_type=media_type,
                title=str(title),
                release_date=released,
                vote_count=_vote_count(entry),
                trending_rank=rank,
            )
        )
    return items, rank, bool(results)


def _item_matches_decade(item: TrendingItem, decade: Decade, today: date) -> bool:
    return (
        decade.includes_media(item.media_type)
        and decade.includes_date(item.release_date, today)
        and decade.meets_floor(item.media_type, item.vote_count)
    )


def _fetch_page(client: Any, page: int, pacer: RequestPacer) -> Any:
    pacer.wait()
    return client.weekly_trending(page)


def _fetch_page_window(
    executor: ThreadPoolExecutor,
    client: Any,
    pages: Sequence[int],
    pacer: RequestPacer,
) -> list[Any]:
    """Fetch a window concurrently, returning payloads in page order."""
    futures = [executor.submit(_fetch_page, client, page, pacer) for page in pages]
    return [future.result() for future in futures]


def collect_trending(
    client: Any,
    *,
    today: date,
    max_pages: int,
    max_workers: int = 1,
    pacer: RequestPacer | None = None,
    progress: Callable[[Sequence[TrendingItem]], bool] | None = None,
) -> list[TrendingItem]:
    """Return the weekly trending movie/TV list with TMDB order and ranks.

    Rank counts every raw entry (including people and malformed rows) so it
    remains the item's position in the real weekly list. Duplicate ids keep
    their first occurrence. No date or decade filtering happens here.

    Pages are fetched in ordered windows. After each page, ``progress`` receives
    that page's new candidates in provider order and returns whether more pages
    are still needed. The selector uses this to continue scanning based on
    language-filtered selections, not raw candidate counts. A decade/profile
    that can never fill (as with 1930s/1940s in live data) therefore runs the
    scan to the 500-page cap. Pages are fetched once and shared by every
    decade/profile.
    """
    if not isinstance(today, date):
        raise SelectionError("today must be a date.")
    max_pages = _require_int(max_pages, what="max_pages", minimum=1)
    if max_pages > MAX_PAGE_LIMIT:
        raise SelectionError(f"max_pages must be {MAX_PAGE_LIMIT} or fewer.")
    max_workers = _require_int(max_workers, what="max_workers", minimum=1)
    if max_workers > MAX_WORKERS_LIMIT:
        raise SelectionError(f"max_workers must be {MAX_WORKERS_LIMIT} or fewer.")
    pacing = pacer if pacer is not None else RequestPacer(0)

    items: list[TrendingItem] = []
    seen: set[tuple[str, int]] = set()
    rank = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        first = _fetch_page(client, 1, pacing)
        first_items, rank, has_results = _consume_page(first, rank, seen)
        items.extend(first_items)
        _, total_pages = _validate_payload(first)
        limit = min(max_pages, total_pages)
        if not has_results or limit <= 1:
            if progress is not None and has_results:
                progress(first_items)
            return items
        if progress is not None and not progress(first_items):
            return items

        next_page = 2
        while next_page <= limit:
            window = list(range(next_page, min(next_page + max_workers, limit + 1)))
            payloads = _fetch_page_window(executor, client, window, pacing)
            for payload in payloads:
                page_items, rank, has_results = _consume_page(payload, rank, seen)
                items.extend(page_items)
                if not has_results:
                    return items
                if progress is not None and not progress(page_items):
                    return items
            next_page = window[-1] + 1
    return items


# ---------------------------------------------------------------------------
# Poster selection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SelectedPoster:
    tmdb_id: int
    media_type: str
    title: str
    release_date: date
    poster_path: str
    poster_language: str
    trending_rank: int

    @property
    def poster_url(self) -> str:
        return f"{IMAGE_BASE}{self.poster_path}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "tmdb_id": self.tmdb_id,
            "media_type": self.media_type,
            "title": self.title,
            "release_date": self.release_date.isoformat(),
            "poster_path": self.poster_path,
            "poster_language": self.poster_language,
            "poster_url": self.poster_url,
            "trending_rank": self.trending_rank,
        }


@dataclass(frozen=True)
class DecadeSelection:
    decade: str
    requested: int
    selected: tuple[SelectedPoster, ...]
    candidates_in_decade: int
    skipped_no_tagged_poster: int
    skipped_duplicate_poster: int

    @property
    def status(self) -> str:
        return "ok" if len(self.selected) == self.requested else "insufficient"

    @property
    def action(self) -> str:
        """What a downstream renderer may do with this decade's existing art."""
        return "replace" if self.status == "ok" else "preserve_existing"

    @property
    def reason(self) -> str | None:
        if self.status == "ok":
            return None
        return (
            f"Only {len(self.selected)} of {self.requested} requested posters qualified in "
            f"{self.decade}: {self.candidates_in_decade} released trending items matched the "
            f"decade filters, {self.skipped_no_tagged_poster} had no approved language-tagged "
            f"poster, and {self.skipped_duplicate_poster} reused an already selected poster. "
            "Existing artwork is preserved for this decade only; no popular, discover or "
            "new-release fallback was used."
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "action": self.action,
            "requested": self.requested,
            "selected": [poster.to_dict() for poster in self.selected],
            "candidates_in_decade": self.candidates_in_decade,
            "skipped_no_tagged_poster": self.skipped_no_tagged_poster,
            "skipped_duplicate_poster": self.skipped_duplicate_poster,
            "reason": self.reason,
        }


def _pick_tagged_poster(
    posters: Any, languages: Sequence[str]
) -> tuple[str, str] | None:
    """Pick the best poster in language order; untagged/foreign never qualify."""
    if not isinstance(posters, list):
        raise SelectionError("TMDB image response had no posters list.")
    valid: list[tuple[str, str, float, int, int]] = []
    for poster in posters:
        if not isinstance(poster, Mapping):
            continue
        path = poster.get("file_path")
        language = poster.get("iso_639_1")
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
            continue
        if not isinstance(language, str) or not language:
            continue
        vote_average = poster.get("vote_average")
        vote_count = poster.get("vote_count")
        width = poster.get("width")
        height = poster.get("height")
        valid.append(
            (
                path,
                language,
                float(vote_average) if isinstance(vote_average, (int, float)) else 0.0,
                int(vote_count) if isinstance(vote_count, int) and not isinstance(vote_count, bool) else 0,
                (int(width) if isinstance(width, int) and not isinstance(width, bool) else 0)
                * (int(height) if isinstance(height, int) and not isinstance(height, bool) else 0),
            )
        )
    for language in languages:
        matches = [poster for poster in valid if poster[1] == language]
        if matches:
            matches.sort(key=lambda poster: (-poster[2], -poster[3], -poster[4], poster[0]))
            return matches[0][0], matches[0][1]
    return None


def _resolve_poster(
    client: Any,
    item: TrendingItem,
    languages: tuple[str, ...],
    cache: dict[tuple[str, int, tuple[str, ...]], Mapping[str, Any]],
    pacer: RequestPacer,
    fetch_languages: tuple[str, ...] | None = None,
) -> tuple[str, str] | None:
    """Resolve a strict language-tagged poster, sharing one payload per title.

    ``fetch_languages`` is the union requested for all active profiles so a
    single images response serves Baran and Nihal; ``languages`` is this
    profile's preference order.
    """
    requested = tuple(fetch_languages) if fetch_languages is not None else languages
    key = (item.media_type, item.tmdb_id, requested)
    if key not in cache:
        pacer.wait()
        payload = client.poster_images(item.media_type, item.tmdb_id, list(requested))
        if not isinstance(payload, Mapping):
            raise SelectionError("TMDB image response was not an object.")
        cache[key] = payload
    return _pick_tagged_poster(cache[key].get("posters"), languages)


class DecadeTracker:
    """Incremental, language-filtered selection state for one profile/decade."""

    def __init__(
        self,
        client: Any,
        decade: Decade,
        profile: Mapping[str, Any],
        *,
        today: date,
        target: int,
        image_cache: dict[tuple[str, int, tuple[str, ...]], Mapping[str, Any]],
        pacer: RequestPacer,
        fetch_languages: Sequence[str] | None = None,
    ) -> None:
        self.client = client
        self.decade = decade
        self.today = today
        self.target = _require_int(target, what="target", minimum=1)
        self.languages = tuple(profile["poster_languages"])
        if not self.languages:
            raise SelectionError("A profile must request at least one poster language.")
        self.fetch_languages = (
            tuple(fetch_languages) if fetch_languages is not None else self.languages
        )
        if not set(self.languages).issubset(set(self.fetch_languages)):
            raise SelectionError("Fetch languages must include the profile's poster languages.")
        self.image_cache = image_cache
        self.pacer = pacer
        self.selected: list[SelectedPoster] = []
        self.used_paths: set[str] = set()
        self.candidates_in_decade = 0
        self.skipped_language = 0
        self.skipped_duplicate = 0

    @property
    def done(self) -> bool:
        return len(self.selected) >= self.target

    def consume(self, items: Sequence[TrendingItem]) -> None:
        """Consume new provider-ordered candidates; stop once this state is full."""
        if self.done:
            return
        for item in items:
            if self.done:
                break
            if not _item_matches_decade(item, self.decade, self.today):
                continue
            self.candidates_in_decade += 1
            poster = _resolve_poster(
                self.client,
                item,
                self.languages,
                self.image_cache,
                self.pacer,
                self.fetch_languages,
            )
            if poster is None:
                self.skipped_language += 1
                continue
            poster_path, poster_language = poster
            if poster_path in self.used_paths:
                self.skipped_duplicate += 1
                continue
            self.used_paths.add(poster_path)
            self.selected.append(
                SelectedPoster(
                    tmdb_id=item.tmdb_id,
                    media_type=item.media_type,
                    title=item.title,
                    release_date=item.release_date,
                    poster_path=poster_path,
                    poster_language=poster_language,
                    trending_rank=item.trending_rank,
                )
            )

    def result(self) -> DecadeSelection:
        return DecadeSelection(
            decade=self.decade.key,
            requested=self.target,
            selected=tuple(self.selected),
            candidates_in_decade=self.candidates_in_decade,
            skipped_no_tagged_poster=self.skipped_language,
            skipped_duplicate_poster=self.skipped_duplicate,
        )


def select_decade(
    client: Any,
    candidates: Sequence[TrendingItem],
    decade: Decade,
    profile: Mapping[str, Any],
    *,
    today: date,
    target: int,
    image_cache: dict[tuple[str, int, tuple[str, ...]], Mapping[str, Any]] | None = None,
    pacer: RequestPacer | None = None,
    fetch_languages: Sequence[str] | None = None,
) -> DecadeSelection:
    """Select up to ``target`` posters, preserving weekly trending order."""
    cache = image_cache if image_cache is not None else {}
    pacing = pacer if pacer is not None else RequestPacer(0)
    tracker = DecadeTracker(
        client,
        decade,
        profile,
        today=today,
        target=target,
        image_cache=cache,
        pacer=pacing,
        fetch_languages=fetch_languages,
    )
    tracker.consume(candidates)
    return tracker.result()


# ---------------------------------------------------------------------------
# Profile / whole-run selection
# ---------------------------------------------------------------------------


def select_all(
    client: Any,
    config: Mapping[str, Any],
    *,
    today: date | None = None,
    profiles: Sequence[str] | None = None,
    max_pages: int | None = None,
    max_workers: int | None = None,
    min_interval_seconds: float | None = None,
) -> dict[str, Any]:
    """Select decade posters for both profiles from one shared trending fetch.

    Pages are scanned adaptively once, in provider order, with bounded worker
    concurrency and a shared request pacer. Only the two client methods required
    by selection are called: ``weekly_trending`` and ``poster_images``. There is
    no popularity/discover/new-release fallback path.

    An insufficient decade carries ``action: preserve_existing``; it never
    aborts or alters the other decades' results and never touches artwork.
    Scanning continues until every tracked profile/decade reaches the target
    after language filtering or all available pages are exhausted.
    """
    active_today = today if today is not None else date.today()
    if not isinstance(active_today, date):
        raise SelectionError("today must be a date.")
    active_profiles = tuple(profiles) if profiles is not None else PROFILE_NAMES
    unknown = [name for name in active_profiles if name not in PROFILE_NAMES]
    if unknown:
        raise SelectionError(f"Unknown profile: {unknown[0]}.")
    if (
        "_decades" not in config
        or "_target" not in config
        or "_max_pages" not in config
        or "_request_policy" not in config
    ):
        raise SelectionError("select_all needs a config returned by load_config().")

    policy = config["_request_policy"]
    page_limit = max_pages if max_pages is not None else int(config["_max_pages"])
    workers = max_workers if max_workers is not None else int(policy["max_workers"])
    interval = (
        min_interval_seconds
        if min_interval_seconds is not None
        else float(policy["min_interval_seconds"])
    )
    target = int(config["_target"])
    if not active_profiles:
        raise SelectionError("At least one profile is required.")
    pacer = RequestPacer(interval)

    fetch_languages: list[str] = []
    for name in active_profiles:
        for code in config["profiles"][name]["poster_languages"]:
            if code not in fetch_languages:
                fetch_languages.append(code)
    fetch_order = tuple(fetch_languages)

    image_cache: dict[tuple[str, int, tuple[str, ...]], Mapping[str, Any]] = {}
    trackers: dict[tuple[str, str], DecadeTracker] = {}
    for name in active_profiles:
        profile = config["profiles"][name]
        for decade in config["_decades"]:
            trackers[(name, decade.key)] = DecadeTracker(
                client,
                decade,
                profile,
                today=active_today,
                target=target,
                image_cache=image_cache,
                pacer=pacer,
                fetch_languages=fetch_order,
            )

    def still_needed(new_items: Sequence[TrendingItem]) -> bool:
        for tracker in trackers.values():
            tracker.consume(new_items)
        return not all(tracker.done for tracker in trackers.values())

    collect_trending(
        client,
        today=active_today,
        max_pages=page_limit,
        max_workers=workers,
        pacer=pacer,
        progress=still_needed,
    )

    manifest: dict[str, Any] = {
        "version": 1,
        "generated_for": active_today.isoformat(),
        "source": f"tmdb /trending/{TRENDING_MEDIA}/{TRENDING_WINDOW}",
        "fallback": "none",
        "profiles": {},
    }
    for name in active_profiles:
        profile = config["profiles"][name]
        decades: dict[str, Any] = {}
        for decade in config["_decades"]:
            decades[decade.key] = trackers[(name, decade.key)].result().to_dict()
        replace = [key for key, value in decades.items() if value["action"] == "replace"]
        preserve = [
            key for key, value in decades.items() if value["action"] == "preserve_existing"
        ]
        manifest["profiles"][name] = {
            "poster_languages": list(profile["poster_languages"]),
            "subdir": profile["subdir"],
            "status": "complete" if not preserve else "partial",
            "replace_decades": replace,
            "preserve_existing_decades": preserve,
            "decades": decades,
        }
    return manifest


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


class TMDBClient:
    """Minimal read-only TMDB client. The key is never stored in output."""

    def __init__(
        self,
        api_key: str,
        *,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 20.0,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise SelectionError("TMDB_API_KEY is missing or empty.")
        if not isinstance(timeout, (int, float)) or timeout <= 0:
            raise SelectionError("timeout must be positive.")
        self._api_key = api_key.strip()
        self._api_base = api_base.rstrip("/")
        self._timeout = float(timeout)

    def __repr__(self) -> str:
        return f"TMDBClient(api_base={self._api_base!r})"

    @classmethod
    def from_env(cls, **kwargs: Any) -> "TMDBClient":
        key = os.environ.get("TMDB_API_KEY")
        if not key:
            raise SelectionError("TMDB_API_KEY is not set in the environment.")
        return cls(key, **kwargs)

    def _get(self, path: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        query = dict(params)
        query["api_key"] = self._api_key
        url = f"{self._api_base}/{path.lstrip('/')}?{urlencode(query)}"
        try:
            with urlopen(url, timeout=self._timeout) as response:
                data = response.read()
        except HTTPError as exc:
            # Never include the URL: it carries the API key.
            raise SelectionError(f"TMDB request failed with HTTP status {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise SelectionError("TMDB request failed before a response arrived.") from None
        try:
            payload = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SelectionError("TMDB returned an unreadable response.") from None
        if not isinstance(payload, Mapping):
            raise SelectionError("TMDB returned an unexpected response shape.")
        return payload

    def weekly_trending(self, page: int) -> Mapping[str, Any]:
        page = _require_int(page, what="page", minimum=1)
        return self._get(
            f"/trending/{TRENDING_MEDIA}/{TRENDING_WINDOW}",
            {"page": page, "language": "en-US"},
        )

    def poster_images(
        self, media_type: str, tmdb_id: int, languages: Sequence[str]
    ) -> Mapping[str, Any]:
        if media_type not in MEDIA_TYPES:
            raise SelectionError("Unsupported media type for image lookup.")
        tmdb_id = _require_int(tmdb_id, what="tmdb_id", minimum=1)
        codes = [str(code) for code in languages if isinstance(code, str) and code]
        if not codes:
            raise SelectionError("At least one poster language is required.")
        return self._get(
            f"/{media_type}/{tmdb_id}/images",
            {"include_image_language": ",".join(codes)},
        )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Select decade-filtered weekly TMDB trending posters (no rendering)."
    )
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--profile", choices=(*PROFILE_NAMES, "all"), default="all")
    parser.add_argument("--today", type=date.fromisoformat, default=None)
    parser.add_argument("--max-pages", type=int, default=None)
    parser.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help="Override request concurrency (1-16); config default is 8.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON manifest path; stdout when omitted.",
    )
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        profiles = PROFILE_NAMES if args.profile == "all" else (args.profile,)
        client = TMDBClient.from_env()
        manifest = select_all(
            client,
            config,
            today=args.today,
            profiles=profiles,
            max_pages=args.max_pages,
            max_workers=args.max_workers,
        )
    except SelectionError as exc:
        print(f"decades-selection: {exc}", file=sys.stderr)
        return 1

    text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    if args.output is not None:
        destination = args.output
        if destination.exists():
            raise SystemExit("Refusing to overwrite an existing manifest.")
        destination.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
