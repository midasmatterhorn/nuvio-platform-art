"""Reference poster-wall geometry for the live platform covers.

The New Releases cover at ``platforms-live/covers/folder-np-new.png`` is the
approved layout reference:

* 700x394 canvas (this package renders the same geometry at 1400x788 = 2x),
* a poster wall tilted -21.9 degrees,
* four prominent poster slots at fixed positions,
* a dark gradient over the left third.

The slot rectangles and the four visible-edge measurements were proved in
``work/decade-mask-proof`` (``checks/edge_geometry.json``) and are pinned in
``platforms-live/config/geometry.json``.  This module pins the same numbers so a
standalone checkout of the package can rasterise the reference masks without
reading any other workspace directory.

Coordinate systems
------------------
* *canvas* coordinates are the 700x394 (or 1400x788) output pixels.
* *rectified* coordinates are the canvas rotated back by +21.9 degrees, so the
  tilted wall becomes an axis-aligned grid.  ``matrix()`` maps canvas -> rectified
  and ``rectified_size()`` returns the covering rectified canvas.

Everything here is pure Pillow; no OpenCV or NumPy is required.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter

# --- Pinned reference geometry (1x, 700x394) --------------------------------
CANVAS_W = 700
CANVAS_H = 394
ROTATION_DEG = -21.9          # image-analysis sign: a clockwise wall tilt
CORNER_RADIUS = 8.0           # measured rounded-corner radius at 1x
SLOT_ORDER = ("snow", "robin", "dracula", "disney")

# Full slot rectangles in rectified space, from the New Releases proof.
SLOT_RECTS: dict[str, tuple[float, float, float, float]] = {
    "snow": (352.3, -35.0, 500.9, 187.9),
    "robin": (352.5, 201.7, 501.0, 424.5),
    "dracula": (514.8, 265.0, 677.5, 488.4),
    "disney": (352.5, 439.0, 501.0, 685.0),
}

# The rectified grid that the four slots sit on.  The proof rectangles land on
# this lattice to within 2 px; the renderer uses the lattice for the rest of the
# wall and the exact proof rectangles for the four prominent slots.
GRID_LEFT = 352.5
GRID_TOP = -35.0
COL_STEP = 162.3
COL_DROP = 63.0
ROW_STEP = 237.0
TILE_W = 148.5
TILE_H = 222.8

# --- Left gradient (1x) ------------------------------------------------------
FADE_START = 120.0
FADE_END = 430.0
VIGNETTE_STRENGTH = 0.28

# --- Logo placement (1x) -----------------------------------------------------
LOGO_BOX_W = 215
LOGO_BOX_H = 95
LOGO_X = 38

# Prominence order copied from the established New Releases compositor: the
# newest poster goes to the most prominent slot.
SLOT_PROMINENCE = ("robin", "dracula", "disney", "snow")


@dataclass(frozen=True)
class Geometry:
    """Canvas scale and the affine transform for one output size."""

    scale: int
    width: int
    height: int
    rectified_width: int
    rectified_height: int
    matrix: tuple[float, float, float, float, float, float]

    def slot_rect(self, slot: str) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = SLOT_RECTS[slot]
        s = self.scale
        return (x0 * s, y0 * s, x1 * s, y1 * s)

    def logo_box(self) -> tuple[int, int]:
        return LOGO_BOX_W * self.scale, LOGO_BOX_H * self.scale

    def logo_origin(self, logo_height: int) -> tuple[int, int]:
        return LOGO_X * self.scale, (self.height - logo_height) // 2


def _base_matrix() -> tuple[tuple[float, float, float, float, float, float], int, int]:
    """canvas(700x394) -> rectified affine, the same transform as the proof.

    Equivalent to ``cv2.getRotationMatrix2D(centre, -21.9, 1)`` followed by the
    translation that moves the rotated image into a positive rectified canvas.
    """
    cx, cy = CANVAS_W / 2.0, CANVAS_H / 2.0
    angle = math.radians(ROTATION_DEG)
    cos, sin = math.cos(angle), math.sin(angle)
    alpha, beta = cos, sin

    rw = int(CANVAS_H * abs(sin) + CANVAS_W * abs(cos))
    rh = int(CANVAS_W * abs(sin) + CANVAS_H * abs(cos))

    tx = (1 - alpha) * cx - beta * cy
    ty = beta * cx + (1 - alpha) * cy
    tx += rw / 2.0 - cx
    ty += rh / 2.0 - cy
    return (alpha, beta, tx, -beta, alpha, ty), rw, rh


_BASE, _BASE_RW, _BASE_RH = _base_matrix()


def geometry(scale: int = 2) -> Geometry:
    """Return the geometry for ``scale`` (2 = 1400x788).

    Scaling the canvas must NOT scale the rotation coefficients: the transform
    stays a similarity, only the translation and the rectified canvas double.
    """
    if scale < 1:
        raise ValueError("scale must be positive")
    a, b, c, d, e, f = _BASE
    width, height = CANVAS_W * scale, CANVAS_H * scale
    matrix = (a, b, c * scale, d, e, f * scale)
    return Geometry(
        scale=scale,
        width=width,
        height=height,
        rectified_width=_BASE_RW * scale,
        rectified_height=_BASE_RH * scale,
        matrix=matrix,
    )


def to_canvas(rectified: Image.Image, geo: Geometry) -> Image.Image:
    """Rotate a rectified wall back onto the output canvas."""
    return rectified.transform(
        (geo.width, geo.height),
        Image.Transform.AFFINE,
        geo.matrix,
        resample=Image.Resampling.BICUBIC,
    )


def rounded_mask(
    size: tuple[int, int], radius: float, *, scale: int
) -> Image.Image:
    """A single rounded-rectangle mask at the current supersampling scale."""
    w, h = size
    mask = Image.new("L", (max(1, w), max(1, h)), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, max(0, w - 1), max(0, h - 1)),
        radius=max(1, round(radius * scale)),
        fill=255,
    )
    return mask


def slot_mask(slot: str, geo: Geometry) -> Image.Image:
    """The reference slot mask in canvas coordinates (L, 255 inside)."""
    x0, y0, x1, y1 = geo.slot_rect(slot)
    w, h = max(1, round(x1 - x0)), max(1, round(y1 - y0))
    local = rounded_mask((w, h), CORNER_RADIUS, scale=geo.scale)

    # Draw into rectified space, then sample back to the canvas.  Off-canvas
    # parts of the rotated mask are clipped by the transform automatically.
    rectified = Image.new("L", (geo.rectified_width, geo.rectified_height), 0)
    rectified.paste(local, (round(x0), round(y0)))
    return rectified.transform(
        (geo.width, geo.height),
        Image.Transform.AFFINE,
        geo.matrix,
        resample=Image.Resampling.BILINEAR,
    ).point(lambda value: 255 if value >= 128 else 0)


def slot_masks(geo: Geometry) -> dict[str, Image.Image]:
    return {slot: slot_mask(slot, geo) for slot in SLOT_ORDER}


def grid_cells(geo: Geometry) -> list[tuple[int, int, int, int, int]]:
    """Background grid cells that intersect the rectified canvas.

    Returns ``(col, row, x, y, w, h)`` rectangles in rectified coordinates.
    The four reference slots are part of this lattice; callers skip them when
    filling the background.
    """
    s = geo.scale
    cells: list[tuple[int, int, int, int, int]] = []
    tw, th = round(TILE_W * s), round(TILE_H * s)
    for col in range(-6, 8):
        x = GRID_LEFT * s + COL_STEP * s * col
        if x > geo.rectified_width or x + tw < 0:
            continue
        for row in range(-4, 6):
            y = GRID_TOP * s + COL_DROP * s * col + ROW_STEP * s * row
            if y > geo.rectified_height or y + th < 0:
                continue
            cells.append((col, row, round(x), round(y), tw, th))
    return cells


def hero_cells() -> dict[str, tuple[int, int]]:
    """Lattice coordinates of the four prominent slots."""
    return {"snow": (0, 0), "robin": (0, 1), "disney": (0, 2), "dracula": (1, 1)}


def scrim(size: tuple[int, int], scale: int) -> Image.Image:
    """Black left-to-right scrim with a soft corner falloff (canvas space)."""
    w, h = size
    alpha = Image.new("L", (w, 1), 0)
    px = alpha.load()
    start, end = FADE_START * scale, FADE_END * scale
    for x in range(w):
        if x <= start:
            value = 255
        elif x >= end:
            value = 0
        else:
            t = (x - start) / (end - start)
            t = t * t * (3 - 2 * t)
            value = round(255 * (1 - t))
        px[x, 0] = value
    alpha = alpha.resize((w, h), Image.Resampling.NEAREST)

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    layer.putalpha(alpha)

    # Corner falloff keeps the focus on the logo side.
    vignette = Image.new("L", (w, h), 0)
    ImageDraw.Draw(vignette).ellipse(
        (-int(w * 0.35), -int(h * 0.5), int(w * 1.05), int(h * 1.5)), fill=90
    )
    vignette = vignette.filter(ImageFilter.BoxBlur(int(140 * scale)))
    dark = Image.new("RGBA", (w, h), (0, 0, 0, 255))
    dark.putalpha(vignette.point(lambda value: int((255 - value) * VIGNETTE_STRENGTH)))
    return Image.alpha_composite(layer, dark)
