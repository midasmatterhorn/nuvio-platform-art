"""Verified four-slot Decades mask geometry, self-contained.

Provenance
----------
The constants below are the measured geometry from
``work/decade-mask-proof/scripts/common.py`` (1930s proof, corrected pass):

* collage rotation ``-21.9 deg``;
* rounded-corner radius ``8.0`` rectified px;
* the four strict proof tiles ``snow``, ``robin``, ``dracula``, ``disney``;
* the verified 1970 local fix: the Snow tile bottom is ``183.0`` instead of
  ``187.9`` (``-4.9 px``).

The affine matrix is reproduced from first principles instead of reading the
1930s JPEG, so this module has no runtime dependency on the proof directory.
``tests/test_masks.py`` compares the generated masks byte-for-byte against the
saved proof masks in ``work/decade-mask-proof/masks/`` and asserts the exact
pixel counts (95,058 shared; 94,331 for the 1970 fix).

Only the four strict slots are ever written. The left column (Wizard,
Casablanca) is deliberately absent because its fade is baked into the flattened
JPEG; ``fade_zone_mask`` guards that region.
"""
from __future__ import annotations

import functools
import hashlib
import math
from dataclasses import dataclass, replace

import numpy as np

COVER_W = 700
COVER_H = 394
ROTATION_DEG = -21.9
CORNER_RADIUS = 8.0
RECTIFIED_W = 796
RECTIFIED_H = 626

# The only slots the mask proof defends. Order is also the deterministic
# poster-to-slot assignment order used by the renderer.
SLOT_ORDER: tuple[str, ...] = ("snow", "robin", "dracula", "disney")

# The left-to-right fade is baked into the flattened cover. The proof's rule is
# "rectified x < 350 is the first column / fade zone". No proof mask may touch it.
FADE_ZONE_MAX_U = 350.0

# Verified per-cover fix. Only the 1970s Snow tile needs a different bottom edge.
SNOW_BOTTOM_1970 = 183.0
SNOW_BOTTOM_SHARED = 187.9

SHARED_MASK_PIXELS = 95_058
SNOW_FIX_MASK_PIXELS = 94_331
SHARED_MASK_FRACTION = SHARED_MASK_PIXELS / (COVER_W * COVER_H)
SNOW_FIX_MASK_FRACTION = SNOW_FIX_MASK_PIXELS / (COVER_W * COVER_H)


class MaskInvariantError(RuntimeError):
    """Raised when the verification-derived mask geometry is not as expected."""


@dataclass(frozen=True)
class Tile:
    id: str
    title: str
    x0: float
    y0: float
    x1: float
    y1: float
    tier: str
    note: str


# Exact rectified-space coordinates from the mask proof. Do not round these:
# the fractional edges are what make the raster masks match the saved proof.
TILES: dict[str, Tile] = {
    "snow": Tile(
        "snow",
        "Snow White and the Seven Dwarfs (1937)",
        352.3,
        -35.0,
        500.9,
        SNOW_BOTTOM_SHARED,
        "B",
        "top clipped by canvas; left/right/bottom edges measured",
    ),
    "robin": Tile(
        "robin",
        "The Adventures of Robin Hood (1938)",
        352.5,
        201.7,
        501.0,
        424.5,
        "A",
        "fully inside canvas; four edges measured",
    ),
    "dracula": Tile(
        "dracula",
        "Dracula (1931)",
        514.8,
        265.0,
        677.5,
        488.4,
        "A",
        "fully inside canvas; top/bottom edges low contrast",
    ),
    "disney": Tile(
        "disney",
        "Walt Disney showcase still",
        352.5,
        439.0,
        501.0,
        685.0,
        "B",
        "bottom clipped by canvas; left/right/top edges measured",
    ),
}


def normalize_decade(decade: str | int) -> str:
    """Return a four-digit decade year from ``1970``, ``"1970"`` or ``"1970s"``."""
    text = str(decade).strip()
    if text.endswith("s"):
        text = text[:-1]
    if len(text) != 4 or not text.isdigit():
        raise ValueError(f"not a decade: {decade!r}")
    year = int(text)
    if year % 10:
        raise ValueError(f"not a decade boundary: {decade!r}")
    return text


def decade_year(decade: str | int) -> int:
    return int(normalize_decade(decade))


def _affine_matrix() -> np.ndarray:
    """Reproduce ``cv2.getRotationMatrix2D((w/2,h/2), -21.9, 1)`` then centre-shift.

    This is exactly the matrix used by ``decade-mask-proof/scripts/common.py``;
    the test suite asserts the generated masks equal the saved proof masks.
    """
    angle = math.radians(ROTATION_DEG)
    cx, cy = COVER_W / 2.0, COVER_H / 2.0
    a, b = math.cos(angle), math.sin(angle)
    matrix = np.array(
        [[a, b, (1 - a) * cx - b * cy], [-b, a, b * cx + (1 - a) * cy]],
        dtype=np.float64,
    )
    rw = int(COVER_H * abs(b) + COVER_W * abs(a))
    rh = int(COVER_H * abs(a) + COVER_W * abs(b))
    if (rw, rh) != (RECTIFIED_W, RECTIFIED_H):  # pragma: no cover - invariant guard
        raise MaskInvariantError(f"unexpected rectified canvas {rw}x{rh}")
    matrix[0, 2] += rw / 2.0 - cx
    matrix[1, 2] += rh / 2.0 - cy
    return matrix


@functools.lru_cache(maxsize=1)
def affine_matrix() -> np.ndarray:
    """Cached source->rectified affine matrix (read-only)."""
    matrix = _affine_matrix()
    matrix.setflags(write=False)
    return matrix


