"""Minimal TMDB client.

The key is held in memory, never printed, never written to a report, and never
placed in an error message.  All calls are read-only GETs.
"""
from __future__ import annotations

import os
import urllib.parse
from pathlib import Path

from .transport import HttpError, request_json, url_with_params

API = "https://api.themoviedb.org/3/"
IMAGE = "https://image.tmdb.org/t/p/w500"


class TmdbError(RuntimeError):
    pass


class TmdbClient:
    def __init__(self, key: str, *, timeout: float = 30.0):
        self._key = key
        self.timeout = timeout

    def __repr__(self) -> str:
        return "TmdbClient(key=<redacted>)"

    def _get(self, path: str, params: dict | None = None):
        params = dict(params or {})
        params["api_key"] = self._key
        url = url_with_params(API + path.lstrip("/"), params)
        try:
            payload = request_json(url, timeout=self.timeout)
        except HttpError as exc:
            raise TmdbError(f"TMDB request failed for {path.split('?')[0]} ({exc})") from None
        if not isinstance(payload, dict):
            raise TmdbError(f"TMDB returned a non-object payload for {path}")
        return payload

    def discover(self, media: str, params: dict) -> dict:
        return self._get(f"discover/{media}", params)

    def list(self, list_id: int, page: int = 1) -> dict:
        return self._get(f"list/{list_id}", {"language": "en-US", "page": page})

    def collection(self, collection_id: int) -> dict:
        return self._get(f"collection/{collection_id}", {"language": "en-US"})


def load_key(*, key_file: str | Path | None = None, property_name: str = "tmdb_api_key_1") -> str:
    """Load a TMDB key from an explicit properties file or TMDB_API_KEY."""
    if key_file:
        path = Path(key_file).expanduser()
        if not path.is_file():
            raise TmdbError("TMDB key file is missing")
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(property_name + "="):
                value = line.split("=", 1)[1].strip()
                if value:
                    return value
        raise TmdbError("TMDB key property is missing")
    value = os.environ.get("TMDB_API_KEY", "").strip()
    if not value:
        raise TmdbError("no TMDB key: pass --tmdb-key-file or set TMDB_API_KEY")
    return value


def poster_url(path: str) -> str:
    if not path:
        raise TmdbError("empty poster path")
    return IMAGE + path


def redact(value: str) -> str:
    """Defensive redaction for anything accidentally printed."""
    if not value:
        return value
    if len(value) <= 8:
        return "***"
    return value[:3] + "..." + value[-2:]
