#!/usr/bin/env python3
"""Render the human-review evidence: before/after sheets, mask/guard overlays,
diff maps and zoomed logo-boundary crops."""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

EXAMPLES = C.OUT / "examples"
COLORS = {
    "snow": (0, 0, 255),
    "robin": (0, 255, 0),
    "dracula": (255, 96, 0),
    "disney": (0, 255, 255),
}


def label(img, text, origin=(8, 20), scale=0.55, color=(255, 255, 255)):
    cv2.putText(img, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(img, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def main() -> int:
    EXAMPLES.mkdir(parents=True, exist_ok=True)
    geometry = C.load_geometry()
    targets = C.load_targets()["targets"]
    build = C.read_json(C.CHECKS / "build.json")["covers"]
    a = C.affine(geometry["rotation_deg"])

    rows = []
    for target in targets:
        slug = target["slug"]
        src = C.load_cover(slug)
        out = cv2.imread(str(C.OUT / "png" / f"{slug}.png"), cv2.IMREAD_COLOR)
        rec = build[slug]
        guards = C.guard_mask(target.get("logo_guards", []))

        # --- overlay: applied masks green, preserved red, guards yellow ---
        overlay = out.copy()
        for slot in geometry["slots"]:
            base = (cv2.imread(
                str(C.SOURCE / "masks" / f"{target['family']}-{slot}.png"),
                cv2.IMREAD_GRAYSCALE,
            ) > 127)
            if slot in rec["applied_slots"]:
                mask = C.erode_mask(base, C.EROSION[rec["slots"][slot]["status"]])
                contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                cv2.drawContours(overlay, contours, -1, COLORS[slot], 1, cv2.LINE_AA)
                ys, xs = np.where(base)
                label(overlay, slot, (int(xs.min()) + 3, int(ys.min()) + 15), 0.4, COLORS[slot])
            else:
                contours, _ = cv2.findContours(base.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                cv2.drawContours(overlay, contours, -1, (0, 0, 255), 1, cv2.LINE_AA)
                ys, xs = np.where(base)
                label(overlay, slot + " old", (int(xs.min()) + 3, int(ys.min()) + 15), 0.4, (0, 0, 255))
        if guards.any():
            contours, _ = cv2.findContours(guards.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(overlay, contours, -1, (0, 220, 255), 1, cv2.LINE_AA)
        for x0, y0, x1, y1 in geometry["protected_rects"]:
            cv2.rectangle(overlay, (x0, y0), (x1 - 1, y1 - 1), (255, 0, 255), 1)

        diff = np.any(out != src, axis=2)
        diff_img = np.zeros_like(out)
        diff_img[diff] = (255, 255, 255)
        label(diff_img, f"changed={int(diff.sum())}", (8, 20), 0.5)

        cv2.imwrite(str(EXAMPLES / f"overlay-{slug}.png"), overlay)
        cv2.imwrite(str(EXAMPLES / f"diff-{slug}.png"), diff_img)

        before = src.copy()
        after = out.copy()
        label(before, f"{target['label']} — before", (8, 24), 0.6)
        label(after, f"{target['label']} — after ({len(rec['applied_slots'])}/{len(geometry['slots'])} tiles)", (8, 24), 0.55)
        rows.append(np.hstack([before, after]))

        # Zoom evidence for the left edge of the robin tile (logo boundary).
        robin_mask = (cv2.imread(
            str(C.SOURCE / "masks" / f"{target['family']}-robin.png"),
            cv2.IMREAD_GRAYSCALE,
        ) > 127)
        ys, xs = np.where(robin_mask)
        x0 = max(0, int(xs.min()) - 80)
        y0 = max(0, int(ys.min()) - 10)
        x1 = min(C.IMAGE_W, int(xs.max()) + 5)
        y1 = min(C.IMAGE_H, int(ys.max()) + 10)
        if x1 > x0 and y1 > y0:
            crop = overlay[y0:y1, x0:x1]
            scale = 3
            crop = cv2.resize(crop, (crop.shape[1] * scale, crop.shape[0] * scale), interpolation=cv2.INTER_NEAREST)
            label(crop, "robin edge + logo guard", (4, 14), 0.35, (0, 220, 255))
            cv2.imwrite(str(EXAMPLES / f"logo-edge-{slug}.png"), crop)

    sheet = np.vstack(rows)
    cv2.imwrite(str(EXAMPLES / "before-after-sheet.png"), sheet)

    # Full-size masks on a neutral plate.
    plate = np.full((C.IMAGE_H, C.IMAGE_W, 3), 24, np.uint8)
    for family in ("new-releases", "platform"):
        canvas = plate.copy()
        for slot in geometry["slots"]:
            mask = (cv2.imread(
                str(C.SOURCE / "masks" / f"{family}-{slot}.png"), cv2.IMREAD_GRAYSCALE
            ) > 127)
            contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(canvas, contours, -1, COLORS[slot], 1, cv2.LINE_AA)
            ys, xs = np.where(mask)
            label(canvas, f"{slot} {int(mask.sum())}px", (int(xs.min()) + 3, int(ys.min()) + 16), 0.45, COLORS[slot])
        label(canvas, f"{family} masks", (8, C.IMAGE_H - 12), 0.6)
        cv2.imwrite(str(EXAMPLES / f"masks-{family}.png"), canvas)

    print(f"examples written to {EXAMPLES.relative_to(C.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
