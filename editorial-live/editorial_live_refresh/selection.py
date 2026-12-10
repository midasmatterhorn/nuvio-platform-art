"""Newest-released selection with real-poster validation.

Hard guarantees:

* only members returned by the folder's own source can be selected;
* future, undated, ambiguous current-year year-only, and poster-less members
  are rejected;
* duplicate titles/posters are collapsed;
* the remaining members are ordered by real release date, never popularity;
* exactly four valid posters are required, otherwise the cover is preserved.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np

from .config import SLOT_COUNT, SLOT_ORDER, ContractError, Cover
from .sources import Candidate
from .transport import HttpError, request_bytes


@dataclass
class SelectedPoster:
    rank: int
    slot: str
    candidate: Candidate
    poster_bytes: bytes
    sha256: str
    width: int
    height: int
    saved_name: str


def _slug(text: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
    return value[:60] or "poster"


def _valid_dimensions(image, min_width=300, min_height=450) -> tuple[bool, str]:
    height, width = image.shape[:2]
    if width < min_width or height < min_height:
        return False, f"too_small:{width}x{height}"
    aspect = width / float(height)
    if not (0.55 <= aspect <= 0.80):
        return False, f"bad_aspect:{aspect:.3f}"
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if float(np.std(gray)) < 8.0:
        return False, "flat_placeholder"
    return True, "ok"


def filter_candidates(candidates: Iterable[Candidate], today: date) -> tuple[list[Candidate], dict]:
    rejected = {"future": 0, "undated": 0, "ambiguous_year_only": 0, "no_title": 0, "no_poster": 0, "duplicate": 0}
    seen_ids = set()
    seen_posters = set()
    kept: list[Candidate] = []
    for item in candidates:
        if not item.title:
            rejected["no_title"] += 1
            continue
        if not item.poster_url:
            rejected["no_poster"] += 1
            continue
        if not item.release_date:
            rejected["undated"] += 1
            continue
        try:
            released = date.fromisoformat(item.release_date)
        except ValueError:
            rejected["undated"] += 1
            continue
        if released > today:
            rejected["future"] += 1
            continue
        if item.precision == "year" and released.year == today.year:
            rejected["ambiguous_year_only"] += 1
            continue
        if item.source_id in seen_ids or item.poster_url in seen_posters:
            rejected["duplicate"] += 1
            continue
        seen_ids.add(item.source_id)
        seen_posters.add(item.poster_url)
        kept.append(item)
    kept.sort(key=lambda c: c.sort_key())
    return kept, rejected


def fetch_and_validate(
    candidates: list[Candidate],
    *,
    poster_dir: Path,
    today: date,
    downloader=request_bytes,
    min_width: int = 300,
    min_height: int = 450,
) -> tuple[list[SelectedPoster], list[dict]]:
    chosen: list[SelectedPoster] = []
    skipped: list[dict] = []
    seen_hashes = set()
    for candidate in candidates:
        if len(chosen) >= SLOT_COUNT:
            break
        try:
            data = downloader(candidate.poster_url)
        except HttpError as exc:
            skipped.append({"title": candidate.title, "reason": f"download:{exc}"})
            continue
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            skipped.append({"title": candidate.title, "reason": "not_an_image"})
            continue
        ok, reason = _valid_dimensions(image, min_width, min_height)
        if not ok:
            skipped.append({"title": candidate.title, "reason": reason})
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen_hashes:
            skipped.append({"title": candidate.title, "reason": "duplicate_bytes"})
            continue
        seen_hashes.add(digest)
        rank = len(chosen) + 1
        slot = SLOT_ORDER[rank - 1]
        suffix = "jpg" if data[:2] == b"\xff\xd8" else "png"
        saved_name = f"{rank:02d}-{_slug(candidate.title)}.{suffix}"
        chosen.append(
            SelectedPoster(
                rank=rank,
                slot=slot,
                candidate=candidate,
                poster_bytes=data,
                sha256=digest,
                width=image.shape[1],
                height=image.shape[0],
                saved_name=saved_name,
            )
        )
    return chosen, skipped


def selection_record(cover: Cover, chosen: list[SelectedPoster], membership: dict, rejected: dict, skipped: list[dict], today: date) -> dict:
    return {
        "cover": cover.id,
        "folder_id": cover.folder_id,
        "label": cover.label,
        "canvas": list(cover.canvas),
        "as_of": today.isoformat(),
        "status": "replace" if len(chosen) == SLOT_COUNT else "keep_existing",
        "reason": "ok" if len(chosen) == SLOT_COUNT else f"insufficient_valid_posters:{len(chosen)}/{SLOT_COUNT}",
        "membership": membership,
        "rejected": rejected,
        "selected": [
            {
                "rank": item.rank,
                "slot": item.slot,
                "source_id": item.candidate.source_id,
                "title": item.candidate.title,
                "release_date": item.candidate.release_date,
                "precision": item.candidate.precision,
                "media_type": item.candidate.media_type,
                "poster_url": item.candidate.poster_url,
                "poster_sha256": item.sha256,
                "poster_file": item.saved_name,
                "width": item.width,
                "height": item.height,
                "source_kind": item.candidate.source_kind,
                "source_index": item.candidate.source_index,
                "catalog_id": item.candidate.catalog_id,
                "extra": item.candidate.extra,
            }
            for item in chosen
        ],
        "skipped": skipped,
    }


def write_posters(chosen: list[SelectedPoster], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for item in chosen:
        path = directory / item.saved_name
        path.write_bytes(item.poster_bytes)


def assert_selection_is_membership(record: dict, candidates: list[Candidate]) -> None:
    """Independent check that nothing was fabricated."""
    allowed = {(c.source_id, c.title, c.poster_url) for c in candidates}
    for item in record.get("selected", []):
        key = (item["source_id"], item["title"], item["poster_url"])
        if key not in allowed:
            raise ContractError(f"selected title is not a member of the source: {item['title']}")
    dates = [item["release_date"] for item in record.get("selected", [])]
    if dates != sorted(dates, reverse=True):
        raise ContractError("selection is not newest-first by real release date")
