#!/usr/bin/env python3
"""Independent validation gate for the published general live PNG cover set.

This is the last check before a commit.  It validates the exact directory that
would be published, not in-memory renders:

* the expected index names exactly 83 stable folder-id ``.png`` files;
* the directory contains exactly those files, all regular files (no symlink,
  no subdirectory, no legacy JPEG, no extra evidence file);
* every file decodes as a 700 x 394 lossless RGB PNG with real image detail;
* when an integration ``assets/`` directory is supplied, every published PNG is
  compared pixel-for-pixel with the pinned original JPEG outside the union of
  the four proved poster masks.  The comparison must find **exactly zero**
  changed pixels.  This is the audit that a JPEG re-encode cannot pass: a
  quality-98 JPEG changes millions of pixels outside the masks.

Any problem raises ``CoverValidationError`` and makes the workflow fail before
``git add`` or ``git push``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from PIL import Image, ImageStat

WIDTH, HEIGHT = 700, 394
MIN_BYTES = 20_000
MIN_COLORS = 256
MIN_LUMA_STDDEV = 3.0
EXPECTED_COUNT = 83
FOLDER_ID_RE = re.compile(r"^[a-z0-9-]+$")
SCHEMA = "nuvio-general-live-publisher/expected-covers-png-v1"
IMAGE_FORMAT = "PNG"
IMAGE_SUFFIX = ".png"
MASK_SLOTS = ("snow", "robin", "dracula", "disney")
DEFAULT_INDEX = Path(__file__).resolve().parent / "expected_covers.json"


class CoverValidationError(RuntimeError):
    """The files that would be published are not all valid."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_expected(index: str | Path | None = None) -> dict[str, str]:
    """Return ``folder_id -> filename`` from the pinned expected index."""

    path = Path(index or DEFAULT_INDEX)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CoverValidationError(f"cannot read expected index {path}: {exc}") from exc

    if document.get("schema") != SCHEMA:
        raise CoverValidationError(f"unexpected expected-index schema in {path}")
    if document.get("format") != "png":
        raise CoverValidationError("expected index format must be png")
    if document.get("content_type") != "image/png":
        raise CoverValidationError("expected index content_type must be image/png")
    base_url = document.get("base_url")
    if not isinstance(base_url, str) or not base_url.startswith("https://"):
        raise CoverValidationError("expected index base_url must be a stable HTTPS URL")

    rows = document.get("covers")
    if not isinstance(rows, list) or len(rows) != EXPECTED_COUNT:
        found = len(rows) if isinstance(rows, list) else "non-list"
        raise CoverValidationError(
            f"expected index must list exactly {EXPECTED_COUNT} covers, found {found}"
        )

    expected: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise CoverValidationError("every expected cover must be an object")
        folder_id = row.get("folder_id")
        filename = row.get("file")
        url = row.get("url")
        if not isinstance(folder_id, str) or not FOLDER_ID_RE.match(folder_id):
            raise CoverValidationError(f"unsafe folder id in expected index: {folder_id!r}")
        if filename != f"{folder_id}{IMAGE_SUFFIX}":
            raise CoverValidationError(
                f"{folder_id}: filename must be {folder_id}{IMAGE_SUFFIX}"
            )
        if row.get("format") != "png":
            raise CoverValidationError(f"{folder_id}: row format must be png")
        if row.get("content_type") != "image/png":
            raise CoverValidationError(f"{folder_id}: row content_type must be image/png")
        if url != f"{base_url}/{filename}":
            raise CoverValidationError(f"{folder_id}: url does not match the base url")
        if folder_id in expected:
            raise CoverValidationError(f"duplicate folder id in expected index: {folder_id}")
        expected[folder_id] = filename

    if len(set(expected.values())) != EXPECTED_COUNT:
        raise CoverValidationError("expected filenames are not unique")
    return expected


