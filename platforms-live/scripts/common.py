"""Shared geometry, mask and image helpers.

Standalone: this module reads only files inside this package. It implements the
same four-slot geometry that was proved in `work/decade-mask-proof` for the
700x394 Nuvio cover template and the same rounded-rectangle construction, so
the `new-releases` masks regenerate byte-identically (verified by SHA-256).
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
SOURCE = ROOT / "source"
OUT = ROOT / "out"
CHECKS = ROOT / "checks"
IMAGE_W, IMAGE_H = 700, 394


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def sha256_bytes(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_geometry() -> dict:
    return read_json(CONFIG / "geometry.json")


def load_targets() -> dict:
    return read_json(CONFIG / "targets.json")


@dataclass(frozen=True)
class Affine:
    M: np.ndarray
    MINV: np.ndarray
    width: int
    height: int


def affine(rotation_deg: float = -21.9) -> Affine:
    c = (IMAGE_W / 2.0, IMAGE_H / 2.0)
    m = cv2.getRotationMatrix2D(c, rotation_deg, 1.0)
    ca, sa = abs(m[0, 0]), abs(m[0, 1])
    rw = int(IMAGE_H * sa + IMAGE_W * ca)
    rh = int(IMAGE_W * sa + IMAGE_H * ca)
    m[0, 2] += rw / 2.0 - c[0]
    m[1, 2] += rh / 2.0 - c[1]
    return Affine(m, cv2.invertAffineTransform(m), rw, rh)


def to_rect(a: Affine, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    u = a.M[0, 0] * x + a.M[0, 1] * y + a.M[0, 2]
    v = a.M[1, 0] * x + a.M[1, 1] * y + a.M[1, 2]
    return u, v


def rectify(img: np.ndarray, a: Affine) -> np.ndarray:
    return cv2.warpAffine(
        img, a.M, (a.width, a.height), flags=cv2.INTER_CUBIC, borderValue=(0, 0, 0)
    )


def unrectify(img: np.ndarray, a: Affine) -> np.ndarray:
    return cv2.warpAffine(
        img, a.MINV, (IMAGE_W, IMAGE_H), flags=cv2.INTER_CUBIC, borderValue=(0, 0, 0)
    )


def rounded_rect_mask(rect, a: Affine, radius: float = 8.0) -> np.ndarray:
    """Boolean HxW mask in ORIGINAL space.

    Identical construction to the decade-mask proof: a pixel centre is inside
    when its rectified coordinate falls in the rounded rectangle.
    """
    yy, xx = np.mgrid[0:IMAGE_H, 0:IMAGE_W]
    u, v = to_rect(a, xx.astype(np.float64), yy.astype(np.float64))
    x0, y0, x1, y1 = rect
    r = float(radius)
    inside = (u >= x0) & (u <= x1) & (v >= y0) & (v <= y1)
    tl = (u < x0 + r) & (v < y0 + r)
    tr = (u > x1 - r) & (v < y0 + r)
    bl = (u < x0 + r) & (v > y1 - r)
    br = (u > x1 - r) & (v > y1 - r)
    corner = (
        (tl & (((u - (x0 + r)) ** 2 + (v - (y0 + r)) ** 2) <= r * r))
        | (tr & (((u - (x1 - r)) ** 2 + (v - (y0 + r)) ** 2) <= r * r))
        | (bl & (((u - (x0 + r)) ** 2 + (v - (y1 - r)) ** 2) <= r * r))
        | (br & (((u - (x1 - r)) ** 2 + (v - (y1 - r)) ** 2) <= r * r))
    )
    return inside & (~(tl | tr | bl | br) | corner)


def erode_mask(mask: np.ndarray, iterations: int) -> np.ndarray:
    if iterations <= 0:
        return mask.copy()
    return cv2.erode(
        mask.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=iterations
    ).astype(bool)


def guard_mask(rects) -> np.ndarray:
    mask = np.zeros((IMAGE_H, IMAGE_W), dtype=bool)
    for x0, y0, x1, y1 in rects or []:
        mask[max(0, int(y0)) : min(IMAGE_H, int(y1)), max(0, int(x0)) : min(IMAGE_W, int(x1))] = True
    return mask


def protected_mask(geometry: dict) -> np.ndarray:
    mask = np.zeros((IMAGE_H, IMAGE_W), dtype=bool)
    for x0, y0, x1, y1 in geometry["protected_rects"]:
        mask[int(y0) : int(y1), int(x0) : int(x1)] = True
    return mask


def left_fade_mask(geometry: dict, a: Affine) -> np.ndarray:
    yy, xx = np.mgrid[0:IMAGE_H, 0:IMAGE_W]
    u, _ = to_rect(a, xx.astype(np.float64), yy.astype(np.float64))
    return u < float(geometry["left_fade_u"])


def _measure_edge(
    gx: np.ndarray, gy: np.ndarray, ori: str, a: int, b: int, guess: float, win: int = 4
) -> tuple[float, float, float]:
    if ori == "v":
        prof = gx[a:b, int(guess) - win : int(guess) + win + 1].mean(0)
        off = int(guess) - win
    else:
        prof = gy[int(guess) - win : int(guess) + win + 1, a:b].mean(1)
        off = int(guess) - win
    i = int(np.argmax(prof))
    peak = float(prof[i])
    base = float(np.median(prof)) + 1e-6
    pos = off + i
    if 0 < i < len(prof) - 1:
        p0, p1, p2 = prof[i - 1], prof[i], prof[i + 1]
        den = p0 - 2.0 * p1 + p2
        if den != 0:
            pos += float(0.5 * (p0 - p2) / den)
    return pos, peak, peak / base


def measure_slots(gray_rect: np.ndarray, geometry: dict) -> dict[str, list[dict]]:
    gx = np.abs(cv2.Sobel(gray_rect, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray_rect, cv2.CV_32F, 0, 1, ksize=3))
    out: dict[str, list[dict]] = {}
    for slot, edges in geometry["edge_probes"].items():
        rows = []
        for name, ori, a, b, guess in edges:
            pos, peak, snr = _measure_edge(gx, gy, ori, a, b, guess)
            rows.append(
                {
                    "edge": name,
                    "declared": float(guess),
                    "measured": round(pos, 3),
                    "snr": round(snr, 3),
                    "peak": round(peak, 3),
                    "weak": bool(snr < 2.0),
                }
            )
        out[slot] = rows
    return out


def slot_status(rows: list[dict], template: tuple, tolerance: float = 2.0) -> tuple[str, dict]:
    """Classify a slot against the family template.

    Returns (status, info) where status is proved / proved_weak /
    internal_edge_outlier / unproved. Deltas are measured - template.
    """
    x0, y0, x1, y1 = template
    expected = {"left": x0, "right": x1, "top": y0, "bottom": y1}
    deltas = []
    for row in rows:
        row["delta"] = round(row["measured"] - expected[row["edge"]], 3)
        if not row["weak"]:
            deltas.append(abs(row["delta"]))
    within2 = sum(1 for d in deltas if d <= tolerance)
    worst = max(deltas) if deltas else 999.0
    info = {
        "reliable_edges": len(deltas),
        "weak_edges": len(rows) - len(deltas),
        "within_2px": within2,
        "max_reliable_delta": round(worst, 2) if deltas else None,
    }
    if len(deltas) >= 3 and worst <= tolerance:
        return "proved", info
    if len(deltas) == 2 and worst <= tolerance:
        return "proved_weak", info
    if len(deltas) >= 2 and worst <= 5.0 and within2 >= len(deltas) - 1 and within2 >= 1:
        return "internal_edge_outlier", info
    return "unproved", info


APPLICABLE = ("proved", "proved_weak", "internal_edge_outlier")
EROSION = {"proved": 1, "proved_weak": 2, "internal_edge_outlier": 2}


def fit_poster(poster: np.ndarray, rect: tuple) -> np.ndarray:
    x0, y0, x1, y1 = rect
    tw = max(1, int(round(x1 - x0)))
    th = max(1, int(round(y1 - y0)))
    ph, pw = poster.shape[:2]
    scale = max(tw / float(pw), th / float(ph))
    rw, rh = max(1, int(math.ceil(pw * scale))), max(1, int(math.ceil(ph * scale)))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    resized = cv2.resize(poster, (rw, rh), interpolation=interp)
    cx = max(0, (rw - tw) // 2)
    cy = max(0, int(round((rh - th) * 0.45)))
    cx = min(cx, max(0, rw - tw))
    cy = min(cy, max(0, rh - th))
    crop = resized[cy : cy + th, cx : cx + tw]
    if crop.shape[0] != th or crop.shape[1] != tw:
        crop = cv2.resize(crop, (tw, th), interpolation=cv2.INTER_CUBIC)
    return crop


def render_slot(dst: np.ndarray, mask: np.ndarray, rect: tuple, poster: np.ndarray, a: Affine) -> int:
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return 0
    u, v = to_rect(a, xs.astype(np.float64), ys.astype(np.float64))
    x0, y0, x1, y1 = rect
    fitted = fit_poster(poster, rect)
    th, tw = fitted.shape[:2]
    px = np.clip((u - x0) / (x1 - x0), 0.0, 1.0) * (tw - 1)
    py = np.clip((v - y0) / (y1 - y0), 0.0, 1.0) * (th - 1)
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
    dst[ys, xs] = sampled
    return int(len(xs))


def dhash(img: np.ndarray, size: int = 8) -> int:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    small = cv2.resize(gray, (size + 1, size), interpolation=cv2.INTER_AREA)
    bits = small[:, 1:] > small[:, :-1]
    value = 0
    for bit in bits.flatten():
        value = (value << 1) | int(bit)
    return value


def hamming(a: int, b: int) -> int:
    return int((a ^ b).bit_count())


def load_cover(slug: str) -> np.ndarray:
    path = SOURCE / "covers" / f"{slug}.jpg"
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None or img.shape != (IMAGE_H, IMAGE_W, 3):
        raise SystemExit(f"bad cover {path}")
    return img
