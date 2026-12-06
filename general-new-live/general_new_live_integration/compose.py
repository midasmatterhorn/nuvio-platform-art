"""Compose the live-selected posters through the proved four-slot masks.

The compositor is intentionally boring and fail-closed:

* the 83 source covers are read from ``assets/covers`` and their pinned SHA-256
  is checked before use;
* each slot's geometry is re-measured on that cover before it may be painted;
* a mask that touches the label/dot block or the left fade is refused;
* a folder whose poster files are missing or hash-mismatched keeps its old
  artwork;
* after rendering, any changed pixel outside the applied mask union aborts the
  build instead of writing a cover.

Only the four proved poster rectangles may change.  Everything else is
expected to be byte-identical to the source cover in the canonical PNG.
"""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import cv2
import numpy as np

from . import paths
from .geometry import (
    APPLY_STATUSES,
    IMAGE_H,
    IMAGE_W,
    SLOTS,
    STRICT_APPLY_STATUSES,
    TILES,
    dhash,
    hamming,
    label_mask,
    left_fade_mask,
    load_masks,
    mask_guard,
    measure_slots,
    protected_mask,
    rectify,
    render_slot,
    sha256_bytes,
    sha256_file,
    slot_status,
    union_mask,
    validate_geometry,
)

SCHEMA = "nuvio-general-new-live-integration/coverage-v1"


class ComposeError(RuntimeError):
    """A hard layout or provenance contract failed; nothing unsafe is written."""


@dataclass(frozen=True)
class BuildOptions:
    strict_geometry: bool = False
    jpeg_quality: int = 98
    only_folders: frozenset[str] | None = None
    write_jpeg: bool = True


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: str | Path, document: Mapping[str, Any]) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(destination)
    return destination


def load_covers() -> dict[str, dict[str, Any]]:
    return {record["folder_id"]: record for record in read_json(paths.COVERS_CONFIG)}


def _load_source_cover(record: Mapping[str, Any]) -> tuple[np.ndarray, str]:
    path = paths.COVERS / f"{record['folder_id']}.jpg"
    if not path.is_file():
        raise ComposeError(f"{record['folder_id']}: missing source cover {path}")
    digest = sha256_file(path)
    if digest != record["cover_sha256"]:
        raise ComposeError(f"{record['folder_id']}: source cover SHA-256 changed")
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None or image.shape != (IMAGE_H, IMAGE_W, 3):
        raise ComposeError(f"{record['folder_id']}: source cover is not 700x394")
    return image, digest


def _load_picked_poster(record: Mapping[str, Any]) -> np.ndarray:
    path = paths.PROJECT_ROOT / record["file"]
    if not path.is_file():
        raise ComposeError(f"{record['slot']}: missing poster {record['file']}")
    if sha256_file(path) != record["sha256"]:
        raise ComposeError(f"{record['slot']}: poster SHA-256 changed")
    poster = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if poster is None:
        raise ComposeError(f"{record['slot']}: poster cannot be decoded")
    height, width = poster.shape[:2]
    if width < 400 or height < 600:
        raise ComposeError(f"{record['slot']}: poster is too small ({width}x{height})")
    return poster


def _write_png(path: Path, image: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".tmp.png")
    if not cv2.imwrite(str(temporary), image):
        raise ComposeError(f"cannot write {temporary}")
    temporary.replace(path)


def _write_jpeg(path: Path, image: np.ndarray, quality: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".tmp.jpg")
    ok = cv2.imwrite(
        str(temporary),
        image,
        [
            cv2.IMWRITE_JPEG_QUALITY,
            int(quality),
            cv2.IMWRITE_JPEG_SAMPLING_FACTOR,
            cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444,
        ],
    )
    if not ok:
        raise ComposeError(f"cannot write {temporary}")
    temporary.replace(path)


