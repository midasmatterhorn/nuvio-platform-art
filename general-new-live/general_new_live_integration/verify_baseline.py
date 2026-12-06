"""Independent verifier for the live integration output.

It does not trust the compositor's counters.  It re-measures every cover,
reconstructs which slots are allowed to be painted, and re-proves the layout
contract directly from the source cover, the output PNG and the downloaded
poster files.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Mapping

import cv2
import numpy as np
from PIL import Image

from . import paths
from .compose import ComposeError, read_json, write_json
from .geometry import (
    APPLY_STATUSES,
    IMAGE_H,
    IMAGE_W,
    SLOTS,
    TILES,
    label_mask,
    left_fade_mask,
    load_masks,
    mask_guard,
    measure_slots,
    protected_mask,
    rectify,
    sha256_bytes,
    sha256_file,
    slot_status,
    union_mask,
    validate_geometry,
)
from .selection import selector_provenance

SCHEMA = "nuvio-general-new-live-integration/verify-v1"


def _load_bgr(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"cannot decode {path.name}")
    return image


def verify(
    selection_path: str | Path | None = None,
    coverage_path: str | Path | None = None,
    *,
    output_root: str | Path | None = None,
    checks_root: str | Path | None = None,
) -> dict[str, Any]:
    selection = read_json(selection_path or (paths.CHECKS / "selection.json"))
    coverage_document = read_json(coverage_path or (paths.CHECKS / "coverage.json"))
    covers = {row["folder_id"]: row for row in read_json(paths.COVERS_CONFIG)}
    recorded_covers = coverage_document.get("covers") or {}
    out_root = Path(output_root or paths.OUT)
    check_root = Path(checks_root or paths.CHECKS)

    geometry = validate_geometry()
    errors: list[str] = list(geometry.get("errors") or [])
    warnings: list[str] = []

    masks = {erode: load_masks(erode=erode) for erode in (0, 1, 2)}
    protected = protected_mask()
    label = label_mask()
    fade = left_fade_mask()

    status_counts: Counter[str] = Counter()
    applied_total = 0
    per_cover: dict[str, dict[str, Any]] = {}

    for folder in selection.get("folders") or []:
        fid = folder["folder_id"]
        record = covers.get(fid)
        if record is None:
            errors.append(f"{fid}: no source cover record")
            continue
        coverage = recorded_covers.get(fid)
        if coverage is None:
            errors.append(f"{fid}: no coverage record")
            continue
        source_path = paths.COVERS / f"{fid}.jpg"
        png_path = out_root / "png" / f"{fid}.png"
        jpg_path = out_root / "jpg" / f"{fid}.jpg"
        if not source_path.is_file():
            errors.append(f"{fid}: missing source cover")
            continue
        if not png_path.is_file():
            errors.append(f"{fid}: missing output PNG")
            continue
        if not jpg_path.is_file():
            errors.append(f"{fid}: missing output JPEG")
        source_sha = sha256_file(source_path)
        if source_sha != record["cover_sha256"]:
            errors.append(f"{fid}: source cover SHA-256 changed")
        source = _load_bgr(source_path)
        output = _load_bgr(png_path)
        if source.shape != (IMAGE_H, IMAGE_W, 3):
            errors.append(f"{fid}: source shape is not 700x394")
            continue
        if output.shape != (IMAGE_H, IMAGE_W, 3):
            errors.append(f"{fid}: output shape is not 700x394")
            continue

        rectified = rectify(source)
        gray = cv2.cvtColor(rectified, cv2.COLOR_BGR2GRAY).astype(np.float32)
        measured = measure_slots(gray)
        picked = {poster["slot"]: poster for poster in folder.get("posters") or []}
        action = folder.get("action") or "keep_existing"
        selector_status = folder.get("selector_status")

        # This is the guard that makes it impossible to mistake the old
        # curated/popularity selection (or an arbitrary poster manifest) for a
        # valid live selection.
        if selector_status not in ("replace", "keep_existing"):
            errors.append(f"{fid}: missing/invalid selector_status")
        if action not in ("replace", "keep_existing"):
            errors.append(f"{fid}: invalid action {action!r}")
        if selector_status == "keep_existing" and action == "replace":
            errors.append(f"{fid}: selector keep_existing was turned into a replace")
        if action == "replace" and selector_status != "replace":
            errors.append(f"{fid}: replace without a selector replace decision")
        posters = folder.get("posters") or []
        if action == "replace":
            if len(posters) != 4:
                errors.append(f"{fid}: replace needs exactly four posters")
            if [poster.get("rank") for poster in posters] != [1, 2, 3, 4]:
                errors.append(f"{fid}: poster ranks are not 1..4")
            if [poster.get("slot") for poster in posters] != list(SLOTS):
                errors.append(f"{fid}: poster slots are not the proved slot order")
            try:
                today_date = date.fromisoformat(str(selection.get("today")))
            except ValueError:
                today_date = None
                errors.append("invalid selection today")
            for poster in posters:
                if poster.get("iso_639_1") != "en":
                    errors.append(f"{fid}/{poster.get('slot')}: poster is not English-tagged")
                url = poster.get("url")
                if not isinstance(url, str) or not url.startswith(
                    "https://image.tmdb.org/t/p/"
                ):
                    errors.append(f"{fid}/{poster.get('slot')}: poster is not a TMDB URL")
                if today_date is not None:
                    try:
                        released = date.fromisoformat(str(poster.get("release_date")))
                    except ValueError:
                        released = None
                        errors.append(f"{fid}/{poster.get('slot')}: invalid release_date")
                    if released and released > today_date:
                        errors.append(f"{fid}/{poster.get('slot')}: future release")
        elif posters:
            errors.append(f"{fid}: keep_existing must not carry posters")

        reconstructed: dict[str, np.ndarray] = {}
        slot_info: dict[str, dict[str, Any]] = {}
        for slot in SLOTS:
            status, info = slot_status(measured[slot])
            status_counts[status] += 1
            allowed = action == "replace" and status in APPLY_STATUSES and slot in picked
            if allowed:
                guard_ok, _ = mask_guard(slot, status)
                allowed = guard_ok
            if allowed:
                erode = 1 if status == "proved" else 2
                reconstructed[slot] = masks[erode][slot]
            slot_info[slot] = {
                "status": status,
                **info,
                "independently_applied": bool(allowed),
            }
            recorded = (coverage.get("slots") or {}).get(slot)
            if not isinstance(recorded, dict):
                errors.append(f"{fid}/{slot}: missing slot record")
                continue
            if recorded.get("status") != status:
                errors.append(f"{fid}/{slot}: recorded status {recorded.get('status')} != {status}")
            if bool(recorded.get("applied")) != allowed:
                errors.append(f"{fid}/{slot}: applied flag disagrees with independent check")
            if allowed:
                # Geometry must remain inside the proved envelope.
                reliable = [row for row in measured[slot] if not row["weak"]]
                deltas = [abs(row["delta"]) for row in reliable]
                worst = max(deltas) if deltas else 999.0
                if len(reliable) < 2:
                    errors.append(f"{fid}/{slot}: fewer than two reliable edges")
                if worst > 5.0:
                    errors.append(f"{fid}/{slot}: reliable edge delta {worst:.2f} > 5 px")
                if status == "proved" and worst > 2.0:
                    errors.append(f"{fid}/{slot}: proved slot edge delta {worst:.2f} > 2 px")
                if status in ("proved_weak", "internal_edge_outlier") and worst > 5.0:
                    errors.append(f"{fid}/{slot}: weak/outlier edge delta {worst:.2f} > 5 px")
                poster_path = paths.PROJECT_ROOT / picked[slot]["file"]
                if not poster_path.is_file():
                    errors.append(f"{fid}/{slot}: poster file missing")
                else:
                    if sha256_file(poster_path) != picked[slot]["sha256"]:
                        errors.append(f"{fid}/{slot}: poster SHA-256 changed")
                    try:
                        with Image.open(poster_path) as image:
                            width, height = image.size
                    except Exception as exc:
                        errors.append(f"{fid}/{slot}: poster cannot be decoded ({exc})")
                    else:
                        if width < 400 or height < 600:
                            errors.append(f"{fid}/{slot}: poster too small {width}x{height}")
                        aspect = width / height if height else 0.0
                        if not 0.55 <= aspect <= 0.80:
                            errors.append(f"{fid}/{slot}: poster aspect {aspect:.4f}")

        union = (
            union_mask(reconstructed)
            if reconstructed
            else np.zeros((IMAGE_H, IMAGE_W), dtype=bool)
        )
        outside = ~union
        diff = np.any(output != source, axis=2)
        changed = int(diff.sum())
        outside_diff = int((diff & outside).sum())
        protected_diff = int((diff & protected).sum())
        label_diff = int((diff & label).sum())
        fade_diff = int((diff & fade).sum())
        inside_union = not bool((diff & ~union).any())
        if outside_diff:
            errors.append(f"{fid}: {outside_diff} changed pixels outside the applied masks")
        if protected_diff:
            errors.append(f"{fid}: {protected_diff} changed pixels in the protected area")
        if label_diff:
            errors.append(f"{fid}: {label_diff} changed pixels in the label/dot area")
        if fade_diff:
            errors.append(f"{fid}: {fade_diff} changed pixels in the left fade")
        if not inside_union:
            errors.append(f"{fid}: changed pixels exist outside the applied union")
        if sha256_bytes(output[outside]) != sha256_bytes(source[outside]):
            errors.append(f"{fid}: outside-mask SHA-256 mismatch")

        recorded_applied = sorted(coverage.get("applied_slots") or [])
        if recorded_applied != sorted(reconstructed):
            errors.append(f"{fid}: applied slot list disagrees with independent check")
        recorded_preserved = sorted(coverage.get("preserved_slots") or [])
        if recorded_preserved != sorted(set(SLOTS) - set(reconstructed)):
            errors.append(f"{fid}: preserved slot list disagrees with independent check")
        if bool(coverage.get("outside_sha256_equal")) != (
            sha256_bytes(output[outside]) == sha256_bytes(source[outside])
        ):
            errors.append(f"{fid}: recorded outside SHA flag is wrong")
        if int(coverage.get("changed_pixels", -1)) != changed:
            errors.append(f"{fid}: recorded changed pixel count is wrong")
        if int(coverage.get("protected_changed_pixels", -1)) != protected_diff:
            errors.append(f"{fid}: recorded protected pixel count is wrong")
        if int(coverage.get("label_changed_pixels", -1)) != label_diff:
            errors.append(f"{fid}: recorded label pixel count is wrong")
        if int(coverage.get("fade_changed_pixels", -1)) != fade_diff:
            errors.append(f"{fid}: recorded fade pixel count is wrong")

        if action != "replace" or not reconstructed:
            if changed:
                errors.append(f"{fid}: kept cover changed {changed} pixels")
            if sha256_file(jpg_path) != source_sha:
                errors.append(f"{fid}: kept cover JPEG is not the original bytes")
        elif changed == 0:
            warnings.append(f"{fid}: replace action produced no changed pixels")

        if sha256_file(png_path) != coverage.get("png_sha256"):
            errors.append(f"{fid}: PNG SHA-256 record mismatch")
        if jpg_path.is_file() and sha256_file(jpg_path) != coverage.get("jpg_sha256"):
            errors.append(f"{fid}: JPEG SHA-256 record mismatch")

        applied_total += len(reconstructed)
        per_cover[fid] = {
            "folder": record["folder"],
            "collection": record["collection"],
            "action": action,
            "slots": slot_info,
            "applied_slots": sorted(reconstructed),
            "changed_pixels": changed,
            "outside_changed": outside_diff,
            "protected_changed": protected_diff,
            "label_changed": label_diff,
            "fade_changed": fade_diff,
            "png_sha256": sha256_file(png_path),
            "jpg_sha256": sha256_file(jpg_path) if jpg_path.is_file() else None,
            "source_sha256": source_sha,
        }
        print(
            f"{fid:24s} action={action:13s} applied={len(reconstructed)} "
            f"outside={outside_diff} label={label_diff} protected={protected_diff}"
        )

    # Output counts and contract-level checks.
    expected = len(selection.get("folders") or [])
    if len(per_cover) != expected:
        errors.append(f"verified {len(per_cover)} covers, expected {expected}")
    if expected == 83:
        if selection.get("summary", {}).get("folders") != 83:
            errors.append("selection summary does not declare 83 folders")
        if not selection.get("selector", {}).get("summary"):
            errors.append("selector summary missing")
    summary = coverage_document.get("summary") or {}
    if int(summary.get("covers", -1)) != expected:
        errors.append("coverage summary cover count is wrong")
    if int(summary.get("slots_applied", -1)) != applied_total:
        errors.append("coverage summary applied-slot count is wrong")
    if int(summary.get("slots_total", -1)) != expected * len(SLOTS):
        errors.append("coverage summary total-slot count is wrong")
    if int(summary.get("slots_preserved", -1)) != expected * len(SLOTS) - applied_total:
        errors.append("coverage summary preserved-slot count is wrong")
    if int(summary.get("posters_applied", -1)) != applied_total:
        errors.append("coverage summary applied-poster count is wrong")
    if summary.get("all_outside_exact") is not True:
        errors.append("coverage summary does not declare outside-exact")
    if summary.get("all_protected_exact") is not True:
        errors.append("coverage summary does not declare protected-exact")
    if summary.get("all_label_exact") is not True:
        errors.append("coverage summary does not declare label-exact")
    if summary.get("all_fade_exact") is not True:
        errors.append("coverage summary does not declare fade-exact")

    # The finished selector must remain a byte-identical vendored copy.
    provenance = selector_provenance()
    if provenance["result"] != "PASS":
        errors.append("vendored selector provenance check failed")

    # No credential or local absolute path may appear in the public checks.
    public_text = json.dumps(
        {
            "selection": selection,
            "coverage": coverage_document,
        },
        ensure_ascii=False,
    )
    for marker in ("api_key=", "Bearer ", "Authorization:", "/Users/", "/Volumes/", "file://"):
        if marker in public_text:
            errors.append(f"public checks contain forbidden marker: {marker}")

    result = {
        "schema": SCHEMA,
        "today": selection.get("today"),
        "geometry": {
            "result": geometry["result"],
            "mask_pixels": geometry["mask_pixels"],
            "mask_union_pixels": geometry["mask_union_pixels"],
            "mask_union_fraction_of_canvas": geometry["mask_union_fraction_of_canvas"],
        },
        "selector_provenance": provenance,
        "summary": {
            "covers_verified": len(per_cover),
            "slots_applied": applied_total,
            "slot_status_counts": dict(status_counts),
            "all_outside_exact": all(
                record["outside_changed"] == 0 for record in per_cover.values()
            ),
            "all_protected_exact": all(
                record["protected_changed"] == 0 for record in per_cover.values()
            ),
            "all_label_exact": all(record["label_changed"] == 0 for record in per_cover.values()),
            "all_fade_exact": all(record["fade_changed"] == 0 for record in per_cover.values()),
            "errors": errors,
            "warnings": warnings,
            "result": "PASS" if not errors else "FAIL",
        },
        "covers": per_cover,
    }
    write_json(check_root / "verify.json", result)
    print("\n" + json.dumps(result["summary"], indent=2))
    if errors:
        print("ERRORS:")
        for error in errors:
            print(" -", error)
    return result
