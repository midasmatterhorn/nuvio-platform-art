"""Consumer API for the selector manifest.

The plain contract is deliberately small:

    for folder in manifest["folders"]:
        if folder["status"] == "replace":
            urls = [p["english_poster"]["url"] for p in folder["posters"]]

``to_general_cover_selection`` is an adapter for the four-slot mask builder in
``work/general-cover-masks``; it downloads posters into a caller-owned directory
and never writes into that sibling project.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Iterable, Mapping

from .errors import VerificationError
from .selector import INTEGRATION_SCHEMA


def folder_by_id(manifest: Mapping[str, Any], folder_id: str) -> dict[str, Any]:
    for folder in manifest.get("folders") or []:
        if folder.get("folder_id") == folder_id:
            return folder
    raise KeyError(folder_id)


def poster_urls(folder: Mapping[str, Any], limit: int | None = None) -> list[str]:
    """Ordered cover poster URLs, or [] when the folder must keep old artwork."""

    if folder.get("status") != "replace":
        return []
    posters = folder.get("posters") or []
    return [p["english_poster"]["url"] for p in posters[:limit]]


def replaceable_folders(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [folder for folder in manifest.get("folders") or [] if folder.get("status") == "replace"]


def kept_folders(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        folder
        for folder in manifest.get("folders") or []
        if folder.get("status") == "keep_existing"
    ]


def integration_document(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """A compact, stable document for any cover renderer."""

    folders = []
    for folder in manifest.get("folders") or []:
        posters = []
        if folder.get("status") == "replace":
            for poster in folder.get("posters") or []:
                english = poster["english_poster"]
                posters.append(
                    {
                        "rank": poster["rank"],
                        "tmdb_id": poster["tmdb_id"],
                        "media_type": poster["media_type"],
                        "title": poster["title"],
                        "release_date": poster["release_date"],
                        "original_language": poster.get("original_language"),
                        "url": english["url"],
                        "original_url": english.get("original_url"),
                        "width": english["width"],
                        "height": english["height"],
                        "iso_639_1": "en",
                        "verification": poster.get("verification"),
                        "saved": poster.get("saved"),
                    }
                )
        folders.append(
            {
                "folder_id": folder["folder_id"],
                "collection": folder["collection"],
                "label": folder["label"],
                "label_tr": folder.get("label_tr"),
                "status": folder["status"],
                "reason": folder.get("reason"),
                "posters": posters,
            }
        )
    return {
        "schema": INTEGRATION_SCHEMA,
        "generated_at": manifest.get("generated_at"),
        "today": manifest.get("today"),
        "tiles_per_folder": manifest.get("tiles_per_folder"),
        "summary": manifest.get("summary"),
        "folders": folders,
    }


def to_general_cover_selection(
    manifest: Mapping[str, Any],
    poster_dir: str | Path,
    *,
    slots: Iterable[str] = ("snow", "robin", "dracula", "disney"),
    client: Any | None = None,
) -> dict[str, Any]:
    """Build a ``general-cover-masks``-shaped selection dictionary.

    The caller must supply a ``TmdbClient`` when poster files should be
    downloaded.  Without a client the adapter still emits the ordered URL rows,
    with ``poster_path`` left null, so the consumer can download them itself.
    """

    slot_list = list(slots)
    root = Path(poster_dir)
    out: dict[str, Any] = {}
    for folder in manifest.get("folders") or []:
        fid = folder["folder_id"]
        picked: list[dict[str, Any]] = []
        status = folder.get("status")
        if status == "replace":
            for rank, poster in enumerate(folder.get("posters") or [], start=1):
                if rank > len(slot_list):
                    break
                slot = slot_list[rank - 1]
                english = poster["english_poster"]
                record: dict[str, Any] = {
                    "index": rank - 1,
                    "title": poster["title"],
                    "release": str(poster.get("release_date") or "")[:4],
                    "type": "movie" if poster["media_type"] == "movie" else "series",
                    "poster_url": english["url"],
                    "source": "tmdb-new-release",
                    "catalog_id": None,
                    "slot": slot,
                    "poster_path": None,
                    "poster_sha256": None,
                    "validation": {
                        "width": english["width"],
                        "height": english["height"],
                        "aspect": english.get("aspect_ratio"),
                        "iso_639_1": "en",
                    },
                }
                if client is not None:
                    suffix = Path(english["file_path"]).suffix or ".jpg"
                    destination = root / fid / f"{slot}{suffix}"
                    saved = client.download_image(english["url"], destination)
                    record["poster_path"] = str(destination)
                    record["poster_sha256"] = saved["sha256"]
                    record["validation"].update(
                        {
                            "width": saved.get("width", english["width"]),
                            "height": saved.get("height", english["height"]),
                            "bytes": saved.get("bytes"),
                            "format": saved.get("format"),
                        }
                    )
                picked.append(record)
        out[fid] = {
            "folder": folder["label"],
            "collection": folder["collection"],
            "status": "ok" if status == "replace" else "keep_existing",
            "reason": folder.get("reason"),
            "picked": picked,
        }
    return out


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def require_replaceable(folder: Mapping[str, Any], minimum: int) -> list[str]:
    urls = poster_urls(folder)
    if len(urls) < minimum:
        raise VerificationError(
            f"{folder.get('folder_id')}: need {minimum} posters, have {len(urls)}"
        )
    return urls
