"""Shared deterministic fixtures for the offline tests."""
from __future__ import annotations

import numpy as np
import cv2

from editorial_live_refresh.sources import Candidate
from editorial_live_refresh.tmdb import TmdbClient
from editorial_live_refresh.stremlist import StremlistClient


def poster_bytes(width: int = 500, height: int = 750, seed: int = 1) -> bytes:
    rng = np.random.default_rng(seed)
    image = rng.integers(0, 255, size=(height, width, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    assert ok
    return buf.tobytes()


def candidate(
    title: str,
    release: str | None,
    *,
    media: str = "movie",
    source_id: str | None = None,
    poster: str | None = None,
    precision: str = "day",
    index: int = 0,
    popularity: float = 0.0,
) -> Candidate:
    return Candidate(
        media_type=media,
        source_id=source_id or f"{media}:{title}",
        title=title,
        release_date=release,
        precision=precision,
        poster_url=poster or f"https://example.invalid/{title.replace(' ', '_')}.jpg",
        source_kind="test",
        source_index=index,
        extra={"popularity": popularity},
    )


class FakeTmdb(TmdbClient):
    def __init__(self):
        super().__init__("not-a-real-key")

    def discover(self, media, params):  # noqa: D401
        raise AssertionError("offline test must not call discover")


class FakeStremlist(StremlistClient):
    def __init__(self):
        super().__init__(None)

    def catalog(self, media, catalog_id):
        raise AssertionError("offline test must not call the addon")


def downloader_for(mapping):
    def _download(url):
        value = mapping.get(url)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise AssertionError(f"unexpected poster URL {url}")
        return value

    return _download
