#!/usr/bin/env python3
"""Independent masks used to audit a studio cover before publishing.

These masks are built from the original canvas geometry and the vendored mark,
not from ``studio_masks.replacement_mask``. They use a different sampling
(8x instead of 4x) and the *un-eroded* full-coverage boundary, so a spill into
an anti-aliased tile edge, a gap pixel, the 2 px frame or the mark shadow
cannot hide inside the build mask.

Nothing here writes files.
"""
from __future__ import annotations

import json
import os

import numpy as np
from PIL import Image, ImageFilter

import template

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = template.W, template.H
ORIGINALS = os.path.join(HERE, "assets", "original")
LOGOS_JSON = os.path.join(HERE, "assets", "logos.json")
LABELS_JSON = os.path.join(HERE, "assets", "labels.json")
TEST_SS = 8


def dilate(mask: np.ndarray, r: int) -> np.ndarray:
    if r <= 0:
        return mask
    im = Image.fromarray((mask.astype(np.uint8) * 255))
    im = im.filter(ImageFilter.MaxFilter(2 * r + 1))
    return np.asarray(im) > 127


def geometry(ss: int = TEST_SS) -> dict:
    cov = 1.0 - np.asarray(template.wall_mask(ss=ss), dtype=np.float32) / 255.0
    yy, xx = np.mgrid[0:H, 0:W]
    out = {
        "cov": cov,
        "frame2": (xx < 2) | (yy < 2) | (xx >= W - 2) | (yy >= H - 2),
        "frame4": (xx < 4) | (yy < 4) | (xx >= W - 4) | (yy >= H - 4),
        "gap": cov <= 0.001,
        "aa": (cov > 0.001) & (cov < 0.999),
        "poster": cov >= 0.999,
    }
    out["aa_plus1"] = dilate(out["aa"], 1)
    out["aa_plus2"] = dilate(out["aa"], 2)
    return out


def mark_masks(meta: dict, dilate_px: int = 2) -> dict:
    """Mark ink and drop shadow from the vendored mark, at canvas position."""
    lg = Image.open(os.path.join(HERE, meta["path"])).convert("RGBA")
    fit, _ = template.fit_logo(lg, meta["logo_scale"])
    lw, lh = fit.size
    x, y = (W - lw) // 2, (H - lh) // 2
    A = np.zeros((H, W), np.float32)
    A[y:y + lh, x:x + lw] = np.asarray(fit)[:, :, 3].astype(np.float32) / 255.0

    pad = 80
    sm = Image.new("L", (lw + 2 * pad, lh + 2 * pad), 0)
    sm.paste(fit.split()[3], (pad, pad))
    sm = sm.filter(ImageFilter.GaussianBlur(template.LOGO_BLUR / 2))
    a = np.clip(np.asarray(sm, np.float32) * template.LOGO_ALPHA, 0, 255).astype(np.uint8)
    S = np.zeros((H, W), np.float32)
    ox, oy = x - pad, y - pad + template.LOGO_DY
    y0, y1 = max(0, oy), min(H, oy + a.shape[0])
    x0, x1 = max(0, ox), min(W, ox + a.shape[1])
    S[y0:y1, x0:x1] = a[y0 - oy:y1 - oy, x0 - ox:x1 - ox].astype(np.float32) / 255.0

    ink = A > 0
    shadow = S > 0
    return {
        "A": A, "S": S, "ink": ink, "ink_d1": dilate(ink, 1),
        "shadow": shadow, "union": ink | shadow,
        "union_d2": dilate(ink | shadow, dilate_px),
        "box": (x, y, lw, lh),
    }


def changed(orig: np.ndarray, out: np.ndarray, mask: np.ndarray) -> dict:
    d = np.abs(out.astype(np.int16) - orig.astype(np.int16)).max(2)
    v = d[mask]
    return {
        "pixels": int(mask.sum()),
        "changed": int((v > 0).sum()) if v.size else 0,
        "max": int(v.max()) if v.size else 0,
        "mean": round(float(v.mean()), 3) if v.size else 0.0,
    }


def load_orig(slug: str) -> np.ndarray:
    return np.asarray(Image.open(os.path.join(ORIGINALS, slug + ".webp")).convert("RGB"))


def load_cover(path: str) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"))


def load_labels() -> dict:
    with open(LABELS_JSON) as f:
        return json.load(f)


def all_slugs() -> list[str]:
    import studios
    return [s.slug for s in studios.STUDIOS]
