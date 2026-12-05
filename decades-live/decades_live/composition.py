"""Composite real poster tiles into the four verified mask slots only.

The contract is narrow on purpose:

* every pixel outside the four masks is copied from the original cover
  unchanged, and that is asserted before a composite is accepted;
* every pixel inside the baked left-fade zone is unchanged, and that is
  asserted too;
* a poster is sampled through the same rectified rounded-rectangle geometry as
  the proof, so the collage rotation and tile crop are preserved;
* a missing, invalid or implausible poster aborts that decade's composite; the
  caller then keeps the original cover.

Nothing here downloads, publishes or writes a profile.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

import cv2
import numpy as np

from .masks import (
    COVER_H,
    COVER_W,
    SLOT_ORDER,
    Tile,
    affine_matrix,
    fade_zone_mask,
    masks_for,
    normalize_decade,
    tile_for,
    union_mask,
)

SUPERSAMPLE = 4  # matches the mask proof's specimen supersampling factor
MIN_POSTER_WIDTH = 200
MIN_POSTER_HEIGHT = 300
MIN_POSTER_STD = 3.0


class CompositionError(RuntimeError):
    """Raised when a decade composite cannot be proven safe."""


class PosterValidationError(ValueError):
    """Raised when downloaded bytes are not a plausible portrait poster."""


def _sha256_array(array: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(array).tobytes()).hexdigest()


def decode_image(data: bytes, *, source: str = "image") -> np.ndarray:
    """Decode bytes to a BGR uint8 array or raise ``PosterValidationError``."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 256:
        raise PosterValidationError(f"{source}: empty or too small")
    buffer = np.frombuffer(data, dtype=np.uint8)
    image = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        raise PosterValidationError(f"{source}: not a decodable image")
    return image


def validate_poster(image: np.ndarray, *, source: str = "poster") -> np.ndarray:
    """Validate shape, portrait aspect, size and non-blankness."""
    if image is None or image.ndim != 3 or image.shape[2] != 3:
        raise PosterValidationError(f"{source}: expected an HxWx3 colour image")
    height, width = image.shape[:2]
    if width < MIN_POSTER_WIDTH or height < MIN_POSTER_HEIGHT:
        raise PosterValidationError(
            f"{source}: {width}x{height} is below the {MIN_POSTER_WIDTH}x{MIN_POSTER_HEIGHT} floor"
        )
    aspect = width / height
    if not 0.45 <= aspect <= 0.90:
        raise PosterValidationError(f"{source}: aspect {aspect:.3f} is not portrait poster shape")
    if float(image.std()) < MIN_POSTER_STD:
        raise PosterValidationError(f"{source}: image is effectively blank (std={image.std():.2f})")
    return image


def title_pixels(source: np.ndarray) -> np.ndarray:
    """Reuse the proof's white-title detector (bottom-left title block)."""
    blue, green, red = cv2.split(source)
    white = (
        (blue > 185)
        & (green > 185)
        & (red > 185)
        & ((source.max(axis=2).astype(np.int16) - source.min(axis=2)) < 40)
    )
    white[:280, :] = False
    white[:, 300:] = False
    return white


def _center_crop_to_aspect(poster: np.ndarray, target_aspect: float) -> np.ndarray:
    height, width = poster.shape[:2]
    source_aspect = width / height
    if source_aspect > target_aspect:
        new_width = max(1, int(round(height * target_aspect)))
        x0 = (width - new_width) // 2
        return poster[:, x0 : x0 + new_width]
    new_height = max(1, int(round(width / target_aspect)))
    y0 = (height - new_height) // 2
    return poster[y0 : y0 + new_height, :]


def _sample_poster(poster: np.ndarray, tile: Tile) -> np.ndarray:
    """Sample a poster as if it filled the full (possibly clipped) tile rect."""
    target_w = max(2, int(round(tile.x1 - tile.x0)))
    target_h = max(2, int(round(tile.y1 - tile.y0)))
    cropped = _center_crop_to_aspect(poster, target_w / target_h)
    patch = cv2.resize(
        cropped,
        (target_w * SUPERSAMPLE, target_h * SUPERSAMPLE),
        interpolation=cv2.INTER_AREA,
    )

    matrix = affine_matrix()
    yy, xx = np.mgrid[0:COVER_H, 0:COVER_W]
    u = matrix[0, 0] * xx + matrix[0, 1] * yy + matrix[0, 2]
    v = matrix[1, 0] * xx + matrix[1, 1] * yy + matrix[1, 2]
    map_x = ((u - tile.x0) * SUPERSAMPLE).astype(np.float32)
    map_y = ((v - tile.y0) * SUPERSAMPLE).astype(np.float32)
    return cv2.remap(
        patch,
        map_x,
        map_y,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )


