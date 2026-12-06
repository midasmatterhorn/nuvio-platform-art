"""Proved four-slot geometry and compositing primitives.

The numbers and algorithms are the ones proved in ``work/decade-mask-proof`` and
shipped by ``work/general-cover-masks``.  They are copied here so this package
is standalone; the upstream files are never imported at runtime and never
modified.

Contract: only pixels inside an *applied* slot mask may change.  The folder
label block, the orange dot, the left fade, the tile borders and every other
poster are outside those masks or explicitly protected.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping

import cv2
import numpy as np

from . import paths

IMAGE_W, IMAGE_H = 700, 394
ROTATION_DEG = -21.9
CORNER_RADIUS = 8.0


@dataclass(frozen=True)
class Tile:
    id: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
        }


# Rectified-space rounded rectangles, copied from the proof.
TILES: dict[str, Tile] = {
    "snow": Tile("snow", 352.3, -35.0, 500.9, 187.9),
    "robin": Tile("robin", 352.5, 201.7, 501.0, 424.5),
    "dracula": Tile("dracula", 514.8, 265.0, 677.5, 488.4),
    "disney": Tile("disney", 352.5, 439.0, 501.0, 685.0),
}
SLOTS: tuple[str, ...] = ("snow", "robin", "dracula", "disney")

# Edge probes exactly as in the proof transfer test.
EDGES: dict[str, list[tuple[str, str, int, int, float]]] = {
    "robin": [
        ("left", "v", 220, 420, 352.5),
        ("right", "v", 220, 420, 501.0),
        ("top", "h", 365, 490, 201.7),
        ("bottom", "h", 365, 490, 424.5),
    ],
    "dracula": [
        ("left", "v", 285, 465, 514.8),
        ("right", "v", 285, 465, 677.5),
        ("top", "h", 525, 665, 265.0),
        ("bottom", "h", 525, 665, 488.4),
    ],
    "snow": [
        ("left", "v", 100, 180, 352.3),
        ("right", "v", 100, 180, 500.9),
        ("bottom", "h", 365, 490, 187.9),
    ],
    "disney": [
        ("left", "v", 455, 530, 352.5),
        ("right", "v", 455, 530, 501.0),
        ("top", "h", 455, 530, 439.0),
    ],
}

# Regions that must never be painted: the English folder label, orange dot and
# glow, plus the left-most background/fade strip.
PROTECTED_RECTS: tuple[tuple[int, int, int, int], ...] = (
    (0, 310, 345, 394),
    (0, 0, 60, 394),
)
LEFT_FADE_U = 350.0

APPLY_STATUSES = ("proved", "proved_weak", "internal_edge_outlier")
ERODE_BY_STATUS = {"proved": 1, "proved_weak": 2, "internal_edge_outlier": 2}
STRICT_APPLY_STATUSES = ("proved", "proved_weak")

# Only these statuses are allowed to paint.  ``unproved`` always preserves the
# original tile.
SKIP_REASONS = {
    "unproved": "slot geometry not proved",
    "protected": "mask intersects label/fade area",
    "missing_poster": "no selected poster for this slot",
    "invalid_poster": "downloaded poster failed validation",
    "folder_kept": "folder has no verified eligible poster set",
}


def sha256_bytes(array: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(array).tobytes()).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@lru_cache(maxsize=1)
def geometry_config() -> dict[str, Any]:
    return json.loads(paths.GEOMETRY_CONFIG.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def affine() -> tuple[np.ndarray, np.ndarray, int, int]:
    """Source -> rectified affine and its inverse for a 700x394 cover."""

    center = (IMAGE_W / 2.0, IMAGE_H / 2.0)
    matrix = cv2.getRotationMatrix2D(center, ROTATION_DEG, 1.0)
    cos_a, sin_a = abs(matrix[0, 0]), abs(matrix[0, 1])
    rect_w = int(IMAGE_H * sin_a + IMAGE_W * cos_a)
    rect_h = int(IMAGE_H * cos_a + IMAGE_W * sin_a)
    matrix[0, 2] += rect_w / 2.0 - center[0]
    matrix[1, 2] += rect_h / 2.0 - center[1]
    return matrix, cv2.invertAffineTransform(matrix), rect_w, rect_h


M, MINV, RECT_W, RECT_H = affine()


def rectify(image: np.ndarray) -> np.ndarray:
    return cv2.warpAffine(
        image, M, (RECT_W, RECT_H), flags=cv2.INTER_CUBIC, borderValue=(0, 0, 0)
    )


def unrectify(image: np.ndarray) -> np.ndarray:
    return cv2.warpAffine(
        image, MINV, (IMAGE_W, IMAGE_H), flags=cv2.INTER_CUBIC, borderValue=(0, 0, 0)
    )


def to_rect(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    u = M[0, 0] * x + M[0, 1] * y + M[0, 2]
    v = M[1, 0] * x + M[1, 1] * y + M[1, 2]
    return u, v


def load_masks(erode: int = 0) -> dict[str, np.ndarray]:
    """Load the four proved masks as boolean arrays in 700x394 space."""

    masks: dict[str, np.ndarray] = {}
    for slot in SLOTS:
        path = paths.MASKS / f"mask_{slot}.png"
        mask = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise RuntimeError(f"cannot read mask {path}")
        if mask.shape != (IMAGE_H, IMAGE_W):
            raise RuntimeError(f"unexpected mask shape {mask.shape} for {path}")
        binary = mask > 127
        if erode > 0:
            binary = cv2.erode(
                binary.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=erode
            ).astype(bool)
        masks[slot] = binary
    return masks


def union_mask(masks: Mapping[str, np.ndarray]) -> np.ndarray:
    union = np.zeros((IMAGE_H, IMAGE_W), dtype=bool)
    for mask in masks.values():
        union |= mask
    return union


def protected_mask() -> np.ndarray:
    mask = np.zeros((IMAGE_H, IMAGE_W), dtype=bool)
    for x0, y0, x1, y1 in PROTECTED_RECTS:
        mask[y0:y1, x0:x1] = True
    return mask


def label_mask() -> np.ndarray:
    """The label/dot block only (kept separate for reporting)."""

    mask = np.zeros((IMAGE_H, IMAGE_W), dtype=bool)
    mask[310:394, 0:345] = True
    return mask


def left_fade_mask() -> np.ndarray:
    yy, xx = np.mgrid[0:IMAGE_H, 0:IMAGE_W]
    u, _ = to_rect(xx.astype(np.float64), yy.astype(np.float64))
    return u < LEFT_FADE_U


def measure_edge(
    gx: np.ndarray,
    gy: np.ndarray,
    orientation: str,
    start: int,
    end: int,
    guess: float,
    window: int = 4,
) -> tuple[float, float, float]:
    if orientation == "v":
        profile = gx[start:end, int(guess) - window : int(guess) + window + 1].mean(0)
        offset = int(guess) - window
    else:
        profile = gy[int(guess) - window : int(guess) + window + 1, start:end].mean(1)
        offset = int(guess) - window
    index = int(np.argmax(profile))
    peak = float(profile[index])
    base = float(np.median(profile)) + 1e-6
    position = offset + index
    if 0 < index < len(profile) - 1:
        y0, y1, y2 = profile[index - 1], profile[index], profile[index + 1]
        denominator = y0 - 2.0 * y1 + y2
        if denominator != 0:
            position += float(0.5 * (y0 - y2) / denominator)
    return position, peak, peak / base


def measure_slots(gray_rect: np.ndarray) -> dict[str, list[dict[str, Any]]]:
    gx = np.abs(cv2.Sobel(gray_rect, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray_rect, cv2.CV_32F, 0, 1, ksize=3))
    measured: dict[str, list[dict[str, Any]]] = {}
    for slot, edges in EDGES.items():
        rows = []
        for name, orientation, start, end, guess in edges:
            position, peak, snr = measure_edge(gx, gy, orientation, start, end, guess)
            rows.append(
                {
                    "edge": name,
                    "declared": guess,
                    "measured": round(position, 2),
                    "delta": round(position - guess, 2),
                    "snr": round(snr, 2),
                    "peak": round(peak, 2),
                    "weak": bool(snr < 2.0),
                }
            )
        measured[slot] = rows
    return measured


def slot_status(rows: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Classify one slot from its reliable edge measurements.

    ``proved``                  three or more reliable edges, all within 2 px.
    ``proved_weak``             exactly two reliable edges, both within 2 px.
    ``internal_edge_outlier``   at least two reliable edges, all within 5 px,
                                at most one outside 2 px, and at least one
                                within 2 px.  Visually checked upstream to be
                                an internal poster border, not a tile shift.
    ``unproved``                anything else; the slot is preserved.
    """

    reliable = [row for row in rows if not row["weak"]]
    deltas = [abs(row["delta"]) for row in reliable]
    within_two = sum(1 for delta in deltas if delta <= 2.0)
    worst = max(deltas) if deltas else 999.0
    info = {
        "reliable_edges": len(reliable),
        "weak_edges": len(rows) - len(reliable),
        "within_2px": within_two,
        "max_reliable_delta": round(worst, 2) if deltas else None,
    }
    if len(reliable) >= 3 and worst <= 2.0:
        return "proved", info
    if len(reliable) == 2 and worst <= 2.0:
        return "proved_weak", info
    if (
        len(reliable) >= 2
        and worst <= 5.0
        and within_two >= len(reliable) - 1
        and within_two >= 1
    ):
        return "internal_edge_outlier", info
    return "unproved", info


