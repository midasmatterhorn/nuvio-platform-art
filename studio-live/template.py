"""Pixel renderer for the live Nuvio 'brand' cover template (1600x900 WebP).

The layout constants below are transcribed from the public generator that made
the live covers (`mali-king/nuvio-collections`, `build/covers.py`, function
``brand``). Nothing is redesigned: the 7-column poster wall, -11 deg rotation,
1.02 scale, poster grade, tint/shade/edge layers, logo sizing, drop shadow and
2 px frame are the original CSS values.

CSS filters are specified in linearRGB, so the poster grade is evaluated in
linear light. Blending (hue/color, alpha compositing, noise overlay) stays in
sRGB, which is what a browser does.

Only Pillow + numpy are needed; no browser, Playwright or font is used.
"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

W, H = 1600, 900
BG = (9, 9, 13)

# -- poster wall (covers.py: .wall / .p) --------------------------------------
WALL_W = 2350.0
COLS = 7
GAP = 22.0
RADIUS = 14.0
ROTATE = 11.0          # CSS rotate(-11deg); PIL rotates the other way
SCALE = 1.02
TILES = 21             # 7 x 3, template pads/repeats to this count
POSTER_SAT = 0.9
POSTER_BRIGHT = 0.6
SHADOW_DY, SHADOW_BLUR, SHADOW_ALPHA = 18, 40, 0.5
COL_W = (WALL_W - (COLS - 1) * GAP) / COLS
TILE_H = COL_W * 3 / 2
WALL_H = 3 * TILE_H + 2 * GAP

# -- overlay layers (covers.py: .shade / .edge / .tint) ----------------------
INK = np.array([6, 6, 9], dtype=np.float32) / 255.0
SHADE = ((0.58 * W, 0.64 * H), [(0.0, 0.82), (0.55, 0.60), (1.0, 0.40)])
EDGE = [(0.0, 0.65), (0.32, 0.0), (0.68, 0.0), (1.0, 0.55)]
TINT_RADIAL = ((0.52 * W, 0.62 * H),
               [(0.0, 0x66 / 255), (0.48, 0x26 / 255), (0.78, 0.0)])
NEUTRAL = np.array([170, 180, 200], dtype=np.float32) / 255.0
NEUTRAL_RADIAL = ((0.52 * W, 0.62 * H),
                  [(0.0, 0.16), (0.75, 0.0)])

# -- logo (covers.py: .center / .logo) --------------------------------------
LOGO_AREA = 230000.0
LOGO_MAX_W, LOGO_MAX_H = 1000, 380
LOGO_DY, LOGO_BLUR, LOGO_ALPHA = 12, 40, 0.75
FRAME_ALPHA = 0.06


def _hex(value: str) -> np.ndarray:
    v = value.lstrip("#")
    return np.array([int(v[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float32) / 255.0


def _hsl(rgb: np.ndarray):
    mx = rgb.max(2)
    mn = rgb.min(2)
    light = (mx + mn) / 2.0
    delta = mx - mn
    sat = np.where(delta > 1e-9, delta / np.maximum(1 - np.abs(2 * light - 1), 1e-9), 0.0)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    hue = np.zeros_like(light)
    m = delta > 1e-9
    rm, gm, bm = m & (mx == r), m & (mx == g), m & (mx == b)
    hue[rm] = ((g[rm] - b[rm]) / delta[rm]) % 6
    hue[gm] = (b[gm] - r[gm]) / delta[gm] + 2
    hue[bm] = (r[bm] - g[bm]) / delta[bm] + 4
    return hue / 6.0, sat, light


def _rgb_from_hsl(hue: np.ndarray, sat: np.ndarray, light: np.ndarray) -> np.ndarray:
    chroma = (1 - np.abs(2 * light - 1)) * sat
    hp = (hue % 1.0) * 6.0
    x = chroma * (1 - np.abs(hp % 2 - 1))
    r = np.zeros_like(hue)
    g = np.zeros_like(hue)
    b = np.zeros_like(hue)
    for i in range(6):
        m = (hp >= i) & (hp < i + 1)
        if i == 0:
            r[m], g[m], b[m] = chroma[m], x[m], 0
        elif i == 1:
            r[m], g[m], b[m] = x[m], chroma[m], 0
        elif i == 2:
            r[m], g[m], b[m] = 0, chroma[m], x[m]
        elif i == 3:
            r[m], g[m], b[m] = 0, x[m], chroma[m]
        elif i == 4:
            r[m], g[m], b[m] = x[m], 0, chroma[m]
        else:
            r[m], g[m], b[m] = chroma[m], 0, x[m]
    base = light - chroma / 2
    return np.stack([r + base, g + base, b + base], axis=-1)


def _srgb_to_linear(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


def grade_poster(im: Image.Image, sat: float = POSTER_SAT,
                 bright: float = POSTER_BRIGHT) -> Image.Image:
    """CSS filter:saturate(.9) brightness(.6), evaluated in linearRGB."""
    x = np.asarray(im.convert("RGB"), dtype=np.float32) / 255.0
    lin = _srgb_to_linear(x)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    nr = (0.213 + 0.787 * sat) * r + (0.715 - 0.715 * sat) * g + (0.072 - 0.072 * sat) * b
    ng = (0.213 - 0.213 * sat) * r + (0.715 + 0.285 * sat) * g + (0.072 - 0.072 * sat) * b
    nb = (0.213 - 0.213 * sat) * r + (0.715 - 0.715 * sat) * g + (0.072 + 0.928 * sat) * b
    out = np.clip(np.stack([nr, ng, nb], axis=-1) * bright, 0, 1)
    out = np.clip(_linear_to_srgb(out), 0, 1)
    return Image.fromarray((out * 255 + 0.5).astype(np.uint8))


def _rounded_mask(w: int, h: int, radius: float, ss: int = 1) -> Image.Image:
    m = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(m).rounded_rectangle(
        [0, 0, w * ss - 1, h * ss - 1], radius=radius * ss, fill=255
    )
    return m.resize((w, h), Image.LANCZOS) if ss > 1 else m


def _cover_resize(im: Image.Image, w: int, h: int) -> Image.Image:
    """CSS background-size: cover."""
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
    top = (new_h - h) // 2
    return im.crop((left, top, left + w, top + h))


def build_wall(posters: list[Image.Image], ss: int = 2) -> Image.Image:
    if not posters:
        raise ValueError("at least one poster is required")
    wall = Image.new("RGBA", (int(round(WALL_W * ss)), int(round(WALL_H * ss))), BG + (255,))
    tw, th = int(round(COL_W * ss)), int(round(TILE_H * ss))
    for i in range(TILES):
        col, row = i % COLS, i // COLS
        x = int(round(col * (COL_W + GAP) * ss))
        y = int(round(row * (TILE_H + GAP) * ss))
        poster = _cover_resize(posters[i % len(posters)], tw, th)
        graded = grade_poster(poster)
        mask = _rounded_mask(tw, th, RADIUS * ss)

        pad, dy = 60 * ss, SHADOW_DY * ss
        sh = Image.new("RGBA", (tw + 2 * pad, th + 2 * pad + dy), (0, 0, 0, 0))
        sm = Image.new("L", sh.size, 0)
        ImageDraw.Draw(sm).rounded_rectangle(
            [pad, pad, pad + tw - 1, pad + th - 1], radius=RADIUS * ss,
            fill=int(round(SHADOW_ALPHA * 255)),
        )
        sh.putalpha(sm.filter(ImageFilter.GaussianBlur(SHADOW_BLUR * ss / 2)))
        wall.alpha_composite(sh, (x - pad, y - pad + dy))

        tile = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        tile.paste(graded, (0, 0), mask)
        wall.alpha_composite(tile, (x, y))

    wall = wall.resize(
        (int(round(wall.width * SCALE / ss)), int(round(wall.height * SCALE / ss))),
        Image.LANCZOS,
    )
    rotated = wall.rotate(ROTATE, resample=Image.BICUBIC, expand=True)
    canvas = Image.new("RGBA", (W, H), BG + (255,))
    canvas.alpha_composite(rotated, ((W - rotated.width) // 2, (H - rotated.height) // 2))
    return canvas


def _radial_alpha(rx: float, ry: float, stops: list[tuple[float, float]]) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W]
    d = np.sqrt(((xx - W / 2) / rx) ** 2 + ((yy - H / 2) / ry) ** 2)
    return np.interp(d, [s[0] for s in stops] + [1e9],
                     [s[1] for s in stops] + [stops[-1][1]])


def _edge_alpha() -> np.ndarray:
    t = np.mgrid[0:H, 0:W][0] / (H - 1)
    return np.interp(t, [s[0] for s in EDGE], [s[1] for s in EDGE])


def _noise_tile(seed: int = 20261206, size: int = 160) -> np.ndarray:
    """Deterministic fractal value noise, an approximation of the CSS SVG grain."""
    rng = np.random.default_rng(seed)
    out = np.zeros((size, size), dtype=np.float32)
    total = 0.0
    for cell, weight in ((4, 1.0), (8, 0.6), (16, 0.35), (32, 0.2)):
        small = rng.random((cell, cell)).astype(np.float32)
        grid = Image.fromarray((small * 255).astype(np.uint8)).resize(
            (size, size), Image.BICUBIC
        )
        out += weight * (np.asarray(grid, dtype=np.float32) / 255.0)
        total += weight
    return out / total


def _apply_noise(arr: np.ndarray, alpha: float = 0.05, seed: int = 20261206) -> np.ndarray:
    tile = _noise_tile(seed)
    noise = np.tile(tile, (H // tile.shape[0] + 1, W // tile.shape[1] + 1))[:H, :W]
    src = noise[..., None]
    blended = np.where(arr <= 0.5, 2 * arr * src, 1 - 2 * (1 - arr) * (1 - src))
    return arr * (1 - alpha) + blended * alpha


def fit_logo(im: Image.Image, scale: float = 1.0) -> tuple[Image.Image, dict]:
    """covers.py fit(): size by ink area, not bounding box."""
    alpha = np.asarray(im)[:, :, 3]
    ys, xs = np.where(alpha > 12)
    if not len(xs):
        raise ValueError("logo is empty after trim")
    im = im.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    cov = float((np.asarray(im)[:, :, 3] > 128).mean())
    area = LOGO_AREA * scale ** 2
    area *= min(1.7, max(0.8, (0.42 / cov) ** 0.6))
    ar = im.width / max(im.height, 1)
    fw, fh = math.sqrt(area * ar), math.sqrt(area / ar)
    k = min(1.0, LOGO_MAX_W / fw, LOGO_MAX_H / fh)
    w, h = int(fw * k), int(fh * k)
    return im.resize((w, h), Image.LANCZOS), {"w": w, "h": h, "cov": round(cov, 4)}


def apply_logo(canvas: Image.Image, logo: Image.Image, mode: str = "color",
               scale: float = 1.0, dy: int = 0, dx: int = 0) -> tuple[Image.Image, dict]:
    lg, meta = fit_logo(logo, scale)
    if mode == "white":
        a = np.asarray(lg).copy()
        a[:, :, :3] = 255
        lg = Image.fromarray(a)
    elif mode == "invert":
        a = np.asarray(lg).copy()
        a[:, :, :3] = 255 - a[:, :, :3]
        lg = Image.fromarray(a)
    lw, lh = lg.size

    pad = 80
    shadow = Image.new("RGBA", (lw + 2 * pad, lh + 2 * pad), (0, 0, 0, 0))
    sm = Image.new("L", shadow.size, 0)
    sm.paste(lg.split()[3], (pad, pad))
    sm = sm.filter(ImageFilter.GaussianBlur(LOGO_BLUR / 2))
    alpha = (np.asarray(sm, dtype=np.float32) * LOGO_ALPHA).astype(np.uint8)
    black = Image.new("RGBA", shadow.size, (0, 0, 0, 255))
    black.putalpha(Image.fromarray(alpha))
    x = (W - lw) // 2 + dx
    y = (H - lh) // 2 + dy
    canvas.alpha_composite(black, (x - pad, y - pad + LOGO_DY))
    canvas.alpha_composite(lg, (x, y))
    meta.update({"x": x, "y": y, "mode": mode})
    return canvas, meta


def render_cover(posters: list[Image.Image], logo: Image.Image, tint: str | None,
                 logo_mode: str = "color", logo_scale: float = 1.0,
                 noise: bool = True, seed: int = 20261206) -> tuple[Image.Image, dict]:
    """Render one 1600x900 cover. Returns (RGB image, metadata)."""
    canvas = build_wall(posters)
    arr = np.asarray(canvas.convert("RGB"), dtype=np.float32) / 255.0

    if tint:
        tr = _hex(tint)
        th, ts, _ = _hsl(tr.reshape(1, 1, 3))
        _, _, light = _hsl(arr)
        blend = _rgb_from_hsl(np.full_like(light, th[0, 0]),
                              np.full_like(light, ts[0, 0]), light)
        arr = 0.32 * blend + 0.68 * arr
        stops = TINT_RADIAL[1]
        tint_rgb = tr
    else:
        stops = NEUTRAL_RADIAL[1]
        tint_rgb = NEUTRAL

    rx, ry = SHADE[0]
    a = _radial_alpha(rx, ry, SHADE[1])
    arr = arr * (1 - a[..., None]) + INK * a[..., None]

    ae = _edge_alpha()
    arr = arr * (1 - ae[..., None]) + INK * ae[..., None]

    rx, ry = TINT_RADIAL[0]
    at = _radial_alpha(rx, ry, stops)
    arr = arr * (1 - at[..., None]) + tint_rgb * at[..., None]

    if noise:
        arr = _apply_noise(arr, seed=seed)

    out = Image.fromarray((np.clip(arr, 0, 1) * 255 + 0.5).astype(np.uint8)).convert("RGBA")
    out, meta = apply_logo(out, logo, mode=logo_mode, scale=logo_scale)

    frame = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(frame).rectangle(
        [0, 0, W - 1, H - 1], outline=(255, 255, 255, int(FRAME_ALPHA * 255)), width=2
    )
    out.alpha_composite(frame)
    meta.update({"tint": tint, "noise": noise, "canvas": [W, H]})
    return out.convert("RGB"), meta


# -- geometry masks for verification ---------------------------------------
def wall_mask(ss: int = 2) -> Image.Image:
    """255 where the flat wall background (gaps, rounded corners) is visible."""
    wall = Image.new("L", (int(round(WALL_W * ss)), int(round(WALL_H * ss))), 255)
    d = ImageDraw.Draw(wall)
    for i in range(TILES):
        col, row = i % COLS, i // COLS
        x, y = col * (COL_W + GAP), row * (TILE_H + GAP)
        d.rounded_rectangle(
            [x * ss, y * ss, (x + COL_W) * ss - 1, (y + TILE_H) * ss - 1],
            radius=RADIUS * ss, fill=0,
        )
    wall = wall.resize((int(round(wall.width * SCALE / ss)),
                        int(round(wall.height * SCALE / ss))), Image.LANCZOS)
    wall = wall.rotate(ROTATE, resample=Image.BICUBIC, expand=True)
    canvas = Image.new("L", (W, H), 255)
    canvas.paste(wall, ((W - wall.width) // 2, (H - wall.height) // 2))
    return canvas
