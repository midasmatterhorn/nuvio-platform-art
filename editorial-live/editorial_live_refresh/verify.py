"""Independent verification of a built cover set.

The verifier does not trust the builder.  It re-reads the current covers, the
selection manifest, the poster files and the outputs, and proves:

* every selected title is a member of the loaded source;
* release dates are present, not in the future, and ordered newest first;
* no duplicate title or poster;
* canvas, mask and safe-area contracts hold;
* every pixel outside the four masks is identical in the canonical PNG;
* the delivery JPEG drift outside the masks is bounded;
* poster files match their recorded SHA-256;
* no credential pattern leaked into a report.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import cv2
import numpy as np

from . import geometry
from .config import (
    COVER_BY_ID,
    COVERS,
    OUT,
    POSTERS_DIR,
    REPORTS,
    ContractError,
    cover_asset,
    read_json,
    sha256_file,
)
from .selection import assert_selection_is_membership

SECRET_PATTERNS = (
    re.compile(r"sl_[A-Za-z0-9]{6,}"),
    re.compile(r"api_key=[^&\s\"']+", re.IGNORECASE),
)


def _read_image(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ContractError(f"cannot decode {path.name}")
    return image


def verify_selection(selection: dict, *, candidates_by_cover: dict | None = None) -> list[str]:
    problems: list[str] = []
    today = date.fromisoformat(selection["as_of"])
    if set(selection.get("covers", {})) != {c.id for c in COVERS}:
        problems.append("selection does not contain exactly the four target covers")
    for cover in COVERS:
        entry = selection["covers"].get(cover.id)
        if not entry:
            problems.append(f"{cover.id}: missing entry")
            continue
        if entry.get("folder_id") != cover.folder_id:
            problems.append(f"{cover.id}: folder id drift")
        selected = entry.get("selected", [])
        if entry.get("status") == "replace":
            if len(selected) != 4:
                problems.append(f"{cover.id}: replace needs four posters")
                continue
            dates = []
            ids = set()
            posters = set()
            for item in selected:
                if item.get("title", "") == "":
                    problems.append(f"{cover.id}: empty title")
                if not item.get("release_date"):
                    problems.append(f"{cover.id}: undated selected title")
                    continue
                day = date.fromisoformat(item["release_date"])
                if day > today:
                    problems.append(f"{cover.id}: future title {item['title']}")
                dates.append(item["release_date"])
                if item["source_id"] in ids:
                    problems.append(f"{cover.id}: duplicate source id")
                ids.add(item["source_id"])
                if item["poster_url"] in posters:
                    problems.append(f"{cover.id}: duplicate poster url")
                posters.add(item["poster_url"])
                if item.get("precision") == "year" and day.year == today.year:
                    problems.append(f"{cover.id}: ambiguous current-year year-only title")
                poster_path = POSTERS_DIR / cover.id / item["poster_file"]
                if not poster_path.is_file():
                    problems.append(f"{cover.id}: missing poster {item['poster_file']}")
                elif sha256_file(poster_path) != item["poster_sha256"]:
                    problems.append(f"{cover.id}: poster hash drift")
            if dates != sorted(dates, reverse=True):
                problems.append(f"{cover.id}: not newest-first")
            if candidates_by_cover and cover.id in candidates_by_cover:
                try:
                    assert_selection_is_membership(entry, candidates_by_cover[cover.id])
                except ContractError as exc:
                    problems.append(f"{cover.id}: {exc}")
        elif entry.get("status") == "keep_existing":
            if selected:
                problems.append(f"{cover.id}: keep_existing carries posters")
        else:
            problems.append(f"{cover.id}: unknown status {entry.get('status')}")
    return problems


def verify_outputs(selection: dict, build_report: dict | None = None) -> tuple[list[str], dict]:
    problems: list[str] = []
    detail = {}
    for cover in COVERS:
        entry = selection["covers"][cover.id]
        if entry.get("status") != "replace":
            detail[cover.id] = {"status": "keep_existing"}
            continue
        canonical = OUT / "canonical" / f"{cover.id}.png"
        delivery = OUT / cover.output_name
        if not canonical.is_file():
            problems.append(f"{cover.id}: canonical output missing")
            continue
        if not delivery.is_file():
            problems.append(f"{cover.id}: delivery output missing")
            continue
        current = _read_image(cover_asset(cover.id))
        composed = _read_image(canonical)
        if (composed.shape[1], composed.shape[0]) != cover.canvas:
            problems.append(f"{cover.id}: wrong canvas")
            continue
        masks = geometry.masks_for(*cover.canvas)
        union = geometry.union_mask(masks)
        outside = ~union
        differing = int(np.count_nonzero(np.any(composed[outside] != current[outside], axis=1)))
        if differing:
            problems.append(f"{cover.id}: {differing} pixels differ outside the masks in the canonical PNG")
        protected = geometry.label_mask(current)
        unsafe = int(np.count_nonzero(union & protected))
        if unsafe:
            problems.append(f"{cover.id}: masks intersect the title/dot pixels")
        outside_delivery = None
        if cover.output_format == "jpg":
            delivered = _read_image(delivery)
            if (delivered.shape[1], delivered.shape[0]) != cover.canvas:
                problems.append(f"{cover.id}: wrong delivery canvas")
            else:
                delta = np.abs(delivered.astype(np.int16) - composed.astype(np.int16))
                outside_delivery = {
                    "max": int(delta[outside].max()),
                    "mean": round(float(delta[outside].mean()), 4),
                }
                if outside_delivery["max"] > 12 or outside_delivery["mean"] > 0.5:
                    problems.append(f"{cover.id}: JPEG drift outside masks exceeds the bound")
        detail[cover.id] = {
            "status": "replace",
            "outside_mask_differing_pixels": differing,
            "safe_area_intersection": unsafe,
            "jpeg_drift": outside_delivery,
            "canonical_sha256": sha256_file(canonical),
            "delivery_sha256": sha256_file(delivery),
        }
        if build_report:
            built = build_report.get("covers", {}).get(cover.id, {})
            if built.get("canonical_sha256") and built["canonical_sha256"] != detail[cover.id]["canonical_sha256"]:
                problems.append(f"{cover.id}: build report canonical hash mismatch")
    return problems, detail


def scan_for_secrets(paths: list[Path]) -> list[str]:
    hits = []
    for path in paths:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                hits.append(f"{path.name}: credential-like pattern")
                break
    return hits
