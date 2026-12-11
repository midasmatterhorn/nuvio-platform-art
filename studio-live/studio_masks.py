#!/usr/bin/env python3
"""Conservative exact-artwork mask engine (vendored from studio-exact-masks-v2).

The shipped cover is the base, byte for byte. A hard mask selects only pixels
that are *proven poster interior*:

  * tile coverage from the live wall geometry (7x3, -11 deg, 1.02), sampled at
    4x and thresholded at full coverage (no anti-aliased edge pixel qualifies);
  * eroded by ``ERODE_PX`` so the mask never reaches a tile border or a
    rounded corner;
  * the 2 px white canvas frame is excluded with a ``FRAME_PX`` safety ring;
  * the studio mark ink is excluded (bit-exact), dilated by ``INK_DILATE_PX``;
  * the mark's drop shadow is re-applied from the exact fitted alpha only
    inside the poster mask, so no old-poster rectangle is left behind.

Every masked pixel is replaced by the same wall renderer the live covers use
(grade -> wall -> shade -> edge -> tint -> grain). Every unmasked pixel is the
original byte stream: no feather, no partial alpha at the boundary.

This is a copy of ``work/studio-exact-masks-v2/build.py`` (which is under an
independent audit and is not modified here) with the file inputs and the CLI
removed. It performs no network access and writes no files.
"""
from __future__ import annotations

import os

import numpy as np
from PIL import Image, ImageFilter

import template

HERE = os.path.dirname(os.path.abspath(__file__))
LOGOS_JSON = os.path.join(HERE, "assets", "logos.json")

W, H = template.W, template.H

# -- conservative mask constants (pinned) ----------------------------------
MASK_SS = 4              # supersampling used to rasterise the wall geometry
ERODE_PX = 3             # keep this many px away from every tile border
FRAME_PX = 4             # 2 px frame + 2 px safety
INK_DILATE_PX = 1        # keep the mark ink (plus 1 px) bit-exact


# --------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------
def tile_coverage(ss: int = MASK_SS) -> np.ndarray:
    """0..1 poster-wall coverage in canvas space (1 = fully poster)."""
    return 1.0 - np.asarray(template.wall_mask(ss=ss), dtype=np.float32) / 255.0


def erode(mask: np.ndarray, r: int) -> np.ndarray:
    if r <= 0:
        return mask
    im = Image.fromarray((mask.astype(np.uint8) * 255))
    im = im.filter(ImageFilter.MinFilter(2 * r + 1))
    return np.asarray(im) > 127


def dilate(mask: np.ndarray, r: int) -> np.ndarray:
    if r <= 0:
        return mask
    im = Image.fromarray((mask.astype(np.uint8) * 255))
    im = im.filter(ImageFilter.MaxFilter(2 * r + 1))
    return np.asarray(im) > 127


def frame_mask(px: int = FRAME_PX) -> np.ndarray:
    m = np.zeros((H, W), dtype=bool)
    m[:px, :] = m[-px:, :] = True
    m[:, :px] = m[:, -px:] = True
    return m


# --------------------------------------------------------------------------
# mark + shadow (identical placement maths to the live generator)
# --------------------------------------------------------------------------
def _logo(meta: dict) -> Image.Image:
    return Image.open(os.path.join(HERE, meta["path"])).convert("RGBA")


def mark(meta: dict):
    lg = _logo(meta)
    fit, info = template.fit_logo(lg, meta["logo_scale"])
    lw, lh = fit.size
    x = (W - lw) // 2
    y = (H - lh) // 2
    alpha = np.asarray(fit)[:, :, 3].astype(np.float32) / 255.0
    A = np.zeros((H, W), np.float32)
    A[y:y + lh, x:x + lw] = alpha
    return fit, (x, y, lw, lh), info, A


def shadow_alpha(fit: Image.Image) -> np.ndarray:
    """The exact black drop-shadow alpha the live renderer composites."""
    lw, lh = fit.size
    pad = 80
    sm = Image.new("L", (lw + 2 * pad, lh + 2 * pad), 0)
    sm.paste(fit.split()[3], (pad, pad))
    sm = sm.filter(ImageFilter.GaussianBlur(template.LOGO_BLUR / 2))
    a = np.clip(np.asarray(sm, dtype=np.float32) * template.LOGO_ALPHA,
                0, 255).astype(np.uint8)
    S = np.zeros((H, W), np.float32)
    x, y = (W - lw) // 2, (H - lh) // 2
    ox, oy = x - pad, y - pad + template.LOGO_DY
    y0, y1 = max(0, oy), min(H, oy + a.shape[0])
    x0, x1 = max(0, ox), min(W, ox + a.shape[1])
    S[y0:y1, x0:x1] = a[y0 - oy:y1 - oy, x0 - ox:x1 - ox].astype(np.float32) / 255.0
    return S


