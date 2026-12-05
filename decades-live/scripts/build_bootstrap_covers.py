#!/usr/bin/env python3
"""Seed the ten published PNG covers from the original design covers.

The published set uses one stable ``.png`` URL per decade. Replaced covers are
lossless composites and preserved covers are kept byte-for-byte, so a single
extension keeps both profiles' URLs stable across runs. Seeding encodes each
original JPEG to PNG without resizing or colour changes; the script proves the
decoded pixels are identical before writing anything and records the hashes in
``originals/manifest.json``.

Run once when preparing the package. The scheduled refresh never calls it.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

PACKAGE_DIR = Path(__file__).resolve().parents[1]
ORIGINALS = PACKAGE_DIR / "originals"
COVERS = PACKAGE_DIR / "covers"
DECADES = list(range(1930, 2030, 10))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    COVERS.mkdir(parents=True, exist_ok=True)
    records = []
    for year in DECADES:
        source = ORIGINALS / f"folder-dc-{year}.jpg"
        data = source.read_bytes()
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape != (394, 700, 3):
            raise SystemExit(f"original cover is not 700x394: {source}")
        ok, encoded = cv2.imencode(".png", image)
        if not ok:
            raise SystemExit(f"could not encode {year}")
        png = encoded.tobytes()
        decoded = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        if decoded is None or not np.array_equal(decoded, image):
            raise SystemExit(f"{year}: PNG round-trip changed pixels")
        destination = COVERS / f"folder-dc-{year}.png"
        destination.write_bytes(png)
        records.append(
            {
                "decade": f"{year}s",
                "original_file": source.name,
                "original_sha256": sha256_bytes(data),
                "original_pixels_sha256": sha256_bytes(np.ascontiguousarray(image).tobytes()),
                "width": int(image.shape[1]),
                "height": int(image.shape[0]),
                "cover_file": destination.name,
                "cover_sha256": sha256_bytes(png),
                "pixels_identical_to_original": True,
            }
        )
        print(f"{year}: {destination.name} {len(png)} bytes")
    manifest = {
        "version": 1,
        "note": (
            "Bootstrap published covers. Each PNG is a lossless, pixel-identical encoding "
            "of the corresponding original design cover; layout is untouched."
        ),
        "decades": records,
    }
    (ORIGINALS / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