def _copy_bytes(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    shutil.copyfile(source, temporary)
    temporary.replace(destination)


def build(
    selection_path: str | Path | None = None,
    *,
    output_root: str | Path | None = None,
    checks_root: str | Path | None = None,
    options: BuildOptions | None = None,
) -> dict[str, Any]:
    options = options or BuildOptions()
    geometry = validate_geometry()
    if geometry["result"] != "PASS":
        raise ComposeError("geometry assets failed validation: " + "; ".join(geometry["errors"]))
    selection = read_json(selection_path or (paths.CHECKS / "selection.json"))
    covers = load_covers()
    out_root = Path(output_root or paths.OUT)
    check_root = Path(checks_root or paths.CHECKS)
    (out_root / "png").mkdir(parents=True, exist_ok=True)
    (out_root / "jpg").mkdir(parents=True, exist_ok=True)
    check_root.mkdir(parents=True, exist_ok=True)

    raw_masks = {erode: load_masks(erode=erode) for erode in (0, 1, 2)}
    protected = protected_mask()
    label = label_mask()
    fade = left_fade_mask()

    coverage: dict[str, dict[str, Any]] = {}
    csv_rows: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    applied_by_status: Counter[str] = Counter()
    preserved_reasons: Counter[str] = Counter()
    by_collection: dict[str, dict[str, Any]] = {}
    applied_total = 0
    posters_possible = 0
    masked_fractions: list[float] = []
    dhash_distances: list[int] = []
    jpeg_outside_max = 0

    for folder in selection.get("folders") or []:
        fid = folder["folder_id"]
        if options.only_folders and fid not in options.only_folders:
            continue
        record = covers.get(fid)
        if record is None:
            raise ComposeError(f"{fid}: no pinned source cover record")
        source, source_sha = _load_source_cover(record)
        rectified = rectify(source)
        gray = cv2.cvtColor(rectified, cv2.COLOR_BGR2GRAY).astype(np.float32)
        measured = measure_slots(gray)
        statuses: dict[str, dict[str, Any]] = {}
        for slot in SLOTS:
            status, info = slot_status(measured[slot])
            statuses[slot] = {
                "status": status,
                **info,
                "edges": measured[slot],
                "geometry_ok": status
                in (STRICT_APPLY_STATUSES if options.strict_geometry else APPLY_STATUSES),
                "strict_geometry": options.strict_geometry,
            }
            status_counts[status] += 1

        picked = {record["slot"]: record for record in folder.get("posters") or []}
        posters_possible += len(folder.get("posters") or [])
        action = folder.get("action") or "keep_existing"
        reason = folder.get("reason") or "keep_existing"
        selector_status = folder.get("selector_status")
        if action not in ("replace", "keep_existing"):
            raise ComposeError(f"{fid}: invalid action {action!r}")
        if selector_status == "keep_existing" and action == "replace":
            raise ComposeError(f"{fid}: selector kept this folder; refusing to replace it")

        # A folder is only replaceable if every poster file is present, decoded
        # and hash-matched before any pixel is touched.
        poster_images: dict[str, np.ndarray] = {}
        if action == "replace":
            try:
                for slot, poster_record in picked.items():
                    if poster_record.get("iso_639_1") != "en":
                        raise ComposeError(f"{slot}: poster is not English-tagged")
                    url = poster_record.get("url")
                    if not isinstance(url, str) or not url.startswith(
                        "https://image.tmdb.org/t/p/"
                    ):
                        raise ComposeError(f"{slot}: poster is not a TMDB image")
                    poster_images[slot] = _load_picked_poster(poster_record)
            except ComposeError as exc:
                action = "keep_existing"
                reason = "poster_invalid_at_compose_time"
                picked = {}
                poster_images = {}
                folder.setdefault("errors", []).append(str(exc))

        working = source.copy()
        applied_masks: dict[str, np.ndarray] = {}
        slot_reports: dict[str, dict[str, Any]] = {}
        for slot in SLOTS:
            status_info = statuses[slot]
            status = status_info["status"]
            report = {
                **status_info,
                "applied": False,
            }
            if action != "replace":
                report["skip_reason"] = "folder has no verified eligible poster set"
            elif not status_info["geometry_ok"]:
                report["skip_reason"] = (
                    "strict geometry mode rejects this slot"
                    if options.strict_geometry
                    and status in APPLY_STATUSES
                    and status not in STRICT_APPLY_STATUSES
                    else "slot geometry not proved"
                )
            elif slot not in picked:
                report["skip_reason"] = "no selected poster for this slot"
            else:
                allowed, skip = mask_guard(slot, status)
                if not allowed:
                    report["skip_reason"] = skip
                else:
                    erode = 1 if status == "proved" else 2
                    mask = raw_masks[erode][slot]
                    painted = render_slot(working, mask, TILES[slot], poster_images[slot])
                    applied_masks[slot] = mask
                    applied_by_status[status] += 1
                    applied_total += 1
                    poster_record = picked[slot]
                    report.update(
                        {
                            "applied": True,
                            "mask_pixels": int(mask.sum()),
                            "painted_pixels": painted,
                            "poster_rank": poster_record.get("rank"),
                            "poster_title": poster_record.get("title"),
                            "poster_tmdb_id": poster_record.get("tmdb_id"),
                            "poster_media_type": poster_record.get("media_type"),
                            "poster_release_date": poster_record.get("release_date"),
                            "poster_url": poster_record.get("url"),
                            "poster_sha256": poster_record.get("sha256"),
                            "poster_file": poster_record.get("file"),
                        }
                    )
            if not report["applied"]:
                preserved_reasons[report.get("skip_reason", "not applied")] += 1
            slot_reports[slot] = report

        applied_union = (
            union_mask(applied_masks)
            if applied_masks
            else np.zeros((IMAGE_H, IMAGE_W), dtype=bool)
        )
        outside = ~applied_union
        diff = np.any(working != source, axis=2)
        changed = int(diff.sum())
        outside_diff = int((diff & outside).sum())
        protected_diff = int((diff & protected).sum())
        label_diff = int((diff & label).sum())
        fade_diff = int((diff & fade).sum())
        outside_sha_equal = sha256_bytes(working[outside]) == sha256_bytes(source[outside])
        all_inside_union = not bool((diff & ~applied_union).any())

        if outside_diff or protected_diff or label_diff or fade_diff or not all_inside_union:
            raise ComposeError(
                f"{fid}: layout contract failed "
                f"(outside={outside_diff}, protected={protected_diff}, "
                f"label={label_diff}, fade={fade_diff}, inside_union={all_inside_union})"
            )
        if not outside_sha_equal:
            raise ComposeError(f"{fid}: outside-mask bytes are not identical")

        png_path = out_root / "png" / f"{fid}.png"
        jpg_path = out_root / "jpg" / f"{fid}.jpg"
        _write_png(png_path, working)
        source_jpg = paths.COVERS / f"{fid}.jpg"
        if options.write_jpeg:
            if changed == 0:
                _copy_bytes(source_jpg, jpg_path)
                jpeg_mode = "source_bytes"
            else:
                _write_jpeg(jpg_path, working, options.jpeg_quality)
                jpeg_mode = "reencoded"

        novelty: dict[str, dict[str, int]] = {}
        new_rectified = rectify(working)
        for slot, mask in applied_masks.items():
            tile = TILES[slot]
            x0 = max(0, int(tile.x0) + 4)
            y0 = max(0, int(tile.y0) + 4)
            x1 = min(rectified.shape[1], int(tile.x1) - 4)
            y1 = min(rectified.shape[0], int(tile.y1) - 4)
            old_crop = rectified[y0:y1, x0:x1]
            new_crop = new_rectified[y0:y1, x0:x1]
            if old_crop.size and new_crop.size:
                distance = hamming(dhash(old_crop), dhash(new_crop))
                novelty[slot] = {"dhash_distance": distance}
                dhash_distances.append(distance)
        if applied_masks:
            cover_distance = hamming(dhash(rectified), dhash(new_rectified))
        else:
            cover_distance = 0
        min_slot_distance = min(
            (value["dhash_distance"] for value in novelty.values()), default=None
        )

        jpeg_outside = {"max_abs": 0, "mean_abs": 0.0}
        if options.write_jpeg:
            decoded = cv2.imread(str(jpg_path), cv2.IMREAD_COLOR)
            if decoded is None or decoded.shape != (IMAGE_H, IMAGE_W, 3):
                raise ComposeError(f"{fid}: written JPEG cannot be decoded")
            if outside.any():
                delta = np.abs(decoded.astype(np.int16) - working.astype(np.int16))
                jpeg_outside = {
                    "max_abs": int(delta[outside].max()),
                    "mean_abs": round(float(delta[outside].mean()), 4),
                }
                jpeg_outside_max = max(jpeg_outside_max, jpeg_outside["max_abs"])

        fraction = round(float(applied_union.sum()) / (IMAGE_W * IMAGE_H), 4)
        if action == "replace":
            masked_fractions.append(fraction)

        applied_slots = [slot for slot in SLOTS if slot in applied_masks]
        preserved_slots = [slot for slot in SLOTS if slot not in applied_masks]
        rec = {
            "folder": record["folder"],
            "collection": record["collection"],
            "source_sha256": source_sha,
            "source_pixels_equal": not bool(diff.any()),
            "action": action,
            "reason": reason,
            "slots": slot_reports,
            "applied_slots": applied_slots,
            "preserved_slots": preserved_slots,
            "applied_count": len(applied_slots),
            "mask_pixels": int(applied_union.sum()),
            "mask_fraction_of_canvas": fraction,
            "changed_pixels": changed,
            "outside_mask_changed_pixels": outside_diff,
            "outside_sha256_equal": outside_sha_equal,
            "protected_changed_pixels": protected_diff,
            "label_changed_pixels": label_diff,
            "fade_changed_pixels": fade_diff,
            "all_changes_inside_applied_union": all_inside_union,
            "min_slot_dhash_distance": min_slot_distance,
            "cover_dhash_distance": cover_distance,
            "novelty": novelty,
            "png": f"out/png/{fid}.png",
            "png_sha256": sha256_file(png_path),
            "jpg": f"out/jpg/{fid}.jpg",
            "jpg_sha256": sha256_file(jpg_path),
            "jpg_mode": jpeg_mode if options.write_jpeg else "not_written",
            "jpg_byte_identical_to_source": sha256_file(jpg_path) == source_sha
            if options.write_jpeg
            else None,
            "jpeg_outside_drift": jpeg_outside,
        }
        coverage[fid] = rec

        bc = by_collection.setdefault(
            record["collection"],
            {
                "covers": 0,
                "replace": 0,
                "keep_existing": 0,
                "slots_possible": 0,
                "slots_applied": 0,
                "covers_all_four": 0,
                "covers_zero_change": 0,
            },
        )
        bc["covers"] += 1
        bc["replace" if action == "replace" else "keep_existing"] += 1
        bc["slots_possible"] += len(SLOTS)
        bc["slots_applied"] += len(applied_slots)
        if len(applied_slots) == 4:
            bc["covers_all_four"] += 1
        if changed == 0:
            bc["covers_zero_change"] += 1

        csv_rows.append(
            {
                "folder_id": fid,
                "label": record["folder"],
                "collection": record["collection"],
                "action": action,
                "reason": reason,
                "applied_slots": "+".join(applied_slots),
                "preserved_slots": "+".join(preserved_slots),
                "statuses": "+".join(f"{slot}:{statuses[slot]['status']}" for slot in SLOTS),
                "mask_pixels": int(applied_union.sum()),
                "mask_fraction": fraction,
                "changed_pixels": changed,
                "outside_changed": outside_diff,
                "label_changed": label_diff,
                "protected_changed": protected_diff,
                "fade_changed": fade_diff,
                "min_dhash": min_slot_distance,
                "png_sha256": sha256_file(png_path),
                "jpg_sha256": sha256_file(jpg_path) if options.write_jpeg else "",
                "source_sha256": source_sha,
            }
        )
        print(
            f"{fid:24s} {record['folder']:32s} {action:13s} "
            f"slots={len(applied_slots)} px={int(applied_union.sum()):6d} "
            f"changed={changed:6d} outside={outside_diff} label={label_diff}"
        )

    covers_count = len(coverage)
    slots_total = covers_count * len(SLOTS)
    all_outside_exact = all(
        rec["outside_mask_changed_pixels"] == 0 for rec in coverage.values()
    )
    all_protected_exact = all(
        rec["protected_changed_pixels"] == 0 for rec in coverage.values()
    )
    all_label_exact = all(rec["label_changed_pixels"] == 0 for rec in coverage.values())
    all_fade_exact = all(rec["fade_changed_pixels"] == 0 for rec in coverage.values())
    summary = {
        "covers": covers_count,
        "by_collection": by_collection,
        "selector_replace": sum(
            1 for folder in selection.get("folders") or [] if folder.get("action") == "replace"
        ),
        "selector_keep_existing": sum(
            1 for folder in selection.get("folders") or []
            if folder.get("action") != "replace"
        ),
        "action_replace": sum(1 for rec in coverage.values() if rec["action"] == "replace"),
        "action_keep_existing": sum(
            1 for rec in coverage.values() if rec["action"] == "keep_existing"
        ),
        "posters_selected_available": posters_possible,
        "posters_applied": applied_total,
        "posters_unused": posters_possible - applied_total,
        "slots_total": slots_total,
        "slots_applied": applied_total,
        "slots_preserved": slots_total - applied_total,
        "slot_coverage_of_all_slots": round(applied_total / slots_total, 4)
        if slots_total
        else 0.0,
        "poster_coverage_of_selected_posters": round(applied_total / posters_possible, 4)
        if posters_possible
        else 0.0,
        "slot_status_counts": dict(status_counts),
        "applied_by_status": dict(applied_by_status),
        "preserved_reasons": dict(preserved_reasons),
        "covers_all_four": sum(1 for rec in coverage.values() if rec["applied_count"] == 4),
        "covers_zero_change": sum(
            1 for rec in coverage.values() if rec["changed_pixels"] == 0
        ),
        "mean_masked_fraction_of_replace_covers": round(
            float(np.mean(masked_fractions)), 4
        )
        if masked_fractions
        else 0.0,
        "max_masked_fraction_of_canvas": round(max(masked_fractions), 4)
        if masked_fractions
        else 0.0,
        "all_outside_exact": all_outside_exact,
        "all_protected_exact": all_protected_exact,
        "all_label_exact": all_label_exact,
        "all_fade_exact": all_fade_exact,
        "jpeg_outside_max_abs": jpeg_outside_max,
        "min_dhash_distance": min(dhash_distances) if dhash_distances else None,
        "strict_geometry": options.strict_geometry,
        "layout": {
            "canvas": [IMAGE_W, IMAGE_H],
            "slots": {slot: TILES[slot].as_dict() for slot in SLOTS},
            "mask_union_pixels_before_erosion": int(raw_masks[0]["snow"].sum())
            + int(raw_masks[0]["robin"].sum())
            + int(raw_masks[0]["dracula"].sum())
            + int(raw_masks[0]["disney"].sum()),
            "protected_rects": [[0, 310, 345, 394], [0, 0, 60, 394]],
            "left_fade_u": 350.0,
        },
    }
    document = {
        "schema": SCHEMA,
        "generated_at": selection.get("generated_at"),
        "today": selection.get("today"),
        "summary": summary,
        "covers": coverage,
    }
    write_json(check_root / "coverage.json", document)

    csv_path = check_root / "coverage.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(csv_rows[0].keys()) if csv_rows else ["folder_id"])
        writer.writeheader()
        writer.writerows(csv_rows)

    print(json.dumps(summary, indent=2))
    return document
