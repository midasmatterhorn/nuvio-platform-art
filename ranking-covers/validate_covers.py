#!/usr/bin/env python3
"""Independent pre-publish gate for the two shared ranking covers.

Reads the selection report produced by ``refresh.py refresh`` and validates the
exact files that would be committed, plus the live-source binding:

* the Rotten Tomatoes set was built from the repository's current
  ``verified-catalogs/catalog/movie/rt-top-250.json`` (same SHA-256), so a cover
  rendered from an older catalog can never be published after a concurrent
  catalog refresh;
* the Metacritic set came from the bound addon catalog (ids only, no URL);
* exactly ``new-popular/rotten-tomatoes-v1.jpg`` and
  ``new-popular/metacritic-v1.jpg`` exist, are regular files, decode as JPEG,
  are exactly 1400x788, have enough detail, and match their recorded SHA-256;
* each selection has 12 unique posters, is newest-first, contains only
  verified released movies, keeps no unverified same-year year-only title, and
  still has a 1:1 ``source_index``/id match in the live Rotten Tomatoes catalog;
* no addon token, TMDB key or key-bearing query appears in the report.

Any failure stops the workflow before a commit is created.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

from PIL import Image

PUBLISH_DIR = "new-popular"
OUTPUT_FILES = {
    "rotten-tomatoes": "rotten-tomatoes-v1.jpg",
    "metacritic": "metacritic-v1.jpg",
}
CANVAS = (1400, 788)
MIN_BYTES = 8_000
MIN_COLORS = 256
POSTERS = 12
RT_BINDING = "folder-df5ec105-6952-4f81-a110-2c0e771636c3"
MC_BINDING = "folder-8ad4d8c4-5bee-4b47-b365-0063f7f40119"
SECRET_PATTERNS = (
    re.compile(r"sl_[A-Za-z0-9]{6,}"),
    re.compile(r"(?i)(?:apikey|api_key|token|secret)="),
    re.compile(r"/manifest\.json"),
)


class ValidationError(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _binding(repo_root: Path, folder_id: str) -> dict:
    bindings = json.loads(
        (Path(__file__).resolve().parent / "bindings.json").read_text(encoding="utf-8")
    )["bindings"]
    return bindings[folder_id]


def validate(repo_root: Path, report_dir: Path) -> list[Path]:
    repo_root = Path(repo_root).resolve()
    report_dir = Path(report_dir)
    errors: list[str] = []
    checked: list[Path] = []

    selection_path = report_dir / "selection.json"
    if not selection_path.is_file():
        raise ValidationError("selection report is missing; run refresh first")
    text = selection_path.read_text(encoding="utf-8", errors="ignore")
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise ValidationError("selection report contains a private value")

    try:
        report = json.loads(text)
    except ValueError:
        raise ValidationError("selection report is not valid JSON") from None

    if report.get("passed") is not True:
        errors.append("selection report did not pass")
    if report.get("language") != "en":
        errors.append("selection is not the English set")
    if sorted(str(key) for key in (report.get("profiles") or {})) != ["1", "2"]:
        errors.append("the two profiles do not share one set")
    try:
        as_of = date.fromisoformat(str(report.get("as_of") or "")[:10])
    except ValueError:
        as_of = None
        errors.append("selection report has no usable as_of date")

    # Live Rotten Tomatoes binding.
    rt_binding = _binding(repo_root, RT_BINDING)
    rt_rel = str(rt_binding.get("path") or "")
    rt_unresolved = repo_root / rt_rel
    rt_path = rt_unresolved.resolve()
    catalog_dir = (repo_root / "verified-catalogs" / "catalog" / "movie").resolve()
    try:
        rt_path.relative_to(catalog_dir)
    except ValueError:
        errors.append("Rotten Tomatoes binding is outside the live catalog directory")
    if rt_unresolved.is_symlink() or not rt_path.is_file():
        errors.append("live Rotten Tomatoes catalog is missing or a symlink")
        live_sha = None
    else:
        live_sha = _sha256(rt_path)

    sources = report.get("sources") or {}
    rt_source = sources.get("rotten-tomatoes") or {}
    rt_record = report.get("rt_catalog") or {}
    if rt_source.get("kind") != "repo_verified_catalog":
        errors.append("Rotten Tomatoes source is not the repository catalog")
    if rt_source.get("path") != rt_rel:
        errors.append("Rotten Tomatoes source path does not match the binding")
    if live_sha is not None and (
        rt_record.get("sha256") != live_sha or rt_source.get("sha256") != live_sha
    ):
        errors.append("Rotten Tomatoes covers are stale against the current live catalog")

    rt_posters = (report.get("covers") or {}).get("rotten-tomatoes", {}).get("posters") or []
    if live_sha is not None:
        try:
            live_metas = json.loads(rt_path.read_text(encoding="utf-8")).get("metas") or []
        except (ValueError, AttributeError):
            live_metas = []
        for row in rt_posters:
            index = row.get("source_index")
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(live_metas):
                errors.append(f"Rotten Tomatoes poster {row.get('id')} is not at a live catalog index")
            elif str(live_metas[index].get("id")) != str(row.get("id")):
                errors.append(f"Rotten Tomatoes poster {row.get('id')} no longer matches its live catalog entry")

    mc_binding = _binding(repo_root, MC_BINDING)
    mc_source = sources.get("metacritic") or {}
    if mc_source.get("kind") != "addon_catalog":
        errors.append("Metacritic source is not the bound addon catalog")
    if mc_source.get("addon_id") != mc_binding.get("addon_id"):
        errors.append("Metacritic addon id does not match the binding")
    if mc_source.get("catalog_id") != mc_binding.get("catalog_id"):
        errors.append("Metacritic catalog id does not match the binding")

    publish_dir = repo_root / PUBLISH_DIR
    if publish_dir.is_symlink():
        raise ValidationError(f"{PUBLISH_DIR} is a symlink")
    if not publish_dir.is_dir():
        raise ValidationError(f"{PUBLISH_DIR} is missing")

    existing = sorted(
        path.name for path in publish_dir.iterdir() if path.is_file() and path.suffix == ".jpg"
    )
    expected_names = sorted(OUTPUT_FILES.values())
    if existing != expected_names:
        errors.append(f"unexpected JPEG set in {PUBLISH_DIR}: {existing}")

    covers = report.get("covers") or {}
    for cover, filename in OUTPUT_FILES.items():
        path = publish_dir / filename
        record = covers.get(cover) or {}
        if path.is_symlink():
            errors.append(f"{filename} is a symlink")
            continue
        if not path.is_file():
            errors.append(f"{filename} is missing")
            continue
        if record.get("output") != f"{PUBLISH_DIR}/{filename}":
            errors.append(f"{filename} output path was not recorded")
        if record.get("sha256") != _sha256(path):
            errors.append(f"{filename} does not match the selection report")
        if path.stat().st_size < MIN_BYTES:
            errors.append(f"{filename} is suspiciously small")
        try:
            with Image.open(path) as image:
                image.load()
                if image.format != "JPEG":
                    errors.append(f"{filename} is not JPEG")
                elif image.size != CANVAS:
                    errors.append(f"{filename} is not {CANVAS[0]}x{CANVAS[1]}")
                else:
                    colors = image.convert("RGB").getcolors(maxcolors=CANVAS[0] * CANVAS[1])
                    if not colors or len(colors) < MIN_COLORS:
                        errors.append(f"{filename} is missing image detail")
        except (OSError, ValueError):
            errors.append(f"{filename} cannot be decoded")
            continue
        posters = record.get("posters") or []
        if len(posters) != POSTERS:
            errors.append(f"{filename} does not record {POSTERS} posters")
        if [row.get("position") for row in posters] != list(range(POSTERS)):
            errors.append(f"{filename} poster positions are not 0..11")
        ids = [row.get("id") for row in posters]
        if len(set(ids)) != len(ids):
            errors.append(f"{filename} repeats a poster id")
        if any(row.get("verified_release") is not True for row in posters):
            errors.append(f"{filename} contains a release that was not verified")
        if any(str(row.get("type") or "movie").strip().lower() != "movie" for row in posters):
            errors.append(f"{filename} contains a non-movie entry")
        releases = [str(row.get("release") or "") for row in posters]
        if releases != sorted(releases, reverse=True):
            errors.append(f"{filename} posters are not ordered newest first")
        if as_of is not None:
            for row in posters:
                precision = row.get("release_precision")
                year = row.get("release_year")
                if precision == "year":
                    if isinstance(year, bool) or not isinstance(year, int) or year >= as_of.year:
                        errors.append(
                            f"{filename} keeps an unverified same-year title {row.get('id')}"
                        )
                elif precision == "day":
                    try:
                        released = date.fromisoformat(str(row.get("release") or "")[:10])
                    except ValueError:
                        errors.append(f"{filename} has an unreadable release date")
                        continue
                    if released > as_of:
                        errors.append(f"{filename} contains a future release {row.get('id')}")
                else:
                    errors.append(f"{filename} has an unknown release precision")
        checked.append(path)

    if errors:
        raise ValidationError("; ".join(errors))
    return checked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        checked = validate(args.repo_root, args.report_dir)
    except ValidationError as exc:
        print(f"Cover validation failed: {exc}", file=sys.stderr)
        return 1
    for path in checked:
        print(path)
    print(f"Validated {len(checked)} shared English ranking covers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
