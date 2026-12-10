"""Resolve and read the Stremlist addon catalogs used by IMDb Top Rated.

The manifest URL can contain a private key.  It is only ever held in memory.
Reports receive the addon id and catalog id, never the URL or token.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .transport import HttpError, request_json

ADDON_ID = "com.stremlist.a41c568a2092365e"


class StremlistError(RuntimeError):
    pass


def _parse_installed_urls(raw: str) -> list[str]:
    """Parse Nuvio's Java-style escaped JSON array of addon URLs."""
    candidates = [raw]
    fixed = re.sub(r'\\(?!["\\/bfnrtu])', "", raw)
    if fixed != raw:
        candidates.append(fixed)
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, list):
            return [str(v) for v in value if isinstance(v, str)]
    return []


def candidate_urls(properties_file: str | Path | None) -> list[str]:
    urls: list[str] = []
    explicit = os.environ.get("NUVIO_STREMLIST_MANIFEST_URL", "").strip()
    if explicit:
        urls.append(explicit)
    path = Path(properties_file).expanduser() if properties_file else None
    if path and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("installed_addon_urls_"):
                urls.extend(_parse_installed_urls(line.split("=", 1)[1]))
    seen = set()
    out = []
    for url in urls:
        if not url.rstrip("/").endswith("manifest.json"):
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _base(manifest_url: str) -> str:
    base = manifest_url.rsplit("manifest.json", 1)[0]
    return base if base.endswith("/") else base + "/"


class StremlistClient:
    def __init__(self, properties_file: str | Path | None = None, *, timeout: float = 30.0):
        self.properties_file = properties_file
        self.timeout = timeout
        self._base_url: str | None = None
        self._manifest: dict | None = None

    def __repr__(self) -> str:
        return "StremlistClient(base=<redacted>)"

    def _resolve(self) -> str:
        if self._base_url:
            return self._base_url
        tried = 0
        for url in candidate_urls(self.properties_file):
            tried += 1
            if tried > 40:
                break
            try:
                manifest = request_json(url, timeout=self.timeout)
            except HttpError:
                continue
            if isinstance(manifest, dict) and manifest.get("id") == ADDON_ID:
                self._manifest = manifest
                self._base_url = _base(url)
                return self._base_url
        raise StremlistError(
            "could not resolve the IMDb Top Rated addon manifest URL; "
            "set NUVIO_STREMLIST_MANIFEST_URL or pass --nuvio-addons-properties"
        )

    def catalogs(self) -> list[dict]:
        self._resolve()
        assert self._manifest is not None
        return [c for c in self._manifest.get("catalogs", []) if isinstance(c, dict)]

    def catalog(self, media: str, catalog_id: str) -> tuple[list[dict], dict]:
        base = self._resolve()
        assert self._manifest is not None
        entry = next((c for c in self._manifest.get("catalogs", []) if c.get("id") == catalog_id), None)
        if entry is None:
            raise StremlistError(f"addon does not expose catalog {catalog_id}")
        if entry.get("type") not in (None, media):
            raise StremlistError(f"catalog {catalog_id} is not a {media} catalog")
        url = base + f"catalog/{media}/{catalog_id}.json"
        try:
            payload = request_json(url, timeout=self.timeout)
        except HttpError as exc:
            raise StremlistError(f"catalog {catalog_id} request failed ({exc})") from None
        metas = payload.get("metas") if isinstance(payload, dict) else None
        if not isinstance(metas, list):
            raise StremlistError(f"catalog {catalog_id} has no metas")
        meta = {
            "kind": "stremlist_catalog",
            "addon_id": ADDON_ID,
            "catalog_id": catalog_id,
            "catalog_name": str(entry.get("name") or ""),
        }
        return [m for m in metas if isinstance(m, dict)], meta
