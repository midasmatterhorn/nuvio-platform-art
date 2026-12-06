"""Reusable newest-first TMDB selector for Nuvio Genres/Themes/World Cinema.

Public API
----------
``load_source_catalog(path)``
    Extract the 83 target folders and their exact ``New Movies`` / ``New Series``
    DISCOVER sources from the sanitised source map.

``TmdbCredentials.from_env()`` / ``from_key_file()`` / ``resolve_credentials()``
    Explicit credential loading.  The credential is never printed or stored.

``SelectionOptions`` / ``select_folder()`` / ``select_folders()``
    Newest-first, filter-preserving, English-poster selection with a
    ``replace`` / ``keep_existing`` decision per folder.

``build_plan()`` / ``write_json_atomic()`` / ``verify_manifest()``
    Offline plan, atomic output, and independent contract verification.
"""

from .credentials import TmdbCredentials, resolve_credentials
from .errors import (
    CredentialError,
    FilterError,
    SelectorError,
    SourceMapError,
    TmdbAuthError,
    TmdbError,
    TransportError,
    VerificationError,
)
from .integration import (
    folder_by_id,
    integration_document,
    kept_folders,
    poster_urls,
    replaceable_folders,
    to_general_cover_selection,
)
from .selector import (
    INTEGRATION_SCHEMA,
    SCHEMA,
    SelectionOptions,
    build_plan,
    manifest_json,
    select_folder,
    select_folders,
    verify_manifest,
    write_json_atomic,
)
from .source_map import (
    EXPECTED_COUNTS,
    EXPECTED_TOTAL,
    TARGET_COLLECTIONS,
    FolderSpec,
    SourceCatalog,
    SourceSpec,
    load_source_catalog,
)
from .tmdb import RequestStats, TmdbClient

__all__ = [
    "CredentialError",
    "EXPECTED_COUNTS",
    "EXPECTED_TOTAL",
    "FilterError",
    "FolderSpec",
    "INTEGRATION_SCHEMA",
    "RequestStats",
    "SCHEMA",
    "SelectionOptions",
    "SelectorError",
    "SourceCatalog",
    "SourceMapError",
    "SourceSpec",
    "TARGET_COLLECTIONS",
    "TmdbAuthError",
    "TmdbClient",
    "TmdbCredentials",
    "TmdbError",
    "TransportError",
    "VerificationError",
    "build_plan",
    "folder_by_id",
    "integration_document",
    "kept_folders",
    "load_source_catalog",
    "manifest_json",
    "poster_urls",
    "replaceable_folders",
    "resolve_credentials",
    "select_folder",
    "select_folders",
    "to_general_cover_selection",
    "verify_manifest",
    "write_json_atomic",
]
