"""TMDB client used by the new-release selector.

Only two TMDB operations exist here:

* ``discover`` (newest-first release/air date, filters supplied by the caller)
* ``images``  (strict English-tagged poster lookup)

There is no popular/trending endpoint and no credential logging.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlencode

from .credentials import TmdbCredentials
from .errors import TmdbAuthError, TmdbError, TransportError, VerificationError
from .transport import HttpResponse, UrllibTransport

TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"


@dataclass
class RequestStats:
    requests: int = 0
    retries: int = 0
    discover_pages: int = 0
    image_lists: int = 0
    image_verifications: int = 0
    downloads: int = 0
    errors: int = 0
    bytes_received: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "requests": self.requests,
            "retries": self.retries,
            "discover_pages": self.discover_pages,
            "image_lists": self.image_lists,
            "image_verifications": self.image_verifications,
            "downloads": self.downloads,
            "errors": self.errors,
            "bytes_received": self.bytes_received,
        }


def _retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    for name, value in headers.items():
        if name.lower() != "retry-after":
            continue
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return None
    return None


def image_dimensions(payload: bytes) -> tuple[str, int, int] | None:
    """Best-effort format and dimensions from the image header only."""

    if payload.startswith(b"\x89PNG\r\n\x1a\n") and len(payload) >= 24:
        return ("png", int.from_bytes(payload[16:20], "big"), int.from_bytes(payload[20:24], "big"))

    if payload.startswith(b"\xff\xd8"):
        index = 2
        while index + 9 < len(payload):
            if payload[index] != 0xFF:
                index += 1
                continue
            marker = payload[index + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                index += 2
                continue
            if index + 4 > len(payload):
                break
            length = int.from_bytes(payload[index + 2 : index + 4], "big")
            if length < 2:
                break
            if marker in {
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            }:
                if index + 9 > len(payload):
                    break
                height = int.from_bytes(payload[index + 5 : index + 7], "big")
                width = int.from_bytes(payload[index + 7 : index + 9], "big")
                return ("jpeg", width, height)
            index += 2 + length
        return None

    if payload.startswith(b"RIFF") and payload[8:12] == b"WEBP" and len(payload) >= 30:
        chunk = payload[12:16]
        if chunk == b"VP8X":
            width = 1 + int.from_bytes(payload[24:27], "little")
            height = 1 + int.from_bytes(payload[27:30], "little")
            return ("webp", width, height)
        if chunk == b"VP8 " and len(payload) >= 30 and payload[23:26] == b"\x9d\x01\x2a":
            width = int.from_bytes(payload[26:28], "little") & 0x3FFF
            height = int.from_bytes(payload[28:30], "little") & 0x3FFF
            return ("webp", width, height)
        if chunk == b"VP8L" and len(payload) >= 25 and payload[20] == 0x2F:
            bits = int.from_bytes(payload[21:25], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return ("webp", width, height)
    return None


def _validate_file_path(file_path: Any) -> str | None:
    if not isinstance(file_path, str) or not file_path.startswith("/"):
        return None
    if ".." in file_path or "://" in file_path:
        return None
    suffix = file_path.rsplit(".", 1)[-1].lower() if "." in file_path else ""
    if suffix not in {"jpg", "jpeg", "png", "webp"}:
        return None
    return file_path


@dataclass
class TmdbClient:
    credentials: TmdbCredentials
    transport: Any = None
    base_url: str = TMDB_BASE_URL
    image_base: str = TMDB_IMAGE_BASE
    max_attempts: int = 3
    backoff_seconds: float = 0.6
    min_interval_seconds: float = 0.05
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    stats: RequestStats = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.transport is None:
            self.transport = UrllibTransport()
        if self.stats is None:
            self.stats = RequestStats()
        self._last_request_at: float | None = None

    # -- request plumbing -------------------------------------------------

    def _pace(self) -> None:
        if self.min_interval_seconds <= 0:
            return
        now = self.clock()
        if self._last_request_at is not None:
            delay = self.min_interval_seconds - (now - self._last_request_at)
            if delay > 0:
                self.sleep(delay)
        self._last_request_at = self.clock()

    def _url(self, path: str, params: Mapping[str, Any] | None) -> str:
        merged: dict[str, Any] = dict(self.credentials.query_params())
        merged.update({k: v for k, v in (params or {}).items() if v is not None})
        query = urlencode(merged, doseq=True)
        base = self.base_url.rstrip("/")
        clean = path.lstrip("/")
        return f"{base}/{clean}" + (f"?{query}" if query else "")

    def _headers(self) -> dict[str, str]:
        return dict(self.credentials.headers())

    def _error_message(self, response: HttpResponse) -> str:
        message = ""
        try:
            payload = json.loads(response.body.decode("utf-8"))
            if isinstance(payload, dict):
                message = str(payload.get("status_message") or "")
        except Exception:
            message = ""
        message = self.credentials.redact(message)[:240]
        return message

    def _get_json(self, path: str, params: Mapping[str, Any] | None, *, allow_404: bool = False):
        last_status: int | None = None
        last_problem = "network error"
        for attempt in range(1, self.max_attempts + 1):
            self._pace()
            try:
                response = self.transport.get(self._url(path, params), headers=self._headers())
            except TransportError:
                last_problem = "network error"
                self.stats.errors += 1
                if attempt < self.max_attempts:
                    self.stats.retries += 1
                    self.sleep(self.backoff_seconds * (2 ** (attempt - 1)))
                    continue
                break

            self.stats.requests += 1
            self.stats.bytes_received += len(response.body)
            last_status = response.status
            if response.status == 200:
                try:
                    value = response.json()
                except ValueError as exc:
                    raise TmdbError("TMDB returned an invalid JSON response") from exc
                return value
            if response.status in (401, 403):
                raise TmdbAuthError(
                    f"TMDB rejected the credential (HTTP {response.status})",
                    status=response.status,
                )
            if response.status == 404 and allow_404:
                return None
            if response.status == 429 or 500 <= response.status <= 599:
                self.stats.errors += 1
                last_problem = f"HTTP {response.status}"
                if attempt < self.max_attempts:
                    self.stats.retries += 1
                    delay = _retry_after_seconds(response.headers)
                    if delay is None:
                        delay = self.backoff_seconds * (2 ** (attempt - 1))
                    self.sleep(min(delay, 10.0))
                    continue
                break
            message = self._error_message(response)
            suffix = f": {message}" if message else ""
            raise TmdbError(
                f"TMDB request failed (HTTP {response.status}){suffix}",
                status=response.status,
            )

        if last_status is None:
            raise TmdbError(f"TMDB request failed after retries: {last_problem}")
        raise TmdbError(
            f"TMDB request failed after {self.max_attempts} attempts "
            f"(last {last_problem})",
            status=last_status,
        )

    # -- public API -------------------------------------------------------

    def discover(self, media_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
        if media_type not in {"movie", "tv"}:
            raise TmdbError(f"unsupported media type: {media_type!r}")
        if "popularity" in str(params.get("sort_by", "")):
            raise TmdbError("popularity sorting is not allowed")
        response = self._get_json(f"discover/{media_type}", params)
        self.stats.discover_pages += 1
        return response

    def images(self, media_type: str, tmdb_id: int) -> list[dict[str, Any]]:
        if media_type not in {"movie", "tv"}:
            raise TmdbError(f"unsupported media type: {media_type!r}")
        response = self._get_json(
            f"{media_type}/{int(tmdb_id)}/images",
            {"include_image_language": "en"},
            allow_404=True,
        )
        self.stats.image_lists += 1
        if not response:
            return []
        posters = response.get("posters")
        return posters if isinstance(posters, list) else []

    def english_posters(
        self,
        media_type: str,
        tmdb_id: int,
        *,
        min_width: int = 500,
        min_height: int = 750,
        aspect_min: float = 0.60,
        aspect_max: float = 0.75,
    ) -> list[dict[str, Any]]:
        valid: list[dict[str, Any]] = []
        for poster in self.images(media_type, tmdb_id):
            if not isinstance(poster, dict):
                continue
            if poster.get("iso_639_1") != "en":
                continue
            file_path = _validate_file_path(poster.get("file_path"))
            if not file_path:
                continue
            try:
                width = int(poster.get("width") or 0)
                height = int(poster.get("height") or 0)
            except (TypeError, ValueError):
                continue
            if width < min_width or height < min_height:
                continue
            aspect = width / height if height else 0.0
            if not aspect_min <= aspect <= aspect_max:
                continue
            valid.append(
                {
                    "iso_639_1": "en",
                    "file_path": file_path,
                    "width": width,
                    "height": height,
                    "aspect_ratio": round(aspect, 4),
                    "vote_average": float(poster.get("vote_average") or 0.0),
                    "vote_count": int(poster.get("vote_count") or 0),
                    "url": self.poster_url(file_path, "w500"),
                    "original_url": self.poster_url(file_path, "original"),
                }
            )
        valid.sort(
            key=lambda item: (
                -item["vote_average"],
                -item["vote_count"],
                -item["width"],
                item["file_path"],
            )
        )
        return valid

    def poster_url(self, file_path: str, size: str = "w500") -> str:
        return f"{self.image_base.rstrip('/')}/{size}{file_path}"

    def verify_image(
        self,
        url: str,
        *,
        min_width: int = 400,
        min_height: int = 600,
        aspect_min: float = 0.55,
        aspect_max: float = 0.80,
        max_bytes: int = 65536,
    ) -> dict[str, Any]:
        """Fetch a bounded prefix and prove it is a real image of poster shape."""

        self._pace()
        response = self.transport.get(url, max_bytes=max_bytes)
        self.stats.requests += 1
        self.stats.bytes_received += len(response.body)
        self.stats.image_verifications += 1
        if response.status not in (200, 206):
            raise VerificationError(f"poster fetch failed (HTTP {response.status})")
        content_type = response.content_type.split(";", 1)[0].strip().lower()
        if not content_type.startswith("image/"):
            raise VerificationError("poster response is not an image")
        parsed = image_dimensions(response.body)
        if parsed is None:
            raise VerificationError("poster header is not a recognised image")
        fmt, width, height = parsed
        if width < min_width or height < min_height:
            raise VerificationError("poster dimensions are too small")
        aspect = width / height if height else 0.0
        if not aspect_min <= aspect <= aspect_max:
            raise VerificationError("poster aspect ratio is not poster-shaped")
        return {
            "status": response.status,
            "content_type": content_type,
            "bytes_read": len(response.body),
            "format": fmt,
            "width": width,
            "height": height,
            "aspect_ratio": round(aspect, 4),
        }

    def download_image(self, url: str, destination: str | Path) -> dict[str, Any]:
        """Download the full poster atomically and return size/hash evidence."""

        self._pace()
        response = self.transport.get(url, max_bytes=None)
        self.stats.requests += 1
        self.stats.bytes_received += len(response.body)
        self.stats.downloads += 1
        if response.status != 200:
            raise VerificationError(f"poster download failed (HTTP {response.status})")
        content_type = response.content_type.split(";", 1)[0].strip().lower()
        if not content_type.startswith("image/"):
            raise VerificationError("poster download is not an image")
        parsed = image_dimensions(response.body)
        if parsed is None:
            raise VerificationError("downloaded poster is not a recognised image")
        fmt, width, height = parsed
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(response.body)
        temporary.replace(path)
        return {
            "path": str(path),
            "bytes": len(response.body),
            "sha256": hashlib.sha256(response.body).hexdigest(),
            "format": fmt,
            "width": width,
            "height": height,
            "content_type": content_type,
        }
