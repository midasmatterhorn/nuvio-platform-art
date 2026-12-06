"""Newest-first TMDB selection for the 83 Genres/Themes/World Cinema folders.

Hard rules enforced here:

* only the folder's own ``New Movies`` / ``New Series`` discover sources;
* date-descending sort, release/air date <= today;
* every non-null source filter preserved;
* deduplicate by TMDB identity and poster path;
* poster must be tagged ``iso_639_1 == "en"`` and pass a real image check;
* fewer than the required tiles => ``keep_existing`` (old artwork stays).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from .credentials import TmdbCredentials
from .errors import TmdbAuthError, TmdbError, VerificationError
from .filters import build_discover_params, filter_fingerprint
from .source_map import EXPECTED_TOTAL, FolderSpec, SourceCatalog, SourceSpec

SCHEMA = "nuvio-new-cover-source-selection/v1"
INTEGRATION_SCHEMA = "nuvio-new-cover-source-selection/integration-v1"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _norm_title(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def filters_sha256(source: SourceSpec) -> str:
    payload = json.dumps(
        filter_fingerprint(source), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class SelectionOptions:
    today: date
    tiles_per_folder: int = 4
    max_pages: int = 3
    max_image_checks: int = 24
    verify_images: bool = True
    download_dir: Path | None = None
    generated_at: str | None = None
    language: str = "en-US"
    min_width: int = 500
    min_height: int = 750
    aspect_min: float = 0.60
    aspect_max: float = 0.75
    exclude_ids: frozenset[tuple[str, int]] = frozenset()
    exclude_titles: frozenset[str] = frozenset()

    def validate(self) -> None:
        if not isinstance(self.today, date):
            raise VerificationError("today must be a date")
        if not 1 <= self.tiles_per_folder <= 30:
            raise VerificationError("tiles_per_folder must be within 1..30")
        if not 1 <= self.max_pages <= 500:
            raise VerificationError("max_pages must be within 1..500")
        if self.max_image_checks < self.tiles_per_folder:
            raise VerificationError("max_image_checks must be >= tiles_per_folder")
        if self.max_image_checks > 500:
            raise VerificationError("max_image_checks is unreasonably large")
        if not 0 < self.aspect_min < self.aspect_max < 2:
            raise VerificationError("invalid aspect bounds")

    @property
    def generated_at_value(self) -> str:
        return self.generated_at or _now_iso()

    def policy(self) -> dict[str, Any]:
        return {
            "sort": "release/first-air date descending",
            "upper_date_bound": "today",
            "lower_date_bound": "source releaseDateGte (preserved)",
            "source_kind": "the folder's own New Movies / New Series DISCOVER sources",
            "filters": "all non-null source filters preserved",
            "dedupe": "media_type + TMDB id, then poster file_path within a folder",
            "poster": "iso_639_1 == en, >= 500x750, 0.60..0.75 aspect, real image bytes",
            "insufficient": "status=keep_existing; no partial replacement",
            "fallbacks": "none (no popularity, curated list, addon catalog, or snapshot)",
        }


@dataclass
class Candidate:
    media_type: str
    tmdb_id: int
    title: str
    release_date: date
    original_language: str
    genre_ids: tuple[int, ...]
    vote_average: float
    vote_count: int
    poster_path: str | None
    source_title: str
    source_index: int

    @property
    def key(self) -> tuple[str, int]:
        return (self.media_type, self.tmdb_id)

    def sort_key(self) -> tuple:
        return (
            -self.release_date.toordinal(),
            self.source_index,
            0 if self.media_type == "movie" else 1,
            self.tmdb_id,
        )


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _candidate_from_result(
    result: Mapping[str, Any],
    source: SourceSpec,
    today: date,
    options: SelectionOptions,
) -> tuple[Candidate | None, str | None]:
    if not isinstance(result, Mapping):
        return None, "malformed"
    if result.get("adult") is True:
        return None, "adult"
    raw_id = result.get("id")
    try:
        tmdb_id = int(raw_id)
    except (TypeError, ValueError):
        return None, "missing_id"
    title = result.get("title") if source.media_type == "movie" else result.get("name")
    if not isinstance(title, str) or not title.strip():
        return None, "missing_title"
    released = _parse_date(
        result.get("release_date") if source.media_type == "movie" else result.get("first_air_date")
    )
    if released is None:
        return None, "undated"
    if released > today:
        return None, "future"
    gte = source.filters.get("releaseDateGte")
    if gte and released.isoformat() < gte:
        return None, "before_window"
    if (source.media_type, tmdb_id) in options.exclude_ids:
        return None, "excluded"
    if _norm_title(title) in options.exclude_titles:
        return None, "excluded"

    genre_ids: list[int] = []
    for raw in result.get("genre_ids") or []:
        try:
            genre_ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    try:
        vote_average = float(result.get("vote_average") or 0.0)
        vote_count = int(result.get("vote_count") or 0)
    except (TypeError, ValueError):
        vote_average, vote_count = 0.0, 0
    poster_path = result.get("poster_path")
    if not isinstance(poster_path, str):
        poster_path = None

    return (
        Candidate(
            media_type=source.media_type,
            tmdb_id=tmdb_id,
            title=title.strip(),
            release_date=released,
            original_language=str(result.get("original_language") or ""),
            genre_ids=tuple(sorted(set(genre_ids))),
            vote_average=round(vote_average, 3),
            vote_count=vote_count,
            poster_path=poster_path,
            source_title=source.title,
            source_index=source.source_index,
        ),
        None,
    )


def _new_counts() -> dict[str, int]:
    return {
        "sources": 0,
        "discover_pages": 0,
        "raw_results": 0,
        "rejected_future": 0,
        "rejected_undated": 0,
        "rejected_before_window": 0,
        "rejected_other": 0,
        "duplicates": 0,
        "candidates": 0,
        "candidate_checks": 0,
        "no_english": 0,
        "duplicate_poster": 0,
        "unverifiable": 0,
        "image_errors": 0,
        "selected": 0,
    }


def _reject(counts: dict[str, int], reason: str | None) -> None:
    if reason == "future":
        counts["rejected_future"] += 1
    elif reason == "undated":
        counts["rejected_undated"] += 1
    elif reason == "before_window":
        counts["rejected_before_window"] += 1
    else:
        counts["rejected_other"] += 1


def _collect_source(
    source: SourceSpec,
    client: Any,
    options: SelectionOptions,
    counts: dict[str, int],
) -> tuple[list[Candidate], dict[str, Any]]:
    record: dict[str, Any] = {
        "title": source.title,
        "media_type": source.media_type,
        "sort_by": source.sort_by,
        "filters": dict(source.filters),
        "filters_sha256": filters_sha256(source),
        "params_page1": build_discover_params(source, options.today, 1, language=options.language),
        "pages": [],
        "error": None,
    }
    collected: list[Candidate] = []
    seen: set[tuple[str, int]] = set()
    counts["sources"] += 1

    for page in range(1, options.max_pages + 1):
        params = build_discover_params(source, options.today, page, language=options.language)
        try:
            payload = client.discover(source.media_type, params)
        except TmdbAuthError:
            raise
        except TmdbError as exc:
            record["error"] = str(exc)
            break

        counts["discover_pages"] += 1
        results = payload.get("results")
        if not isinstance(results, list):
            results = []
        accepted = 0
        for result in results:
            counts["raw_results"] += 1
            candidate, reason = _candidate_from_result(result, source, options.today, options)
            if candidate is None:
                _reject(counts, reason)
                continue
            if candidate.key in seen:
                counts["duplicates"] += 1
                continue
            seen.add(candidate.key)
            collected.append(candidate)
            accepted += 1

        try:
            total_pages = int(payload.get("total_pages") or 0)
            total_results = int(payload.get("total_results") or 0)
        except (TypeError, ValueError):
            total_pages, total_results = 0, 0
        record["pages"].append(
            {
                "page": page,
                "total_pages": total_pages,
                "total_results": total_results,
                "results": len(results),
                "accepted": accepted,
            }
        )
        if total_pages and page >= total_pages:
            break
        if not results:
            break

    return collected, record


def _select_english_poster(
    candidate: Candidate,
    client: Any,
    options: SelectionOptions,
    selected_paths: set[str],
    errors: list[str],
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        posters = client.english_posters(
            candidate.media_type,
            candidate.tmdb_id,
            min_width=options.min_width,
            min_height=options.min_height,
            aspect_min=options.aspect_min,
            aspect_max=options.aspect_max,
        )
    except TmdbAuthError:
        raise
    except TmdbError as exc:
        errors.append(f"{candidate.media_type}/{candidate.tmdb_id}: {exc}")
        return None, "image_error"

    if not posters:
        return None, "no_english"
    poster = posters[0]
    if poster["file_path"] in selected_paths:
        return None, "duplicate_poster"

    verification = None
    if options.verify_images:
        try:
            verification = client.verify_image(
                poster["url"],
                min_width=min(options.min_width, 400),
                min_height=min(options.min_height, 600),
                aspect_min=min(options.aspect_min, 0.55),
                aspect_max=max(options.aspect_max, 0.80),
            )
        except (TmdbError, VerificationError) as exc:
            errors.append(f"{candidate.media_type}/{candidate.tmdb_id}: {exc}")
            return None, "unverifiable"

    saved = None
    if options.download_dir is not None:
        suffix = Path(poster["file_path"]).suffix or ".jpg"
        destination = (
            Path(options.download_dir)
            / candidate.media_type
            / f"{candidate.tmdb_id}-{candidate.release_date.isoformat()}-{poster['file_path'].rsplit('/', 1)[-1]}"
        )
        if destination.suffix == "":
            destination = destination.with_suffix(suffix)
        try:
            saved = client.download_image(poster["url"], destination)
        except (TmdbError, VerificationError) as exc:
            errors.append(f"{candidate.media_type}/{candidate.tmdb_id}: {exc}")
            return None, "unverifiable"

    return {"poster": poster, "saved": saved, "verification": verification}, None


def select_folder(
    folder: FolderSpec,
    client: Any,
    options: SelectionOptions,
) -> dict[str, Any]:
    options.validate()
    counts = _new_counts()
    errors: list[str] = []
    source_records: list[dict[str, Any]] = []
    collected: list[Candidate] = []
    seen: set[tuple[str, int]] = set()

    for source in folder.sources:
        source_candidates, record = _collect_source(source, client, options, counts)
        source_records.append(record)
        if record.get("error"):
            errors.append(f"{source.title}: {record['error']}")
        for candidate in source_candidates:
            if candidate.key in seen:
                counts["duplicates"] += 1
                continue
            seen.add(candidate.key)
            collected.append(candidate)

    collected.sort(key=lambda item: item.sort_key())
    counts["candidates"] = len(collected)

    selected: list[dict[str, Any]] = []
    selected_paths: set[str] = set()
    checks = 0
    for candidate in collected:
        if len(selected) >= options.tiles_per_folder:
            break
        if checks >= options.max_image_checks:
            break
        checks += 1
        counts["candidate_checks"] += 1
        found, reason = _select_english_poster(
            candidate, client, options, selected_paths, errors
        )
        if found is None:
            if reason == "no_english":
                counts["no_english"] += 1
            elif reason == "duplicate_poster":
                counts["duplicate_poster"] += 1
            elif reason == "unverifiable":
                counts["unverifiable"] += 1
            elif reason == "image_error":
                counts["image_errors"] += 1
            continue
        poster = found["poster"]
        selected_paths.add(poster["file_path"])
        selected.append(
            {
                "rank": len(selected) + 1,
                "tmdb_id": candidate.tmdb_id,
                "media_type": candidate.media_type,
                "title": candidate.title,
                "release_date": candidate.release_date.isoformat(),
                "original_language": candidate.original_language,
                "genre_ids": list(candidate.genre_ids),
                "vote_average": candidate.vote_average,
                "vote_count": candidate.vote_count,
                "source_title": candidate.source_title,
                "english_poster": poster,
                "verification": found.get("verification"),
                "saved": found.get("saved"),
            }
        )

    counts["selected"] = len(selected)
    replace = len(selected) >= options.tiles_per_folder
    if replace:
        reason = "ok"
    elif not collected:
        any_source_error = any(record.get("error") for record in source_records)
        reason = "source_error" if any_source_error else "no_new_titles"
    elif counts["no_english"] >= counts["candidate_checks"]:
        reason = "no_english_posters"
    elif (
        counts["unverifiable"] + counts["image_errors"] >= counts["candidate_checks"]
    ):
        reason = "poster_verification_failed"
    elif (
        counts["candidate_checks"] >= options.max_image_checks
        and counts["candidate_checks"] < len(collected)
    ):
        reason = "insufficient_within_image_budget"
    else:
        reason = "insufficient_valid_posters"

    return {
        "folder_id": folder.folder_id,
        "collection": folder.collection,
        "label": folder.label,
        "label_tr": folder.label_tr,
        "status": "replace" if replace else "keep_existing",
        "action": "replace" if replace else "keep_existing",
        "reason": reason,
        "required_tiles": options.tiles_per_folder,
        "selected_tiles": len(selected),
        "keep_existing": not replace,
        "posters": selected,
        "poster_urls": [item["english_poster"]["url"] for item in selected] if replace else [],
        "sources": source_records,
        "counts": counts,
        "errors": errors,
    }


def select_folders(
    catalog: SourceCatalog,
    client: Any,
    options: SelectionOptions,
    folder_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    options.validate()
    folders = catalog.select(folder_ids)
    results: list[dict[str, Any]] = []
    for folder in folders:
        try:
            results.append(select_folder(folder, client, options))
        except TmdbAuthError:
            raise
        except TmdbError as exc:
            results.append(
                {
                    "folder_id": folder.folder_id,
                    "collection": folder.collection,
                    "label": folder.label,
                    "label_tr": folder.label_tr,
                    "status": "keep_existing",
                    "action": "keep_existing",
                    "reason": "source_error",
                    "required_tiles": options.tiles_per_folder,
                    "selected_tiles": 0,
                    "keep_existing": True,
                    "posters": [],
                    "poster_urls": [],
                    "sources": [],
                    "counts": _new_counts(),
                    "errors": [str(exc)],
                }
            )

    replace_count = sum(1 for item in results if item["status"] == "replace")
    keep_count = len(results) - replace_count
    return {
        "schema": SCHEMA,
        "generated_at": options.generated_at_value,
        "today": options.today.isoformat(),
        "tiles_per_folder": options.tiles_per_folder,
        "policy": options.policy(),
        "source_map": {
            "file": catalog.path.name,
            "sha256": catalog.sha256,
        },
        "collection_counts": catalog.collection_counts(),
        "summary": {
            "folders": len(results),
            "replace": replace_count,
            "keep_existing": keep_count,
            "posters_selected": sum(item["selected_tiles"] for item in results),
            "folders_with_errors": sum(1 for item in results if item["errors"]),
        },
        "request_stats": client.stats.to_dict(),
        "folders": results,
    }


def build_plan(catalog: SourceCatalog, options: SelectionOptions) -> dict[str, Any]:
    """Offline evidence: every target folder and its exact requests."""

    options.validate()
    folders = []
    for folder in catalog.folders:
        sources = []
        for source in folder.sources:
            sources.append(
                {
                    "title": source.title,
                    "media_type": source.media_type,
                    "endpoint": source.endpoint,
                    "sort_by": source.sort_by,
                    "filters": dict(source.filters),
                    "filters_sha256": filters_sha256(source),
                    "params_page1": build_discover_params(
                        source, options.today, 1, language=options.language
                    ),
                }
            )
        folders.append(
            {
                "folder_id": folder.folder_id,
                "collection": folder.collection,
                "label": folder.label,
                "label_tr": folder.label_tr,
                "sources": sources,
            }
        )
    return {
        "schema": "nuvio-new-cover-source-selection/plan-v1",
        "today": options.today.isoformat(),
        "tiles_per_folder": options.tiles_per_folder,
        "policy": options.policy(),
        "source_map": {"file": catalog.path.name, "sha256": catalog.sha256},
        "collection_counts": catalog.collection_counts(),
        "summary": {"folders": len(folders), "sources": sum(len(f["sources"]) for f in folders)},
        "folders": folders,
    }


def manifest_json(manifest: Mapping[str, Any]) -> str:
    return json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"


def write_json_atomic(document: Mapping[str, Any], path: str | Path) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    text = manifest_json(document)
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        import os

        os.fsync(handle.fileno())
    temporary.replace(destination)
    return destination


def verify_manifest(
    manifest: Mapping[str, Any],
    catalog: SourceCatalog,
    *,
    credentials: TmdbCredentials | None = None,
) -> list[str]:
    """Return all contract violations (empty means pass)."""

    errors: list[str] = []
    if manifest.get("schema") != SCHEMA:
        errors.append("wrong schema")
    today = manifest.get("today")
    try:
        today_date = date.fromisoformat(str(today))
    except ValueError:
        errors.append("invalid today")
        today_date = date.today()
    tiles = int(manifest.get("tiles_per_folder") or 0)
    if tiles < 1:
        errors.append("invalid tiles_per_folder")

    folders = manifest.get("folders")
    if not isinstance(folders, list):
        return errors + ["folders must be a list"]
    expected_ids = [folder.folder_id for folder in catalog.folders]
    got_ids = [item.get("folder_id") for item in folders if isinstance(item, dict)]
    positions = {folder_id: index for index, folder_id in enumerate(expected_ids)}
    got_positions = [positions.get(folder_id) for folder_id in got_ids]
    if any(position is None for position in got_positions) or len(set(got_ids)) != len(got_ids):
        errors.append("folder ids do not match the source catalog")
    summary = manifest.get("summary")
    if not isinstance(summary, dict) or summary.get("folders") != len(got_ids):
        errors.append("summary.folders does not match the folder list")

    by_id = {folder.folder_id: folder for folder in catalog.folders}
    for item in folders:
        if not isinstance(item, dict):
            errors.append("folder entry is not an object")
            continue
        fid = item.get("folder_id")
        spec = by_id.get(fid)
        if spec is None:
            errors.append(f"{fid}: not in source catalog")
            continue
        status = item.get("status")
        if status not in {"replace", "keep_existing"}:
            errors.append(f"{fid}: invalid status {status!r}")
            continue
        posters = item.get("posters")
        if not isinstance(posters, list):
            errors.append(f"{fid}: posters must be a list")
            continue
        if status == "replace" and len(posters) != tiles:
            errors.append(f"{fid}: replace needs exactly {tiles} posters, got {len(posters)}")
        if status == "keep_existing" and item.get("poster_urls"):
            errors.append(f"{fid}: keep_existing must not expose poster_urls")
        if status == "keep_existing" and not item.get("reason"):
            errors.append(f"{fid}: keep_existing needs a reason")
        if item.get("selected_tiles") != len(posters):
            errors.append(f"{fid}: selected_tiles does not match posters")
        if item.get("required_tiles") != tiles:
            errors.append(f"{fid}: required_tiles does not match manifest tiles")
        seen_ids: set[tuple[str, int]] = set()
        seen_paths: set[str] = set()
        for rank, poster in enumerate(posters, start=1):
            if not isinstance(poster, dict):
                errors.append(f"{fid}: poster {rank} is not an object")
                continue
            if poster.get("rank") != rank:
                errors.append(f"{fid}: poster rank mismatch at {rank}")
            key = (poster.get("media_type"), poster.get("tmdb_id"))
            if key in seen_ids:
                errors.append(f"{fid}: duplicate title {key}")
            seen_ids.add(key)
            try:
                released = date.fromisoformat(str(poster.get("release_date")))
            except ValueError:
                errors.append(f"{fid}: invalid release_date at {rank}")
                released = None
            if released and released > today_date:
                errors.append(f"{fid}: future release at {rank}")
            source_for_poster = {
                source.media_type: source for source in spec.sources
            }.get(poster.get("media_type"))
            gte = (source_for_poster.filters.get("releaseDateGte") if source_for_poster else None)
            if released and gte and released.isoformat() < gte:
                errors.append(f"{fid}: release before the source window at {rank}")
            english = poster.get("english_poster") or {}
            if english.get("iso_639_1") != "en":
                errors.append(f"{fid}: poster {rank} is not English-tagged")
            path = english.get("file_path")
            if not isinstance(path, str) or not path.startswith("/"):
                errors.append(f"{fid}: poster {rank} has invalid file_path")
            elif path in seen_paths:
                errors.append(f"{fid}: duplicate poster file_path {path}")
            else:
                seen_paths.add(path)
            url = english.get("url")
            if not isinstance(url, str) or not url.startswith("https://image.tmdb.org/t/p/"):
                errors.append(f"{fid}: poster {rank} is not a TMDB image URL")
            try:
                width = int(english.get("width") or 0)
                height = int(english.get("height") or 0)
            except (TypeError, ValueError):
                width, height = 0, 0
            if width < 500 or height < 750:
                errors.append(f"{fid}: poster {rank} is below 500x750")
        if status == "replace":
            expected_urls = [p.get("english_poster", {}).get("url") for p in posters]
            if item.get("poster_urls") != expected_urls:
                errors.append(f"{fid}: poster_urls do not match posters")

        source_specs = {source.media_type: source for source in spec.sources}
        for source in item.get("sources") or []:
            if not isinstance(source, dict):
                errors.append(f"{fid}: source record is not an object")
                continue
            spec_source = source_specs.get(source.get("media_type"))
            if spec_source is None:
                errors.append(f"{fid}: unknown source media_type")
                continue
            if source.get("title") != spec_source.title:
                errors.append(f"{fid}: source title changed")
            if source.get("filters") != spec_source.filters:
                errors.append(f"{fid}: source filters changed")
            if source.get("sort_by") != spec_source.sort_by:
                errors.append(f"{fid}: source sort changed")
            if "popularity" in str(source.get("sort_by") or ""):
                errors.append(f"{fid}: popularity sort is forbidden")
            params = source.get("params_page1") or {}
            if "popularity.desc" in str(params.get("sort_by") or ""):
                errors.append(f"{fid}: popularity parameters are forbidden")
            if params.get("sort_by") != spec_source.sort_by:
                errors.append(f"{fid}: params sort does not match the source")
            date_key = f"{spec_source.date_field}.lte"
            if params.get(date_key) != today:
                errors.append(f"{fid}: params upper date is not today")

    text = json.dumps(manifest, ensure_ascii=False)
    if "api_key=" in text or "Bearer " in text:
        errors.append("manifest contains a credential-like string")
    if credentials is not None and credentials.secret in text:
        errors.append("manifest contains the live credential")
    return errors