def protection(meta: dict):
    fit, box, info, A = mark(meta)
    S = shadow_alpha(fit)
    # Only the logo ink is protected. Its shadow is re-applied inside the
    # poster mask; preserving the whole shadow rectangle would leave an
    # obvious patch of the old posters around every logo.
    protect = dilate(A > 0.0, INK_DILATE_PX)
    return fit, box, info, A, S, protect


# --------------------------------------------------------------------------
# replacement mask
# --------------------------------------------------------------------------
def replacement_mask(cov: np.ndarray, protect: np.ndarray) -> np.ndarray:
    """Hard 0/1 mask of pixels we are allowed to write.

    Only pixels whose 4x4 subpixel samples are *all* poster qualify; those are
    then eroded by ``ERODE_PX``, and the frame and mark ink are removed.
    """
    strict = cov >= 1.0
    strict = erode(strict, ERODE_PX)
    return strict & ~frame_mask(FRAME_PX) & ~protect


# --------------------------------------------------------------------------
# wall render (no logo, no frame, no shadow)
# --------------------------------------------------------------------------
def _hex(value: str) -> np.ndarray:
    return template._hex(value)


def render_wall(posters: list[Image.Image], tint, noise: bool = True) -> np.ndarray:
    canvas = template.build_wall(posters)
    arr = np.asarray(canvas.convert("RGB"), dtype=np.float32) / 255.0
    if tint:
        tr = _hex(tint)
        th, ts, _ = template._hsl(tr.reshape(1, 1, 3))
        _, _, light = template._hsl(arr)
        blend = template._rgb_from_hsl(np.full_like(light, th[0, 0]),
                                       np.full_like(light, ts[0, 0]), light)
        arr = 0.32 * blend + 0.68 * arr
        stops, tint_rgb = template.TINT_RADIAL[1], tr
    else:
        stops, tint_rgb = template.NEUTRAL_RADIAL[1], template.NEUTRAL
    rx, ry = template.SHADE[0]
    a = template._radial_alpha(rx, ry, template.SHADE[1])
    arr = arr * (1 - a[..., None]) + template.INK * a[..., None]
    ae = template._edge_alpha()
    arr = arr * (1 - ae[..., None]) + template.INK * ae[..., None]
    rx, ry = template.TINT_RADIAL[0]
    at = template._radial_alpha(rx, ry, stops)
    arr = arr * (1 - at[..., None]) + tint_rgb * at[..., None]
    if noise:
        arr = template._apply_noise(arr)
    return np.clip(arr, 0, 1) * 255.0


# --------------------------------------------------------------------------
# compose + hard invariants
# --------------------------------------------------------------------------
class MaskInvariantError(AssertionError):
    pass


def compose(base_rgb: np.ndarray, wall: np.ndarray, mask: np.ndarray,
            shadow: np.ndarray, protect: np.ndarray, cov: np.ndarray,
            slug: str) -> tuple[np.ndarray, dict]:
    """Replace only ``mask`` pixels; return (final uint8, report).

    Raises ``MaskInvariantError`` if any pixel outside the mask, under the mark
    ink, or in the mark shadow outside the poster wall changes.
    """
    O = base_rgb.astype(np.float32)
    shaded = wall * (1.0 - shadow[..., None])
    final = O.copy()
    final[mask] = shaded[mask]
    final = np.clip(final + 0.5, 0, 255).astype(np.uint8)

    diff = np.abs(final.astype(np.int16) - O.astype(np.int16)).max(2)
    outside = diff[~mask]
    under_logo = diff[protect]
    tile_px = cov >= 1.0
    shadow_outside_poster = (shadow > 0) & ~tile_px
    changed = diff > 0

    if outside.size and outside.max() != 0:
        raise MaskInvariantError(f"{slug}: changed outside replacement mask")
    if under_logo.size and under_logo.max() != 0:
        raise MaskInvariantError(f"{slug}: changed under mark ink")
    if shadow_outside_poster.any() and diff[shadow_outside_poster].max() != 0:
        raise MaskInvariantError(f"{slug}: shadow regenerated outside poster")

    report = {
        "canvas_px": int(W * H),
        "proven_poster_px": int(tile_px.sum()),
        "replaced_px": int(mask.sum()),
        "canvas_coverage": round(float(mask.mean()), 4),
        "poster_coverage": round(float(mask.sum() / max(int(tile_px.sum()), 1)), 4),
        "mark_ink_px": int(protect.sum()),
        "shadow_px": int((shadow > 0).sum()),
        "frame_px": int(frame_mask(FRAME_PX).sum()),
        "changed_px": int(changed.sum()),
        "changed_outside_mask": int((diff[~mask] > 0).sum()),
        "changed_under_mark": int((diff[protect] > 0).sum()),
        "changed_shadow_outside_poster": int((diff[shadow_outside_poster] > 0).sum()),
        "max_abs_outside_mask": int(outside.max()) if outside.size else 0,
    }
    return final, report
