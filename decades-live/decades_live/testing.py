"""Test-only helpers.

The scheduled refresh never imports this module. The tests build a fresh
bootstrap set from the immutable originals so they never depend on whatever the
live ``covers/`` directory currently contains. A published decade can be a
trending composite, so using the live tree as test input would make the suite
fail after a successful refresh.
"""
from __future__ import annotations

from pathlib import Path

import cv2

from .selection import ORIGINALS_DIR


def build_bootstrap_covers(
    destination: str | Path,
    originals_dir: str | Path | None = None,
) -> Path:
    """Encode every original design cover to a lossless PNG in ``destination``."""
    root = Path(originals_dir) if originals_dir is not None else ORIGINALS_DIR
    target = Path(destination)
    target.mkdir(parents=True, exist_ok=True)
    for year in range(1930, 2030, 10):
        source = root / f"folder-dc-{year}.jpg"
        image = cv2.imread(str(source), cv2.IMREAD_COLOR)
        if image is None or image.shape != (394, 700, 3):
            raise RuntimeError(f"original cover is not 700x394: {source}")
        ok, encoded = cv2.imencode(".png", image)
        if not ok:
            raise RuntimeError(f"could not encode {year}")
        (target / f"folder-dc-{year}.png").write_bytes(encoded.tobytes())
    return target


__all__ = ["build_bootstrap_covers"]