def to_rect(u: np.ndarray | None = None, v: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Map source pixel coordinates to rectified coordinates.

    ``to_rect(x, y)`` returns ``(u, v)``. ``to_rect()`` builds the full grid.
    """
    if u is None or v is None:
        yy, xx = np.mgrid[0:COVER_H, 0:COVER_W]
        u, v = xx.astype(np.float64), yy.astype(np.float64)
    matrix = affine_matrix()
    return (
        matrix[0, 0] * u + matrix[0, 1] * v + matrix[0, 2],
        matrix[1, 0] * u + matrix[1, 1] * v + matrix[1, 2],
    )


def rounded_rect_mask(
    tile: Tile,
    shape: tuple[int, int] = (COVER_H, COVER_W),
    radius: float = CORNER_RADIUS,
) -> np.ndarray:
    """Boolean mask of source pixel centres inside the tile's rounded rectangle."""
    height, width = shape
    if (height, width) != (COVER_H, COVER_W):  # pragma: no cover - invariant guard
        raise MaskInvariantError(f"unexpected cover shape {shape}; expected {(COVER_H, COVER_W)}")
    u, v = to_rect()
    x0, y0, x1, y1 = tile.x0, tile.y0, tile.x1, tile.y1
    r = radius

    inside = (u >= x0) & (u <= x1) & (v >= y0) & (v <= y1)
    tl = (u < x0 + r) & (v < y0 + r)
    tr = (u > x1 - r) & (v < y0 + r)
    bl = (u < x0 + r) & (v > y1 - r)
    br = (u > x1 - r) & (v > y1 - r)
    corners = (
        (tl & (((u - (x0 + r)) ** 2 + (v - (y0 + r)) ** 2) <= r * r))
        | (tr & (((u - (x1 - r)) ** 2 + (v - (y0 + r)) ** 2) <= r * r))
        | (bl & (((u - (x0 + r)) ** 2 + (v - (y1 - r)) ** 2) <= r * r))
        | (br & (((u - (x1 - r)) ** 2 + (v - (y1 - r)) ** 2) <= r * r))
    )
    inside &= ~(tl | tr | bl | br) | corners
    mask = np.ascontiguousarray(inside, dtype=bool)
    mask.setflags(write=False)
    return mask


def tile_for(decade: str | int, slot: str) -> Tile:
    """Return the tile for one slot, applying the verified 1970 Snow fix."""
    if slot not in TILES:
        raise KeyError(slot)
    tile = TILES[slot]
    if normalize_decade(decade) == "1970" and slot == "snow":
        tile = replace(tile, y1=SNOW_BOTTOM_1970)
    return tile


@functools.lru_cache(maxsize=16)
def _mask_set(decade: str) -> tuple[tuple[str, np.ndarray], ...]:
    decade = normalize_decade(decade)
    return tuple((slot, rounded_rect_mask(tile_for(decade, slot))) for slot in SLOT_ORDER)


def masks_for(decade: str | int) -> dict[str, np.ndarray]:
    """Return the four strict masks (read-only arrays) for a decade."""
    return dict(_mask_set(normalize_decade(str(decade))))


def union_mask(decade: str | int) -> np.ndarray:
    masks = masks_for(decade)
    union = np.zeros((COVER_H, COVER_W), dtype=bool)
    for slot in SLOT_ORDER:
        union |= masks[slot]
    union.setflags(write=False)
    return union


def fade_zone_mask() -> np.ndarray:
    """True where the rectified x coordinate is inside the baked left fade zone."""
    u, _ = to_rect()
    mask = np.ascontiguousarray(u < FADE_ZONE_MAX_U, dtype=bool)
    mask.setflags(write=False)
    return mask


def sha256_bytes(array: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(array).tobytes()).hexdigest()


def mask_report(decade: str | int) -> dict:
    """Machine-readable geometry facts for one decade."""
    masks = masks_for(decade)
    union = union_mask(decade)
    fade = fade_zone_mask()
    min_u = float("inf")
    for slot in SLOT_ORDER:
        u, _ = to_rect()
        min_u = min(min_u, float(u[masks[slot]].min()))
    return {
        "decade": normalize_decade(decade),
        "slots": {slot: int(masks[slot].sum()) for slot in SLOT_ORDER},
        "mask_pixels": int(union.sum()),
        "mask_fraction": round(float(union.mean()), 6),
        "union_sha256": sha256_bytes(union),
        "min_rectified_u": round(min_u, 3),
        "fade_zone_pixels_in_mask": int((union & fade).sum()),
        "snow_bottom": tile_for(decade, "snow").y1,
    }


def assert_invariants(decade: str | int) -> dict:
    """Fail loudly if the reproduced geometry drifts from the verified evidence."""
    decade = normalize_decade(str(decade))
    report = mask_report(decade)
    expected = SNOW_FIX_MASK_PIXELS if decade == "1970" else SHARED_MASK_PIXELS
    if report["mask_pixels"] != expected:
        raise MaskInvariantError(
            f"{decade}: {report['mask_pixels']} mask pixels, expected {expected}"
        )
    if report["fade_zone_pixels_in_mask"] != 0:
        raise MaskInvariantError(f"{decade}: masks touch the baked fade zone")
    if report["min_rectified_u"] < FADE_ZONE_MAX_U:
        raise MaskInvariantError(
            f"{decade}: mask reaches rectified x={report['min_rectified_u']} < {FADE_ZONE_MAX_U}"
        )
    return report
