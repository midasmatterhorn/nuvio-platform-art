#!/usr/bin/env python3
"""Atomic, fail-closed installation of verified studio covers.

Rules:
  * only files the refresh marked ``refreshed`` and the independent validator
    passed are copied;
  * every preserved studio keeps its already-published file byte for byte;
  * nothing is deleted and no unexpected path is touched;
  * symlinked or non-regular paths are refused;
  * each copy is a temp file + ``os.replace`` in the same directory, so a
    reader never sees a partial image;
  * the published set is re-checked after the copy (14 regular files).

The module writes only inside ``publish_dir`` and never touches git.
"""
from __future__ import annotations

import hashlib
import os
import shutil


class SyncError(RuntimeError):
    pass


def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _refuse_symlinks(directory: str) -> None:
    for root, dirs, files in os.walk(directory):
        for name in dirs + files:
            path = os.path.join(root, name)
            if os.path.islink(path):
                raise SyncError(f"refusing symlinked publish path: {path}")


def snapshot(publish_dir: str, expected: list[str]) -> dict[str, str | None]:
    """sha256 of each expected published file (None when absent)."""
    out: dict[str, str | None] = {}
    for slug in expected:
        path = os.path.join(publish_dir, slug + ".webp")
        if not os.path.exists(path):
            out[slug] = None
        elif os.path.islink(path) or not os.path.isfile(path):
            raise SyncError(f"refusing non-regular published file: {path}")
        else:
            out[slug] = sha_file(path)
    return out


def sync(staged_dir: str, publish_dir: str, refreshed: list[str],
         expected: list[str], dry_run: bool = False) -> dict:
    if not os.path.isdir(publish_dir):
        raise SyncError(f"publish directory is missing: {publish_dir}")
    _refuse_symlinks(publish_dir)

    staged_files = sorted(os.listdir(staged_dir)) if os.path.isdir(staged_dir) else []
    want = {slug + ".webp" for slug in refreshed}
    if set(staged_files) != want:
        raise SyncError(
            f"staged set {sorted(staged_files)} != refreshed set {sorted(want)}"
        )

    copied, unchanged, bootstrapped = [], [], []
    for slug in refreshed:
        src = os.path.join(staged_dir, slug + ".webp")
        dest = os.path.join(publish_dir, slug + ".webp")
        if os.path.islink(dest):
            raise SyncError(f"refusing to replace symlink: {dest}")
        src_sha = sha_file(src)
        if os.path.exists(dest) and sha_file(dest) == src_sha:
            unchanged.append(slug)
            continue
        if not os.path.exists(dest):
            bootstrapped.append(slug)
        if dry_run:
            copied.append(slug)
            continue
        tmp = dest + ".tmp"
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)
        if sha_file(dest) != src_sha:
            raise SyncError(f"{slug}: copy verification failed")
        copied.append(slug)

    present = []
    for slug in expected:
        path = os.path.join(publish_dir, slug + ".webp")
        if os.path.islink(path) or not os.path.isfile(path):
            raise SyncError(f"published set incomplete: {slug} is missing")
        present.append(slug)

    return {
        "copied": copied,
        "unchanged": unchanged,
        "bootstrapped": bootstrapped,
        "preserved": [s for s in expected if s not in refreshed],
        "present": len(present),
        "dry_run": dry_run,
    }
