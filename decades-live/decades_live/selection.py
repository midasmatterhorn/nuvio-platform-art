"""Standalone loader for the vendored weekly-trending selector.

``vendor/decades_selection.py`` is an unmodified copy of the reviewed
``work/decades-live-refresh/decades_selection.py`` selector. This module only:

* loads that copy by path, independent of ``sys.path``;
* pins its SHA-256 and the checked-in config SHA-256 so a silent edit fails;
* overrides both Nuvio profiles to the same English-only poster rule (the
  integrated prototype decision: both profiles use one shared English set);
* runs the weekly-trending selection and asserts both profiles agree.

There is no popularity, discover, top-rated, now-playing, upcoming or
new-release path in this package. ``run_selection`` refuses a manifest whose
source is anything other than TMDB ``/trending/all/week`` or whose fallback is
not ``none``. A decade that does not reach the target keeps its published cover.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = PACKAGE_ROOT / "vendor"
VENDOR_SELECTOR_PATH = VENDOR_DIR / "decades_selection.py"
VENDOR_CONFIG_PATH = VENDOR_DIR / "decades.json"
CONFIG_PATH = PACKAGE_ROOT / "config" / "decades.json"
ORIGINALS_DIR = PACKAGE_ROOT / "originals"
COVERS_DIR = PACKAGE_ROOT / "covers"
PROOF_DIR = PACKAGE_ROOT / "proof"

TRENDING_SOURCE = "tmdb /trending/all/week"
ENGLISH_LANGUAGE = "en"

# The reviewed selector and its config, pinned by content. Updating either is a
# deliberate change that must also update these constants and the tests.
PINNED_SELECTOR_SHA256 = (
    "bf99927d579f96298b6fde508d1093b20ed00601cd22151259540cc21ee39bde"
)
PINNED_CONFIG_SHA256 = (
    "9752c89c1307f28ee801fb163ca62fc1b9174eae4ccd02462a785c27e7a20f0d"
)


class IntegrationError(RuntimeError):
    """Raised when a safe trending selection cannot be produced."""


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_MODULE: ModuleType | None = None


def vendor_module() -> ModuleType:
    """Load the vendored selector by path and refuse a changed copy."""
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    if not VENDOR_SELECTOR_PATH.is_file():
        raise IntegrationError(f"vendored selector missing: {VENDOR_SELECTOR_PATH}")
    if file_sha256(VENDOR_SELECTOR_PATH) != PINNED_SELECTOR_SHA256:
        raise IntegrationError("vendored selector does not match its pinned SHA-256")
    spec = importlib.util.spec_from_file_location(
        "decades_live_vendor_decades_selection", VENDOR_SELECTOR_PATH
    )
    if spec is None or spec.loader is None:
        raise IntegrationError("could not load the vendored selector")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _MODULE = module
    return module


def load_config(config_path: str | Path | None = None) -> dict:
    """Load the checked-in decade config and force both profiles to English."""
    selector = vendor_module()
    path = Path(config_path) if config_path is not None else CONFIG_PATH
    if file_sha256(path) != PINNED_CONFIG_SHA256:
        raise IntegrationError("decade config does not match its pinned SHA-256")
    config = selector.load_config(path)
    original = {
        name: list(config["profiles"][name]["poster_languages"])
        for name in ("baran", "nihal")
    }
    for name in ("baran", "nihal"):
        config["profiles"][name]["poster_languages"] = [ENGLISH_LANGUAGE]
        config["profiles"][name]["allow_untagged"] = False
    config["_integration"] = {
        "english_only_for_both_profiles": True,
        "original_profile_languages": original,
        "effective_profile_languages": {"baran": ["en"], "nihal": ["en"]},
        "vendor_selector_sha256": file_sha256(VENDOR_SELECTOR_PATH),
        "config_sha256": file_sha256(path),
    }
    return config


def client_from_env():
    """Build the vendored read-only TMDB client from ``TMDB_API_KEY``."""
    selector = vendor_module()
    try:
        return selector.TMDBClient.from_env()
    except Exception as exc:  # noqa: BLE001 - normalize to one integration error
        raise IntegrationError(str(exc)) from None


def _assert_no_secret(value: object, *, secret: str | None = None) -> None:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    lowered = text.lower()
    if "api_key" in lowered or "bearer " in lowered:
        raise IntegrationError("selection manifest contains API credential material")
    if secret and secret in text:
        raise IntegrationError("selection manifest contains the live API key")


def assert_shared_english(manifest: dict, *, require_english_tag: bool = True) -> None:
    """Both profiles must carry byte-identical decade selections in English."""
    profiles = manifest.get("profiles")
    if not isinstance(profiles, dict) or set(profiles) != {"baran", "nihal"}:
        raise IntegrationError("selection manifest must contain baran and nihal")
    baran, nihal = profiles["baran"], profiles["nihal"]
    if baran.get("decades") != nihal.get("decades"):
        raise IntegrationError("profiles received different decade selections")
    if not require_english_tag:
        return
    for name, profile in profiles.items():
        for decade, block in profile.get("decades", {}).items():
            for poster in block.get("selected", []):
                if poster.get("poster_language") != ENGLISH_LANGUAGE:
                    raise IntegrationError(
                        f"{name}/{decade} selected a non-English poster: "
                        f"{poster.get('poster_language')!r}"
                    )


def run_selection(
    client,
    *,
    config_path: str | Path | None = None,
    today: date | None = None,
    max_pages: int | None = None,
    max_workers: int | None = None,
    min_interval_seconds: float | None = None,
    secret: str | None = None,
) -> dict:
    """Run the vendored weekly-trending selector for both English profiles."""
    selector = vendor_module()
    config = load_config(config_path)
    try:
        manifest = selector.select_all(
            client,
            config,
            today=today,
            profiles=("baran", "nihal"),
            max_pages=max_pages,
            max_workers=max_workers,
            min_interval_seconds=min_interval_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - normalize selection failures
        if isinstance(exc, IntegrationError):
            raise
        raise IntegrationError(str(exc)) from None

    if manifest.get("source") != TRENDING_SOURCE or manifest.get("fallback") != "none":
        raise IntegrationError("selector did not return a pure weekly-trending manifest")

    manifest["integration"] = {
        "english_only_for_both_profiles": True,
        "shared_english_images": True,
        "original_profile_languages": config["_integration"]["original_profile_languages"],
        "effective_profile_languages": {
            "baran": [ENGLISH_LANGUAGE],
            "nihal": [ENGLISH_LANGUAGE],
        },
        "selection_source": TRENDING_SOURCE,
        "fallback": "none",
        "vendor_selector_sha256": config["_integration"]["vendor_selector_sha256"],
        "config_sha256": config["_integration"]["config_sha256"],
    }
    for name in ("baran", "nihal"):
        manifest["profiles"][name]["image_language"] = ENGLISH_LANGUAGE
        manifest["profiles"][name]["shared_english_images"] = True

    assert_shared_english(manifest)
    _assert_no_secret(manifest, secret=secret)
    return manifest


def vendor_info() -> dict:
    """Provenance for the pinned selector/config copies."""
    return {
        "vendor_selector": str(VENDOR_SELECTOR_PATH),
        "vendor_selector_sha256": file_sha256(VENDOR_SELECTOR_PATH),
        "vendor_selector_sha256_pinned": PINNED_SELECTOR_SHA256,
        "vendor_config": str(VENDOR_CONFIG_PATH),
        "vendor_config_sha256": file_sha256(VENDOR_CONFIG_PATH),
        "config": str(CONFIG_PATH),
        "config_sha256": file_sha256(CONFIG_PATH),
        "config_sha256_pinned": PINNED_CONFIG_SHA256,
        "selector_matches_pin": file_sha256(VENDOR_SELECTOR_PATH) == PINNED_SELECTOR_SHA256,
        "config_matches_pin": file_sha256(CONFIG_PATH) == PINNED_CONFIG_SHA256,
    }
