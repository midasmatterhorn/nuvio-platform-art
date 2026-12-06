"""Translate sanitised Nuvio source filters into TMDB discover parameters.

The only sort allowed here is the source's own newest-first date sort.  There is
no popularity, vote-average, curated-list, or snapshot path.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .errors import FilterError
from .source_map import SourceSpec

# Explicit allow-list.  A new key in the source map must be reviewed here
# instead of being silently dropped.
FILTER_TO_PARAM = {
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

MAX_PAGE = 500  # TMDB hard cap


def _iso(value: date | str) -> str:
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def build_discover_params(
    source: SourceSpec,
    today: date | str,
    page: int = 1,
    *,
    language: str = "en-US",
) -> dict[str, Any]:
    """Return the exact query parameters for one discover page.

    * ``sort_by`` is the date-descending sort from the source, never popularity.
    * the upper date bound is always today (or an earlier source bound).
    * every non-null source filter is preserved under its TMDB name.
    """

    if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= MAX_PAGE:
        raise FilterError(f"page must be an integer within 1..{MAX_PAGE}")

    today_iso = _iso(today)
    date_field = source.date_field
    expected_sort = f"{date_field}.desc"
    if source.sort_by != expected_sort:
        raise FilterError(
            f"{source.folder_id}/{source.title}: refusing non-date sort "
            f"{source.sort_by!r} (expected {expected_sort!r})"
        )

    params: dict[str, Any] = {
        "page": page,
        "sort_by": expected_sort,
        "include_adult": "false",
        "language": language,
    }

    filters = dict(source.filters)
    if "year" in filters:
        params["year" if source.media_type == "movie" else "first_air_date_year"] = filters["year"]

    for name, value in filters.items():
        if name in {"year", "releaseDateGte", "releaseDateLte"}:
            continue
        if name not in FILTER_TO_PARAM:
            raise FilterError(f"{source.folder_id}/{source.title}: unmapped filter {name!r}")
        params[FILTER_TO_PARAM[name]] = value

    gte = filters.get("releaseDateGte")
    lte = filters.get("releaseDateLte")
    if lte is None or lte > today_iso:
        lte = today_iso
    if gte and gte > lte:
        raise FilterError(
            f"{source.folder_id}/{source.title}: no release window "
            f"({gte} is after {lte})"
        )
    if gte:
        params[f"{date_field}.gte"] = gte
    params[f"{date_field}.lte"] = lte

    # Defence in depth: a date-desc sort is the only accepted value, and the
    # upper bound is today.  This also catches a future source map edit.
    if params["sort_by"] != expected_sort:
        raise FilterError("internal sort guard failed")
    if params[f"{date_field}.lte"] > today_iso:
        raise FilterError("internal date guard failed")
    return params


def filter_fingerprint(source: SourceSpec) -> dict[str, Any]:
    """Stable audit record of the source filters actually used."""

    return {
        "media_type": source.media_type,
        "title": source.title,
        "sort_by": source.sort_by,
        "filters": dict(source.filters),
    }


def param_audit(source: SourceSpec, today: date | str) -> dict[str, Any]:
    """Page-1 parameters plus a field-level provenance note (never a key)."""

    params = build_discover_params(source, today, 1)
    return {
        "endpoint": source.endpoint,
        "params": params,
        "derived_from": {
            "sort_by": f"source.sortBy={source.sort_by}",
            "date_lte": f"today={_iso(today)} (or earlier source bound)",
            "filters": sorted(source.filters),
        },
    }
