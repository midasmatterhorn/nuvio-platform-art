"""Shared test helpers: synthetic posters, a fake TMDB, temp publish dirs."""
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
    """A deterministic, plausible portrait poster (342x513 JPEG)."""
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
    draw.text((40, 460), f"{hue:03d}", fill=(255, 255, 255))
    img.save(path, format="JPEG", quality=88)


def make_posters(directory: str, slug: str, count: int = 18) -> list[dict]:
    os.makedirs(directory, exist_ok=True)
    records = []
    for i in range(count):
        name = f"{i:02d}.jpg"
        path = os.path.join(directory, name)
        make_poster(path, i, slug)
        records.append({
            "id": 900000 + i, "title": f"{slug} fixture {i:02d}",
            "release_date": f"2026-{(i % 9) + 1:02d}-{(i % 27) + 1:02d}",
            "vote_count": 100 + i, "poster_path": f"/fixture-{i:02d}.jpg",
            "file": name, "sha256": _sha(path),
        })
    return records


def tmdb_rows(count: int = 18, future: int = 0) -> list[dict]:
    rows = []
    for i in range(count):
        rows.append({
            "id": 1000 + i, "title": f"Fixture Release {i:02d}",
            "release_date": f"2026-{(i % 9) + 1:02d}-{(i % 27) + 1:02d}",
            "poster_path": f"/fixture-poster-{i:02d}.jpg",
            "vote_count": 200 + i,
        })
    for i in range(future):
        rows.append({
            "id": 5000 + i, "title": f"Unreleased {i:02d}",
            "release_date": "2027-05-01",
            "poster_path": f"/future-{i:02d}.jpg", "vote_count": 999,
        })
    return rows


class FakeTMDB:
    ROWS = None

    def __init__(self, key, cache_dir):
        self.key = key
        self.cache_dir = cache_dir

    def get(self, endpoint, **params):
        if self.ROWS is None:
            raise AssertionError("FakeTMDB.ROWS must be set by the test")
        return {"results": list(self.ROWS), "total_pages": 1}

    def image(self, path, size, dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        make_poster(dest, sum(path.encode()) % 18, "download")
        return dest


class FailingTMDB(FakeTMDB):
    def get(self, endpoint, **params):
        from tmdb_client import TMDBError
        raise TMDBError("TMDB request failed: discover/movie (HTTP 401)")


def make_publish_dir(directory: str, slugs: list[str] | None = None) -> None:
    """Last-good set: dummy bytes are enough for sync/hash tests."""
    os.makedirs(directory, exist_ok=True)
    for slug in slugs or SLUGS:
        with open(os.path.join(directory, slug + ".webp"), "wb") as f:
            f.write(b"LAST-GOOD-" + slug.encode() + b"-" + b"x" * 64)


def make_publish_dir_from_originals(directory: str, originals: str,
                                    slugs: list[str] | None = None) -> None:
    os.makedirs(directory, exist_ok=True)
    for slug in slugs or SLUGS:
        with open(os.path.join(originals, slug + ".webp"), "rb") as src, \
                open(os.path.join(directory, slug + ".webp"), "wb") as dst:
            dst.write(src.read())
