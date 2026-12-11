#!/usr/bin/env python3
"""Offline full-set rehearsal with the real latest-released poster set.

This does not call TMDB. It renders all 14 covers through the same composer the
workflow uses, using the already-vendored real newest-18 poster selection from
work/studio-exact-masks-v2/inputs (read-only), then runs the independent
complete-set validator. It is the scale test: 14 covers, pinned masks, no
network, no writes outside --out.

Usage:
  rehearse.py [--posters-root PATH] [--out DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import independent_masks as im  # noqa: E402
import refresh  # noqa: E402
import studios  # noqa: E402
import studio_masks  # noqa: E402
from validate_covers import validate  # noqa: E402

DEFAULT_POSTERS = os.path.abspath(os.path.join(
    ROOT, "..", "..", "studio-exact-masks-v2", "inputs"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--posters-root", default=DEFAULT_POSTERS)
    p.add_argument("--out", default=os.path.join(ROOT, "..", "reports", "rehearsal"))
    args = p.parse_args(argv)

    manifest = os.path.join(args.posters_root, "reference", "latest.json")
    if not os.path.isfile(manifest):
        raise SystemExit(f"vendored poster manifest not found: {manifest}")
    with open(manifest) as f:
        posters = json.load(f)
    with open(os.path.join(ROOT, "assets", "logos.json")) as f:
        logos = json.load(f)
    with open(os.path.join(ROOT, "assets", "mask_pins.json")) as f:
        pins = json.load(f)["covers"]

    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    cov = studio_masks.tile_coverage()
    report = {"source": os.path.relpath(manifest, os.path.dirname(ROOT)),
              "covers": {}}
    started = time.time()
    problems: list[str] = []

    for studio in studios.STUDIOS:
        records = posters[studio.slug]
        if len(records) != 18:
            problems.append(f"{studio.slug}: {len(records)} posters, expected 18")
            continue
        dest = os.path.join(out, studio.slug + ".webp")
        cover = refresh.render_studio(studio, records, args.posters_root, logos,
                                      cov, dest)
        row = {
            "changed_px": cover["changed_px"],
            "replaced_px": cover["replaced_px"],
            "pinned_replaced_px": pins[studio.slug]["replaced_px"],
            "canvas_coverage": cover["canvas_coverage"],
            "poster_coverage": cover["poster_coverage"],
            "changed_outside_mask": cover["changed_outside_mask"],
            "output_sha256": cover["output_sha256"],
            "newest": records[0]["release_date"],
            "oldest": records[-1]["release_date"],
            "posters": [r["title"] for r in records],
        }
        if row["replaced_px"] != row["pinned_replaced_px"]:
            problems.append(f"{studio.slug}: mask geometry drifted")
        if row["changed_outside_mask"]:
            problems.append(f"{studio.slug}: changed outside mask")
        report["covers"][studio.slug] = row
        print(f"{studio.slug:16s} {row['changed_px']:7d} changed  "
              f"{row['newest']} .. {row['oldest']}")

    check = validate(out, require_complete=True)
    problems.extend(check["problems"])
    report["validate"] = {"ok": check["ok"], "problems": check["problems"]}
    report["seconds"] = round(time.time() - started, 1)
    report["covers_rendered"] = len(report["covers"])
    report["ok"] = not problems
    report["problems"] = problems

    report_path = os.path.join(os.path.dirname(out), "rehearsal-report.json")
    with open(report_path, "w") as f:
        json.dump(report, f, indent=1, sort_keys=True)
        f.write("\n")
    for problem in problems:
        print("PROBLEM:", problem)
    print(f"rehearsal: {report['covers_rendered']}/14 in {report['seconds']}s; "
          f"validation {'OK' if check['ok'] else 'FAILED'}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
