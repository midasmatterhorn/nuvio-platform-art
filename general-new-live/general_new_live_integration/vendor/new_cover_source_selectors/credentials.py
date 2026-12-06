"""TMDB credential loading with strict redaction.

Credentials come from exactly one explicit place:

* ``TMDB_API_KEY`` (environment), or
* an explicitly named key file, optionally with a property name so a Nuvio
  ``*.properties`` file can be read directly.

There is no ``--api-key`` CLI flag, no default path, no discovery of secrets,
and no code path that writes the credential to a file or a report.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .errors import CredentialError

_V3_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_V4_RE = re.compile(r"^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")

REDACTED = "<redacted>"


def _redact_query(text: str) -> str:
    text = re.sub(r"(?i)(api_key=)[^&\s\"']+", r"\1" + REDACTED, text)
    text = re.sub(r"(?i)(authorization:\s*bearer\s+)\S+", r"\1" + REDACTED, text)
    return text


def redact_secrets(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return _redact_query(text)


def _read_properties(path: Path) -> dict[str, str]:
    """Minimal, value-preserving Java-properties reader."""

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CredentialError("cannot read the explicit key file") from exc
    props: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("!"):
            continue
        split_at = None
        escaped = False
        for index, char in enumerate(line):
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
                continue
            if char in "=:":
                split_at = index
                break
        if split_at is None:
            continue
        key = line[:split_at].strip()
        value = line[split_at + 1 :].strip()
        if key:
            props[key] = value
    return props


@dataclass(frozen=True)
class TmdbCredentials:
    """A validated TMDB v3 API key or v4 read token.

    ``__repr__`` and ``__str__`` are always redacted; callers must not serialise
    the dataclass or access ``.secret`` for logging.
    """

    secret: str = field(repr=False)
    kind: str  # "api_key" | "bearer"
    origin: str

    def __post_init__(self) -> None:
        if self.kind not in {"api_key", "bearer"}:
            raise CredentialError("unsupported credential kind")
        if not self.secret:
            raise CredentialError("empty credential")

    def __repr__(self) -> str:
        return f"TmdbCredentials(kind={self.kind!r}, origin={self.origin!r}, secret={REDACTED})"

    __str__ = __repr__

    @classmethod
    def from_secret(cls, secret: str, *, origin: str) -> "TmdbCredentials":
        value = (secret or "").strip()
        if not value:
            raise CredentialError("no TMDB credential was supplied")
        if _V3_RE.match(value):
            return cls(secret=value, kind="api_key", origin=origin)
        if _V4_RE.match(value):
            return cls(secret=value, kind="bearer", origin=origin)
        raise CredentialError(
            "the supplied TMDB credential is neither a 32-hex v3 key nor a v4 read token"
        )

    @classmethod
    def from_env(cls, variable: str = "TMDB_API_KEY") -> "TmdbCredentials":
        value = os.environ.get(variable, "")
        if not value.strip():
            raise CredentialError(
                f"{variable} is not set; supply it or use an explicit key file"
            )
        return cls.from_secret(value, origin=f"env:{variable}")

    @classmethod
    def from_key_file(
        cls, path: str | Path, *, property_name: str | None = None
    ) -> "TmdbCredentials":
        key_path = Path(path).expanduser()
        if not key_path.is_file():
            raise CredentialError("the explicit key file does not exist")
        if property_name:
            props = _read_properties(key_path)
            if property_name not in props:
                names = ", ".join(sorted(props)) or "(none)"
                raise CredentialError(
                    f"property {property_name!r} not found in the key file; "
                    f"available properties: {names}"
                )
            return cls.from_secret(
                props[property_name],
                origin=f"key_file:property={property_name}",
            )

        try:
            lines = [
                line.strip()
                for line in key_path.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.strip().startswith("#")
            ]
        except OSError as exc:
            raise CredentialError("cannot read the explicit key file") from exc
        if len(lines) != 1:
            raise CredentialError(
                "the key file must contain one bare key, or pass --key-property "
                "for a properties file"
            )
        if "=" in lines[0] or ":" in lines[0]:
            raise CredentialError(
                "the key file looks like a properties file; pass --key-property"
            )
        return cls.from_secret(lines[0], origin="key_file:bare")

    def query_params(self) -> Mapping[str, str]:
        return {"api_key": self.secret} if self.kind == "api_key" else {}

    def headers(self) -> Mapping[str, str]:
        if self.kind == "bearer":
            return {"Authorization": f"Bearer {self.secret}"}
        return {}

    def redact(self, text: str) -> str:
        return redact_secrets(text, [self.secret])


def resolve_credentials(
    *,
    key_file: str | Path | None = None,
    key_property: str | None = None,
    env_variable: str = "TMDB_API_KEY",
) -> TmdbCredentials:
    """Explicit key file wins; otherwise the named environment variable."""

    if key_property and not key_file:
        raise CredentialError("--key-property requires --key-file")
    if key_file:
        return TmdbCredentials.from_key_file(key_file, property_name=key_property)
    return TmdbCredentials.from_env(env_variable)
