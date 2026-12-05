"""Deterministic offline TMDB fixtures for the integrated prototype.

The fake client exposes exactly the two methods the selector is allowed to use.
Popularity/discover/new-release methods are present only so an accidental
fallback fails loudly in tests. Poster images map to four local synthetic JPEGs
that are clearly labelled fixtures, not TMDB artwork.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import cv2
import numpy as np

from decades_live.composition import decode_image, validate_poster
from decades_live.images import ImageError

DECADE_COUNTS: dict[int, int] = {
    1930: 4,
    1940: 7,
    1950: 11,
    1960: 12,
    1970: 12,
    1980: 12,
    1990: 12,
    2000: 12,
    2010: 12,
    2020: 12,
}
FIXTURE_TODAY = date(2026, 12, 5)
POSTER_FILES = ("fixture_a.jpg", "fixture_b.jpg", "fixture_c.jpg", "fixture_d.jpg")


def _iso_date(year: int, index: int) -> str:
    month = 1 + (index % 12)
    day = 1 + (index % 27)
    return f"{year:04d}-{month:02d}-{day:02d}"


def build_entries() -> list[dict]:
    entries: list[dict] = []
    for decade, count in DECADE_COUNTS.items():
        for index in range(count):
            media_type = "tv" if decade >= 1950 and index % 3 == 2 else "movie"
            tmdb_id = 100_000 + decade * 10 + index
            year = decade + (index % (6 if decade == 2020 else 10))
            release_date = _iso_date(year, index)
            entry = {
                "id": tmdb_id,
                "media_type": media_type,
                "vote_count": 80 if media_type == "movie" else 40,
                "vote_average": 7.0,
                "poster_path": f"/fixture-{tmdb_id}.jpg",
                "fixture_decade": f"{decade}s",
            }
            if media_type == "tv":
                entry["first_air_date"] = release_date
                entry["original_name"] = f"{decade}s Fixture TV {index:02d}"
            else:
                entry["release_date"] = release_date
                entry["original_title"] = f"{decade}s Fixture Movie {index:02d}"
            entries.append(entry)

    # Interleave decades so no decade occupies only one page.
    entries.sort(key=lambda e: (int(e["poster_path"].split("-")[1].split(".")[0]) % 10, e["fixture_decade"]))
    # Noise the selector must skip: people, undated items, future release.
    noise = [
        {"id": 1, "media_type": "person", "popularity": 99.0},
        {"id": 2, "media_type": "person", "popularity": 98.0},
        {"id": 3, "media_type": "movie", "original_title": "Undated Fixture"},
        {"id": 4, "media_type": "movie", "release_date": "2029-12-31", "original_title": "Future Fixture", "vote_count": 999, "poster_path": "/fixture-4.jpg"},
        {"id": 5, "media_type": "tv", "first_air_date": "", "original_name": "Empty Date Fixture"},
        {"id": 6, "media_type": "movie", "release_date": "not-a-date", "original_title": "Malformed Date Fixture"},
    ]
    entries[5:5] = noise
    # Duplicate provider row: the second occurrence must be ignored.
    entries.insert(20, dict(entries[0]))
    return entries


def split_pages(entries: list[dict], page_size: int = 60) -> list[list[dict]]:
    return [entries[index : index + page_size] for index in range(0, len(entries), page_size)]


class FakeTMDBClient:
    def __init__(self, page_size: int = 60) -> None:
        self.entries = build_entries()
        self.pages = split_pages(self.entries, page_size=page_size)
        self.calls = {"weekly_trending": [], "poster_images": []}

    def weekly_trending(self, page: int) -> dict:
        if not 1 <= page <= len(self.pages):
            raise AssertionError(f"page {page} outside fixture range 1..{len(self.pages)}")
        self.calls["weekly_trending"].append(page)
        return {
            "page": page,
            "total_pages": len(self.pages),
            "total_results": len(self.entries),
            "results": self.pages[page - 1],
        }

    def poster_images(self, media_type: str, tmdb_id: int, languages) -> dict:
        if media_type not in ("movie", "tv"):
            raise AssertionError(f"unexpected media type {media_type}")
        self.calls["poster_images"].append((media_type, tmdb_id, tuple(languages)))
        posters = [
            {
                "file_path": f"/fixture-{tmdb_id}.jpg",
                "iso_639_1": "en",
                "vote_average": 7.0,
                "vote_count": 10,
                "width": 500,
                "height": 750,
            }
        ]
        if tmdb_id % 2 == 0:
            # A higher-rated Turkish poster must never win while the profile is
            # English-only. This makes an accidental tr preference detectable.
            posters.insert(
                0,
                {
                    "file_path": f"/fixture-tr-{tmdb_id}.jpg",
                    "iso_639_1": "tr",
                    "vote_average": 9.9,
                    "vote_count": 99,
                    "width": 1000,
                    "height": 1500,
                },
            )
        return {"id": tmdb_id, "posters": posters}

    def _forbidden(self, *args, **kwargs):
        raise AssertionError("fallback endpoint must never be called")

    popular = _forbidden
    discover = _forbidden
    top_rated = _forbidden
    now_playing = _forbidden
    upcoming = _forbidden
    new_releases = _forbidden


def ensure_fixture_posters(directory: str | Path | None = None) -> list[Path]:
    """Create four deterministic, clearly-labelled synthetic posters."""
    root = Path(directory) if directory is not None else Path(__file__).resolve().parent / "posters"
    root.mkdir(parents=True, exist_ok=True)
    paths = [root / name for name in POSTER_FILES]
    if all(path.is_file() and path.stat().st_size > 1000 for path in paths):
        return paths

    width, height = 500, 750
    palettes = [
        ((18, 28, 54), (232, 168, 64), "A"),
        ((64, 18, 34), (86, 214, 176), "B"),
        ((16, 62, 48), (238, 106, 84), "C"),
        ((48, 30, 78), (250, 212, 92), "D"),
    ]
    for path, (dark, bright, letter) in zip(paths, palettes):
        yy, xx = np.mgrid[0:height, 0:width]
        t = yy / (height - 1)
        canvas = np.zeros((height, width, 3), np.uint8)
        for channel in range(3):
            canvas[:, :, channel] = (
                dark[channel] * (1 - t) + bright[channel] * t
            ).astype(np.uint8)
        # Diagonal bands.
        band = (((xx + yy) // 56) % 2).astype(np.uint8)
        canvas[band == 1] = (
            canvas[band == 1].astype(np.float32) * 0.82
            + np.array(bright, np.float32) * 0.18
        ).astype(np.uint8)
        cv2.rectangle(canvas, (28, 28), (width - 29, height - 29), bright, 4)
        cv2.rectangle(canvas, (44, height - 170), (width - 44, height - 44), (12, 12, 12), -1)
        cv2.putText(
            canvas,
            f"FIXTURE {letter}",
            (44, 160),
            cv2.FONT_HERSHEY_DUPLEX,
            2.0,
            (255, 255, 255),
            5,
            cv2.LINE_AA,
        )
        cv2.putText(
            canvas,
            "NOT TMDB ARTWORK",
            (44, 222),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (255, 255, 255),
            3,
            cv2.LINE_AA,
        )
        cv2.putText(
            canvas,
            "OFFLINE TEST ONLY",
            (44, height - 104),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.9,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            canvas,
            f"SLOT {letter}  /  500x750",
            (44, height - 62),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.62,
            (220, 220, 220),
            2,
            cv2.LINE_AA,
        )
        ok, encoded = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if not ok:
            raise RuntimeError(f"could not encode fixture poster {path}")
        path.write_bytes(encoded.tobytes())
    return paths


class FixturePosterSource:
    """Map every fixture poster URL to one of four local synthetic images."""

    def __init__(self, poster_dir: str | Path | None = None) -> None:
        self.paths = ensure_fixture_posters(poster_dir)
        self.hits = 0
        self.misses = 0

    def _path_for(self, url: str) -> Path:
        match = re.search(r"(\d+)", url.rsplit("/", 1)[-1])
        if match is None:
            raise ImageError(f"fixture poster URL has no id: {url}")
        return self.paths[int(match.group(1)) % len(self.paths)]

    def load(self, url: str):
        try:
            path = self._path_for(url)
        except ImageError:
            self.misses += 1
            raise
        if not path.is_file():
            self.misses += 1
            raise ImageError(f"fixture image missing: {path}")
        self.hits += 1
        try:
            image = decode_image(path.read_bytes(), source=path.name)
            return validate_poster(image, source=path.name)
        except Exception as exc:  # noqa: BLE001
            raise ImageError(str(exc)) from None

    def stats(self) -> dict:
        return {"kind": "synthetic-fixture", "hits": self.hits, "misses": self.misses}
