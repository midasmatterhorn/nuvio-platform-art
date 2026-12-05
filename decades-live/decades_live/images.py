"""Poster image acquisition with an SSD-first cache and strict URL policy.

Live mode talks only to ``image.tmdb.org`` (the public image CDN). It never
sends or stores an API key: the key is used by the selector for API calls only.

Large scratch data (download cache) goes to the external SSD when mounted:

1. ``--scratch`` / ``DECADES_LIVE_CACHE_DIR`` if given;
2. ``/Volumes/Extreme APFS/Codex/decades-live-scratch`` if mounted;
3. the system temporary directory otherwise (reported, never silent).

Tests and fixture samples use :class:`MappedImageSource`, which reads local
files and never touches the network.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Mapping, Protocol
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .composition import PosterValidationError, decode_image, validate_poster

SSD_ROOT = Path("/Volumes/Extreme APFS")
DEFAULT_SSD_SCRATCH = SSD_ROOT / "Codex" / "decades-live-scratch"
ALLOWED_IMAGE_HOST = "image.tmdb.org"
MAX_IMAGE_BYTES = 12 * 1024 * 1024
USER_AGENT = "decades-live/1.0 (Nuvio decade covers)"


class ImageError(RuntimeError):
    """Raised when a poster cannot be fetched or used safely."""


class PosterSource(Protocol):
    def load(self, url: str):  # pragma: no cover - protocol
        ...


def resolve_scratch_dir(preferred: str | Path | None = None) -> tuple[Path, str]:
    """Return ``(path, reason)`` for the scratch cache, preferring the SSD."""
    candidates: list[tuple[Path, str]] = []
    if preferred:
        candidates.append((Path(preferred).expanduser(), "explicit"))
    env_value = os.environ.get("DECADES_LIVE_CACHE_DIR")
    if env_value:
        candidates.append((Path(env_value).expanduser(), "environment"))
    if SSD_ROOT.is_dir():
        candidates.append((DEFAULT_SSD_SCRATCH, "external ssd"))
    candidates.append(
        (Path(tempfile.gettempdir()) / "decades-live-scratch", "system temp fallback")
    )
    for path, reason in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        if os.access(path, os.W_OK):
            return path, reason
    raise ImageError("no writable scratch directory available")


def validate_image_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ImageError("poster URL must use https")
    if parsed.username or parsed.password or parsed.port:
        raise ImageError("poster URL must not carry credentials or a port")
    if parsed.hostname != ALLOWED_IMAGE_HOST:
        raise ImageError(f"poster host {parsed.hostname!r} is not {ALLOWED_IMAGE_HOST!r}")
    if not parsed.path.startswith("/t/p/"):
        raise ImageError("poster URL is not a TMDB image path")
    return url


def _cache_name(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest() + ".img"


class ImageFetcher:
    """Download TMDB poster bytes into the SSD cache and validate them."""

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        *,
        timeout: float = 30.0,
    ) -> None:
        base, self.scratch_reason = resolve_scratch_dir(cache_dir)
        self.cache_dir = base / "tmdb-images"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = float(timeout)
        self.hits = 0
        self.misses = 0

    def fetch_bytes(self, url: str) -> bytes:
        validate_image_url(url)
        destination = self.cache_dir / _cache_name(url)
        if destination.exists() and destination.stat().st_size > 0:
            self.hits += 1
            return destination.read_bytes()

        self.misses += 1
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                content_type = response.headers.get_content_type()
                if not content_type.startswith("image/"):
                    raise ImageError(f"poster response is {content_type!r}, not an image")
                declared = response.headers.get("Content-Length")
                if declared is not None and int(declared) > MAX_IMAGE_BYTES:
                    raise ImageError("poster response is larger than the safety cap")
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_IMAGE_BYTES:
                        raise ImageError("poster response exceeded the safety cap")
                    chunks.append(chunk)
        except ImageError:
            raise
        except Exception as exc:  # noqa: BLE001 - one narrow public error type
            raise ImageError(f"poster download failed: {type(exc).__name__}") from None

        data = b"".join(chunks)
        if len(data) < 256:
            raise ImageError("poster response was empty")
        temporary = destination.with_suffix(destination.suffix + f".part-{os.getpid()}")
        temporary.write_bytes(data)
        os.replace(temporary, destination)
        return data

    def load(self, url: str):
        try:
            data = self.fetch_bytes(url)
        except ImageError:
            raise
        try:
            image = decode_image(data, source=urlparse(url).path)
            return validate_poster(image, source=urlparse(url).path)
        except PosterValidationError as exc:
            raise ImageError(str(exc)) from None

    def stats(self) -> dict:
        return {
            "cache_dir": str(self.cache_dir),
            "scratch_reason": self.scratch_reason,
            "hits": self.hits,
            "misses": self.misses,
        }


class MappedImageSource:
    """Read poster bytes from local files. Used by fixtures/tests only."""

    def __init__(self, mapping: Mapping[str, str | Path]) -> None:
        self.mapping = {url: Path(path) for url, path in mapping.items()}
        self.hits = 0
        self.misses = 0

    def load(self, url: str):
        path = self.mapping.get(url)
        if path is None:
            self.misses += 1
            raise ImageError(f"no fixture image mapped for {url}")
        if not path.is_file():
            self.misses += 1
            raise ImageError(f"fixture image missing: {path}")
        self.hits += 1
        try:
            image = decode_image(path.read_bytes(), source=path.name)
            return validate_poster(image, source=path.name)
        except PosterValidationError as exc:
            raise ImageError(str(exc)) from None

    def stats(self) -> dict:
        return {"kind": "mapped-fixture", "hits": self.hits, "misses": self.misses}
