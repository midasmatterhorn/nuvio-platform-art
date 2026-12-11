#!/usr/bin/env python3
"""Validate the shared published English cover set before a workflow commits it.

The generator validates every render in memory. This is an independent gate over
the files that are about to be published. It checks that all five shared English
covers exist, are regular files rather than symlinks, decode as JPEG, are exactly
1400x788, contain enough image detail, fill the right and bottom edges, still
hold a poster in each of the four reference slots, carry the authentic brand
logo at left middle in its brand colour, and contain no "New Releases" label.

Any failure stops the workflow before a commit.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

import layout
import refresh_covers as R

WIDTH, HEIGHT = R.WIDTH, R.HEIGHT
MIN_BYTES = 8_000
MIN_COLORS = 256
PLATFORM_FILES = ("BBC.jpg", "ITV.jpg", "Channel-4.jpg", "AMC.jpg", "FX.jpg")
FILENAME_TO_PLATFORM = {
    f"{name.replace(' ', '-')}.jpg": name for name in R.EXPECTED_PLATFORMS
}


class CoverValidationError(RuntimeError):
    """Raised when the files that would be published are not all valid."""


def _meta_for(platform_name: str, config: dict) -> dict:
    platform = config["platforms"][platform_name]
    geo = layout.geometry(R.SCALE)
    logo = R.brand_logo(
        R._logo_path(platform), platform.get("logo_color"), geo.logo_box()
    )
    lx, ly = geo.logo_origin(logo.height)
    return {
        "platform": platform_name,
        "label_drawn": False,
        "logo": {
            "asset": Path(platform["logo"]).name,
            "colour": platform.get("logo_color", "original"),
            "anchor": "left-middle",
            "box": [layout.LOGO_BOX_W, layout.LOGO_BOX_H],
            "bbox": [lx, ly, lx + logo.width, ly + logo.height],
        },
        "slot_rects": {
            slot: [round(value, 3) for value in geo.slot_rect(slot)]
            for slot in layout.SLOT_ORDER
        },
    }


def validate_all(root: Path) -> list[Path]:
    """Validate the shared cover directory under ``root`` and return its files."""
    checked: list[Path] = []
    errors: list[str] = []

    if root.is_symlink():
        raise CoverValidationError(f"cover root is a symlink: {root}")

    try:
        config = R.load_source_config()
    except R.CoverRefreshError as exc:
        raise CoverValidationError(str(exc)) from exc

    for filename in PLATFORM_FILES:
        path = root / filename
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
            with Image.open(path) as source:
                source.load()
                if source.format != "JPEG":
                    errors.append(f"cover is not JPEG: {path}")
                    continue
                if source.size != (WIDTH, HEIGHT):
                    errors.append(f"cover has wrong dimensions: {path}")
                    continue
                image = source.convert("RGB")
            if len(image.getcolors(maxcolors=WIDTH * HEIGHT) or []) < MIN_COLORS:
                errors.append(f"cover is missing image detail: {path}")
                continue
            R._validate_layout_pixels(
                image, FILENAME_TO_PLATFORM[filename], _meta_for(FILENAME_TO_PLATFORM[filename], config)
            )
        except R.CoverRefreshError as exc:
            errors.append(f"{path.name}: {exc}")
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
