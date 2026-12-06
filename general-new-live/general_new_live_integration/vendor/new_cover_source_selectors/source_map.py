"""Read and validate the sanitised Nuvio live cover source map.

The selector consumes the two *new-release* sources that exist in every target
folder:

* ``New Movies``  -> ``tmdb`` / ``DISCOVER`` / ``MOVIE`` / ``primary_release_date.desc``
* ``New Series``  -> ``tmdb`` / ``DISCOVER`` / ``TV`` / ``first_air_date.desc``

Popular/curated/addon/snapshot sources are deliberately *not* modelled, so a
caller cannot accidentally fall back to one.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from .errors import SourceMapError

TARGET_COLLECTIONS = ("Genres", "Themes", "World Cinema")
EXPECTED_COUNTS = {"Genres": 18, "Themes": 46, "World Cinema": 19}
EXPECTED_TOTAL = sum(EXPECTED_COUNTS.values())  # 83

ALLOWED_FILTERS = frozenset(
    {
        "year",
        "withGenres",
        "withoutGenres",
        "withKeywords",
        "withoutKeywords",
        "withNetworks",
        "withCompanies",
        "withoutCompanies",
        "withOriginCountry",
        "withOriginalLanguage",
        "withWatchProviders",
        "withoutWatchProviders",
        "watchRegion",
        "voteCountGte",
        "voteAverageGte",
        "voteAverageLte",
        "releaseDateGte",
        "releaseDateLte",
    }
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID_LIST_RE = re.compile(r"^\d+([,|]\d+)*$")
_COUNTRY_LIST_RE = re.compile(r"^[A-Za-z]{2}([,|][A-Za-z]{2})*$")
_LANG_LIST_RE = re.compile(r"^[A-Za-z]{2,3}([,|][A-Za-z]{2,3})*$")

_EXPECTED_SORT = {
    "movie": "primary_release_date.desc",
    "tv": "first_air_date.desc",
}
_EXPECTED_TITLE = {"movie": "New Movies", "tv": "New Series"}
_EXPECTED_MEDIA = {"movie": "MOVIE", "tv": "TV"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SourceMapError(f"{label} must be a non-empty string")
    return value.strip()


def _validate_filter(name: str, value: Any, where: str) -> Any:
    if name not in ALLOWED_FILTERS:
        raise SourceMapError(f"{where}: unsupported filter {name!r}")
    if value is None or value == "":
        return None
    if name in {"voteCountGte", "year"}:
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise SourceMapError(f"{where}: {name} must be an integer") from exc
        if number < 0:
            raise SourceMapError(f"{where}: {name} must be >= 0")
        return number
    if name in {"voteAverageGte", "voteAverageLte"}:
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise SourceMapError(f"{where}: {name} must be numeric") from exc
        if not 0 <= number <= 10:
            raise SourceMapError(f"{where}: {name} must be within 0..10")
        return number
    if name in {"releaseDateGte", "releaseDateLte"}:
        text = _require_str(value, f"{where}.{name}")
        if not _DATE_RE.match(text):
            raise SourceMapError(f"{where}: {name} must be YYYY-MM-DD")
        return text
    if name == "watchRegion":
        text = _require_str(value, f"{where}.{name}")
        if not re.match(r"^[A-Za-z]{2}$", text):
            raise SourceMapError(f"{where}: watchRegion must be a 2-letter code")
        return text.upper()
    if name in {"withOriginCountry"}:
        text = _require_str(value, f"{where}.{name}")
        if not _COUNTRY_LIST_RE.match(text):
            raise SourceMapError(f"{where}: {name} must be ISO country codes")
        return text
    if name in {"withOriginalLanguage"}:
        text = _require_str(value, f"{where}.{name}")
        if not _LANG_LIST_RE.match(text):
            raise SourceMapError(f"{where}: {name} must be language codes")
        return text
    if name in {
        "withGenres",
        "withoutGenres",
        "withKeywords",
        "withoutKeywords",
        "withNetworks",
        "withCompanies",
        "withoutCompanies",
        "withWatchProviders",
        "withoutWatchProviders",
    }:
        text = str(value).strip()
        if not _ID_LIST_RE.match(text):
            raise SourceMapError(f"{where}: {name} must be numeric ids")
        return text
    return value


@dataclass
class SourceSpec:
    """One new-release source from one folder."""

    folder_id: str
    collection: str
    label: str
    label_tr: str
    media_type: str  # "movie" | "tv"
    title: str
    sort_by: str
    filters: dict[str, Any]
    source_index: int

    @property
    def endpoint(self) -> str:
        return "discover/movie" if self.media_type == "movie" else "discover/tv"

    @property
    def date_field(self) -> str:
        return "primary_release_date" if self.media_type == "movie" else "first_air_date"

    def to_dict(self) -> dict[str, Any]:
        return {
            "folder_id": self.folder_id,
            "collection": self.collection,
            "label": self.label,
            "label_tr": self.label_tr,
            "media_type": self.media_type,
            "title": self.title,
            "sort_by": self.sort_by,
            "filters": dict(self.filters),
            "source_index": self.source_index,
        }


@dataclass
class FolderSpec:
    folder_id: str
    collection: str
    label: str
    label_tr: str
    sources: list[SourceSpec] = field(default_factory=list)

    def source_for(self, media_type: str) -> SourceSpec:
        for source in self.sources:
            if source.media_type == media_type:
                return source
        raise SourceMapError(f"{self.folder_id}: no source for {media_type}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "folder_id": self.folder_id,
            "collection": self.collection,
            "label": self.label,
            "label_tr": self.label_tr,
            "sources": [source.to_dict() for source in self.sources],
        }


@dataclass
class SourceCatalog:
    path: Path
    sha256: str
    folders: list[FolderSpec]

    @property
    def by_id(self) -> dict[str, FolderSpec]:
        return {folder.folder_id: folder for folder in self.folders}

    def select(self, folder_ids: Iterable[str] | None = None) -> list[FolderSpec]:
        if not folder_ids:
            return list(self.folders)
        wanted = list(dict.fromkeys(folder_ids))
        by_id = self.by_id
        missing = [folder_id for folder_id in wanted if folder_id not in by_id]
        if missing:
            raise SourceMapError(f"unknown folder id(s): {', '.join(missing)}")
        return [by_id[folder_id] for folder_id in wanted]

    def collection_counts(self) -> dict[str, int]:
        counts = {name: 0 for name in TARGET_COLLECTIONS}
        for folder in self.folders:
            counts[folder.collection] += 1
        return counts


def _pick_new_sources(
    folder_id: str, collection: str, label: str, label_tr: str, raw_sources: Any
) -> list[SourceSpec]:
    if not isinstance(raw_sources, list) or not raw_sources:
        raise SourceMapError(f"{folder_id}: sources must be a non-empty list")

    found: dict[str, list[tuple[int, dict[str, Any]]]] = {"movie": [], "tv": []}
    for index, source in enumerate(raw_sources):
        if not isinstance(source, dict):
            raise SourceMapError(f"{folder_id}: source #{index} is not an object")
        if source.get("provider") != "tmdb":
            continue
        if source.get("tmdbSourceType") != "DISCOVER":
            continue
        media_type = str(source.get("mediaType") or "").lower()
        if media_type not in found:
            continue
        raw_title = source.get("title")
        if raw_title != _EXPECTED_TITLE[media_type]:
            continue
        found[media_type].append((index, source))

    specs: list[SourceSpec] = []
    for media_type in ("movie", "tv"):
        matches = found[media_type]
        if len(matches) != 1:
            raise SourceMapError(
                f"{folder_id}: expected exactly one {_EXPECTED_TITLE[media_type]!r} "
                f"DISCOVER source, found {len(matches)}"
            )
        source_index, raw = matches[0]
        title = _require_str(raw.get("title"), f"{folder_id}.title")
        sort_by = _require_str(raw.get("sortBy"), f"{folder_id}.{title}.sortBy")
        if sort_by != _EXPECTED_SORT[media_type]:
            raise SourceMapError(
                f"{folder_id}.{title}: sortBy must be {_EXPECTED_SORT[media_type]!r} "
                f"(newest first), got {sort_by!r}"
            )
        if raw.get("mediaType") != _EXPECTED_MEDIA[media_type]:
            raise SourceMapError(f"{folder_id}.{title}: mediaType mismatch")

        raw_filters = raw.get("filters") or {}
        if not isinstance(raw_filters, dict):
            raise SourceMapError(f"{folder_id}.{title}: filters must be an object")
        filters: dict[str, Any] = {}
        for name, value in raw_filters.items():
            checked = _validate_filter(
                name, value, f"{folder_id}.{title}.filters"
            )
            if checked is not None:
                filters[name] = checked

        if "withWatchProviders" in filters and "watchRegion" not in filters:
            raise SourceMapError(
                f"{folder_id}.{title}: withWatchProviders requires watchRegion"
            )
        gte = filters.get("releaseDateGte")
        lte = filters.get("releaseDateLte")
        if gte and lte and gte > lte:
            raise SourceMapError(
                f"{folder_id}.{title}: releaseDateGte is after releaseDateLte"
            )

        specs.append(
            SourceSpec(
                folder_id=folder_id,
                collection=collection,
                label=label,
                label_tr=label_tr,
                media_type=media_type,
                title=title,
                sort_by=sort_by,
                filters=filters,
                source_index=source_index,
            )
        )
    return specs


def load_source_catalog(
    path: str | Path, *, strict_counts: bool = True
) -> SourceCatalog:
    """Load the sanitised source map and extract the 83 target folders.

    ``strict_counts`` enforces 18 Genres / 46 Themes / 19 World Cinema / 83
    total.  Turning it off is useful for small offline fixtures only.
    """

    map_path = Path(path)
    if not map_path.is_file():
        raise SourceMapError(f"source map not found: {map_path}")
    try:
        raw = json.loads(map_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceMapError(f"cannot read source map: {map_path}") from exc
    if not isinstance(raw, list):
        raise SourceMapError("source map must be a JSON list")

    folders: list[FolderSpec] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise SourceMapError("every source map entry must be an object")
        collections = entry.get("collections") or {}
        collection = collections.get("1") if isinstance(collections, dict) else None
        if collection not in TARGET_COLLECTIONS:
            continue
        folder_id = _require_str(entry.get("folder_id"), "folder_id")
        if folder_id in seen:
            raise SourceMapError(f"duplicate folder_id: {folder_id}")
        seen.add(folder_id)
        labels = entry.get("labels") or {}
        if not isinstance(labels, dict):
            raise SourceMapError(f"{folder_id}: labels must be an object")
        label = _require_str(labels.get("1"), f"{folder_id}.labels.1")
        label_tr = labels.get("2") or label
        if not isinstance(label_tr, str):
            raise SourceMapError(f"{folder_id}.labels.2 must be a string")
        sources = _pick_new_sources(
            folder_id, collection, label, label_tr, entry.get("sources")
        )
        folders.append(
            FolderSpec(
                folder_id=folder_id,
                collection=collection,
                label=label,
                label_tr=label_tr,
                sources=sources,
            )
        )

    counts = {name: 0 for name in TARGET_COLLECTIONS}
    for folder in folders:
        counts[folder.collection] += 1
    if strict_counts:
        if counts != EXPECTED_COUNTS:
            raise SourceMapError(
                f"target collection counts changed: {counts!r} "
                f"(expected {EXPECTED_COUNTS!r})"
            )
        if len(folders) != EXPECTED_TOTAL:
            raise SourceMapError(
                f"expected {EXPECTED_TOTAL} target folders, found {len(folders)}"
            )

    return SourceCatalog(
        path=map_path, sha256=sha256_file(map_path), folders=folders
    )
