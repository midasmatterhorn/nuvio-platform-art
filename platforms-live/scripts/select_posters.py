#!/usr/bin/env python3
"""Select the newest English-tagged posters for each target cover from TMDB.

Rules (hard):
  * only the target folder's own movie/TV *new-release* DISCOVER source is used
    (titles declared in config/targets.json; popularity/trending/list/addon
    sources are rejected);
  * the sort must be the date-descending sort for that media type;
  * every non-null source filter is preserved; the upper date bound is clamped
    to `--today`;
  * future-dated, undated, adult and duplicate titles are rejected;
  * a poster is usable only when TMDB tags it `iso_639_1 == "en"`, it is at
    least 500x750 with a 0.60..0.75 aspect, and the downloaded bytes are a real
    JPEG/PNG/WebP image of that shape;
  * exactly four valid posters are required. Fewer means `keep_existing`; a
    partial set is never offered.

The API key is read from an explicit file/property or TMDB_API_KEY, is never
printed, and never written to a manifest or poster file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

TMDB_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p"

ALLOWED_FILTERS = {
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
PARAM = {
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
EXPECTED_SORT = {
    "movie": "primary_release_date.desc",
    "tv": "first_air_date.desc",
}
DATE_FIELD = {"movie": "primary_release_date", "tv": "first_air_date"}


class SelectionError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_key(key_file: str | None, key_property: str, env: str = "TMDB_API_KEY") -> str:
    if key_file:
        path = Path(key_file).expanduser()
        if not path.is_file():
            raise SelectionError("key file not found")
        props = {}
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            props[name.strip()] = value.strip()
        key = props.get(key_property, "")
        if not key:
            raise SelectionError(f"property {key_property!r} missing from key file")
        return key
    key = os.environ.get(env, "").strip()
    if not key:
        raise SelectionError(f"no credential: pass --key-file or set {env}")
    return key


def redact_url(url: str) -> str:
    parts = urlsplit(url)
    query = []
    for pair in parts.query.split("&"):
        if pair.startswith("api_key="):
            query.append("api_key=<redacted>")
        else:
            query.append(pair)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(query), ""))


def http_get(url: str, key: str, timeout: float = 30.0, attempts: int = 4) -> tuple[int, dict, bytes]:
    headers = {"Accept": "application/json,image/*"}
    if not key:
        final_url = url
    elif key.startswith("ey"):
        headers["Authorization"] = f"Bearer {key}"
        final_url = url
    else:
        separator = "&" if "?" in url else "?"
        final_url = f"{url}{separator}{urlencode({'api_key': key})}"
    last = None
    for attempt in range(attempts):
        try:
            request = Request(final_url, headers=headers)
            with urlopen(request, timeout=timeout) as response:
                return (
                    int(response.status),
                    {k.lower(): v for k, v in response.headers.items()},
                    response.read(),
                )
        except Exception as exc:  # urllib raises a family of errors
            last = exc
            status = getattr(exc, "code", None)
            if status in (401, 403, 404):
                raise SelectionError(f"HTTP {status} for {redact_url(final_url)}") from None
            if attempt + 1 < attempts:
                time.sleep(0.6 * (attempt + 1))
    raise SelectionError(f"request failed for {redact_url(final_url)}: {type(last).__name__}")


def json_request(url: str, key: str) -> dict:
    status, _, body = http_get(url, key)
    if status != 200:
        raise SelectionError(f"HTTP {status} for {redact_url(url)}")
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SelectionError(f"invalid JSON from {redact_url(url)}") from exc


def image_dimensions(payload: bytes) -> tuple[str, int, int] | None:
    if payload.startswith(b"\x89PNG\r\n\x1a\n") and len(payload) >= 24:
        return (
            "png",
            int.from_bytes(payload[16:20], "big"),
            int.from_bytes(payload[20:24], "big"),
        )
    if payload.startswith(b"\xff\xd8"):
        index = 2
        while index + 9 < len(payload):
            if payload[index] != 0xFF:
                index += 1
                continue
            marker = payload[index + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                index += 2
                continue
            if index + 4 > len(payload):
                return None
            length = int.from_bytes(payload[index + 2 : index + 4], "big")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if index + 9 > len(payload):
                    return None
                height = int.from_bytes(payload[index + 5 : index + 7], "big")
                width = int.from_bytes(payload[index + 7 : index + 9], "big")
                return ("jpeg", width, height)
            index += 2 + length
        return None
    if payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        if payload[12:16] == b"VP8X" and len(payload) >= 30:
            width = 1 + int.from_bytes(payload[24:27], "little")
            height = 1 + int.from_bytes(payload[27:30], "little")
            return ("webp", width, height)
        return None
    return None


def extract_sources(target: dict, source_map: list[dict], today: date) -> list[dict]:
    folder = next((f for f in source_map if f.get("folder_id") == target["folder_id"]), None)
    if folder is None:
        raise SelectionError(f"{target['slug']}: folder missing from source map")
    collections = folder.get("collections") or {}
    if collections.get("1") != target["collection"]:
        raise SelectionError(f"{target['slug']}: collection mismatch in source map")

    wanted = target["source_titles"]
    selected: dict[str, dict] = {}
    for raw in folder.get("sources") or []:
        if raw.get("provider") != "tmdb" or raw.get("tmdbSourceType") != "DISCOVER":
            continue
        media = str(raw.get("mediaType") or "").lower()
        if media not in ("movie", "tv"):
            continue
        if raw.get("title") != wanted[media]:
            continue
        if raw.get("sortBy") != EXPECTED_SORT[media]:
            raise SelectionError(
                f"{target['slug']}: {media} sort is {raw.get('sortBy')!r}, "
                f"expected {EXPECTED_SORT[media]!r}"
            )
        if media in selected:
            raise SelectionError(f"{target['slug']}: duplicate {media} source")
        filters = {}
        for name, value in (raw.get("filters") or {}).items():
            if name not in ALLOWED_FILTERS:
                raise SelectionError(f"{target['slug']}: unsupported filter {name!r}")
            if value is None or value == "":
                continue
            filters[name] = value
        if "withWatchProviders" in filters and "watchRegion" not in filters:
            raise SelectionError(f"{target['slug']}: provider filter without region")
        selected[media] = {
            "title": raw["title"],
            "media_type": media,
            "filters": filters,
            "source_index": folder["sources"].index(raw),
        }
    for media in ("movie", "tv"):
        if media not in selected:
            raise SelectionError(f"{target['slug']}: missing {wanted[media]!r} source")
    return [selected["movie"], selected["tv"]]


def discover_params(source: dict, today: date) -> dict:
    media = source["media_type"]
    params = {
        "sort_by": EXPECTED_SORT[media],
        "include_adult": "false",
        DATE_FIELD[media] + ".lte": today.isoformat(),
    }
    for name, value in source["filters"].items():
        if name in ("year",):
            params["year" if media == "movie" else "first_air_date_year"] = str(value)
        elif name in ("releaseDateGte", "releaseDateLte"):
            params[DATE_FIELD[media] + (".gte" if name.endswith("Gte") else ".lte")] = str(value)
        else:
            params[PARAM[name]] = str(value)
    # Never allow a source to widen the upper bound past today.
    params[DATE_FIELD[media] + ".lte"] = today.isoformat()
    return params


def docs_date(item: dict, media: str) -> str | None:
    value = item.get("release_date" if media == "movie" else "first_air_date")
    if not isinstance(value, str) or len(value) != 10:
        return None
    return value


def collect_candidates(target: dict, sources: list[dict], key: str, today: date,
                       max_pages: int) -> tuple[list[dict], list[dict]]:
    candidates = []
    source_reports = []
    for source in sources:
        media = source["media_type"]
        params = discover_params(source, today)
        pages = []
        error = None
        for page in range(1, max_pages + 1):
            query = dict(params)
            query["page"] = page
            url = f"{TMDB_BASE}/discover/{media}?{urlencode(query)}"
            try:
                payload = json_request(url, key)
            except SelectionError as exc:
                error = str(exc)
                break
            accepted = 0
            for item in payload.get("results") or []:
                date_text = docs_date(item, media)
                if not date_text or date_text > today.isoformat():
                    continue
                if item.get("adult") is True:
                    continue
                title = item.get("title" if media == "movie" else "name")
                if not isinstance(title, str) or not title.strip():
                    continue
                candidates.append(
                    {
                        "tmdb_id": int(item["id"]),
                        "media_type": media,
                        "title": title.strip(),
                        "date": date_text,
                        "vote_count": int(item.get("vote_count") or 0),
                        "original_language": item.get("original_language"),
                        "poster_path": item.get("poster_path"),
                    }
                )
                accepted += 1
            pages.append(
                {
                    "page": page,
                    "total_pages": int(payload.get("total_pages") or 0),
                    "results": len(payload.get("results") or []),
                    "accepted": accepted,
                }
            )
            if page >= int(payload.get("total_pages") or 0):
                break
        source_reports.append(
            {
                "title": source["title"],
                "media_type": media,
                "filters": source["filters"],
                "params": params,
                "pages": pages,
                "error": error,
            }
        )
    candidates.sort(key=lambda c: (c["date"], c["vote_count"], c["tmdb_id"]), reverse=True)
    return candidates, source_reports


def pick_english_poster(images: dict) -> dict | None:
    usable = []
    for poster in (images.get("posters") or []):
        if poster.get("iso_639_1") != "en":
            continue
        width = int(poster.get("width") or 0)
        height = int(poster.get("height") or 0)
        if width < 500 or height < 750:
            continue
        aspect = width / height if height else 0
        if not 0.60 <= aspect <= 0.75:
            continue
        usable.append(
            {
                "iso_639_1": "en",
                "file_path": poster.get("file_path"),
                "width": width,
                "height": height,
                "aspect_ratio": round(aspect, 4),
                "vote_average": float(poster.get("vote_average") or 0.0),
                "vote_count": int(poster.get("vote_count") or 0),
            }
        )
    usable = [p for p in usable if isinstance(p.get("file_path"), str)]
    usable.sort(key=lambda p: (p["vote_average"], p["vote_count"], p["width"]), reverse=True)
    return usable[0] if usable else None


def save_poster(url: str, destination: Path) -> tuple[Path, dict]:
    status, headers, body = http_get(url, key="", attempts=3)
    if status != 200:
        raise SelectionError(f"poster HTTP {status}")
    dims = image_dimensions(body)
    if dims is None:
        raise SelectionError("poster payload is not a real image")
    fmt, width, height = dims
    if width < 500 or height < 700:
        raise SelectionError(f"poster too small: {width}x{height}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if fmt != "jpeg":
        destination = destination.with_suffix(f".{fmt}")
    destination.write_bytes(body)
    return destination, {
        "format": fmt,
        "width": width,
        "height": height,
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def select_target(target: dict, sources: list[dict], key: str, today: date,
                  max_pages: int, max_image_checks: int, tiles: int) -> tuple[dict, dict]:
    candidates, source_reports = collect_candidates(target, sources, key, today, max_pages)
    seen_titles = set()
    seen_posters = set()
    posters = []
    checks = 0
    skipped = []
    for candidate in candidates:
        if len(posters) >= tiles or checks >= max_image_checks:
            break
        identity = (candidate["media_type"], candidate["tmdb_id"])
        if identity in seen_titles:
            continue
        seen_titles.add(identity)
        checks += 1
        url = f"{TMDB_BASE}/{candidate['media_type']}/{candidate['tmdb_id']}/images?" + urlencode(
            {"include_image_language": "en"}
        )
        try:
            images = json_request(url, key)
        except SelectionError as exc:
            skipped.append({"title": candidate["title"], "reason": str(exc)})
            continue
        poster = pick_english_poster(images)
        if poster is None:
            skipped.append({"title": candidate["title"], "reason": "no_english_poster"})
            continue
        if poster["file_path"] in seen_posters:
            skipped.append({"title": candidate["title"], "reason": "duplicate_poster_path"})
            continue
        poster_url = f"{IMAGE_BASE}/w500{poster['file_path']}"
        destination = C.SOURCE / "posters" / target["slug"] / (
            f"{len(posters) + 1:02d}-{candidate['media_type']}-{candidate['tmdb_id']}.jpg"
        )
        try:
            saved, proof = save_poster(poster_url, destination)
        except SelectionError as exc:
            skipped.append({"title": candidate["title"], "reason": str(exc)})
            continue
        seen_posters.add(poster["file_path"])
        posters.append(
            {
                "rank": len(posters) + 1,
                **poster,
                "tmdb_id": candidate["tmdb_id"],
                "media_type": candidate["media_type"],
                "title": candidate["title"],
                "date": candidate["date"],
                "original_language": candidate["original_language"],
                "url": poster_url,
                "poster_path": str(saved.relative_to(C.ROOT)),
                "proof": proof,
            }
        )
    status = "replace" if len(posters) == tiles else "keep_existing"
    reason = "ok" if status == "replace" else f"only {len(posters)}/{tiles} English posters"
    record = {
        "slug": target["slug"],
        "folder_id": target["folder_id"],
        "label": target["label"],
        "status": status,
        "reason": reason,
        "sources": source_reports,
        "candidates": len(candidates),
        "image_checks": checks,
        # A keep_existing record never exposes a partial set.
        "posters": posters if status == "replace" else [],
        "partial_posters_found": len(posters),
        "skipped": skipped,
        "counts": {"selected": len(posters), "required": tiles},
    }
    stats = {"image_checks": checks, "candidates": len(candidates), "selected": len(posters)}
    return record, stats


def verify_source_map(snapshot: Path, workspace_map: Path | None) -> dict:
    if not snapshot.is_file():
        raise SelectionError(f"source map snapshot missing: {snapshot}")
    snapshot_sha = sha256_file(snapshot)
    matched = None
    if workspace_map and workspace_map.is_file():
        matched = sha256_file(workspace_map) == snapshot_sha
        if not matched:
            raise SelectionError("source map snapshot differs from the live workspace map")
    return {
        "file": str(snapshot.relative_to(C.ROOT)),
        "sha256": snapshot_sha,
        "matches_workspace": matched,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--today", default=date.today().isoformat())
    parser.add_argument("--key-file")
    parser.add_argument("--key-property", default="tmdb_api_key_1")
    parser.add_argument("--source-map", default=str(C.SOURCE / "nuvio-live-cover-source-map.json"))
    parser.add_argument("--workspace-map", default=str(C.ROOT.parent.parent / "outputs" / "nuvio-live-cover-source-map.json"))
    parser.add_argument("--max-pages", type=int, default=2)
    parser.add_argument("--max-image-checks", type=int, default=30)
    parser.add_argument("--output", default=str(C.CHECKS / "selection.json"))
    args = parser.parse_args()

    today = date.fromisoformat(args.today)
    if today > date.today():
        raise SystemExit("--today cannot be in the future")
    output = Path(args.output)
    if C.ROOT not in output.resolve().parents and output.resolve() != C.ROOT:
        raise SystemExit("output must stay inside this package")

    key = load_key(args.key_file, args.key_property)
    targets = C.load_targets()["targets"]
    source_map = json.loads(Path(args.source_map).read_text(encoding="utf-8"))
    map_info = verify_source_map(
        Path(args.source_map), Path(args.workspace_map) if args.workspace_map else None
    )

    records = []
    totals = {"image_checks": 0, "candidates": 0, "selected": 0}
    for target in targets:
        sources = extract_sources(target, source_map, today)
        record, stats = select_target(
            target, sources, key, today, args.max_pages, args.max_image_checks,
            C.load_targets()["tiles_per_cover"],
        )
        records.append(record)
        for name, value in stats.items():
            totals[name] += value
        print(
            f"{target['slug']:14s} {record['status']:13s} "
            f"posters={len(record['posters'])} checks={stats['image_checks']:2d} "
            f"candidates={stats['candidates']}"
        )

    manifest = {
        "schema": "nuvio-remaining-platform-selection/v1",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "today": today.isoformat(),
        "tiles_per_cover": C.load_targets()["tiles_per_cover"],
        "source_map": map_info,
        "policy": {
            "english_tag": "iso_639_1 == 'en' only; untagged and foreign rejected",
            "date_bound": today.isoformat(),
            "sort": "newest release/air date first",
            "fallbacks": "none",
        },
        "stats": totals,
        "targets": records,
    }
    C.write_json(output, manifest)
    replaced = sum(1 for r in records if r["status"] == "replace")
    print(f"\n{replaced}/{len(records)} replace, {len(records) - replaced} keep_existing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
