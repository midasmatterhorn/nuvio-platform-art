"""Masked poster compositing for the four editorial covers.

The geometry is the corrected English decades proof: a -21.9 degree collage
rotation, four rounded tile rectangles in rectified space, and binary masks in
original 700x394 space.  A 1400x788 cover (Top Picks) uses the same masks
scaled exactly 2x; edge measurements on the shipped file support that.

Only pixels inside a proved mask are ever written.  Every pixel outside the
mask union is preserved byte-for-byte in the canonical PNG.
"""
from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np

from .config import (
    CANONICAL_H,
    CANONICAL_W,
    MASKS_DIR,
    MASK_ERODE_PX,
    ROTATION_DEG,
    SLOT_ORDER,
    TILES,
    ContractError,
)


def affine(width: int, height: int) -> np.ndarray:
    """Source -> rectified affine for a cover of this size."""
    center = (width / 2.0, height / 2.0)
    matrix = cv2.getRotationMatrix2D(center, ROTATION_DEG, 1.0)
    cos_a, sin_a = abs(matrix[0, 0]), abs(matrix[0, 1])
    rect_w = int(height * sin_a + width * cos_a)
    rect_h = int(height * cos_a + width * sin_a)
    matrix[0, 2] += rect_w / 2.0 - center[0]
    matrix[1, 2] += rect_h / 2.0 - center[1]
    return matrix


def load_mask(slot: str, width: int, height: int) -> np.ndarray:
    """Load one proved mask at the output resolution."""
    path = MASKS_DIR / f"mask_{slot}.png"
    mask = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if mask is None:
        raise ContractError(f"cannot read mask {slot}")
    if mask.shape != (CANONICAL_H, CANONICAL_W):
        raise ContractError(f"mask {slot} has an unexpected shape")
    if (width, height) != (CANONICAL_W, CANONICAL_H):
        mask = cv2.resize(mask, (width, height), interpolation=cv2.INTER_LINEAR)
    return mask > 127


def masks_for(width: int, height: int) -> dict[str, np.ndarray]:
    return {slot: load_mask(slot, width, height) for slot in SLOT_ORDER}


def union_mask(masks: dict[str, np.ndarray]) -> np.ndarray:
    union = np.zeros(next(iter(masks.values())).shape, dtype=bool)
    for mask in masks.values():
        union |= mask
    return union


def protected_mask(width: int, height: int) -> np.ndarray:
    """Coarse reference rectangle (kept for diagnostics only)."""
    scale = width // CANONICAL_W
    mask = np.zeros((height, width), dtype=bool)
    for x0, y0, x1, y1 in (
        (0, 290, 352, 394),
        (0, 0, 60, 394),
    ):
        mask[y0 * scale : y1 * scale, x0 * scale : x1 * scale] = True
    return mask


def label_mask(image_bgr: np.ndarray) -> np.ndarray:
    """Detect the actual white title glyphs and orange dot in the safe area.

    A coarse rectangle would incorrectly flag the diagonal corner of a poster
    tile.  The contract is narrower and stronger: no *title or dot pixel* may
    ever be painted.
    """
    height, width = image_bgr.shape[:2]
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    b, g, r = cv2.split(image_bgr)
    if width == CANONICAL_W:
        area = np.zeros((height, width), dtype=bool)
        area[290:394, 0:352] = True
    else:
        area = np.zeros((height, width), dtype=bool)
        area[520:788, 0:680] = True
    bright = (gray > 165) & area
    orange = (r > 180) & (g > 110) & (g < 215) & (b < 90) & area
    return bright | orange


