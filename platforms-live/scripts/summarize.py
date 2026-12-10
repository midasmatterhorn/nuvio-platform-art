#!/usr/bin/env python3
"""Write the compact machine-readable summary and the per-cover CSV."""
from __future__ import annotations

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def main() -> int:
    geometry = C.load_geometry()
    targets = {t["slug"]: t for t in C.load_targets()["targets"]}
    selection = {t["slug"]: t for t in C.read_json(C.CHECKS / "selection.json")["targets"]}
    build = C.read_json(C.CHECKS / "build.json")
    verify = C.read_json(C.CHECKS / "verify.json")
    masks = C.read_json(C.CHECKS / "masks.json")["masks"]
    calibration = C.read_json(C.CHECKS / "calibration.json")

    rows = []
    for slug, target in targets.items():
        rec = build["covers"][slug]
        sel = selection[slug]
        preserved = []
        for slot in geometry["slots"]:
            if slot in rec["applied_slots"]:
                continue
            preserved.append({"slot": slot, "reasons": rec["slots"][slot]["reasons"]})
        rows.append(
            {
                "slug": slug,
                "label": target["label"],
                "folder_id": target["folder_id"],
                "family": target["family"],
                "selection": sel["status"],
                "applied_slots": rec["applied_slots"],
                "preserved": preserved,
                "mask_pixels": rec["mask_pixels"],
                "changed_pixels": rec["changed_pixels"],
                "outside_changed": rec["outside_mask_changed_pixels"],
                "protected_changed": rec["protected_changed_pixels"],
                "fade_changed": rec["fade_changed_pixels"],
                "logo_guard_changed": rec["logo_guard_changed_pixels"],
                "outside_sha256_equal": rec["outside_sha256_equal"],
                "jpeg_max_outside_drift": rec["jpeg_outside_drift"]["max_abs"],
                "png_sha256": rec["png_sha256"],
                "posters": [
                    {
                        "rank": p["rank"],
                        "title": p["title"],
                        "media_type": p["media_type"],
                        "date": p["date"],
                        "tmdb_id": p["tmdb_id"],
                        "iso_639_1": p["iso_639_1"],
                        "url": p["url"],
                        "sha256": p["proof"]["sha256"],
                    }
                    for p in sel["posters"]
                ],
            }
        )

    summary = {
        "schema": "nuvio-remaining-platform-refresh/v1",
        "today": C.read_json(C.CHECKS / "selection.json")["today"],
        "selection_generated_at": C.read_json(C.CHECKS / "selection.json")["generated_at"],
        "verdict": verify["summary"]["result"],
        "covers": len(rows),
        "slots_total": build["summary"]["slots_total"],
        "slots_applied": build["summary"]["slots_applied"],
        "slots_preserved": build["summary"]["slots_preserved"],
        "covers_all_four": build["summary"]["covers_with_all_four"],
        "all_outside_exact": build["summary"]["all_outside_exact"],
        "all_protected_exact": build["summary"]["all_protected_exact"],
        "all_fade_exact": build["summary"]["all_fade_exact"],
        "all_logo_guards_exact": build["summary"]["all_logo_guards_exact"],
        "calibration_reproducible": verify["summary"]["calibration_reproducible"],
        "slot_status_counts": verify["summary"]["slot_status_counts"],
        "new_release_masks_match_proof": all(
            masks[f"new-releases.{slot}"]["matches_proof_byte_for_byte"]
            for slot in geometry["slots"]
        ),
        "platform_template": calibration["template"],
        "targets": rows,
    }
    C.write_json(C.CHECKS / "summary.json", summary)
    C.write_json(C.ROOT / "evidence" / "SUMMARY.json", summary)

    with (C.CHECKS / "coverage.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["slug", "label", "folder_id", "family", "applied_slots", "preserved_slots",
             "mask_pixels", "changed_pixels", "outside_changed", "logo_guard_changed",
             "outside_sha256_equal", "png_sha256"]
        )
        for row in rows:
            writer.writerow(
                [row["slug"], row["label"], row["folder_id"], row["family"],
                 "+".join(row["applied_slots"]),
                 "+".join(p["slot"] for p in row["preserved"]),
                 row["mask_pixels"], row["changed_pixels"], row["outside_changed"],
                 row["logo_guard_changed"], row["outside_sha256_equal"], row["png_sha256"]]
            )
    print(f"wrote checks/summary.json, checks/coverage.csv, evidence/SUMMARY.json")
    print(f"verdict={summary['verdict']} applied={summary['slots_applied']}/{summary['slots_total']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