def _validate_one(path: Path) -> None:
    if path.is_symlink():
        raise CoverValidationError(f"cover is a symlink: {path}")
    if not path.is_file():
        raise CoverValidationError(f"cover is not a regular file: {path}")
    if path.stat().st_size < MIN_BYTES:
        raise CoverValidationError(f"cover is suspiciously small: {path}")
    try:
        with Image.open(path) as image:
            image.load()
            if image.format != IMAGE_FORMAT:
                raise CoverValidationError(f"cover is not {IMAGE_FORMAT}: {path}")
            if image.mode != "RGB":
                raise CoverValidationError(
                    f"cover is not lossless RGB PNG (mode {image.mode}): {path}"
                )
            if image.size != (WIDTH, HEIGHT):
                raise CoverValidationError(
                    f"cover has wrong dimensions {image.size}: {path}"
                )
            colours = image.getcolors(maxcolors=WIDTH * HEIGHT)
            if colours is not None and len(colours) < MIN_COLORS:
                raise CoverValidationError(f"cover is missing image detail: {path}")
            luma = ImageStat.Stat(image.convert("L")).stddev[0]
            if luma < MIN_LUMA_STDDEV:
                raise CoverValidationError(f"cover is a near-flat placeholder: {path}")
    except CoverValidationError:
        raise
    except (OSError, ValueError) as exc:
        raise CoverValidationError(f"cover cannot be decoded: {path} ({exc})") from exc


