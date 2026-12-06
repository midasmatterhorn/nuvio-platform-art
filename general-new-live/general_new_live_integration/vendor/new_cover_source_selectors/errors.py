"""Errors for the new-cover source selector.

None of these errors ever contain a TMDB credential.  Network errors carry a
status code and a sanitised message only.
"""


class SelectorError(Exception):
    """Base class for all selector failures."""


class SourceMapError(SelectorError):
    """The source map is missing a target folder or has an unsupported shape."""


class FilterError(SelectorError):
    """A source filter is unknown, malformed, or cannot be applied to TMDB."""


class CredentialError(SelectorError):
    """No usable TMDB credential was supplied."""


class TransportError(SelectorError):
    """A network attempt failed before an HTTP response was available."""


class TmdbError(SelectorError):
    """A TMDB request failed after retries.  Never carries the key or URL."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class TmdbAuthError(TmdbError):
    """The credential was rejected (HTTP 401/403).  Fatal for the whole run."""


class VerificationError(SelectorError):
    """A manifest or integration document failed validation."""
