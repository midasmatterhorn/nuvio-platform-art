#!/usr/bin/env python3
"""Independent pre-publish validator for the ten published decade covers.

This does not read ``summary.json`` unless explicitly given. It checks the
on-disk files against the original design covers and the verified mask geometry,
so it catches a tampered, truncated, mis-sized, missing, extra or symlinked
cover even if the refresh report is wrong or absent.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from decades_live.selection import COVERS_DIR, ORIGINALS_DIR
from decades_live.verify import verify_published_tree


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate published decade covers.")
    parser.add_argument("directory", nargs="?", default=str(COVERS_DIR))
    parser.add_argument("--originals-dir", default=str(ORIGINALS_DIR))
    parser.add_argument("--summary", help="optional selection summary to cross-check")
    parser.add_argument("--report", help="optional path to write the JSON result")
    args = parser.parse_args(argv)

    summary = None
    if args.summary:
        summary = json.loads(Path(args.summary).read_text(encoding="utf-8"))
    report = verify_published_tree(
        args.directory,
        originals_dir=args.originals_dir,
        summary=summary,
    )
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.report:
        destination = Path(args.report)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
    print(text, end="")
    if report["ok"]:
        return 0
    for entry in report["checks"]:
        if not entry["ok"]:
            print(f"FAIL: {entry['name']}: {entry['detail']}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
