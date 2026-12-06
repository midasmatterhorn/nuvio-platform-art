"""Small stdlib HTTP transport (urllib), designed for injection in tests."""

from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Mapping

from .errors import TransportError

USER_AGENT = "nuvio-new-cover-source-selectors/1.0 (+offline testable)"


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def content_type(self) -> str:
        for name, value in self.headers.items():
            if name.lower() == "content-type":
                return value
        return ""

    def json(self) -> dict:
        import json

        try:
            value = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("response is not JSON") from exc
        if not isinstance(value, dict):
            raise ValueError("response JSON is not an object")
        return value


@dataclass
class UrllibTransport:
    """Sequential HTTP GET transport with no credential awareness."""

    timeout: float = 25.0
    user_agent: str = USER_AGENT
    headers: dict[str, str] = field(default_factory=dict)

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> HttpResponse:
        merged = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, image/*;q=0.9, */*;q=0.1",
            **self.headers,
            **dict(headers or {}),
        }
        request = urllib.request.Request(url, headers=merged, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read() if max_bytes is None else response.read(max_bytes)
                return HttpResponse(
                    status=int(response.status),
                    headers={k: v for k, v in response.headers.items()},
                    body=body,
                )
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read() if max_bytes is None else exc.read(max_bytes)
            except Exception:  # pragma: no cover - defensive
                body = b""
            return HttpResponse(
                status=int(exc.code),
                headers={k: v for k, v in (exc.headers or {}).items()},
                body=body,
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TransportError("network request failed") from exc
