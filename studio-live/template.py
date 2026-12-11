"""Studio cover renderer on the collection-cover reference wall.

This replaces the old "centered brand logo on a 7x3 wall at -11 deg" studio
template with the collection-cover layout used by the live New Releases /
Trending / Top Picks folders:

  * 700x394 reference canvas (rendered here at 1600x900, scale 16/7);
  * a cascading poster wall at -21.9 deg, measured from
    work/decade-mask-proof/checks/edge_geometry.json and the live
    work/remaining-cover-deploy/repo/platforms-live/covers/folder-np-new.png:
      - poster card            148.5 x 222.8 px at 700w (2:3)
      - corner radius          8 px at 700w
      - column pitch           162.3 px  (gap 13.8)
      - row pitch              236.7 px  (gap 13.9)
      - per-column phase       +63.2 px down for each column to the right
      - wall rotation          -21.9 deg (CSS) == cv2 rectification -21.9
  * the same left->right + bottom scrim, corner falloff and 5% grain as the
    reference family;
  * the true studio mark, fitted at the left middle in its own colours
    (near-black marks are rendered as their official white inverse so they
    stay legible on the dark scrim - hue is never invented or tinted);
  * no outer frame.

Only Pillow + numpy are used. The renderer is deterministic: the same posters,
logo and seed always produce byte-identical pixels.
"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

# -- output -----------------------------------------------------------------
W, H = 1600, 900                     # 16:9, same as the published studio covers
REF_W, REF_H = 700, 394              # measured reference family canvas
SS = 2                               # supersample before the final downscale

# -- measured reference wall geometry (700x394 space) -----------------------
ROTATION_CV = -21.9                  # cv2.getRotationMatrix2D angle for rect
CARD_W, CARD_H = 148.5, 222.8        # 2:3 poster card
CARD_RADIUS = 8.0                    # measured at 700w
COL_PITCH = 162.3                    # column pitch (gap 13.8)
ROW_PITCH = 236.7                    # row pitch (gap 13.9)
COL_SHIFT = 63.2                     # cascade: each column down 63.2 px
ANCHOR_COL, ANCHOR_LEFT, ANCHOR_TOP = 1, 352.5, 201.7   # measured "robin" card
COL_RANGE = (-2, 6)                  # columns drawn (clipped by the canvas)
ROW_RANGE = (-2, 3)                  # cards per column
CARD_STROKE = 1.0                    # 1 px light card edge at 700w

# -- poster grade (reference looks natural, not the dark brand wall) --------
POSTER_SAT = 1.0
POSTER_BRIGHT = 1.0
POSTER_CONTRAST = 1.02
SHADOW_DY, SHADOW_BLUR, SHADOW_ALPHA = 12.0, 26.0, 0.42
BG = (7, 7, 10)

# -- reference overlay layers (scene template of the collection covers) -----
INK = np.array([6, 6, 9], dtype=np.float32) / 255.0
G1 = [(0.00, 0.90), (0.32, 0.62), (0.62, 0.12), (0.76, 0.00)]
G2 = [(0.00, 0.90), (0.40, 0.35), (0.64, 0.00)]
G3_CENTER = (1.0, 0.0)
G3_RADIUS = (1.20, 0.90)
G3 = [(0.00, 0.00), (0.45, 0.00), (1.00, 0.30)]
NOISE_ALPHA = 0.05

# -- studio mark (left middle, authentic colours) ---------------------------
LOGO_LEFT = 96.0                     # reference text left edge at 1600w
LOGO_CENTER_Y = 450.0
LOGO_AREA = 105_000.0                # optical area at 1600w
LOGO_MAX_W, LOGO_MAX_H = 500, 230
LOGO_DY, LOGO_BLUR, LOGO_ALPHA = 10.0, 34.0, 0.62
DARK_INK_LUMA = 0.30                 # below this a mark is flipped to white


def _hex(value: str) -> np.ndarray:
    v = value.lstrip("#")
    return np.array([int(v[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float32) / 255.0


def _srgb_to_linear(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


def grade_poster(im: Image.Image, sat: float = POSTER_SAT,
                 bright: float = POSTER_BRIGHT,
                 contrast: float = POSTER_CONTRAST) -> Image.Image:
    """saturate/brightness/contrast in linear light (CSS filter order)."""
    x = np.asarray(im.convert("RGB"), dtype=np.float32) / 255.0
    lin = _srgb_to_linear(x)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    nr = (0.213 + 0.787 * sat) * r + (0.715 - 0.715 * sat) * g + (0.072 - 0.072 * sat) * b
    ng = (0.213 - 0.213 * sat) * r + (0.715 + 0.285 * sat) * g + (0.072 - 0.072 * sat) * b
    nb = (0.213 - 0.213 * sat) * r + (0.715 - 0.715 * sat) * g + (0.072 + 0.928 * sat) * b
    out = np.stack([nr, ng, nb], axis=-1) * bright
    out = (out - 0.5) * contrast + 0.5
    out = np.clip(_linear_to_srgb(np.clip(out, 0, 1)), 0, 1)
    return Image.fromarray((out * 255 + 0.5).astype(np.uint8))


def _cover_fit(im: Image.Image, w: int, h: int) -> Image.Image:
    """CSS background-size: cover, biased slightly to the top for posters."""
    ar_img = im.width / im.height
    ar_box = w / h
    if ar_img > ar_box:
        new_h = h
        new_w = max(w, int(round(h * ar_img)))
    else:
        new_w = w
        new_h = max(h, int(round(w / ar_img)))
    im = im.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - w) // 2
    top = int(round((new_h - h) * 0.40))
    return im.crop((left, top, left + w, top + h))


def _rounded_mask(w: int, h: int, radius: float) -> Image.Image:
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    return m


def reference_affine(width: int = REF_W, height: int = REF_H):
    """Source -> rectified affine for the reference wall (centred, expanded)."""
    cx, cy = width / 2.0, height / 2.0
    ang = math.radians(ROTATION_CV)
    ca, sa = math.cos(ang), math.sin(ang)
    m = np.array([[ca, sa, (1 - ca) * cx - sa * cy],
                  [-sa, ca, sa * cx + (1 - ca) * cy]], dtype=np.float64)
    rect_w = int(height * abs(sa) + width * abs(ca))
    rect_h = int(width * abs(sa) + height * abs(ca))
    m[0, 2] += rect_w / 2.0 - cx
    m[1, 2] += rect_h / 2.0 - cy
    return m, rect_w, rect_h


def inverse_affine(m: np.ndarray) -> np.ndarray:
    top = np.array([[m[0, 0], m[0, 1]], [m[1, 0], m[1, 1]]], dtype=np.float64)
    inv = np.linalg.inv(top)
    t = np.array([m[0, 2], m[1, 2]], dtype=np.float64)
    out = np.zeros((2, 3), dtype=np.float64)
    out[:, :2] = inv
    out[:, 2] = -inv @ t
    return out


def build_wall(posters: list[Image.Image], width: int, height: int) -> Image.Image:
    """Render the cascading, tilted poster wall at (width, height).

    Cards are laid out on the measured rectified grid and each one is mapped to
    the output canvas and rotated +21.9 deg (PIL), which is the reference look
    (Hough edges at -21.9 deg). Drawing the cards individually avoids the
    clipped-corner holes a single whole-image warp leaves at the canvas edge.
    """
    if not posters:
        raise ValueError("at least one poster is required")
    k = width / float(REF_W)
    m, _, _ = reference_affine()
    minv = inverse_affine(m)

    wall = Image.new("RGBA", (width, height), BG + (255,))
    cw, ch = int(round(CARD_W * k)), int(round(CARD_H * k))
    radius = CARD_RADIUS * k
    pad = max(10, int(round(SHADOW_BLUR * k)))
    stroke = max(1, int(round(CARD_STROKE * k)))

    def to_out(u: float, v: float) -> tuple[float, float]:
        x = minv[0, 0] * u + minv[0, 1] * v + minv[0, 2]
        y = minv[1, 0] * u + minv[1, 1] * v + minv[1, 2]
        return x * k, y * k

    # Every card has the same size and rotation, so build each unique poster
    # card (and the shared shadow) once and reuse it across the wall.
    card_mask = _rounded_mask(cw, ch, radius)
    tiles = []
    for poster in posters:
        tile = _cover_fit(poster, cw, ch)
        tile = grade_poster(tile)
        card = Image.new("RGBA", tile.size, (0, 0, 0, 0))
        card.paste(tile, (0, 0), card_mask)
        if stroke > 0:
            ImageDraw.Draw(card).rounded_rectangle(
                [stroke // 2, stroke // 2, card.width - 1 - stroke // 2,
                 card.height - 1 - stroke // 2],
                radius=radius, outline=(255, 255, 255, 38), width=stroke)
        tiles.append(card.rotate(21.9, resample=Image.BICUBIC, expand=True))

    sh = Image.new("RGBA", (tiles[0].width + 2 * pad, tiles[0].height + 2 * pad), (0, 0, 0, 0))
    sm = Image.new("L", sh.size, 0)
    sm.paste(tiles[0].split()[3], (pad, pad))
    sm = sm.filter(ImageFilter.GaussianBlur(SHADOW_BLUR * k / 2))
    alpha = (np.asarray(sm, dtype=np.float32) * SHADOW_ALPHA).astype(np.uint8)
    shadow = Image.new("RGBA", sh.size, (0, 0, 0, 255))
    shadow.putalpha(Image.fromarray(alpha))

    shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    cells = []
    for col in range(COL_RANGE[0], COL_RANGE[1] + 1):
        left = ANCHOR_LEFT + (col - ANCHOR_COL) * COL_PITCH
        top0 = ANCHOR_TOP + (col - ANCHOR_COL) * COL_SHIFT
        for row in range(ROW_RANGE[0], ROW_RANGE[1] + 1):
            top = top0 + row * ROW_PITCH
            cu, cv = left + CARD_W / 2.0, top + CARD_H / 2.0
            cells.append(to_out(cu, cv))

    # All shadows behind all cards, so a neighbour's shadow never washes the
    # poster art (the reference cards stay bright).
    for ox, oy in cells:
        bx = int(round(ox - shadow.width / 2)) + 0
        by = int(round(oy - shadow.height / 2)) + int(round(SHADOW_DY * k))
        shadow_layer.alpha_composite(shadow, (bx, by))
    wall.alpha_composite(shadow_layer)

    # Stride 7 is coprime with the 18-poster selection, so a poster never
    # repeats in an adjacent cell and every poster appears on the wall.
    stride = 7 if len(tiles) != 7 else 3
    for index, (ox, oy) in enumerate(cells):
        tile = tiles[(index * stride) % len(tiles)]
        wall.alpha_composite(tile, (int(round(ox - tile.width / 2)),
                                    int(round(oy - tile.height / 2))))
    return wall


def _overlay(canvas: Image.Image) -> Image.Image:
    """Left->right scrim, bottom scrim, top-right falloff and 5% grain."""
    w, h = canvas.size
    arr = np.asarray(canvas.convert("RGB"), dtype=np.float32) / 255.0

    xs = (np.arange(w, dtype=np.float32) + 0.5) / w
    a1 = np.interp(xs, [s[0] for s in G1], [s[1] for s in G1])[None, :]
    arr = arr * (1 - a1[..., None]) + INK * a1[..., None]

    ys = (np.arange(h, dtype=np.float32) + 0.5) / h
    a2 = np.interp(1.0 - ys, [s[0] for s in G2], [s[1] for s in G2])[:, None]
    arr = arr * (1 - a2[..., None]) + INK * a2[..., None]

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = (xx / w - G3_CENTER[0]) / G3_RADIUS[0]
    dy = (yy / h - G3_CENTER[1]) / G3_RADIUS[1]
    d = np.sqrt(dx * dx + dy * dy)
    a3 = np.interp(d, [s[0] for s in G3], [s[1] for s in G3])
    arr = arr * (1 - a3[..., None])

    arr = _apply_noise(arr, NOISE_ALPHA)
    return Image.fromarray((np.clip(arr, 0, 1) * 255 + 0.5).astype(np.uint8)).convert("RGBA")


def _noise_tile(seed: int = 20261211, size: int = 160) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.zeros((size, size), dtype=np.float32)
    total = 0.0
    for cell, weight in ((4, 1.0), (8, 0.6), (16, 0.35), (32, 0.2)):
        small = rng.random((cell, cell)).astype(np.float32)
        grid = Image.fromarray((small * 255).astype(np.uint8)).resize((size, size), Image.BICUBIC)
        out += weight * (np.asarray(grid, dtype=np.float32) / 255.0)
        total += weight
    return out / total


def _apply_noise(arr: np.ndarray, alpha: float) -> np.ndarray:
    h, w = arr.shape[:2]
    tile = _noise_tile()
    noise = np.tile(tile, (h // tile.shape[0] + 1, w // tile.shape[1] + 1))[:h, :w]
    src = noise[..., None]
    blended = np.where(arr <= 0.5, 2 * arr * src, 1 - 2 * (1 - arr) * (1 - src))
    return arr * (1 - alpha) + blended * alpha


def logo_ink(im: Image.Image) -> tuple[float, float, float]:
    """(median luma, saturated fraction, coverage) of the mark's opaque ink."""
    a = np.asarray(im.convert("RGBA")).astype(np.float32) / 255.0
    mask = a[..., 3] > 0.5
    if not mask.any():
        return 0.0, 0.0, 0.0
    rgb = a[..., :3][mask]
    luma = 0.2126 * rgb[:, 0] + 0.7152 * rgb[:, 1] + 0.0722 * rgb[:, 2]
    mx, mn = rgb.max(1), rgb.min(1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    coloured = float(((sat > 0.25) & (mx > 0.2)).mean())
    return float(np.median(luma)), coloured, float(mask.mean())


def fit_logo(im: Image.Image, area: float = LOGO_AREA,
             max_w: int = LOGO_MAX_W, max_h: int = LOGO_MAX_H) -> Image.Image:
    """Size by optical ink area, preserving the mark's aspect ratio."""
    alpha = np.asarray(im)[:, :, 3]
    ys, xs = np.where(alpha > 12)
    if not len(xs):
        raise ValueError("logo is empty after trim")
    im = im.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    cov = float((np.asarray(im)[:, :, 3] > 128).mean()) or 1.0
    area *= min(1.7, max(0.8, (0.42 / cov) ** 0.6))
    ar = im.width / max(im.height, 1)
    fw, fh = math.sqrt(area * ar), math.sqrt(area / ar)
    k = min(1.0, max_w / fw, max_h / fh)
    return im.resize((max(1, int(fw * k)), max(1, int(fh * k))), Image.LANCZOS)


def prepare_logo(im: Image.Image, area: float = LOGO_AREA) -> tuple[Image.Image, dict]:
    """Fit the mark and choose authentic colour vs the official white inverse."""
    luma, coloured, _ = logo_ink(im)
    logo = fit_logo(im, area)
    mode = "color"
    if luma < DARK_INK_LUMA and coloured < 0.15:
        a = np.asarray(logo).copy()
        a[..., :3] = 255
        logo = Image.fromarray(a)
        mode = "white"
    return logo, {"mode": mode, "ink_luma": round(luma, 3), "coloured": round(coloured, 3)}


def apply_logo(canvas: Image.Image, logo: Image.Image) -> dict:
    w, h = canvas.size
    lw, lh = logo.size
    x = int(round(LOGO_LEFT * w / W))
    y = int(round(LOGO_CENTER_Y * h / H - lh / 2))

    # Soft, borderless scrim behind the mark: keeps every mark legible over the
    # wall without a plate or frame.
    scrim = Image.new("L", (w, h), 0)
    sd = ImageDraw.Draw(scrim)
    sd.ellipse([x - int(lw * 0.28) - 40, y - int(lh * 0.60) - 30,
                x + lw + int(lw * 0.28) + 40, y + lh + int(lh * 0.60) + 30],
               fill=int(0.52 * 255))
    scrim = scrim.filter(ImageFilter.GaussianBlur(int(80 * w / W)))
    dark = Image.new("RGBA", (w, h), (4, 4, 6, 255))
    dark.putalpha(scrim)
    canvas.alpha_composite(dark)

    pad = 70
    shadow = Image.new("RGBA", (lw + 2 * pad, lh + 2 * pad), (0, 0, 0, 0))
    sm = Image.new("L", shadow.size, 0)
    sm.paste(logo.split()[3], (pad, pad))
    sm = sm.filter(ImageFilter.GaussianBlur(LOGO_BLUR / 2))
    alpha = (np.asarray(sm, dtype=np.float32) * LOGO_ALPHA).astype(np.uint8)
    black = Image.new("RGBA", shadow.size, (0, 0, 0, 255))
    black.putalpha(Image.fromarray(alpha))
    canvas.alpha_composite(black, (x - pad, y - pad + int(LOGO_DY * h / H)))
    canvas.alpha_composite(logo, (x, y))
    return {"x": x, "y": y, "w": lw, "h": lh}


def render_cover(posters: list[Image.Image], logo: Image.Image,
                 seed: int = 20261211) -> tuple[Image.Image, dict]:
    """Render one 1600x900 studio cover on the reference wall."""
    big_w, big_h = W * SS, H * SS
    canvas = build_wall(posters, big_w, big_h).convert("RGB")
    canvas = _overlay(canvas).convert("RGB").resize((W, H), Image.LANCZOS).convert("RGBA")

    logo, logo_meta = prepare_logo(logo)
    box = apply_logo(canvas, logo)

    out = canvas.convert("RGB")
    meta = {
        "canvas": [W, H],
        "aspect": "16:9",
        "rotation_deg": ROTATION_CV,
        "card": [CARD_W, CARD_H],
        "radius_px_at_700w": CARD_RADIUS,
        "column_pitch": COL_PITCH,
        "row_pitch": ROW_PITCH,
        "column_shift": COL_SHIFT,
        "frame": None,
        "logo": {"box": box, **logo_meta},
        "seed": seed,
    }
    return out, meta
