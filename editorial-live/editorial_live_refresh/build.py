"""Build the four poster-only covers from a selection manifest.

Outputs are written inside ``out/`` only.  A cover whose selection status is
``keep_existing`` is not written at all.  The shipped file is never touched.
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from . import geometry
from .config import (
    CANONICAL_DIR,
    COVER_BY_ID,
    COVERS,
    OUT,
    POSTERS_DIR,
    ContractError,
    cover_asset,
    read_json,
    sha256_file,
    write_json,
)


def _read_image(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ContractError(f"cannot decode {path.name}")
    return image


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def build_cover(cover_id: str, selection: dict) -> dict:
    cover = COVER_BY_ID[cover_id]
    entry = selection["covers"][cover_id]
    if entry.get("status") != "replace":
        # Do not leave a previous run's artifact where a consumer could mistake
        # it for this run's cover.  The live cover itself is untouched.
        removed = []
        for path in (OUT / cover.output_name, CANONICAL_DIR / f"{cover_id}.png"):
            if path.exists():
                path.unlink()
                removed.append(str(path.relative_to(OUT.parent)))
        return {
            "cover": cover_id,
            "status": "keep_existing",
            "reason": entry.get("reason"),
            "removed_local_outputs": removed,
            "delivery": None,
        }
    if len(entry.get("selected", [])) != 4:
        raise ContractError(f"{cover_id}: a replace selection must contain four posters")

    current = _read_image(cover_asset(cover_id))
    if (current.shape[1], current.shape[0]) != cover.canvas:
        raise ContractError(f"{cover_id}: current cover is not {cover.canvas}")

    posters: dict[str, np.ndarray] = {}
    poster_dir = POSTERS_DIR / cover_id
    for item in entry["selected"]:
        path = poster_dir / item["poster_file"]
        if not path.is_file():
            raise ContractError(f"{cover_id}: poster file is missing")
        if sha256_file(path) != item["poster_sha256"]:
            raise ContractError(f"{cover_id}: poster file hash drifted")
        posters[item["slot"]] = _read_image(path)
    if set(posters) != set(geometry.SLOT_ORDER):
        raise ContractError(f"{cover_id}: poster slots are incomplete")

    canvas, stats = geometry.compose(current, posters)
    png_bytes = geometry.encode_png(canvas)

    canonical_path = CANONICAL_DIR / f"{cover_id}.png"
    _atomic_write(canonical_path, png_bytes)

    delivery_path = OUT / cover.output_name
    result = {
        "cover": cover_id,
        "status": "replace",
        "canvas": list(cover.canvas),
        "canonical": str(canonical_path.relative_to(OUT.parent)),
        "canonical_sha256": sha256_file(canonical_path),
        "delivery": str(delivery_path.relative_to(OUT.parent)),
        "delivery_sha256": None,
        "slots": stats,
    }

    if cover.output_format == "png":
        _atomic_write(delivery_path, png_bytes)
        result["delivery_sha256"] = sha256_file(delivery_path)
        result["delivery_format"] = "png"
        result["outside_mask_exact"] = True
        result["jpeg_drift"] = None
    else:
        jpeg_bytes = geometry.encode_jpeg(canvas, quality=98)
        _atomic_write(delivery_path, jpeg_bytes)
        result["delivery_sha256"] = sha256_file(delivery_path)
        result["delivery_format"] = "jpg"
        decoded = geometry.decode_image(jpeg_bytes)
        masks = geometry.masks_for(*cover.canvas)
        outside = ~geometry.union_mask(masks)
        delta = np.abs(decoded.astype(np.int16) - canvas.astype(np.int16))
        result["outside_mask_exact"] = False
        result["jpeg_drift"] = {
            "outside_max": int(delta[outside].max()),
            "outside_mean": round(float(delta[outside].mean()), 4),
        }
    return result


def build_all(selection_path: Path) -> dict:
    selection = read_json(selection_path)
    results = []
    for cover in COVERS:
        results.append(build_cover(cover.id, selection))
    report = {
        "schema": "nuvio-editorial-live-refresh/build-v1",
        "selection": str(selection_path),
        "covers": {r["cover"]: r for r in results},
    }
    return report