class PixelProof:
    """Prove a published PNG is lossless outside the four proved poster masks.

    The pinned original JPEG is decoded by the same Pillow decoder used here.
    The integration's ``out/png`` is produced from that decoded source, so a
    correct PNG is exact outside the mask union.  A JPEG delivery copy is not:
    its DCT quantisation changes pixels across the whole canvas.
    """

    def __init__(self, assets: str | Path):
        self.assets = Path(assets)
        geometry_path = self.assets / "geometry.json"
        try:
            geometry = json.loads(geometry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CoverValidationError(
                f"cannot read pixel-proof geometry {geometry_path}: {exc}"
            ) from exc
        canvas = geometry.get("canvas")
        if canvas != [WIDTH, HEIGHT]:
            raise CoverValidationError(
                f"pixel-proof geometry canvas must be {WIDTH}x{HEIGHT}, got {canvas!r}"
            )

        mask_dir = self.assets / "masks"
        union = np.zeros((HEIGHT, WIDTH), dtype=bool)
        total = 0
        for slot in MASK_SLOTS:
            path = mask_dir / f"mask_{slot}.png"
            if not path.is_file():
                raise CoverValidationError(f"pixel-proof mask is missing: {path}")
            with Image.open(path) as image:
                image.load()
                if image.size != (WIDTH, HEIGHT):
                    raise CoverValidationError(
                        f"pixel-proof mask has wrong dimensions {image.size}: {path}"
                    )
                mask = np.asarray(image.convert("L")) > 127
            record = (geometry.get("mask_records") or {}).get(slot)
            if record:
                digest = sha256_file(path)
                if digest != record.get("sha256"):
                    raise CoverValidationError(
                        f"pixel-proof mask SHA-256 changed: {slot}"
                    )
                if int(mask.sum()) != record.get("pixels"):
                    raise CoverValidationError(
                        f"pixel-proof mask pixel count changed: {slot}"
                    )
            union |= mask
            total += int(mask.sum())
        if int(union.sum()) != total:
            raise CoverValidationError("pixel-proof masks overlap unexpectedly")
        self.union = union
        self.mask_pixels = int(union.sum())
        self.outside_pixels = int((~union).sum())
        self.source_dir = self.assets / "covers"

    def check(self, folder_id: str, published: Path) -> dict[str, Any]:
        source = self.source_dir / f"{folder_id}.jpg"
        if not source.is_file():
            raise CoverValidationError(
                f"{folder_id}: pinned original is missing for the pixel proof: {source}"
            )
        try:
            with Image.open(published) as image:
                image.load()
                if image.size != (WIDTH, HEIGHT):
                    raise CoverValidationError(
                        f"{folder_id}: published PNG dimensions are {image.size}"
                    )
                rendered = np.asarray(image.convert("RGB"))
            with Image.open(source) as image:
                image.load()
                if image.size != (WIDTH, HEIGHT):
                    raise CoverValidationError(
                        f"{folder_id}: pinned original dimensions are {image.size}"
                    )
                original = np.asarray(image.convert("RGB"))
        except CoverValidationError:
            raise
        except (OSError, ValueError) as exc:
            raise CoverValidationError(
                f"{folder_id}: pixel proof cannot decode an image ({exc})"
            ) from exc

        changed = np.any(rendered != original, axis=2)
        outside_changed = int((changed & ~self.union).sum())
        if outside_changed:
            raise CoverValidationError(
                f"{folder_id}: {outside_changed} pixels changed outside the proved "
                "poster masks"
            )
        return {
            "folder_id": folder_id,
            "outside_changed_pixels": 0,
            "mask_union_pixels": self.mask_pixels,
            "outside_pixels": self.outside_pixels,
        }


def validate_all(
    root: str | Path,
    index: str | Path | None = None,
    expected: dict[str, str] | None = None,
    *,
    assets: str | Path | None = None,
    require_pixel_proof: bool = False,
) -> list[Path]:
    """Validate ``root`` and return its files in expected-index order."""

    root = Path(root)
    expected = expected or load_expected(index)

    if assets is None and require_pixel_proof:
        assets = Path(__file__).resolve().parent / "assets"
    if require_pixel_proof and assets is None:
        raise CoverValidationError("pixel proof was required but no assets were supplied")

    proof = PixelProof(assets) if assets is not None else None

    if root.is_symlink():
        raise CoverValidationError(f"cover root is a symlink: {root}")
    if not root.is_dir():
        raise CoverValidationError(f"cover directory is missing: {root}")

    actual_entries = sorted(root.iterdir(), key=lambda path: path.name)
    directories = [path.name for path in actual_entries if path.is_dir()]
    if directories:
        raise CoverValidationError(
            "cover directory contains unexpected directories: " + ", ".join(directories)
        )

    actual = {path.name for path in actual_entries}
    wanted = set(expected.values())
    missing = sorted(wanted - actual)
    extra = sorted(actual - wanted)
    if missing:
        raise CoverValidationError("missing covers: " + ", ".join(missing[:8]))
    if extra:
        raise CoverValidationError(
            "unexpected files in cover directory: " + ", ".join(extra[:8])
        )

    checked: list[Path] = []
    for folder_id in sorted(expected):
        path = root / expected[folder_id]
        _validate_one(path)
        if proof is not None:
            proof.check(folder_id, path)
        checked.append(path)
    return checked


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate the published general live PNG cover directory."
    )
    parser.add_argument(
        "root",
        nargs="?",
        default=str(Path(__file__).resolve().parent / "covers"),
        help="cover directory to validate (default: ./covers beside this script)",
    )
    parser.add_argument("--index", default=None, help="expected covers index JSON")
    parser.add_argument(
        "--assets",
        default=None,
        help="integration assets directory for the outside-mask pixel proof",
    )
    parser.add_argument(
        "--require-pixel-proof",
        action="store_true",
        help="fail unless every PNG is exact outside the proved poster masks",
    )
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        checked = validate_all(
            args.root,
            index=args.index,
            assets=args.assets,
            require_pixel_proof=args.require_pixel_proof,
        )
    except CoverValidationError as exc:
        print(f"Cover validation failed: {exc}", file=__import__("sys").stderr)
        return 1

    if not args.quiet:
        for path in checked:
            print(path)
    print(f"Validated {len(checked)} published general live PNG covers.")
    if args.assets is not None or args.require_pixel_proof:
        print("Pixel proof PASS: 0 pixels changed outside the proved poster masks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
