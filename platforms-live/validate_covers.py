#!/usr/bin/env python3
"""Independent pre-publish gate for a lossless PNG cover set.

It validates the exact directory that would be committed:

* every file is a lossless RGB PNG of the expected canvas;
* the directory contains exactly the expected `.png` files (no symlink, no
  subdirectory, no legacy JPEG, no extra evidence file);
* every published PNG is pixel-identical to the pinned original outside the
  union of the proved poster masks -- **zero** changed pixels;
* when a sync report is supplied, a newly composed cover's preserved slots are
  additionally unchanged inside their own masks.

This is the check a JPEG re-encode cannot pass.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from publisher_common import (
    PublisherError,
    PixelProof,
    load_expected,
    read_json,
    validate_png_file,
)

SCHEMA = "nuvio-cover-publisher/validate-png-v1"


def _load_config(package: Path) -> dict[str, Any]:
    config = read_json(package / "publisher.json")
    if config.get("schema") != "nuvio-cover-publisher/config-v1":
        raise PublisherError("unexpected publisher.json schema")
    return config


def validate_all(
    root: str | Path,
    *,
    package_dir: str | Path,
    report_path: str | Path | None = None,
) -> list[Path]:
    package = Path(package_dir).resolve()
    config = _load_config(package)
    expected = load_expected(
        config["expected_index"], expected_count=config["expected_count"], package_dir=package
    )
    covers = Path(root)
    if covers.is_symlink():
        raise PublisherError(f"cover root is a symlink: {covers}")
    if not covers.is_dir():
        raise PublisherError(f"cover directory is missing: {covers}")

    actual_entries = sorted(covers.iterdir(), key=lambda path: path.name)
    directories = [path.name for path in actual_entries if path.is_dir()]
    if directories:
        raise PublisherError(
            "cover directory contains unexpected directories: " + ", ".join(directories)
        )
    actual = {path.name for path in actual_entries}
    wanted = {row.file for row in expected}
    missing = sorted(wanted - actual)
    extra = sorted(actual - wanted)
    if missing:
        raise PublisherError("missing covers: " + ", ".join(missing[:8]))
    if extra:
        raise PublisherError("unexpected files in cover directory: " + ", ".join(extra[:8]))

    preserved_by_folder: dict[str, list[str]] = {}
    if report_path is not None and Path(report_path).is_file():
        report = read_json(report_path)
        checked = set(report.get("updated") or []) | set(report.get("bootstrapped") or [])
        for folder_id, slots in (report.get("preserved_slots_verified") or {}).items():
            if folder_id in checked:
                preserved_by_folder[folder_id] = list(slots)

    proof = PixelProof(package, expected)
    validated: list[Path] = []
    for cover in expected:
        path = covers / cover.file
        validate_png_file(path, cover.canvas)
        proof.check(
            cover,
            path,
            preserved_slots=preserved_by_folder.get(cover.folder_id, ()),
        )
        validated.append(path)
    return validated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "root",
        nargs="?",
        default=None,
        help="cover directory (default: publisher.json published_directory)",
    )
    parser.add_argument("--package-dir", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--report", default=None, help="sync report for preserved-slot checks")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    package = Path(args.package_dir).resolve()
    try:
        if args.root is None:
            config = _load_config(package)
            root = package / config["published_directory"]
        else:
            root = Path(args.root)
        checked = validate_all(root, package_dir=package, report_path=args.report)
    except PublisherError as exc:
        print(f"Cover validation failed: {exc}", file=sys.stderr)
        return 1

    if not args.quiet:
        for path in checked:
            print(path)
    print(f"Validated {len(checked)} published lossless PNG covers.")
    print("Pixel proof PASS: 0 pixels changed outside the proved poster masks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
