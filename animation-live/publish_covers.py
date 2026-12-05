#!/usr/bin/env python3
"""Render and safely install the 15 shared English animation covers.

The renderer (``animation_covers.py``) preserves the existing 1400x788 layout,
palette, scrim, label/logo treatment and JPEG settings byte-for-byte; only the
twelve poster tiles change. This module adds the publish-side safety layer:

* render into a private staging directory first;
* validate every rendered file independently before touching the repository;
* keep the previous file for any folder whose sources fail;
* never publish a partial 12-tile cover;
* detect a concurrently changed destination file and abort instead of
  overwriting another worker's output;
* roll back every replaced file if an install fails;
* never commit, push, upload, or write credentials.

The git commit/push lives in ``publish_covers.sh`` so rendering and publishing
can be reviewed and tested separately.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

import animation_covers as ac
import validate_covers as vc

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = BASE_DIR / "covers"


class PublishError(RuntimeError):
    """Raised when a safe, complete install cannot be produced."""


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stat_signature(path: Path) -> tuple[int, int] | None:
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    return (status.st_mtime_ns, status.st_size)


def expected_files() -> list[str]:
    """The fixed 15-file publish set, cross-checked against ``sources.json``."""
    names = list(vc.EXPECTED_FILES)
    try:
        config = ac.load_config(require_assets=True)
    except ac.CoverError as exc:
        raise PublishError(str(exc)) from exc
    configured = [str(folder["file"]) for folder in config["folders"]]
    if sorted(configured) != sorted(names):
        raise PublishError(
            "sources.json and the independent validator disagree about the 15 cover files."
        )
    return names


def _missing_directories(path: Path) -> list[Path]:
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    return list(reversed(missing))


def _reject_symlinked_tree(root: Path, names: Sequence[str]) -> None:
    if root.is_symlink():
        raise PublishError(f"Cover directory must not be a symlink: {root}")
    if not root.exists():
        return
    if not root.is_dir():
        raise PublishError(f"Cover output path is not a directory: {root}")
    for name in names:
        if (root / name).is_symlink():
            raise PublishError(f"Refusing to replace a symlinked cover: {name}")


# ---------------------------------------------------------------------------
# Rendering and validation
# ---------------------------------------------------------------------------


def render_into_staging(
    staging: Path,
    *,
    only: Sequence[str] | None = None,
    today: str | None = None,
    report_path: Path | None = None,
    cache_dir: Path | None = None,
    api_key_file: Path | None = None,
) -> dict[str, Any]:
    """Render the requested folders without touching the published set."""
    try:
        key = ac.load_api_key(key_file=Path(api_key_file) if api_key_file else None)
    except ac.CoverError as exc:
        raise PublishError(str(exc)) from exc
    if not key:
        raise PublishError("TMDB_API_KEY is not set.")
    staging = Path(staging)
    if staging.is_symlink():
        raise PublishError("The staging directory must not be a symlink.")
    staging.mkdir(parents=True, exist_ok=True)
    destination_report = (
        Path(report_path)
        if report_path
        else staging.parent / f".{staging.name}-refresh-report.json"
    )
    client = ac.TmdbClient(key, cache_dir=Path(cache_dir) if cache_dir else ac.default_cache_dir())
    try:
        return ac.refresh_all(
            client,
            staging,
            only,
            today=today,
            report_path=destination_report,
        )
    except ac.CoverError as exc:
        raise PublishError(str(exc)) from exc


def validate_staging(staging: Path, expected: Sequence[str]) -> list[str]:
    """Validate rendered files and return the ones that are safe to install.

    A missing file means that folder failed; its previously published file is
    kept. A present but invalid file is a hard error, because it indicates a
    renderer/validator bug rather than an upstream source failure.
    """
    staging = Path(staging)
    if staging.is_symlink():
        raise PublishError("The staging directory must not be a symlink.")
    if not staging.is_dir():
        raise PublishError(f"Staging directory is missing: {staging}")
    expected_set = set(expected)
    for entry in sorted(staging.iterdir()):
        if entry.name not in expected_set:
            raise PublishError(f"Unexpected file in staging directory: {entry.name}")
    present: list[str] = []
    for name in expected:
        path = staging / name
        if not path.exists() and not path.is_symlink():
            continue
        try:
            vc.validate_cover(path)
        except vc.CoverValidationError as exc:
            raise PublishError(str(exc)) from exc
        present.append(name)
    if not present:
        raise PublishError("No cover rendered; all previous outputs were left unchanged.")
    return present


# ---------------------------------------------------------------------------
# Install with rollback and concurrent-change detection
# ---------------------------------------------------------------------------


def install_staged_covers(
    staging: Path,
    destination: Path,
    expected: Sequence[str],
    *,
    require_all: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Install validated staged files, keeping the old file for any failure.

    ``expected`` is the complete 15-file set. Files absent from ``staging`` are
    treated as failed refreshes and are left untouched. If ``require_all`` is
    set, any missing file aborts before anything is replaced.

    The function snapshots every destination file first. If one changes before
    installation (a concurrent worker, a manual edit, a previous workflow), it
    aborts without replacing anything.
    """
    staging = Path(staging)
    destination = Path(destination)
    expected = list(expected)
    if not destination.parent.exists() or not destination.parent.is_dir():
        raise PublishError("The cover output parent directory must already exist.")
    present = validate_staging(staging, expected)
    if require_all and set(present) != set(expected):
        missing = sorted(set(expected) - set(present))
        raise PublishError(
            "Refusing a partial publish because --require-all is set; missing: "
            + ", ".join(missing)
        )

    _reject_symlinked_tree(destination, expected)
    baseline = {name: _stat_signature(destination / name) for name in expected}

    # A failed folder must still have its previous file on disk, otherwise the
    # published set would silently lose a cover.
    for name in expected:
        if name not in present and baseline[name] is None:
            raise PublishError(
                f"Cannot preserve a missing previous cover for a failed folder: {name}"
            )

    changed: list[str] = []
    unchanged: list[str] = []
    for name in present:
        staged = staging / name
        target = destination / name
        if target.exists() and _sha256(staged) == _sha256(target):
            unchanged.append(name)
        else:
            changed.append(name)

    result = {
        "requested": len(expected),
        "rendered": len(present),
        "installed": [],
        "would_install": changed,
        "unchanged": unchanged,
        "missing": [name for name in expected if name not in present],
        "changed": bool(changed),
        "dry_run": bool(dry_run),
    }
    if dry_run:
        return result
    if not changed:
        # Validate the complete on-disk set even when nothing changed.
        try:
            vc.validate_all(destination)
        except vc.CoverValidationError as exc:
            raise PublishError(str(exc)) from exc
        return result

    # Re-check immediately before the first replacement. This is a second,
    # narrower race window check; the snapshot above remains the authoritative
    # baseline for every file.
    for name in expected:
        if _stat_signature(destination / name) != baseline[name]:
            raise PublishError(
                "An existing cover changed during the refresh; nothing was replaced."
            )

    try:
        transaction = Path(tempfile.mkdtemp(prefix=".animation-publish-", dir=destination.parent))
    except OSError as exc:
        raise PublishError("Could not create the publish transaction directory.") from exc
    backup_root = transaction / "backup"
    backup_root.mkdir()
    installed: list[str] = []
    backups: list[tuple[Path, Path]] = []
    temporary_files: list[Path] = []
    created_dirs: list[Path] = []
    try:
        if destination.exists() and not destination.is_dir():
            raise PublishError("Cover output path exists and is not a directory.")
        for directory in _missing_directories(destination):
            directory.mkdir()
            created_dirs.append(directory)

        for index, name in enumerate(changed):
            target = destination / name
            staged = staging / name
            if _stat_signature(target) != baseline[name]:
                raise PublishError(
                    "An existing cover changed during the refresh; nothing was replaced."
                )
            if target.exists():
                backup = backup_root / f"{index}-{name}"
                shutil.copy2(target, backup)
                backups.append((target, backup))
            temporary = destination / f".{name}.tmp"
            temporary_files.append(temporary)
            shutil.copyfile(staged, temporary)
            os.replace(temporary, target)
            installed.append(name)

        # The independent gate runs again over the final 15-file set. If an
        # old file was invalid, roll back the whole install.
        vc.validate_all(destination)
    except (OSError, PublishError, vc.CoverValidationError) as exc:
        for temporary in temporary_files:
            temporary.unlink(missing_ok=True)
        for target, backup in reversed(backups):
            if backup.exists():
                try:
                    os.replace(backup, target)
                except OSError:
                    pass
        for name in reversed(installed):
            target = destination / name
            if not any(target == original for original, _ in backups):
                target.unlink(missing_ok=True)
        for directory in reversed(created_dirs):
            try:
                if directory.exists() and not any(directory.iterdir()):
                    directory.rmdir()
            except OSError:
                pass
        if isinstance(exc, PublishError):
            raise
        if isinstance(exc, vc.CoverValidationError):
            raise PublishError(str(exc)) from exc
        raise PublishError("Could not install all covers; previous files were restored.") from exc
    finally:
        shutil.rmtree(transaction, ignore_errors=True)

    result["installed"] = installed
    return result


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _failure_rows(report: Mapping[str, Any] | None) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if not report:
        return rows
    for result in report.get("results") or []:
        if not isinstance(result, Mapping):
            continue
        if "error" in result:
            rows.append(
                {
                    "folder": str(result.get("folder") or "unknown"),
                    "error": str(result["error"]),
                }
            )
    return rows


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, destination)


