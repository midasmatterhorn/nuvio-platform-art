"""Bridge to the finished new-cover source selector.

The vendored selector is imported as a library.  Its only inputs are the
sanitised source map, the explicitly supplied TMDB credential, and the date.
Its outputs are newest-first English posters for each folder's own
``New Movies`` / ``New Series`` DISCOVER source.

This module adds the integration-specific steps:

* full-file poster download and a second decode/size check;
* a stable rank -> slot mapping (``snow``, ``robin``, ``dracula``, ``disney``);
* a fail-closed ``keep_existing`` decision for a folder whose posters cannot all
  be downloaded and validated;
* public records that contain no credential and no absolute local path.
"""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
from PIL import Image

from . import paths
from .geometry import SLOTS, sha256_file
from .vendor.new_cover_source_selectors import (
    CredentialError,
    SelectionOptions,
    SelectorError,
    TmdbClient,
    load_source_catalog,
    resolve_credentials,
    select_folders,
    verify_manifest,
)

SCHEMA = "nuvio-general-new-live-integration/selection-v1"
RAW_SCHEMA = "nuvio-new-cover-source-selection/v1"


class IntegrationSelectionError(RuntimeError):
    """The selector or the poster download stage failed a hard contract."""


def selector_provenance() -> dict[str, Any]:
    """Prove the vendored selector is an unmodified copy of the finished work."""

    manifest = json.loads(paths.VENDOR_MANIFEST.read_text(encoding="utf-8"))
    errors: list[str] = []
    for name, record in (manifest.get("files") or {}).items():
        path = paths.VENDOR_SELECTOR / name
        if not path.is_file():
            errors.append(f"missing vendored file: {name}")
            continue
        if sha256_file(path) != record.get("sha256"):
            errors.append(f"vendored file changed: {name}")
    upstream = paths.PROJECT_ROOT.parent / "new-cover-source-selectors"
    upstream_available = upstream.is_dir()
    upstream_errors: list[str] = []
    if upstream_available:
        for name, record in (manifest.get("files") or {}).items():
            path = upstream / "new_cover_source_selectors" / name
            if not path.is_file() or sha256_file(path) != record.get("sha256"):
                upstream_errors.append(f"upstream differs: {name}")
    return {
        "vendor_manifest": "general_new_live_integration/vendor/VENDOR.json",
        "files": len(manifest.get("files") or {}),
        "vendor_errors": errors,
        "upstream_path": "work/new-cover-source-selectors",
        "upstream_available": upstream_available,
        "upstream_errors": upstream_errors,
        "result": "PASS" if not errors and not upstream_errors else "FAIL",
    }


def load_catalog(source_map: str | Path | None = None):
    return load_source_catalog(source_map or paths.SOURCE_MAP)


def make_client(
    *,
    key_file: str | Path | None = None,
    key_property: str | None = None,
    env_var: str = "TMDB_API_KEY",
    transport: Any | None = None,
) -> TmdbClient:
    credentials = resolve_credentials(
        key_file=key_file,
        key_property=key_property,
        env_variable=env_var,
    )
    return TmdbClient(credentials, transport=transport)


def run_live_selection(
    *,
    today: date,
    tiles: int = 4,
    max_pages: int = 3,
    max_image_checks: int = 24,
    verify_images: bool = True,
    folder_ids: Iterable[str] | None = None,
    key_file: str | Path | None = None,
    key_property: str | None = None,
    env_var: str = "TMDB_API_KEY",
    generated_at: str | None = None,
    client: TmdbClient | None = None,
    source_map: str | Path | None = None,
):
    """Run the finished selector unchanged and verify its own contract."""

    catalog = load_catalog(source_map)
    options = SelectionOptions(
        today=today,
        tiles_per_folder=tiles,
        max_pages=max_pages,
        max_image_checks=max_image_checks,
        verify_images=verify_images,
        generated_at=generated_at,
    )
    options.validate()
    active_client = client or make_client(
        key_file=key_file, key_property=key_property, env_var=env_var
    )
    manifest = select_folders(catalog, active_client, options, folder_ids)
    errors = verify_manifest(manifest, catalog, credentials=active_client.credentials)
    if errors:
        raise IntegrationSelectionError(
            "selector manifest failed its independent contract: " + "; ".join(errors)
        )
    return manifest, active_client, catalog


