#!/usr/bin/env python3
"""Independent pre-publish validator for the 14 studio covers.

It never trusts the renderer's own mask. For every cover it builds the 8x
canvas geometry and the vendored mark masks, then requires:

  * a regular, non-symlinked ``.webp`` file named after an expected studio;
  * exactly 1600x900 RGB on decode;
  * zero changed pixels against the pinned original in the 2 px frame, the
    4 px frame, wall gaps, anti-aliased tile edges (+0/+1/+2 px), mark ink
    (+0/+1 px), mark shadow outside the poster wall, and every non-poster
    pixel;
  * at least ``MIN_CHANGED_PX`` changed pixels (the poster wall really moved);
  * the replaced-pixel count equals the pinned mask geometry for that slug;
  * the English label set equals the pinned labels (no label text is rendered
    or edited anywhere; this pins the manifest, the pixel proof pins the art).

A complete run requires exactly the 14 expected slugs and no extra files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

import numpy as np
from PIL import Image

import independent_masks as im
import studios

HERE = os.path.dirname(os.path.abspath(__file__))
PINS = os.path.join(HERE, "assets", "mask_pins.json")
MIN_CHANGED_PX = 500_000


def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pixel_sha(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()


def validate(directory: str, *, slugs: list[str] | None = None,
             require_complete: bool = False, status: dict | None = None) -> dict:
    problems: list[str] = []
    with open(im.LOGOS_JSON) as f:
        logos = json.load(f)
    with open(PINS) as f:
        pins = json.load(f)["covers"]
    geometry = im.geometry(im.TEST_SS)

    expected = slugs if slugs is not None else im.all_slugs()
    valid = {s.slug for s in studios.STUDIOS}
    unknown = [s for s in expected if s not in valid]
    if unknown:
        problems.append(f"unknown studio slug(s): {sorted(unknown)}")

    if not os.path.isdir(directory):
        return {"ok": False, "problems": [f"missing directory: {directory}"],
                "covers": {}}

    entries = sorted(os.listdir(directory))
    if require_complete:
        expected_files = {s + ".webp" for s in expected}
        actual = {e for e in entries if os.path.isfile(os.path.join(directory, e))}
        if actual != expected_files:
            problems.append(
                f"published set is not exactly the {len(expected)} expected files; "
                f"missing={sorted(expected_files - actual)} extra={sorted(actual - expected_files)}"
            )

    covers: dict[str, dict] = {}
    for slug in expected:
        path = os.path.join(directory, slug + ".webp")
        if not os.path.isfile(path) or os.path.islink(path):
            problems.append(f"{slug}: missing regular file {slug}.webp")
            continue
        if os.path.getsize(path) < 1000:
            problems.append(f"{slug}: implausible tiny file")
            continue
        try:
            with Image.open(path) as probe:
                fmt = probe.format
                size = probe.size
                arr = np.asarray(probe.convert("RGB"))
        except Exception as exc:
            problems.append(f"{slug}: not a decodable image ({type(exc).__name__})")
            continue
        if fmt != "WEBP":
            problems.append(f"{slug}: format is {fmt}, expected WEBP")
        if size != (im.W, im.H):
            problems.append(f"{slug}: size {size}, expected 1600x900")
            continue

        orig = im.load_orig(slug)
        mm = im.mark_masks(logos[slug])
        shadow_outside = mm["shadow"] & ~geometry["poster"]
        masks = {
            "frame2": geometry["frame2"], "frame4": geometry["frame4"],
            "gap": geometry["gap"], "aa": geometry["aa"],
            "aa+1": geometry["aa_plus1"], "aa+2": geometry["aa_plus2"],
            "ink": mm["ink"], "ink+1": mm["ink_d1"],
            "shadow-outside-poster": shadow_outside,
            "nonposter": geometry["frame4"] | ~geometry["poster"] | mm["ink_d1"],
        }
        d = np.abs(arr.astype(np.int16) - orig.astype(np.int16)).max(2)
        for name, mask in masks.items():
            n = int((d[mask] > 0).sum())
            if n:
                problems.append(f"{slug}: {n} changed px in {name}")
        changed = int((d > 0).sum())
        info = (status.get("covers", {}).get(slug, {}) if status else {})
        is_refreshed = ((status is None and not require_complete)
                        or info.get("status") == "refreshed")
        if is_refreshed and changed < MIN_CHANGED_PX:
            problems.append(f"{slug}: only {changed} changed px (< {MIN_CHANGED_PX})")

        pin = pins.get(slug)
        row = {"changed_px": changed, "sha256": sha_file(path),
               "pixel_sha256": pixel_sha(arr)}
        if pin:
            row["pinned_replaced_px"] = pin["replaced_px"]
        if status and is_refreshed:
            if info.get("changed_px") != changed:
                problems.append(f"{slug}: changed_px {changed} != status {info.get('changed_px')}")
            if info.get("replaced_px") != pin["replaced_px"]:
                problems.append(f"{slug}: replaced_px != pinned mask")
            if info.get("pixel_sha256") and info["pixel_sha256"] != row["pixel_sha256"]:
                problems.append(f"{slug}: staged pixels differ from the status record")
            if info.get("output_sha256") and info["output_sha256"] != row["sha256"]:
                problems.append(f"{slug}: staged bytes differ from the status record")
        covers[slug] = row

    if im.load_labels() != {s.slug: s.title for s in studios.STUDIOS}:
        problems.append("pinned English labels do not match studios.STUDIOS")

    return {"ok": not problems, "problems": problems, "covers": covers,
            "directory": directory, "require_complete": require_complete}


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("directory")
    p.add_argument("--slugs", help="comma separated subset (default: all 14)")
    p.add_argument("--complete", action="store_true",
                   help="require exactly the expected file set")
    p.add_argument("--status", help="refresh status JSON to cross-check")
    p.add_argument("--report", help="write the validation report here")
    args = p.parse_args(argv)
    if args.status:
        with open(args.status) as f:
            status = json.load(f)
    else:
        status = None
    slugs = args.slugs.split(",") if args.slugs else None
    report = validate(args.directory, slugs=slugs,
                      require_complete=args.complete, status=status)
    if args.report:
        with open(args.report, "w") as f:
            json.dump(report, f, indent=1, sort_keys=True)
            f.write("\n")
    for problem in report["problems"]:
        print("PROBLEM:", problem)
    print(f"validate: {'OK' if report['ok'] else 'FAILED'} "
          f"({len(report['covers'])}/{len(slugs) if slugs else len(studios.STUDIOS)} covers)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