def publish(
    output_dir: Path,
    *,
    staging_dir: Path | None = None,
    only: Sequence[str] | None = None,
    today: str | None = None,
    report_path: Path | None = None,
    status_path: Path | None = None,
    cache_dir: Path | None = None,
    api_key_file: Path | None = None,
    require_all: bool = False,
    dry_run: bool = False,
    save_rendered: Path | None = None,
) -> dict[str, Any]:
    """Render (unless staged), validate, and install the shared cover set."""
    output_dir = Path(output_dir)
    if output_dir.is_symlink():
        raise PublishError("The cover output directory must not be a symlink.")
    if not output_dir.parent.exists() or not output_dir.parent.is_dir():
        raise PublishError("The cover output parent directory must already exist.")

    expected = expected_files()
    report: dict[str, Any] | None = None
    temporary_staging: tempfile.TemporaryDirectory[str] | None = None
    temporary_report: Path | None = None

    try:
        if staging_dir is None:
            temporary_staging = tempfile.TemporaryDirectory(
                prefix=".animation-stage-", dir=output_dir.parent
            )
            staging = Path(temporary_staging.name)
            if report_path is None:
                descriptor, report_name = tempfile.mkstemp(
                    prefix="animation-refresh-", suffix=".json"
                )
                os.close(descriptor)
                temporary_report = Path(report_name)
                report_path = temporary_report
            report = render_into_staging(
                staging,
                only=only,
                today=today,
                report_path=report_path,
                cache_dir=cache_dir,
                api_key_file=api_key_file,
            )
        else:
            staging = Path(staging_dir)
            if report_path is not None and Path(report_path).is_file():
                try:
                    report = json.loads(Path(report_path).read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    report = None

        failures = _failure_rows(report)
        result = install_staged_covers(
            staging,
            output_dir,
            expected,
            require_all=require_all,
            dry_run=dry_run,
        )

        if save_rendered is not None:
            # Keep only independently validated staged outputs for review/artifact.
            # This never includes credentials and never writes outside the directory.
            published = set(validate_staging(staging, expected))
            artifact = Path(save_rendered)
            artifact.mkdir(parents=True, exist_ok=True)
            for name in expected:
                if name in published:
                    shutil.copyfile(staging / name, artifact / name)

        result.update(
            {
                "generated_at": today or date.today().isoformat(),
                "output_dir": str(output_dir),
                "failed": failures,
                "failure_count": len(failures),
            }
        )

        if status_path is not None:
            write_json(status_path, result)

        return result
    finally:
        if temporary_staging is not None:
            temporary_staging.cleanup()
        if temporary_report is not None:
            temporary_report.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safely publish the 15 animation covers.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--staging-dir",
        type=Path,
        default=None,
        help="Install an already-rendered set instead of contacting TMDB (tests/manual)",
    )
    parser.add_argument("--report", type=Path, default=None, help="Refresh report path")
    parser.add_argument("--status", type=Path, default=None, help="Publish status JSON path")
    parser.add_argument(
        "--save-rendered",
        type=Path,
        default=None,
        help="Copy independently validated rendered files here (artifact/review)",
    )
    parser.add_argument("--only", nargs="+", default=None, help="Restrict rendering to folder names")
    parser.add_argument("--today", type=str, default=None, help="Release cut-off date (YYYY-MM-DD)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Poster cache directory")
    parser.add_argument(
        "--api-key-file",
        type=Path,
        default=None,
        help="Explicit TMDB key file (prefer TMDB_API_KEY in CI)",
    )
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="Abort instead of keeping previous files when any folder fails",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Render and validate but do not modify the published files",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = publish(
            args.output_dir,
            staging_dir=args.staging_dir,
            only=args.only,
            today=args.today,
            report_path=args.report,
            status_path=args.status,
            cache_dir=args.cache_dir,
            api_key_file=args.api_key_file,
            require_all=args.require_all,
            dry_run=args.check,
            save_rendered=args.save_rendered,
        )
    except PublishError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(
        f"rendered={result['rendered']}/{result['requested']} "
        f"installed={len(result['installed'])} unchanged={len(result['unchanged'])} "
        f"failed={result['failure_count']}"
    )
    if result["missing"]:
        print("kept previous: " + ", ".join(result["missing"]))
    if result["changed"]:
        print("changed: " + ", ".join(result["installed"] or result.get("would_install", [])))
    if result["dry_run"]:
        print(
            f"dry run: published files were not modified; "
            f"would install {len(result.get('would_install', []))}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
