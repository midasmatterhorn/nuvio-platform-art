"""Load the real membership of each target folder from its own source.

No source is guessed or substituted.  Each loader reads the exact source
definition in ``assets/source-map.json``:

* Trending Now  -> TMDB discover, popularity order, vote_count >= 10 (movie+TV)
* Top Picks     -> TMDB list 8704342
* IMDb Top Rated-> Stremlist addon catalogs (movie+series)
* Movie Series  -> the 236 TMDB collection ids listed by the folder

Membership order is whatever the source returns.  Selection later re-sorts the
members by real release date; popularity is never used to choose a title.
"""
from __future__ import annotations

import concurrent.futures
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .config import COVERS, Cover, ContractError, load_source_map
from .stremlist import StremlistClient, StremlistError
from .tmdb import TmdbClient, TmdbError, poster_url

FILTER_MAP = {
    "withGenres": "with_genres",
    "withoutGenres": "without_genres",
    "withKeywords": "with_keywords",
    "withoutKeywords": "without_keywords",
    "withNetworks": "with_networks",
    "withCompanies": "with_companies",
    "withoutCompanies": "without_companies",
    "withOriginCountry": "with_origin_country",
    "withWatchProviders": "with_watch_providers",
    "withoutWatchProviders": "without_watch_providers",
    "watchRegion": "watch_region",
    "withOriginalLanguage": "with_original_language",
    "voteCountGte": "vote_count.gte",
    "voteAverageGte": "vote_average.gte",
    "voteAverageLte": "vote_average.lte",
}


