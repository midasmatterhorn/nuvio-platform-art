#!/usr/bin/env python3
"""Independent verifier for the remaining platform refresh.

Rebuilds the expected applied set from the originals (measure -> status ->
guards) and checks the pixel contract without trusting build.py counters.
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

S_EXPECTED_SORT = {"movie": "primary_release_date.desc", "tv": "first_air_date.desc"}
S_DATE_FIELD = {"movie": "primary_release_date", "tv": "first_air_date"}


def main() -> int:
    geometry = C.load_geometry()
    targets = C.load_targets()["targets"]
    selection_manifest = C.read_json(C.CHECKS / "selection.json")
    selection = {t["slug"]: t for t in selection_manifest["targets"]}
    today = selection_manifest["today"]
    masks_report = C.read_json(C.CHECKS / "masks.json")["masks"]
    calibration = C.read_json(C.CHECKS / "calibration.json")
    build_report = C.read_json(C.CHECKS / "build.json")["covers"]
    a = C.affine(geometry["rotation_deg"])
    protected = C.protected_mask(geometry)
    fade = C.left_fade_mask(geometry, a)

    errors: list[str] = []
    warnings: list[str] = []
    per_cover = {}
    applied_total = 0
    status_counts = {"proved": 0, "proved_weak": 0, "internal_edge_outlier": 0, "unproved": 0}

    # Calibration must be reproducible.
    platform_targets = [t for t in targets if t["family"] == "platform"]
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import derive_masks

    template, _ = derive_masks.calibrate(platform_targets, geometry, a)
    # The template stored in calibration.json is the pinned one the committed
    # masks were rasterised from. A live recalibration is float-sensitive and
    # may drift in the last 0.001 px between platforms, so require agreement
    # within 0.01 px instead of bit equality.
    drift = max(
        abs(float(got) - float(expected))
        for slot in geometry["slots"]
        for got, expected in zip(template[slot], calibration["template"][slot])
    )
    if drift > 0.01:
        errors.append(f"calibration template drifted {drift:.4f} px")
        for slot, rect in template.items():
            if any(
                abs(float(got) - float(expected)) > 0.01
                for got, expected in zip(rect, calibration["template"][slot])
            ):
                errors.append(f"platform.{slot} template mismatch")

    expected_png = set()
    expected_jpg = set()
    for target in targets:
        slug = target["slug"]
        expected_png.add(f"{slug}.png")
        expected_jpg.add(f"{slug}.jpg")
        src = C.load_cover(slug)
        rect = C.rectify(src, a)
        gray = cv2.cvtColor(rect, cv2.COLOR_BGR2GRAY).astype(np.float32)
        measured = C.measure_slots(gray, geometry)
        guards = C.guard_mask(target.get("logo_guards", []))
        record = selection[slug]
        posters = {p["rank"]: p for p in record["posters"]}

        # Selection contract: exact sources, today clamp, English-only, 4/4.
        if record["status"] == "replace" and len(record["posters"]) != 4:
            errors.append(f"{slug}: replace status without four posters")
        if len(record["sources"]) != 2:
            errors.append(f"{slug}: expected two new-release sources")
        for source in record["sources"]:
            media = source["media_type"]
            if source["title"] != target["source_titles"][media]:
                errors.append(f"{slug}: unexpected source title {source['title']!r}")
            if source["params"].get("sort_by") != S_EXPECTED_SORT[media]:
                errors.append(f"{slug}: source sort is not newest-first")
            if source["params"].get(f"{S_DATE_FIELD[media]}.lte") != today:
                errors.append(f"{slug}: source date bound is not today")
        for poster in record["posters"]:
            if poster.get("iso_639_1") != "en":
                errors.append(f"{slug}: non-English poster in selection")
            if poster.get("date", "9999-99-99") > today:
                errors.append(f"{slug}: future-dated poster in selection")
            if not str(poster.get("url", "")).startswith("https://image.tmdb.org/t/p/w500/"):
                errors.append(f"{slug}: unexpected poster URL")

        png_path = C.OUT / "png" / f"{slug}.png"
        jpg_path = C.OUT / "jpg" / f"{slug}.jpg"
        if not png_path.is_file():
            errors.append(f"{slug}: missing PNG")
            continue
        if not jpg_path.is_file():
            errors.append(f"{slug}: missing JPEG")
            continue
        out = cv2.imread(str(png_path), cv2.IMREAD_COLOR)
        if out is None or out.shape != (C.IMAGE_H, C.IMAGE_W, 3):
            errors.append(f"{slug}: bad PNG shape")
            continue

        # Recompute the slot plan and the prominence assignment independently.
        plan = {}
        for slot in geometry["slots"]:
            tpl = tuple(masks_report[f"{target['family']}.{slot}"]["rect"])
            status, info = C.slot_status(
                measured[slot], tpl, float(geometry["calibration"]["apply_tolerance_px"])
            )
            status_counts[status] += 1
            base = (cv2.imread(
                str(C.ROOT / masks_report[f"{target['family']}.{slot}"]["png"]),
                cv2.IMREAD_GRAYSCALE,
            ) > 127)
            reasons = []
            if status not in C.APPLICABLE:
                reasons.append(f"geometry_{status}")
            if record["status"] != "replace" or not posters:
                reasons.append("no_poster")
            if (base & protected).any():
                reasons.append("touches_protected")
            if (base & fade).any():
                reasons.append("touches_fade")
            if (base & guards).any():
                reasons.append("touches_logo_guard")
            plan[slot] = {"tpl": tpl, "status": status, "info": info, "base": base, "reasons": reasons}
        prominence = [
            slot for slot in ("robin", "dracula", "disney", "snow")
            if slot in plan and not plan[slot]["reasons"]
        ]
        assignment = {
            slot: posters[index]
            for index, slot in enumerate(prominence, start=1)
            if index in posters
        }

        applied = {}
        slots = {}
        for slot in geometry["slots"]:
            item = plan[slot]
            poster = assignment.get(slot)
            use = poster is not None
            slots[slot] = {
                "status": item["status"],
                **item["info"],
                "applied": use,
                "reasons": list(item["reasons"]),
            }
            if use:
                built = build_report.get(slug, {}).get("slots", {}).get(slot, {})
                if built.get("poster", {}).get("rank") != poster["rank"]:
                    errors.append(f"{slug}/{slot}: build poster rank differs from verifier")
            if not use:
                continue
            # Poster provenance and validity.
            poster_path = C.ROOT / poster["poster_path"]
            if not poster_path.is_file():
                errors.append(f"{slug}/{slot}: missing poster file")
                continue
            if C.sha256_file(poster_path) != poster["proof"]["sha256"]:
                errors.append(f"{slug}/{slot}: poster SHA mismatch")
            img = cv2.imread(str(poster_path), cv2.IMREAD_COLOR)
            if img is None:
                errors.append(f"{slug}/{slot}: unreadable poster")
                continue
            h, w = img.shape[:2]
            if w < 500 or h < 700:
                errors.append(f"{slug}/{slot}: poster too small {w}x{h}")
            if not 0.55 <= w / h <= 0.80:
                errors.append(f"{slug}/{slot}: poster aspect off {w}x{h}")
            mask = C.erode_mask(item["base"], C.EROSION[item["status"]])
            applied[slot] = mask
            slots[slot]["erosion"] = C.EROSION[item["status"]]
            # Novelty.
            tpl = item["tpl"]
            x0 = max(0, int(min(tpl[0], tpl[2])) + 4)
            y0 = max(0, int(min(tpl[1], tpl[3])) + 4)
            x1 = min(a.width, int(max(tpl[0], tpl[2])) - 4)
            y1 = min(a.height, int(max(tpl[1], tpl[3])) - 4)
            old_crop = rect[y0:y1, x0:x1]
            new_crop = C.rectify(out, a)[y0:y1, x0:x1]
            if old_crop.size and new_crop.size:
                slots[slot]["dhash_distance"] = C.hamming(C.dhash(old_crop), C.dhash(new_crop))

        applied_total += len(applied)
        union = np.zeros((C.IMAGE_H, C.IMAGE_W), dtype=bool)
        for mask in applied.values():
            union |= mask
        outside = ~union
        diff = np.any(out != src, axis=2)
        outside_diff = int((diff & outside).sum())
        protected_diff = int((diff & protected).sum())
        fade_diff = int((diff & fade).sum())
        guard_diff = int((diff & guards).sum())
        if outside_diff:
            errors.append(f"{slug}: {outside_diff} changed pixels outside applied masks")
        if protected_diff:
            errors.append(f"{slug}: {protected_diff} changed pixels in protected area")
        if fade_diff:
            errors.append(f"{slug}: {fade_diff} changed pixels in left fade")
        if guard_diff:
            errors.append(f"{slug}: {guard_diff} changed pixels in logo guard")
        if C.sha256_bytes(out[outside]) != C.sha256_bytes(src[outside]):
            errors.append(f"{slug}: outside SHA mismatch")

        # Preserved slots must be pixel-identical in rectified space.
        new_rect = C.rectify(out, a)
        for slot in geometry["slots"]:
            if slot in applied:
                continue
            tpl = masks_report[f"{target['family']}.{slot}"]["rect"]
            x0 = max(0, int(min(tpl[0], tpl[2])) + 2)
            y0 = max(0, int(min(tpl[1], tpl[3])) + 2)
            x1 = min(a.width, int(max(tpl[0], tpl[2])) - 2)
            y1 = min(a.height, int(max(tpl[1], tpl[3])) - 2)
            if not np.array_equal(rect[y0:y1, x0:x1], new_rect[y0:y1, x0:x1]):
                errors.append(f"{slug}/{slot}: preserved slot changed")

        # JPEG contract.
        jpg = cv2.imread(str(jpg_path), cv2.IMREAD_COLOR)
        if jpg is None or jpg.shape != (C.IMAGE_H, C.IMAGE_W, 3):
            errors.append(f"{slug}: bad JPEG")
            jpeg_max = None
        elif not applied:
            if jpg_path.read_bytes() != (C.SOURCE / "covers" / f"{slug}.jpg").read_bytes():
                errors.append(f"{slug}: keep_existing JPEG bytes changed")
            jpeg_max = 0
        else:
            delta = np.abs(jpg.astype(np.int16) - out.astype(np.int16))
            jpeg_max = int(delta[outside].max()) if outside.any() else 0
            if jpeg_max > 48:
                warnings.append(f"{slug}: JPEG outside drift {jpeg_max}")

        per_cover[slug] = {
            "folder": target["label"],
            "selection_status": record["status"],
            "slots": slots,
            "applied_slots": sorted(applied),
            "outside_mask_changed": outside_diff,
            "protected_changed": protected_diff,
            "fade_changed": fade_diff,
            "logo_guard_changed": guard_diff,
            "jpeg_outside_max": jpeg_max,
            "png_sha256": C.sha256_file(png_path),
            "jpg_sha256": C.sha256_file(jpg_path),
        }
        print(
            f"{slug:14s} applied={len(applied)} outside={outside_diff} "
            f"protected={protected_diff} fade={fade_diff} guard={guard_diff}"
        )

    # New-releases masks must equal the committed proof masks.
    for slot in geometry["slots"]:
        entry = masks_report[f"new-releases.{slot}"]
        if not entry.get("matches_proof_byte_for_byte"):
            errors.append(f"new-releases.{slot}: proof mismatch")
        generated = C.sha256_file(C.ROOT / entry["png"])
        if generated != entry["sha256"]:
            errors.append(f"new-releases.{slot}: mask file changed")

    # Source integrity.
    snap = C.ROOT / selection_manifest["source_map"]["file"]
    if not snap.is_file():
        errors.append("source-map snapshot missing")
    elif C.sha256_file(snap) != selection_manifest["source_map"]["sha256"]:
        errors.append("source-map snapshot SHA mismatch")
    workspace_map = C.ROOT.parent.parent / "outputs" / "nuvio-live-cover-source-map.json"
    if workspace_map.is_file() and C.sha256_file(workspace_map) != C.sha256_file(snap):
        errors.append("workspace source map differs from the snapshot")
    for target in targets:
        cover = C.SOURCE / "covers" / f"{target['slug']}.jpg"
        if not cover.is_file():
            errors.append(f"{target['slug']}: source cover missing")
    pin = C.read_json(C.SOURCE / "covers.json")
    for entry in pin["covers"]:
        path = C.ROOT / entry["file"]
        if not path.is_file():
            errors.append(f"{entry['slug']}: pinned cover missing")
        elif C.sha256_file(path) != entry["sha256"]:
            errors.append(f"{entry['slug']}: pinned cover SHA mismatch")
        if entry["width"] != C.IMAGE_W or entry["height"] != C.IMAGE_H:
            errors.append(f"{entry['slug']}: cover is not 700x394")

    out_files = sorted(p.name for p in (C.OUT / "png").glob("*"))
    jpg_files = sorted(p.name for p in (C.OUT / "jpg").glob("*"))
    if set(out_files) != expected_png:
        errors.append(f"unexpected PNG set: {sorted(set(out_files) ^ expected_png)}")
    if set(jpg_files) != expected_jpg:
        errors.append(f"unexpected JPEG set: {sorted(set(jpg_files) ^ expected_jpg)}")
    gifs = list((C.OUT).rglob("*.gif"))
    if gifs:
        errors.append(f"GIF output is forbidden: {[str(g) for g in gifs]}")

    summary = {
        "covers": len(per_cover),
        "png_outputs": len(out_files),
        "jpg_outputs": len(jpg_files),
        "slot_status_counts": status_counts,
        "slot_masks_applied": applied_total,
        "calibration_reproducible": drift <= 0.01,
        "calibration_drift_px": round(drift, 4),
        "errors": errors,
        "warnings": warnings,
        "result": "PASS" if not errors else "FAIL",
    }
    C.write_json(C.CHECKS / "verify.json", {"summary": summary, "covers": per_cover})
    print("\n" + str({k: v for k, v in summary.items() if k not in ("errors", "warnings")}))
    if warnings:
        print("WARNINGS:", warnings[:10])
    if errors:
        print("ERRORS:")
        for error in errors:
            print(" -", error)
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS — every cover is byte-exact outside its applied masks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
