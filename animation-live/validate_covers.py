#!/usr/bin/env python3
"""Independent gate over the 15 published animation covers.

This module deliberately does not import the renderer. It is the last check
before a git commit: every expected file must exist as a regular file (not a
symlink), decode as JPEG, be exactly 1400x788, and contain enough image detail.
Any unexpected file in the cover directory is rejected so a publisher cannot
smuggle unrelated artwork into the commit.

It performs no network access and never reads credentials.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

WIDTH, HEIGHT = 1400, 788
MIN_BYTES = 8_000
MIN_COLORS = 256

EXPECTED_FILES = (
    "anime-discover-anime.jpg",
    "anime-isekai-fantasy-sagas.jpg",
    "anime-shonen-action-anime.jpg",
    "anime-slice-of-life-romance.jpg",
    "anime-sports-competition-anime.jpg",
    "anime-studio-spotlight.jpg",
    "cartoons-adult-animation.jpg",
    "cartoons-cartoon-network.jpg",
    "cartoons-disney-xd.jpg",
    "cartoons-disney.jpg",
    "cartoons-morning-cartoons.jpg",
    "cartoons-nickolodeon.jpg",
    "cartoons-nicktoons.jpg",
    "cartoons-teletoon.jpg",
    "cartoons-tv-tokyo.jpg",
)
EXPECTED_SET = frozenset(EXPECTED_FILES)


class CoverValidationError(RuntimeError):
    """Raised when the files that would be published are not all valid."""


def validate_cover(path: Path) -> None:
    """Validate one cover file, raising on the first problem."""
    path = Path(path)
    name = path.name
    if path.is_symlink():
        raise CoverValidationError(f"cover is a symlink: {name}")
    if not path.is_file():
        raise CoverValidationError(f"missing cover: {name}")
    try:
        if path.stat().st_size < MIN_BYTES:
            raise CoverValidationError(f"cover is suspiciously small: {name}")
        with Image.open(path) as image:
            image.load()
            if image.format != "JPEG":
                raise CoverValidationError(f"cover is not JPEG: {name}")
            if image.size != (WIDTH, HEIGHT):
                raise CoverValidationError(f"cover has wrong dimensions: {name}")
            if len(image.getcolors(maxcolors=WIDTH * HEIGHT) or []) < MIN_COLORS:
                raise CoverValidationError(f"cover is missing image detail: {name}")
    except CoverValidationError:
        raise
    except (OSError, ValueError) as exc:
        raise CoverValidationError(f"cover cannot be decoded: {name}") from exc


def validate_all(root: Path) -> list[Path]:
    """Validate a cover directory and return the 15 checked paths."""
    root = Path(root)
    if root.is_symlink():
        raise CoverValidationError(f"cover root is a symlink: {root}")
    if not root.is_dir():
        raise CoverValidationError(f"missing cover directory: {root}")

    checked: list[Path] = []
    errors: list[str] = []

    # Reject unexpected entries instead of silently ignoring them. Hidden files
    # (for example .DS_Store on macOS) are not publishable either; the publisher
    # only ever stages the allowed file names, so this keeps the directory tidy.
    for entry in sorted(root.iterdir()):
        if entry.name not in EXPECTED_SET:
            errors.append(f"unexpected file in cover directory: {entry.name}")

    for filename in EXPECTED_FILES:
        path = root / filename
        try:
            validate_cover(path)
        except CoverValidationError as exc:
            errors.append(str(exc))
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
    print(f"Validated {len(checked)} shared English animation covers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
