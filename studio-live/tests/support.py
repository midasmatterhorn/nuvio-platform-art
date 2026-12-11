"""Shared test helpers: synthetic posters, logos, a fake TMDB, temp dirs."""
from __future__ import annotations

import hashlib
import os

from PIL import Image, ImageDraw

SLUGS = ["20th-century", "a24", "blumhouse", "dc", "lionsgate", "lucasfilm",
         "marvel-studios", "paramount", "pixar", "searchlight", "sony-pictures",
         "studio-ghibli", "universal", "warner-bros"]


def _sha(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def make_poster(path: str, index: int, slug: str = "") -> None:
    hue = (index * 37 + (len(slug) * 11)) % 360
    img = Image.new("RGB", (342, 513), (30, 30, 40))
    draw = ImageDraw.Draw(img)
    for y in range(513):
        t = y / 512
        draw.line([(0, y), (342, y)],
                  fill=(int(40 + 120 * abs(hue / 360 - t)),
                        int(30 + 150 * t), int(90 + 100 * (1 - t))))
    draw.rectangle([24, 90, 318, 420], outline=(240, 240, 240), width=6)
    draw.text((40, 40), f"{slug} #{index:02d}", fill=(255, 255, 255))
    img.save(path, format="JPEG", quality=88)


def make_posters(directory: str, count: int = 18, slug: str = "") -> list[str]:
    os.makedirs(directory, exist_ok=True)
    paths = []
    for i in range(count):
        path = os.path.join(directory, f"{i:02d}.jpg")
        make_poster(path, i, slug)
        paths.append(path)
    return paths


def make_logo(path: str, color=(255, 255, 255), size=(600, 240)) -> None:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle([10, 10, size[0] - 10, size[1] - 10], fill=color + (255,))
    d.rectangle([60, 80, size[0] - 60, size[1] - 80], fill=(0, 0, 0, 255))
    img.save(path, format="PNG")


def tmdb_rows(count: int = 18, future: int = 0, start_year: int = 2025) -> list[dict]:
    rows = []
    for i in range(count):
        rows.append({
            "id": 1000 + i,
            "title": f"Fixture Release {i:02d}",
            "release_date": f"{start_year - (i // 12)}-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}",
            "poster_path": f"/fixture-poster-{i:02d}.jpg",
            "vote_count": 200 + i,
        })
    for i in range(future):
        rows.append({
            "id": 9000 + i, "title": f"Future {i}",
            "release_date": f"{start_year + 1}-01-0{i + 1}",
            "poster_path": f"/future-{i}.jpg", "vote_count": 500,
        })
    return rows


def make_publish_dir(directory: str, slugs=None) -> None:
    os.makedirs(directory, exist_ok=True)
    slugs = slugs or SLUGS
    for slug in slugs:
        path = os.path.join(directory, slug + ".webp")
        Image.new("RGB", (1600, 900), (12, 12, 16)).save(
            path, format="WEBP", lossless=True, quality=100)


def sha(path: str) -> str:
    return _sha(path)