@dataclass(frozen=True)
class ComposeResult:
    decade: str
    composite: np.ndarray
    report: dict

    def to_report(self) -> dict:
        return dict(self.report)


def compose_cover(
    source: np.ndarray,
    posters: dict[str, np.ndarray],
    decade: str | int,
) -> ComposeResult:
    """Fill exactly the four verified slots and prove the rest is untouched.

    ``posters`` must map each slot in :data:`SLOT_ORDER` to a validated BGR
    image. Raises :class:`CompositionError` rather than returning a composite
    that fails any outside-mask / fade-zone / title guarantee.
    """
    if source is None or source.shape != (COVER_H, COVER_W, 3):
        raise CompositionError(f"source cover must be {COVER_W}x{COVER_H}x3, got {source.shape}")
    if set(posters) != set(SLOT_ORDER):
        raise CompositionError(f"posters must cover exactly {SLOT_ORDER}; got {sorted(posters)}")

    decade_key = normalize_decade(str(decade))
    masks = masks_for(decade_key)
    comp = source.copy()
    slot_reports: dict[str, dict] = {}

    for slot in SLOT_ORDER:
        poster = validate_poster(posters[slot], source=f"{decade_key}/{slot}")
        tile = tile_for(decade_key, slot)
        sampled = _sample_poster(poster, tile)
        mask = masks[slot]
        comp[mask] = sampled[mask]
        slot_reports[slot] = {
            "mask_pixels": int(mask.sum()),
            "poster_sha256": _sha256_array(poster),
            "poster_shape": [int(poster.shape[0]), int(poster.shape[1])],
            "sampled_mean_bgr": [round(float(value), 2) for value in sampled[mask].mean(axis=0)],
        }

    union = union_mask(decade_key)
    fade = fade_zone_mask()
    diff = np.abs(comp.astype(np.int16) - source.astype(np.int16)).sum(axis=2)
    outside_diff = int((diff[~union] > 0).sum())
    fade_diff = int((diff[fade] > 0).sum())
    changed_inside = int((diff[union] > 0).sum())
    outside_equal = bool(np.array_equal(source[~union], comp[~union]))
    fade_equal = bool(np.array_equal(source[fade], comp[fade]))
    title = title_pixels(source)
    title_in_mask = int((title & union).sum())

    if outside_diff or not outside_equal:
        raise CompositionError(
            f"{decade_key}: {outside_diff} pixels changed outside the verified masks"
        )
    if fade_diff or not fade_equal:
        raise CompositionError(f"{decade_key}: {fade_diff} baked-fade pixels changed")
    if title_in_mask:
        raise CompositionError(f"{decade_key}: {title_in_mask} title pixels fall inside a mask")
    if changed_inside == 0:
        raise CompositionError(f"{decade_key}: composite did not change any mask pixel")

    report = {
        "decade": decade_key,
        "width": COVER_W,
        "height": COVER_H,
        "slot_order": list(SLOT_ORDER),
        "slots": slot_reports,
        "mask_pixels": int(union.sum()),
        "mask_fraction": round(float(union.mean()), 6),
        "snow_bottom": tile_for(decade_key, "snow").y1,
        "changed_inside_mask": changed_inside,
        "outside_differing_pixels": outside_diff,
        "outside_equal": outside_equal,
        "outside_sha256_source": _sha256_array(source[~union]),
        "outside_sha256_composite": _sha256_array(comp[~union]),
        "fade_zone_pixels": int(fade.sum()),
        "fade_differing_pixels": fade_diff,
        "fade_equal": fade_equal,
        "title_pixels_in_mask": title_in_mask,
        "composite_sha256": _sha256_array(comp),
    }
    return ComposeResult(decade=decade_key, composite=comp, report=report)
