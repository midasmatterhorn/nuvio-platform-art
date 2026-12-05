"""Install validated staged covers with rollback and concurrent-change guards.

The renderer writes into a private staging directory. Only after the independent
verifier passes does this module touch the published tree. It:

* refuses symlinked staging files, a symlinked destination root, or extra files;
* snapshots every destination file before installing anything;
* aborts without replacing anything if a destination file changed since the
  snapshot (another process or workflow wrote it);
* keeps a byte-for-byte backup of the previous set so a failed install can be
  rolled back;
* never commits, pushes, uploads or writes credentials. Git publication lives in
  ``publish_covers.sh`` so it can be reviewed and tested separately.
"""
from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Mapping, Sequence


class PublishError(RuntimeError):
    """Raised when a safe, complete install cannot be produced."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write(destination: Path, data: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        f".{destination.name}.tmp-{os.getpid()}-{os.urandom(4).hex()}"
    )
    try:
        temporary.write_bytes(data)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def _check_staging(staging: Path, expected: Sequence[str]) -> None:
    if staging.is_symlink():
        raise PublishError("staging directory must not be a symlink")
    if not staging.is_dir():
        raise PublishError(f"staging directory is missing: {staging}")
    entries = sorted(entry.name for entry in staging.iterdir())
    if entries != sorted(expected):
        raise PublishError(f"staging directory does not contain exactly {list(expected)}")
    for name in expected:
        if (staging / name).is_symlink():
            raise PublishError(f"refusing a symlinked staged cover: {name}")
        if not (staging / name).is_file():
            raise PublishError(f"staged cover is not a regular file: {name}")


def _check_destination(destination: Path) -> None:
    if destination.is_symlink():
        raise PublishError("cover destination must not be a symlink")
    if destination.exists() and not destination.is_dir():
        raise PublishError(f"cover destination is not a directory: {destination}")
    if destination.is_dir():
        for entry in destination.iterdir():
            if entry.is_symlink():
                raise PublishError(f"refusing a symlinked published cover: {entry.name}")


def snapshot(root: Path, names: Sequence[str]) -> dict[str, str | None]:
    return {
        name: sha256_file(root / name) if (root / name).is_file() else None
        for name in names
    }


def install_staged(
    staging: str | Path,
    destination: str | Path,
    *,
    expected_names: Sequence[str],
    backup_dir: str | Path | None = None,
    dry_run: bool = False,
    require_current_sha256: Mapping[str, str] | None = None,
) -> dict:
    """Install all staged covers, or none of them.

    Returns a status dict. With ``dry_run`` it reports which files would change
    without touching the destination.

    ``require_current_sha256`` guards covers that were reused from the published
    tree during rendering: if the destination no longer holds the exact bytes
    that were validated, the install aborts instead of overwriting a concurrent
    update with a stale copy.
    """
    staging = Path(staging)
    destination = Path(destination)
    expected = list(expected_names)
    _check_staging(staging, expected)
    _check_destination(destination)

    before = snapshot(destination, expected)
    if require_current_sha256:
        for name, expected_hash in require_current_sha256.items():
            if name not in expected:
                raise PublishError(f"unexpected concurrent-guard path: {name}")
            if before.get(name) != expected_hash:
                raise PublishError(
                    f"published cover changed after it was validated: {name}; "
                    "aborting without overwriting"
                )
    staged_hashes = {name: sha256_file(staging / name) for name in expected}
    changed = [name for name in expected if before[name] != staged_hashes[name]]

    if dry_run:
        return {
            "dry_run": True,
            "installed": [],
            "changed": changed,
            "unchanged": [name for name in expected if name not in changed],
        }
    if not changed:
        return {
            "dry_run": False,
            "installed": [],
            "changed": [],
            "unchanged": expected,
        }

    destination.mkdir(parents=True, exist_ok=True)
    backup_root = Path(backup_dir) if backup_dir is not None else None
    if backup_root is not None:
        if backup_root.exists() and any(backup_root.iterdir()):
            raise PublishError(f"backup directory is not empty: {backup_root}")
        backup_root.mkdir(parents=True, exist_ok=True)

    # Capture the previous bytes before any replacement.
    for name in expected:
        current = destination / name
        if current.is_file() and backup_root is not None:
            _atomic_write(backup_root / name, current.read_bytes())

    journal: dict[str, bytes | None] = {}
    installed: list[str] = []
    try:
        for name in expected:
            current = destination / name
            previous = current.read_bytes() if current.is_file() else None
            current_hash = hashlib.sha256(previous).hexdigest() if previous is not None else None
            if current_hash != before[name]:
                raise PublishError(
                    f"published cover changed during install: {name}; aborting without overwriting"
                )
            journal[name] = previous
            data = (staging / name).read_bytes()
            _atomic_write(current, data)
            if sha256_file(current) != staged_hashes[name]:
                raise PublishError(f"installed cover failed its post-write hash check: {name}")
            installed.append(name)
    except Exception:
        _restore(destination, journal)
        raise

    return {
        "dry_run": False,
        "installed": installed,
        "changed": changed,
        "unchanged": [name for name in expected if name not in changed],
    }


def _restore(destination: Path, journal: dict[str, bytes | None]) -> None:
    for name, data in journal.items():
        path = destination / name
        if data is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        else:
            _atomic_write(path, data)


def restore_from_backup(
    destination: str | Path,
    backup_dir: str | Path,
    *,
    expected_names: Sequence[str],
) -> None:
    """Restore the previous published set from a backup directory.

    Names with no backup file did not exist before the install and are removed.
    """
    destination = Path(destination)
    backup = Path(backup_dir)
    for name in expected_names:
        saved = backup / name
        target = destination / name
        if saved.is_file():
            _atomic_write(target, saved.read_bytes())
        else:
            try:
                target.unlink()
            except FileNotFoundError:
                pass


def prune(path: str | Path) -> None:
    """Remove a staging or backup directory created by this run."""
    shutil.rmtree(path, ignore_errors=True)
