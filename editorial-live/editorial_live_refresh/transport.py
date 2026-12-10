"""Small HTTP helpers with safe, credential-free error messages."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "nuvio-editorial-live-refresh/1.0"


class HttpError(RuntimeError):
    """A failure that is safe to print (no URL, no token, no key)."""


def request_bytes(url: str, *, timeout: float = 30.0, attempts: int = 3) -> bytes:
    last = "unknown"
    for attempt in range(attempts):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
            if exc.code in (400, 401, 403, 404):
                break
        except Exception as exc:  # noqa: BLE001 - message is replaced
            last = type(exc).__name__
        if attempt + 1 < attempts:
            time.sleep(0.4 * (attempt + 1))
    raise HttpError(f"request failed ({last})")


def request_json(url: str, *, timeout: float = 30.0, attempts: int = 3):
    data = request_bytes(url, timeout=timeout, attempts=attempts)
    try:
        return json.loads(data)
    except ValueError:
        raise HttpError("response was not JSON") from None


def url_with_params(base: str, params: dict) -> str:
    clean = {k: v for k, v in params.items() if v is not None}
    return base + "?" + urllib.parse.urlencode(clean)