def slot_report(gray_rect: np.ndarray, strict: bool = False) -> dict[str, dict[str, Any]]:
    """Measure every slot and return status, edges and applicability."""

    rows = measure_slots(gray_rect)
    out: dict[str, dict[str, Any]] = {}
    for slot in SLOTS:
        status, info = slot_status(rows[slot])
        applies = status in (STRICT_APPLY_STATUSES if strict else APPLY_STATUSES)
        out[slot] = {
            "status": status,
            **info,
            "edges": rows[slot],
            "geometry_ok": applies,
        }
    return out


def slot_mask(slot: str, status: str) -> np.ndarray:
    if status not in ERODE_BY_STATUS:
        raise ValueError(f"slot {slot} has no paintable status {status!r}")
    return load_masks(erode=ERODE_BY_STATUS[status])[slot]


def mask_guard(slot: str, status: str) -> tuple[bool, str | None]:
    mask = slot_mask(slot, status)
    if (mask & protected_mask()).any():
        return False, "mask intersects protected/label area"
    if (mask & left_fade_mask()).any():
        return False, "mask intersects left fade"
    return True, None


def fit_poster(poster: np.ndarray, tile: Tile) -> np.ndarray:
    """Cover-fit a poster to the tile's full rectified pixel rectangle."""

    target_w = max(1, int(round(tile.width)))
    target_h = max(1, int(round(tile.height)))
    poster_h, poster_w = poster.shape[:2]
    scale = max(target_w / float(poster_w), target_h / float(poster_h))
    resized_w = max(1, int(math.ceil(poster_w * scale)))
    resized_h = max(1, int(math.ceil(poster_h * scale)))
    interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    resized = cv2.resize(poster, (resized_w, resized_h), interpolation=interpolation)
    x0 = max(0, (resized_w - target_w) // 2)
    # Keep slightly more of the top (billing/title) than the bottom.
    y0 = max(0, int(round((resized_h - target_h) * 0.45)))
    x0 = min(x0, max(0, resized_w - target_w))
    y0 = min(y0, max(0, resized_h - target_h))
    crop = resized[y0 : y0 + target_h, x0 : x0 + target_w]
    if crop.shape[0] != target_h or crop.shape[1] != target_w:
        crop = cv2.resize(crop, (target_w, target_h), interpolation=cv2.INTER_CUBIC)
    return crop


def render_slot(
    destination: np.ndarray,
    mask: np.ndarray,
    tile: Tile,
    poster: np.ndarray,
) -> int:
    """Paint masked original-space pixels from a poster fitted to the tile."""

    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return 0
    u, v = to_rect(xs.astype(np.float64), ys.astype(np.float64))
    fitted = fit_poster(poster, tile)
    target_h, target_w = fitted.shape[:2]
    px = np.clip((u - tile.x0) / tile.width, 0.0, 1.0) * (target_w - 1)
    py = np.clip((v - tile.y0) / tile.height, 0.0, 1.0) * (target_h - 1)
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
    destination[ys, xs] = sampled
    return int(len(xs))


def dhash(image: np.ndarray, size: int = 8) -> int:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    small = cv2.resize(gray, (size + 1, size), interpolation=cv2.INTER_AREA)
    bits = small[:, 1:] > small[:, :-1]
    value = 0
    for bit in bits.flatten():
        value = (value << 1) | int(bit)
    return value


def hamming(a: int, b: int) -> int:
    return int((a ^ b).bit_count())


def validate_geometry() -> dict[str, Any]:
    """Prove that the vendored geometry and masks still match the proof.

    This is intentionally independent of rendering.  It fails closed if a mask
    was replaced, resized, made non-disjoint, or moved into a protected zone.
    """

    config = geometry_config()
    errors: list[str] = []
    if config.get("rotation_deg") != ROTATION_DEG:
        errors.append("rotation_deg differs from the proved constant")
    if config.get("canvas") != [IMAGE_W, IMAGE_H]:
        errors.append("canvas differs from 700x394")
    if config.get("left_fade_u") != LEFT_FADE_U:
        errors.append("left_fade_u differs from the proved constant")
    if tuple(tuple(rect) for rect in config.get("protected_rects", [])) != PROTECTED_RECTS:
        errors.append("protected rectangles differ from the proved constants")
    for slot in SLOTS:
        expected = config.get("slots", {}).get(slot)
        if expected != TILES[slot].as_dict():
            errors.append(f"{slot}: tile geometry differs from the proved rectangle")

    raw_masks = load_masks(erode=0)
    protected = protected_mask()
    fade = left_fade_mask()
    union = union_mask(raw_masks)
    total = sum(int(raw_masks[slot].sum()) for slot in SLOTS)
    for slot in SLOTS:
        path = paths.MASKS / f"mask_{slot}.png"
        digest = sha256_file(path)
        record = config.get("mask_records", {}).get(slot, {})
        if digest != record.get("sha256"):
            errors.append(f"{slot}: mask sha256 does not match the pinned proof")
        if int(raw_masks[slot].sum()) != record.get("pixels"):
            errors.append(f"{slot}: mask pixel count does not match the pinned proof")
        if int((raw_masks[slot] & protected).sum()):
            errors.append(f"{slot}: mask intersects the label/fade safe area")
        if int((raw_masks[slot] & fade).sum()):
            errors.append(f"{slot}: mask intersects the left fade")
    if int(union.sum()) != total:
        errors.append("mask union is not disjoint")

    return {
        "result": "PASS" if not errors else "FAIL",
        "errors": errors,
        "canvas": [IMAGE_W, IMAGE_H],
        "rotation_deg": ROTATION_DEG,
        "slots": {slot: TILES[slot].as_dict() for slot in SLOTS},
        "mask_pixels": {slot: int(raw_masks[slot].sum()) for slot in SLOTS},
        "mask_union_pixels": int(union.sum()),
        "mask_union_fraction_of_canvas": round(float(union.sum()) / (IMAGE_W * IMAGE_H), 4),
        "masks_disjoint": int(union.sum()) == total,
        "protected_rects": [list(rect) for rect in PROTECTED_RECTS],
        "label_guard_pixels": int(label_mask().sum()),
        "left_fade_pixels": int(fade.sum()),
    }


def iter_slots() -> Iterable[str]:
    return SLOTS
