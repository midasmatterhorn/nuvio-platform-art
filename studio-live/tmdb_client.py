"""Minimal TMDB v3 client with a private, on-disk cache.

The key is never printed, logged, written into a report, or included in an
exception message. Supply it through ``TMDB_API_KEY`` or ``--tmdb-key-file``.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.themoviedb.org/3/"
IMG = "https://image.tmdb.org/t/p/"
UA = "studio-live-refresh/1.0"


class TMDBError(RuntimeError):
    pass


def _redact(text: str, key: str) -> str:
    return text.replace(key, "[redacted]") if key else text


class TMDB:
    def __init__(self, key: str | None, cache_dir: str, timeout: int = 30):
        self.key = key or ""
        self.cache_dir = cache_dir
        self.timeout = timeout
        os.makedirs(cache_dir, exist_ok=True)

    # -- plumbing ---------------------------------------------------------
    def _cache_path(self, endpoint: str, params: dict) -> str:
        clean = {k: v for k, v in params.items() if v not in (None, "")}
        digest = hashlib.sha256(
            (endpoint + json.dumps(clean, sort_keys=True)).encode()
        ).hexdigest()[:24]
        return os.path.join(self.cache_dir, f"{digest}.json")

    def get(self, endpoint: str, **params):
        if not self.key:
            raise TMDBError("TMDB key is missing (set TMDB_API_KEY or --tmdb-key-file)")
        path = self._cache_path(endpoint, params)
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f)
        query = {**{k: v for k, v in params.items() if v not in (None, "")},
                 "api_key": self.key}
        url = BASE + endpoint + "?" + urllib.parse.urlencode(query)
        last = None
        for attempt in range(4):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.load(r)
                with open(path, "w") as f:
                    json.dump(data, f)
                return data
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                last = f"HTTP {e.code}"
                if e.code == 429:
                    time.sleep(2 + attempt * 2)
                    continue
                if 400 <= e.code < 500:
                    break
            except Exception as e:  # network / decode
                last = type(e).__name__
            time.sleep(1 + attempt)
        raise TMDBError(_redact(f"TMDB request failed: {endpoint} ({last})", self.key))

    # -- images -----------------------------------------------------------
    def image(self, path: str, size: str, dest: str) -> str:
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            return dest
        url = IMG + size + path
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = r.read()
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        return dest

    def bytes(self, path: str, size: str) -> bytes:
        url = IMG + size + path
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.read()
