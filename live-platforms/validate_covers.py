#!/usr/bin/env python3
"""Validate the shared published English cover set before a workflow commits it.

The generator validates every render in memory. This is an independent gate over
the files that are about to be published: it checks that all five shared English
covers exist, are regular files rather than symlinks, decode as JPEG, are exactly
1400x788, and contain enough image detail. Any failure stops the workflow before
a commit.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

WIDTH, HEIGHT = 1400, 788
MIN_BYTES = 8_000
MIN_COLORS = 256
PLATFORM_FILES = ("BBC.jpg", "ITV.jpg", "Channel-4.jpg", "AMC.jpg", "FX.jpg")
PROFILE_DIRS = (Path("."),)


class CoverValidationError(RuntimeError):
    """Raised when the files that would be published are not all valid."""


def validate_all(root: Path) -> list[Path]:
    """Validate the shared cover directory under ``root`` and return its files."""
    checked: list[Path] = []
    errors: list[str] = []

    if root.is_symlink():
        raise CoverValidationError(f"cover root is a symlink: {root}")

    for subdir in PROFILE_DIRS:
        profile_dir = root / subdir
        if profile_dir.is_symlink():
            errors.append(f"cover directory is a symlink: {profile_dir}")
            continue
        if not profile_dir.is_dir():
            errors.append(f"missing cover directory: {profile_dir}")
            continue
        for filename in PLATFORM_FILES:
            path = profile_dir / filename
            if path.is_symlink():
                errors.append(f"cover is a symlink: {path}")
                continue
            if not path.is_file():
                errors.append(f"missing cover: {path}")
                continue
            try:
                if path.stat().st_size < MIN_BYTES:
                    errors.append(f"cover is suspiciously small: {path}")
                    continue
                with Image.open(path) as image:
                    image.load()
                    if image.format != "JPEG":
                        errors.append(f"cover is not JPEG: {path}")
                        continue
                    if image.size != (WIDTH, HEIGHT):
                        errors.append(f"cover has wrong dimensions: {path}")
                        continue
                    if len(image.getcolors(maxcolors=WIDTH * HEIGHT) or []) < MIN_COLORS:
                        errors.append(f"cover is missing image detail: {path}")
                        continue
            except (OSError, ValueError) as exc:
                errors.append(f"cover cannot be decoded: {path}")
                continue
            checked.append(path)

    if errors:
        raise CoverValidationError("; ".join(errors))
    return checked


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(args[0]) if args else Path(__file__).resolve().parent / "covers"
    try:
        checked = validate_all(root)
    except CoverValidationError as exc:
        print(f"Cover validation failed: {exc}", file=sys.stderr)
        return 1
    for path in checked:
        print(path)
    print(f"Validated {len(checked)} shared English covers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
