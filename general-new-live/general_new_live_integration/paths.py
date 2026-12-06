"""Package paths.

Everything is resolved relative to this package so the project can be moved,
zipped, or cloned into a GitHub Actions runner without depending on the
original Codex workspace.
"""

from __future__ import annotations

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
ASSETS = PROJECT_ROOT / "assets"
COVERS = ASSETS / "covers"
MASKS = ASSETS / "masks"
EVIDENCE = PROJECT_ROOT / "evidence"
OUT = PROJECT_ROOT / "out"
CHECKS = PROJECT_ROOT / "checks"
DIST = PROJECT_ROOT / "dist"
POSTERS = PROJECT_ROOT / "work" / "posters"

GEOMETRY_CONFIG = ASSETS / "geometry.json"
COVERS_CONFIG = ASSETS / "covers.json"
SOURCE_MAP = ASSETS / "source-map.json"
VENDOR = PACKAGE_ROOT / "vendor"
VENDOR_SELECTOR = VENDOR / "new_cover_source_selectors"
VENDOR_MANIFEST = VENDOR / "VENDOR.json"


def relative(path: str | Path) -> str:
    """Return a stable project-relative path for manifests and evidence."""

    target = Path(path).resolve()
    root = PROJECT_ROOT.resolve()
    try:
        return target.relative_to(root).as_posix()
    except ValueError:
        # Never leak an absolute home/SSD path into a public artifact.
        return target.name


def ensure_directories() -> None:
    for directory in (ASSETS, COVERS, MASKS, EVIDENCE, OUT, CHECKS, DIST, POSTERS):
        directory.mkdir(parents=True, exist_ok=True)