@dataclass
class Candidate:
    media_type: str
    source_id: str
    title: str
    release_date: str | None
    precision: str
    poster_url: str | None
    source_kind: str
    source_index: int
    catalog_id: str | None = None
    extra: dict = field(default_factory=dict)

    def sort_key(self):
        """Newest first, then title, then source id.

        Only the verified release date participates.  ``popularity`` is stored
        as provenance but is deliberately absent from this key.
        """
        ordinal = date.fromisoformat(self.release_date).toordinal() if self.release_date else 0
        return (-ordinal, self.title.casefold(), self.source_id)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_day(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return None
    return day.isoformat()


def _discover_params(source: dict, media: str, today: str, page: int) -> dict:
    filters = source.get("filters") or {}
    params: dict[str, Any] = {"language": "en-US", "page": page, "include_adult": "false"}
    sort_by = source.get("sortBy")
    if sort_by:
        params["sort_by"] = sort_by
    for key, param in FILTER_MAP.items():
        value = filters.get(key)
        if value is not None:
            params[param] = value
    gte = filters.get("releaseDateGte")
    lte = filters.get("releaseDateLte")
    date_prefix = "primary_release_date" if media == "movie" else "first_air_date"
    if gte:
        params[date_prefix + ".gte"] = gte
    # Never allow a source bound beyond today.
    params[date_prefix + ".lte"] = min(lte, today) if lte else today
    year = filters.get("year")
    if year:
        params["year" if media == "movie" else "first_air_date_year"] = year
    return params


def load_trending(client: TmdbClient, cover: Cover, today: str) -> tuple[list[Candidate], dict]:
    row = load_source_map()[cover.folder_id]
    sources = row.get("sources") or []
    candidates: list[Candidate] = []
    stats = []
    index = 0
    for source in sources:
        media = "movie" if source.get("mediaType") == "MOVIE" else "tv"
        if source.get("tmdbSourceType") != "DISCOVER":
            raise ContractError("Trending Now source is not a DISCOVER source")
        page_count = int(cover.membership_pages or 5)
        page_rows = 0
        for page in range(1, page_count + 1):
            payload = client.discover(media, _discover_params(source, media, today, page))
            results = payload.get("results")
            if not isinstance(results, list):
                raise TmdbError("discover response has no results")
            for item in results:
                if not isinstance(item, dict):
                    continue
                if item.get("adult"):
                    continue
                title = _clean(item.get("title") or item.get("name"))
                release = normalize_day(item.get("release_date") if media == "movie" else item.get("first_air_date"))
                path = _clean(item.get("poster_path"))
                source_id = f"{media}:{item.get('id')}"
                candidates.append(
                    Candidate(
                        media_type=media,
                        source_id=source_id,
                        title=title or "",
                        release_date=release,
                        precision="day" if release else "none",
                        poster_url=poster_url(path) if path else None,
                        source_kind="tmdb_discover",
                        source_index=index,
                        extra={"page": page, "popularity": item.get("popularity")},
                    )
                )
                index += 1
                page_rows += 1
            if page >= int(payload.get("total_pages") or 0):
                break
        stats.append({"media": media, "sort_by": source.get("sortBy"), "pages": page_count, "rows": page_rows})
    return candidates, {
        "kind": "tmdb_discover",
        "sources": stats,
        "pages_per_source": int(cover.membership_pages or 5),
        "note": "membership is the source's own popularity order; selection re-sorts by release date",
    }


def load_top_picks(client: TmdbClient, cover: Cover, today: str) -> tuple[list[Candidate], dict]:
    if not cover.list_id:
        raise ContractError("Top Picks has no list id")
    candidates: list[Candidate] = []
    index = 0
    page = 1
    total_pages = 1
    rows = 0
    while page <= total_pages:
        payload = client.list(cover.list_id, page)
        items = payload.get("items")
        if not isinstance(items, list):
            raise TmdbError("TMDB list response has no items")
        total_pages = int(payload.get("total_pages") or 1)
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("media_type") not in (None, "movie"):
                index += 1
                continue
            title = _clean(item.get("title") or item.get("name"))
            release = normalize_day(item.get("release_date"))
            path = _clean(item.get("poster_path"))
            candidates.append(
                Candidate(
                    media_type="movie",
                    source_id=f"movie:{item.get('id')}",
                    title=title or "",
                    release_date=release,
                    precision="day" if release else "none",
                    poster_url=poster_url(path) if path else None,
                    source_kind="tmdb_list",
                    source_index=index,
                    extra={"list_id": cover.list_id},
                )
            )
            index += 1
            rows += 1
        page += 1
        if page > 100:
            break
    return candidates, {
        "kind": "tmdb_list",
        "list_id": cover.list_id,
        "pages": total_pages,
        "rows": rows,
    }


def load_stremlist(client: StremlistClient, cover: Cover, today: str) -> tuple[list[Candidate], dict]:
    candidates: list[Candidate] = []
    catalogs = []
    index = 0
    for catalog_id in cover.catalog_ids:
        media = "series" if catalog_id.endswith("-series") else "movie"
        metas, meta = client.catalog(media, catalog_id)
        rows = 0
        for item in metas:
            title = _clean(item.get("name"))
            released = normalize_day(item.get("released"))
            precision = "day"
            if not released:
                year = _clean(item.get("releaseInfo"))
                if year and year[:4].isdigit():
                    released = f"{year[:4]}-01-01"
                    precision = "year"
                else:
                    released = None
                    precision = "none"
            poster = _clean(item.get("poster"))
            if poster and not poster.startswith(("http://", "https://")):
                poster = None
            source_id = _clean(item.get("imdb_id") or item.get("id")) or f"{media}:{title}:{poster}"
            candidates.append(
                Candidate(
                    media_type="movie" if media == "movie" else "tv",
                    source_id=str(source_id),
                    title=title or "",
                    release_date=released,
                    precision=precision,
                    poster_url=poster,
                    source_kind="stremlist_catalog",
                    source_index=index,
                    catalog_id=catalog_id,
                    extra={"catalog_name": meta.get("catalog_name")},
                )
            )
            index += 1
            rows += 1
        catalogs.append({**meta, "rows": rows})
    return candidates, {"kind": "stremlist", "addon_id": cover.addon_id, "catalogs": catalogs}


def _load_collection(client: TmdbClient, collection_id: int, title: str, today: str, pacer) -> dict:
    pacer()
    try:
        payload = client.collection(collection_id)
    except TmdbError as exc:
        return {"id": collection_id, "name": title, "error": str(exc)}
    parts = payload.get("parts") or []
    newest = None
    for part in parts:
        if not isinstance(part, dict):
            continue
        release = normalize_day(part.get("release_date"))
        if not release or release > today:
            continue
        row = (release, _clean(part.get("title")) or "", part.get("id"))
        if newest is None or row > newest:
            newest = row
    return {
        "id": collection_id,
        "name": _clean(payload.get("name")) or title,
        "poster_path": _clean(payload.get("poster_path")),
        "newest_release": newest[0] if newest else None,
        "newest_title": newest[1] if newest else None,
        "newest_id": newest[2] if newest else None,
        "parts": len(parts),
    }


class _Pacer:
    def __init__(self, interval: float = 0.06):
        self.interval = interval
        self.lock = threading.Lock()
        self.next_at = 0.0

    def __call__(self):
        with self.lock:
            now = time.time()
            wait = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if wait:
            time.sleep(wait)


def load_movie_series(client: TmdbClient, cover: Cover, today: str, *, workers: int = 12) -> tuple[list[Candidate], dict]:
    row = load_source_map()[cover.folder_id]
    collections = []
    for source in row.get("sources") or []:
        if source.get("tmdbSourceType") != "COLLECTION":
            raise ContractError("Movie Series source is not a COLLECTION source")
        collections.append((int(source["tmdbId"]), source.get("title") or ""))
    pacer = _Pacer()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        rows = list(pool.map(lambda pair: _load_collection(client, pair[0], pair[1], today, pacer), collections))
    candidates: list[Candidate] = []
    errors = []
    index = 0
    for record in rows:
        if record.get("error"):
            errors.append({"id": record["id"], "name": record["name"], "error": record["error"]})
            index += 1
            continue
        title = record.get("poster_path") and record.get("name") or record.get("name")
        path = record.get("poster_path")
        candidates.append(
            Candidate(
                media_type="collection",
                source_id=f"collection:{record['id']}",
                title=record.get("name") or "",
                release_date=record.get("newest_release"),
                precision="day" if record.get("newest_release") else "none",
                poster_url=poster_url(path) if path else None,
                source_kind="tmdb_collection",
                source_index=index,
                extra={
                    "collection_id": record["id"],
                    "newest_title": record.get("newest_title"),
                    "newest_id": record.get("newest_id"),
                    "parts": record.get("parts"),
                },
            )
        )
        index += 1
    return candidates, {
        "kind": "tmdb_collections",
        "collections": len(collections),
        "resolved": len(rows) - len(errors),
        "errors": errors,
    }


LOADERS = {
    "tmdb_discover": load_trending,
    "tmdb_list": load_top_picks,
    "stremlist": load_stremlist,
    "tmdb_collections": load_movie_series,
}


def load_membership(
    cover: Cover,
    *,
    tmdb: TmdbClient | None = None,
    stremlist: StremlistClient | None = None,
    today: str,
) -> tuple[list[Candidate], dict]:
    loader = LOADERS.get(cover.source)
    if loader is None:
        raise ContractError(f"unknown source kind {cover.source}")
    if cover.source == "stremlist":
        if stremlist is None:
            raise StremlistError("no Stremlist client")
        return loader(stremlist, cover, today)
    if tmdb is None:
        raise TmdbError("no TMDB client")
    return loader(tmdb, cover, today)