def _validate_poster_file(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            width, height = image.size
            mode = image.mode
            rgb = image.convert("RGB")
    except Exception:
        return None, "full poster decode failed"
    if width < 400 or height < 600:
        return None, f"poster too small ({width}x{height})"
    aspect = width / height if height else 0.0
    if not 0.55 <= aspect <= 0.80:
        return None, f"poster aspect is not portrait ({aspect:.4f})"
    gray = np.asarray(rgb.convert("L"), dtype=np.float32)
    std = float(gray.std())
    if std < 3.0:
        return None, "poster is a near-flat placeholder"
    return {
        "width": width,
        "height": height,
        "aspect": round(aspect, 4),
        "mode": mode,
        "mean": round(float(gray.mean()), 2),
        "std": round(std, 2),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }, None


def _download_poster(
    client: TmdbClient,
    url: str,
    destination: Path,
    *,
    reuse_existing: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    if reuse_existing and destination.is_file():
        validation, error = _validate_poster_file(destination)
        if validation is not None:
            validation["reused"] = True
            return validation, None
    try:
        downloaded = client.download_image(url, destination)
    except SelectorError as exc:
        return None, f"download failed: {exc}"
    validation, error = _validate_poster_file(destination)
    if validation is None:
        return None, error
    validation.update(
        {
            "bytes": downloaded.get("bytes", validation["bytes"]),
            "format": downloaded.get("format"),
            "content_type": downloaded.get("content_type"),
            "sha256": downloaded.get("sha256", validation["sha256"]),
            "reused": False,
        }
    )
    return validation, None


def build_integration_selection(
    manifest: Mapping[str, Any],
    client: TmdbClient,
    *,
    poster_root: str | Path | None = None,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    """Download and validate the four selected posters per replace folder.

    ``reuse_existing`` is off by default because a cached rank/slot file can
    belong to a previous day's selection.  A live refresh must download the
    bytes for the poster URL it actually selected.  The option exists only for
    offline re-runs of an unchanged selection.

    A folder is downgraded to ``keep_existing`` if any one of its four posters
    cannot be downloaded and decoded.  A partial set is never accepted.
    """

    root = Path(poster_root or paths.POSTERS)
    folders: list[dict[str, Any]] = []
    downloaded = 0
    reused = 0
    downgraded = 0

    for folder in manifest.get("folders") or []:
        fid = str(folder.get("folder_id"))
        selector_status = folder.get("status")
        selector_reason = folder.get("reason")
        action = "replace" if selector_status == "replace" else "keep_existing"
        reason = "ok" if action == "replace" else str(selector_reason or "keep_existing")
        picked: list[dict[str, Any]] = []
        errors: list[str] = []

        if action == "replace":
            posters = folder.get("posters") or []
            if len(posters) != len(SLOTS):
                action = "keep_existing"
                reason = "selector_replace_without_exactly_four_posters"
                errors.append(reason)
            else:
                for rank, poster in enumerate(posters, start=1):
                    slot = SLOTS[rank - 1]
                    english = poster.get("english_poster") or {}
                    url = english.get("url")
                    if not isinstance(url, str) or not url.startswith("https://image.tmdb.org/t/p/"):
                        action = "keep_existing"
                        reason = "poster_url_not_tmdb"
                        errors.append(reason)
                        break
                    if english.get("iso_639_1") != "en":
                        action = "keep_existing"
                        reason = "poster_not_english_tagged"
                        errors.append(reason)
                        break
                    if not isinstance(english.get("file_path"), str):
                        action = "keep_existing"
                        reason = "poster_path_invalid"
                        errors.append(reason)
                        break
                    suffix = Path(english.get("file_path") or ".jpg").suffix or ".jpg"
                    destination = root / fid / f"{rank:02d}-{slot}{suffix}"
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    validation, error = _download_poster(
                        client, url, destination, reuse_existing=reuse_existing
                    )
                    if validation is None:
                        action = "keep_existing"
                        reason = "poster_download_or_validation_failed"
                        errors.append(f"{slot}: {error}")
                        break
                    if validation.get("reused"):
                        reused += 1
                    else:
                        downloaded += 1
                    picked.append(
                        {
                            "rank": rank,
                            "slot": slot,
                            "tmdb_id": poster.get("tmdb_id"),
                            "media_type": poster.get("media_type"),
                            "title": poster.get("title"),
                            "release_date": poster.get("release_date"),
                            "original_language": poster.get("original_language"),
                            "iso_639_1": english.get("iso_639_1"),
                            "url": url,
                            "metadata_width": english.get("width"),
                            "metadata_height": english.get("height"),
                            "file": paths.relative(destination),
                            **validation,
                        }
                    )
        if action != "replace":
            downgraded += 1 if selector_status == "replace" else 0
            picked = []

        folders.append(
            {
                "folder_id": fid,
                "collection": folder.get("collection"),
                "label": folder.get("label"),
                "selector_status": selector_status,
                "selector_reason": selector_reason,
                "action": action,
                "reason": reason,
                "posters": picked,
                "errors": errors,
            }
        )

    replace_count = sum(1 for folder in folders if folder["action"] == "replace")
    return {
        "schema": SCHEMA,
        "generated_at": manifest.get("generated_at"),
        "today": manifest.get("today"),
        "tiles_per_folder": manifest.get("tiles_per_folder"),
        "policy": {
            "selector": "finished work/new-cover-source-selectors (vendored byte-identically)",
            "source": "the folder's own New Movies / New Series DISCOVER source",
            "sort": "release/first-air date descending; upper bound today",
            "filters": "all non-null real collection filters preserved",
            "fallbacks": "none (no popularity, curated list, addon catalog, or snapshot)",
            "poster": "TMDB iso_639_1 == en; full download decoded; >=400x600; 0.55..0.80; non-flat",
            "insufficient": "action=keep_existing; old artwork is output byte-for-byte",
            "slot_order": list(SLOTS),
        },
        "selector": {
            "schema": manifest.get("schema"),
            "summary": manifest.get("summary"),
            "request_stats": manifest.get("request_stats"),
            "source_map": manifest.get("source_map"),
        },
        "summary": {
            "folders": len(folders),
            "selector_replace": sum(
                1 for folder in folders if folder["selector_status"] == "replace"
            ),
            "selector_keep_existing": sum(
                1 for folder in folders if folder["selector_status"] == "keep_existing"
            ),
            "replace": replace_count,
            "keep_existing": len(folders) - replace_count,
            "downgraded_after_download": downgraded,
            "posters": sum(len(folder["posters"]) for folder in folders),
            "downloaded": downloaded,
            "reused": reused,
        },
        "folders": folders,
    }


def sanitize_selector_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Strip absolute download paths from the selector manifest for evidence."""

    document = json.loads(json.dumps(manifest))
    for folder in document.get("folders") or []:
        for poster in folder.get("posters") or []:
            saved = poster.get("saved")
            if isinstance(saved, dict) and saved.get("path"):
                saved["path"] = paths.relative(saved["path"])
            elif isinstance(saved, str):
                poster["saved"] = paths.relative(saved)
    return document


def write_json(document: Mapping[str, Any], path: str | Path) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(destination)
    return destination


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def copy_if_exists(source: Path, destination: Path) -> None:
    if source.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
