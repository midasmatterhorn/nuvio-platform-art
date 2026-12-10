#!/usr/bin/env python3
"""Composite the selected posters through the derived masks.

Guarantees for every output:
  * pixels outside the *applied* mask union are byte-identical to the original
    cover in the canonical PNG;
  * the folder label / orange dot and the left fade are never painted;
  * the platform logo guard is never painted; a slot whose mask touches the
    logo guard is preserved untouched;
  * a slot is applied only when its measured geometry is proved, a poster was
    selected, and the mask is clear of the protected, fade and guard areas;
  * `keep_existing` covers are emitted unchanged (JPEG bytes copied exactly).
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def load_poster(record: dict) -> np.ndarray:
    path = C.ROOT / record["poster_path"]
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit(f"cannot read poster {path}")
    return img


def compose_cover(target: dict, record: dict, geometry: dict, masks_report: dict,
                  a: C.Affine, protected: np.ndarray, fade: np.ndarray,
                  poster_loader=load_poster) -> tuple[np.ndarray, dict]:
    src = C.load_cover(target["slug"])
    rect = C.rectify(src, a)
    gray = cv2.cvtColor(rect, cv2.COLOR_BGR2GRAY).astype(np.float32)
    measured = C.measure_slots(gray, geometry)
    picked = {p["rank"]: p for p in record["posters"]}
    guards = C.guard_mask(target.get("logo_guards", []))

    # First decide which slots can be painted, independent of poster rank.
    plan = {}
    for slot in geometry["slots"]:
        template = tuple(masks_report[f"{target['family']}.{slot}"]["rect"])
        status, info = C.slot_status(
            measured[slot], template, float(geometry["calibration"]["apply_tolerance_px"])
        )
        mask_base = cv2.imread(
            str(C.ROOT / masks_report[f"{target['family']}.{slot}"]["png"]),
            cv2.IMREAD_GRAYSCALE,
        )
        if mask_base is None:
            raise SystemExit(f"cannot read mask for {slot}")
        mask_base = mask_base > 127
        reasons = []
        if status not in C.APPLICABLE:
            reasons.append(f"geometry_{status}")
        if record["status"] != "replace" or not picked:
            reasons.append("no_poster")
        if (mask_base & protected).any():
            reasons.append("touches_protected")
        if (mask_base & fade).any():
            reasons.append("touches_fade")
        if (mask_base & guards).any():
            reasons.append("touches_logo_guard")
        plan[slot] = {
            "template": template,
            "status": status,
            "info": info,
            "mask": mask_base,
            "reasons": reasons,
        }

    # Newest poster to the most prominent refreshed tile. When a slot is
    # preserved, the oldest selected poster is the one left unused.
    prominence = [
        slot for slot in ("robin", "dracula", "disney", "snow")
        if slot in plan and not plan[slot]["reasons"]
    ]
    assignment = {
        slot: picked[index]
        for index, slot in enumerate(prominence, start=1)
        if index in picked
    }

    out = src.copy()
    applied: dict[str, np.ndarray] = {}
    slot_report = {}
    for slot in geometry["slots"]:
        item = plan[slot]
        template = item["template"]
        mask_base = item["mask"]
        status = item["status"]
        reasons = list(item["reasons"])
        poster = assignment.get(slot)
        applied_slot = poster is not None
        report = {
            "status": status,
            **item["info"],
            "edges": measured[slot],
            "applied": applied_slot,
            "reasons": reasons,
            "mask_pixels": int(mask_base.sum()),
            "mask_guard_pixels": int((mask_base & guards).sum()),
        }
        if applied_slot:
            mask = C.erode_mask(mask_base, C.EROSION[status])
            if not mask.any():
                report["applied"] = False
                report["reasons"] = ["empty_after_erosion"]
            else:
                poster_img = poster_loader(poster)
                changed = C.render_slot(out, mask, template, poster_img, a)
                applied[slot] = mask
                report.update(
                    {
                        "painted_pixels": changed,
                        "erosion": C.EROSION[status],
                        "poster": {
                            "rank": poster["rank"],
                            "title": poster["title"],
                            "tmdb_id": poster["tmdb_id"],
                            "media_type": poster["media_type"],
                            "date": poster["date"],
                            "url": poster["url"],
                            "sha256": poster["proof"]["sha256"],
                        },
                    }
                )
        slot_report[slot] = report

    applied_union = np.zeros((C.IMAGE_H, C.IMAGE_W), dtype=bool)
    for mask in applied.values():
        applied_union |= mask
    outside = ~applied_union
    diff = np.any(out != src, axis=2)
    new_rect = C.rectify(out, a)
    novelty = {}
    for slot in applied:
        template = tuple(masks_report[f"{target['family']}.{slot}"]["rect"])
        x0 = max(0, int(min(template[0], template[2])) + 4)
        y0 = max(0, int(min(template[1], template[3])) + 4)
        x1 = min(a.width, int(max(template[0], template[2])) - 4)
        y1 = min(a.height, int(max(template[1], template[3])) - 4)
        old_crop = rect[y0:y1, x0:x1]
        new_crop = new_rect[y0:y1, x0:x1]
        if old_crop.size and new_crop.size:
            novelty[slot] = {"dhash_distance": C.hamming(C.dhash(old_crop), C.dhash(new_crop))}

    report = {
        "folder_id": target["folder_id"],
        "folder": target["label"],
        "family": target["family"],
        "selection_status": record["status"],
        "slots": slot_report,
        "applied_slots": sorted(applied),
        "preserved_slots": sorted(set(geometry["slots"]) - set(applied)),
        "mask_pixels": int(applied_union.sum()),
        "changed_pixels": int(diff.sum()),
        "outside_mask_changed_pixels": int((diff & outside).sum()),
        "protected_changed_pixels": int((diff & protected).sum()),
        "fade_changed_pixels": int((diff & fade).sum()),
        "logo_guard_changed_pixels": int((diff & guards).sum()),
        "outside_sha256_equal": C.sha256_bytes(out[outside]) == C.sha256_bytes(src[outside]),
        "novelty": novelty,
        "guard_rects": target.get("logo_guards", []),
        "guard_pixels": int(guards.sum()),
        "source_sha256": C.sha256_bytes(src),
        "output_sha256": C.sha256_bytes(out),
    }
    return out, report


def main() -> int:
    geometry = C.load_geometry()
    targets = C.load_targets()["targets"]
    selection = C.read_json(C.CHECKS / "selection.json")
    masks_report = C.read_json(C.CHECKS / "masks.json")["masks"]
    a = C.affine(geometry["rotation_deg"])
    protected = C.protected_mask(geometry)
    fade = C.left_fade_mask(geometry, a)
    selected = {t["slug"]: t for t in selection["targets"]}

    png_dir = C.OUT / "png"
    jpg_dir = C.OUT / "jpg"
    png_dir.mkdir(parents=True, exist_ok=True)
    jpg_dir.mkdir(parents=True, exist_ok=True)

    covers_report = {}
    total_applied = 0
    total_slots = 0
    for target in targets:
        slug = target["slug"]
        out, report = compose_cover(
            target, selected[slug], geometry, masks_report, a, protected, fade
        )
        png_path = png_dir / f"{slug}.png"
        jpg_path = jpg_dir / f"{slug}.jpg"
        if not cv2.imwrite(str(png_path), out):
            raise SystemExit(f"cannot write {png_path}")
        preserved = not report["applied_slots"]
        if preserved:
            shutil.copyfile(C.SOURCE / "covers" / f"{slug}.jpg", jpg_path)
        else:
            cv2.imwrite(
                str(jpg_path),
                out,
                [
                    cv2.IMWRITE_JPEG_QUALITY,
                    98,
                    cv2.IMWRITE_JPEG_SAMPLING_FACTOR,
                    cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444,
                ],
            )
        jpg_back = cv2.imread(str(jpg_path), cv2.IMREAD_COLOR)
        outside = np.ones((C.IMAGE_H, C.IMAGE_W), dtype=bool)
        for slot in report["applied_slots"]:
            mask = C.erode_mask(
                cv2.imread(
                    str(C.ROOT / masks_report[f"{target['family']}.{slot}"]["png"]),
                    cv2.IMREAD_GRAYSCALE,
                ) > 127,
                C.EROSION[report["slots"][slot]["status"]],
            )
            outside &= ~mask
        jpg_delta = np.abs(jpg_back.astype(np.int16) - out.astype(np.int16))
        report["jpeg_outside_drift"] = {
            "max_abs": int(jpg_delta[outside].max()) if outside.any() else 0,
            "mean_abs": round(float(jpg_delta[outside].mean()), 4) if outside.any() else 0.0,
        }
        report["jpeg_preserved_bytes"] = preserved
        report["png"] = str(png_path.relative_to(C.ROOT))
        report["png_sha256"] = C.sha256_file(png_path)
        report["jpg"] = str(jpg_path.relative_to(C.ROOT))
        report["jpg_sha256"] = C.sha256_file(jpg_path)

        covers_report[slug] = report
        total_applied += len(report["applied_slots"])
        total_slots += len(geometry["slots"])
        print(
            f"{slug:14s} applied={len(report['applied_slots'])}/{len(geometry['slots'])} "
            f"outside_diff={report['outside_mask_changed_pixels']} "
            f"protected={report['protected_changed_pixels']} "
            f"guard={report['logo_guard_changed_pixels']} "
            f"jpeg_max={report['jpeg_outside_drift']['max_abs']}"
        )

    summary = {
        "covers": len(covers_report),
        "slots_total": total_slots,
        "slots_applied": total_applied,
        "slots_preserved": total_slots - total_applied,
        "covers_with_all_four": sum(
            1 for r in covers_report.values() if len(r["applied_slots"]) == 4
        ),
        "all_outside_exact": all(r["outside_mask_changed_pixels"] == 0 for r in covers_report.values()),
        "all_protected_exact": all(r["protected_changed_pixels"] == 0 for r in covers_report.values()),
        "all_fade_exact": all(r["fade_changed_pixels"] == 0 for r in covers_report.values()),
        "all_logo_guards_exact": all(r["logo_guard_changed_pixels"] == 0 for r in covers_report.values()),
    }
    C.write_json(C.CHECKS / "build.json", {"summary": summary, "covers": covers_report})
    print("\n" + str(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
