#!/usr/bin/env python3
"""Independent validator for the 15 unified animation covers.

Deliberately does not import the renderer: it re-checks the files on disk so a
renderer regression cannot validate itself.  Checks:

* the directory contains exactly the 15 expected JPEG filenames (plus nothing
  else except an optional ``validation.json``);
* no symlinks;
* every file decodes as JPEG at 700x394 (or 1400x788 with ``--scale 2``);
* every file is RGB and not blank (pixel standard deviation above a floor);
* the top-left corner is near-black, i.e. the dark left gradient is present.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from PIL import Image, ImageStat

BASE_DIR = Path(__file__).resolve().parent
WIDTH, HEIGHT = 700, 394
BLANK_STDDEV_FLOOR = 8.0


class ValidationError(RuntimeError):
    pass


def expected_filenames() -> list[str]:
    config = json.loads((BASE_DIR / "sources.json").read_text(encoding="utf-8"))
    return [str(folder["file"]) for folder in config["folders"]]


def validate_cover(path: Path, *, scale: int = 1) -> dict[str, Any]:
    if path.is_symlink():
        raise ValidationError(f"{path.name} is a symlink")
    if not path.is_file():
        raise ValidationError(f"missing cover: {path.name}")
    try:
        with Image.open(path) as image:
            image.load()
            fmt, size, mode = image.format, image.size, image.mode
            stats = ImageStat.Stat(image.convert("RGB"))
            corner = image.convert("RGB").getpixel((3, 3))
    except (OSError, ValueError) as exc:
        raise ValidationError(f"unreadable cover: {path.name}") from exc
    if fmt != "JPEG":
        raise ValidationError(f"{path.name} is not JPEG ({fmt})")
    expected = (WIDTH * scale, HEIGHT * scale)
    if size != expected:
        raise ValidationError(f"{path.name} has size {size}, expected {expected}")
    if mode not in {"RGB", "L"}:
        raise ValidationError(f"{path.name} has mode {mode}")
    if sum(stats.stddev) / len(stats.stddev) < BLANK_STDDEV_FLOOR:
        raise ValidationError(f"{path.name} looks blank")
    if sum(corner) > 3 * 24:
        raise ValidationError(f"{path.name} top-left is not dark ({corner})")
    return {
        "file": path.name,
        "format": fmt,
        "size": list(size),
        "mode": mode,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def validate_directory(
    directory: Path, *, scale: int = 1, allow_missing: bool = False, allow_extras: bool = False
) -> dict[str, Any]:
    directory = Path(directory)
    if directory.is_symlink():
        raise ValidationError("cover directory is a symlink")
    if not directory.is_dir():
        raise ValidationError(f"cover directory is missing: {directory}")
    expected = expected_filenames()
    present = {p.name: p for p in directory.iterdir()}
    extras = sorted(name for name in present if name not in expected and name != "validation.json")
    if extras and not allow_extras:
        raise ValidationError("unexpected files: " + ", ".join(extras[:8]))
    files = []
    missing = []
    for name in expected:
        path = directory / name
        try:
            files.append(validate_cover(path, scale=scale))
        except ValidationError as exc:
            if not allow_missing:
                raise
            missing.append(str(exc))
    report = {
        "directory": str(directory),
        "scale": scale,
        "expected": len(expected),
        "valid": len(files),
        "missing": missing,
        "files": files,
    }
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scale", type=int, choices=[1, 2], default=1)
    parser.add_argument("--allow-missing", action="store_true")
    parser.add_argument("--allow-extras", action="store_true")
    parser.add_argument("--report", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = validate_directory(
            args.directory, scale=args.scale, allow_missing=args.allow_missing, allow_extras=args.allow_extras
        )
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"validated {report['valid']}/{report['expected']} covers in {report['directory']}"
    )
    return 0 if report["valid"] == report["expected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