def _fit_poster(poster: np.ndarray, tile_w: int, tile_h: int) -> np.ndarray:
    """Cover-fit a poster to a tile rectangle, biased slightly to the top."""
    ph, pw = poster.shape[:2]
    scale = max(tile_w / float(pw), tile_h / float(ph))
    rw = max(1, int(math.ceil(pw * scale)))
    rh = max(1, int(math.ceil(ph * scale)))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    resized = cv2.resize(poster, (rw, rh), interpolation=interp)
    x0 = min(max(0, (rw - tile_w) // 2), max(0, rw - tile_w))
    y0 = min(max(0, int(round((rh - tile_h) * 0.45))), max(0, rh - tile_h))
    crop = resized[y0 : y0 + tile_h, x0 : x0 + tile_w]
    if crop.shape[0] != tile_h or crop.shape[1] != tile_w:
        crop = cv2.resize(crop, (tile_w, tile_h), interpolation=cv2.INTER_CUBIC)
    return crop


def paint_slot(
    canvas: np.ndarray,
    mask: np.ndarray,
    slot: str,
    poster: np.ndarray,
    *,
    erode: int = MASK_ERODE_PX,
) -> int:
    """Paint one proved slot and return the number of changed pixels."""
    if slot not in TILES:
        raise ContractError(f"unknown slot {slot}")
    height, width = canvas.shape[:2]
    if mask.shape != (height, width):
        raise ContractError("mask and canvas shapes differ")
    usable = mask
    if erode > 0:
        usable = cv2.erode(
            usable.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=erode
        ).astype(bool)

    ys, xs = np.nonzero(usable)
    if len(xs) == 0:
        return 0

    scale = width / float(CANONICAL_W)
    tile = TILES[slot]
    tile_w = max(1, int(round((tile[2] - tile[0]) * scale)))
    tile_h = max(1, int(round((tile[3] - tile[1]) * scale)))
    fitted = _fit_poster(poster, tile_w, tile_h)

    matrix = affine(width, height)
    u = matrix[0, 0] * xs + matrix[0, 1] * ys + matrix[0, 2]
    v = matrix[1, 0] * xs + matrix[1, 1] * ys + matrix[1, 2]
    px = np.clip((u - tile[0] * scale) / float(tile_w), 0.0, 1.0) * (tile_w - 1)
    py = np.clip((v - tile[1] * scale) / float(tile_h), 0.0, 1.0) * (tile_h - 1)

    sampled = np.empty((len(xs), 3), dtype=np.uint8)
    chunk = 20000
    for start in range(0, len(xs), chunk):
        end = min(start + chunk, len(xs))
        mx = px[start:end].astype(np.float32).reshape(1, -1)
        my = py[start:end].astype(np.float32).reshape(1, -1)
        sampled[start:end] = cv2.remap(
            fitted,
            mx,
            my,
            interpolation=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        ).reshape(-1, 3)

    before = canvas[ys, xs].copy()
    canvas[ys, xs] = sampled
    return int(np.count_nonzero(np.any(before != canvas[ys, xs], axis=1)))


def compose(
    current_bgr: np.ndarray,
    posters_bgr: dict[str, np.ndarray],
) -> tuple[np.ndarray, dict]:
    """Return a new BGR canvas and per-slot paint statistics.

    ``posters_bgr`` must contain exactly the four proved slots.
    """
    height, width = current_bgr.shape[:2]
    masks = masks_for(width, height)
    missing = [slot for slot in SLOT_ORDER if slot not in posters_bgr]
    if missing:
        raise ContractError(f"missing posters for slots: {missing}")
    protected = label_mask(current_bgr)
    for slot, mask in masks.items():
        overlap = int(np.count_nonzero(mask & protected))
        if overlap:
            raise ContractError(f"mask {slot} intersects the title/dot pixels")

    canvas = current_bgr.copy()
    stats = {}
    for slot in SLOT_ORDER:
        changed = paint_slot(canvas, masks[slot], slot, posters_bgr[slot])
        stats[slot] = {"changed_pixels": changed, "mask_pixels": int(masks[slot].sum())}

    outside = ~union_mask(masks)
    differing = int(np.count_nonzero(np.any(canvas[outside] != current_bgr[outside], axis=1)))
    if differing:
        raise ContractError(f"compositing changed {differing} pixels outside the masks")
    stats["outside_mask_differing_pixels"] = 0
    return canvas, stats


def decode_image(data: bytes) -> np.ndarray:
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ContractError("poster payload is not a decodable image")
    return image


def encode_png(image_bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", image_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 6])
    if not ok:
        raise ContractError("PNG encoding failed")
    return buf.tobytes()


def encode_jpeg(image_bgr: np.ndarray, quality: int = 98) -> bytes:
    """Encode with Pillow at 4:4:4 to keep outside-mask drift small."""
    import io

    from PIL import Image

    rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(
        buffer,
        format="JPEG",
        quality=quality,
        subsampling=0,
        optimize=True,
    )
    return buffer.getvalue()
