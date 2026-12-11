#!/usr/bin/env python3
"""Independent validator for the 14 studio covers on the reference wall.

It does not import the renderer. It only reads pixels and checks properties the
reference layout must have:

  * exactly 1600x900 RGB WebP, named after an expected studio;
  * the poster wall's dominant edge orientation is the reference -21.9 deg
    (a +21.9 deg wall, i.e. the wrong sign, fails hard);
  * the wall covers the frame: almost no flat background-colour pixels in the
    poster region;
  * the outer edge is not a uniform bright frame line;
  * a studio mark is present in the left-middle box (authentic colours or the
    official white inverse), not a centred watermark;
  * with --complete: exactly the 14 expected files and nothing else.

Exit codes: 0 valid, 1 problems, 2 usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np
from PIL import Image

try:
    import cv2
except ImportError:  # pragma: no cover - requirements install it
    cv2 = None

import studios

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1600, 900
BG = np.array([7, 7, 10], dtype=np.int16)
MIN_ANGLE, MAX_ANGLE = -30.0, -14.0
MAX_BG_FRACTION = 0.16          # card gaps are legitimately background-coloured
MAX_EMPTY_CELL = 0.60           # no 1/24 of the wall may be mostly empty
GRID = (6, 4)


def sha_file(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def edge_orientation(gray: np.ndarray) -> float:
    """Dominant long-edge orientation, folded to (-45, 45], via Hough.

    This is the same pixel measurement that pinned the reference family at
    -21.9 deg; it reads the rendered bytes only and cannot agree with a flipped
    wall by construction.
    """
    if cv2 is None:
        raise RuntimeError("opencv-python-headless is required for the validator")
    g = cv2.resize(gray.astype(np.uint8), (800, 450), interpolation=cv2.INTER_AREA)
    roi = np.zeros_like(g)
    roi[5:-5, int(0.34 * g.shape[1]):-5] = g[5:-5, int(0.34 * g.shape[1]):-5]
    edges = cv2.Canny(roi, 40, 120)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 1800, threshold=30,
                            minLineLength=40, maxLineGap=6)
    angs, weights = [], []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1))
        if ang > 45:
            ang -= 90
        elif ang <= -45:
            ang += 90
        angs.append(ang)
        weights.append(math.hypot(x2 - x1, y2 - y1))
    angs = np.asarray(angs)
    weights = np.asarray(weights)
    hist, bins = np.histogram(angs, bins=np.arange(-45, 46, 0.5), weights=weights)
    peak = float(bins[int(hist.argmax())] + 0.25)
    near = np.abs(angs - peak) <= 2.0
    if near.any():
        peak = float(np.average(angs[near], weights=weights[near]))
    return round(peak, 2)


def flat_background_fraction(rgb: np.ndarray) -> tuple[float, float]:
    region = rgb[int(0.02 * H):int(0.98 * H), int(0.34 * W):int(0.98 * W)].astype(np.int16)
    flat = np.abs(region - BG).max(axis=2) <= 3
    rh, rw = flat.shape
    gh, gw = GRID[1], GRID[0]
    worst = 0.0
    for gy in range(gh):
        for gx in range(gw):
            cell = flat[gy * rh // gh:(gy + 1) * rh // gh, gx * rw // gw:(gx + 1) * rw // gw]
            worst = max(worst, float(cell.mean()))
    return round(float(flat.mean()), 5), round(worst, 4)


def frame_line_delta(gray: np.ndarray) -> float:
    """Median luma difference between the outer 2 px ring and 6-8 px inside."""
    outer = np.concatenate([gray[0:2, :].ravel(), gray[-2:, :].ravel(),
                            gray[:, 0:2].ravel(), gray[:, -2:].ravel()])
    inner = np.concatenate([gray[6:8, :].ravel(), gray[-8:-6, :].ravel(),
                            gray[:, 6:8].ravel(), gray[:, -8:-6].ravel()])
    return round(float(abs(np.median(outer) - np.median(inner))), 2)


def logo_check(rgb: np.ndarray) -> dict:
    x0, x1 = int(0.02 * W), int(0.40 * W)
    y0, y1 = int(0.28 * H), int(0.74 * H)
    box = rgb[y0:y1, x0:x1].astype(np.float32)
    mx = box.max(axis=2)
    mn = box.min(axis=2)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    ink = ((mx > 185) | ((sat > 0.55) & (mx > 120)))
    frac = float(ink.mean())
    if ink.any():
        ys, xs = np.where(ink)
        bbox = [int(x0 + xs.min()), int(y0 + ys.min()),
                int(x0 + xs.max()), int(y0 + ys.max())]
        cy = (bbox[1] + bbox[3]) / 2.0 / H
    else:
        bbox, cy = None, None
    return {"ink_fraction": round(frac, 5), "bbox": bbox, "center_y": round(cy, 3) if cy else None}


def validate(directory: str, *, slugs: list[str] | None = None,
             require_complete: bool = False, status: dict | None = None) -> dict:
    problems: list[str] = []
    expected_all = [s.slug for s in studios.STUDIOS]
    expected = slugs if slugs is not None else expected_all
    if require_complete:
        expected = expected_all

    if not os.path.isdir(directory):
        return {"ok": False, "problems": [f"missing directory: {directory}"], "covers": {}}

    if require_complete:
        actual = {e for e in os.listdir(directory) if os.path.isfile(os.path.join(directory, e))}
        wanted = {s + ".webp" for s in expected_all}
        if actual != wanted:
            problems.append(
                f"cover set is not exactly the {len(wanted)} expected files; "
                f"missing={sorted(wanted - actual)} extra={sorted(actual - wanted)}")

    covers: dict[str, dict] = {}
    for slug in expected:
        path = os.path.join(directory, slug + ".webp")
        row: dict = {"sha256": sha_file(path) if os.path.isfile(path) else None}
        if not os.path.isfile(path) or os.path.islink(path):
            problems.append(f"{slug}: missing or non-regular file")
            covers[slug] = {**row, "ok": False}
            continue
        with Image.open(path) as im:
            if im.size != (W, H):
                problems.append(f"{slug}: size {im.size}, expected {(W, H)}")
            rgb = np.asarray(im.convert("RGB"))
        gray = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2])
        angle = edge_orientation(gray)
        bg_frac, empty_cell = flat_background_fraction(rgb)
        frame = frame_line_delta(gray)
        logo = logo_check(rgb)
        ok = True
        if not (MIN_ANGLE <= angle <= MAX_ANGLE):
            problems.append(f"{slug}: wall orientation {angle} deg is not in "
                            f"[{MIN_ANGLE}, {MAX_ANGLE}] (wrong rotation sign?)")
            ok = False
        if bg_frac > MAX_BG_FRACTION:
            problems.append(f"{slug}: {bg_frac:.1%} flat background in the poster region")
            ok = False
        if empty_cell > MAX_EMPTY_CELL:
            problems.append(f"{slug}: a {1/GRID[1]:.0%}x{1/GRID[0]:.0%} wall cell is "
                            f"{empty_cell:.0%} empty (wall does not cover the frame)")
            ok = False
        if frame > 10.0:
            problems.append(f"{slug}: outer edge differs from the interior by {frame} luma (frame?)")
            ok = False
        if logo["ink_fraction"] < 0.0005:
            problems.append(f"{slug}: no studio mark ink in the left-middle box")
            ok = False
        elif logo["center_y"] is not None and not (0.34 <= logo["center_y"] <= 0.68):
            problems.append(f"{slug}: studio mark is not vertically centred ({logo['center_y']})")
            ok = False
        row.update({"ok": ok, "orientation_deg": angle, "bg_fraction": bg_frac,
                    "worst_empty_cell": empty_cell, "frame_delta": frame, "logo": logo})
        covers[slug] = row

    if status is not None:
        refreshed = set(status.get("refreshed") or [])
        for slug in expected:
            if slug not in refreshed and not require_complete:
                covers[slug]["note"] = "not refreshed in this run; structural checks still applied"

    return {"ok": not problems, "problems": problems, "covers": covers,
            "expected": len(expected), "checked": len(covers)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory")
    ap.add_argument("--complete", action="store_true",
                    help="require exactly the 14 expected files")
    ap.add_argument("--status", help="refresh status JSON (informational)")
    ap.add_argument("--report", help="write the validation report here")
    args = ap.parse_args(argv)
    status = json.load(open(args.status)) if args.status and os.path.exists(args.status) else None
    report = validate(args.directory, require_complete=args.complete, status=status)
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w") as f:
            json.dump(report, f, indent=1, sort_keys=True)
            f.write("\n")
    for problem in report["problems"]:
        print("PROBLEM:", problem)
    print(f"validate: {'OK' if report['ok'] else 'FAILED'} "
          f"({report['checked']}/{report['expected']} covers)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
