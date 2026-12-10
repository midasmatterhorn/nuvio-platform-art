#!/usr/bin/env python3
"""Normalise the remaining-platforms integration reports for the publisher.

The integration verifier is the primary authority; the build report supplies
the per-slot decisions and canonical PNG hashes. Both are cross-checked against
the expected index and the pinned target list, and any inconsistency fails the
whole run (never a partial publish).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from publisher_common import PublisherError, read_json


def _expected_targets(package: Path) -> dict[str, dict[str, Any]]:
    document = read_json(package / "config" / "targets.json")
    targets = document.get("targets")
    if not isinstance(targets, list) or not targets:
        raise PublisherError("config/targets.json has no targets")
    rows = {}
    for target in targets:
        if not isinstance(target, dict):
            raise PublisherError("target entry must be an object")
        folder_id = target.get("folder_id")
        slug = target.get("slug")
        if not folder_id or not slug:
            raise PublisherError("target is missing folder_id/slug")
        rows[folder_id] = target
    return rows


def load_records(package: Path, expected: Any) -> dict[str, Any]:
    package = Path(package).resolve()
    targets = _expected_targets(package)
    if set(targets) != set(expected.covers):
        raise PublisherError(
            "targets.json and the expected index name different covers"
        )

    verify_document = read_json(package / "checks" / "verify.json")
    summary = verify_document.get("summary") or {}
    if summary.get("result") != "PASS":
        raise PublisherError("integration verifier is not PASS")
    if summary.get("errors"):
        raise PublisherError("integration verifier reported errors")
    if summary.get("covers") != len(expected.covers):
        raise PublisherError(
            f"integration verified {summary.get('covers')} covers, expected "
            f"{len(expected.covers)}"
        )
    verify_covers = verify_document.get("covers") or {}
    if not isinstance(verify_covers, dict):
        raise PublisherError("verify.json covers is not an object")

    build_document = read_json(package / "checks" / "build.json")
    build_covers = build_document.get("covers") or {}
    if not isinstance(build_covers, dict):
        raise PublisherError("build.json covers is not an object")

    records: dict[str, Any] = {}
    for folder_id, cover in expected.covers.items():
        target = targets[folder_id]
        slug = cover.slug
        if target.get("slug") != slug:
            raise PublisherError(f"{folder_id}: target slug does not match the index")
        verified = verify_covers.get(slug)
        if not isinstance(verified, dict):
            raise PublisherError(f"{folder_id}: verifier has no record for {slug}")
        built = build_covers.get(slug)
        if not isinstance(built, dict):
            raise PublisherError(f"{folder_id}: build has no record for {slug}")
        if built.get("folder_id") != folder_id:
            raise PublisherError(f"{folder_id}: build record folder id differs")

        for key in ("outside_mask_changed", "protected_changed", "fade_changed", "logo_guard_changed"):
            if verified.get(key) not in (0, None):
                raise PublisherError(f"{folder_id}: verifier reports {key} != 0")
        for key in ("outside_mask_changed_pixels", "protected_changed_pixels",
                    "fade_changed_pixels", "logo_guard_changed_pixels"):
            if built.get(key) not in (0, None):
                raise PublisherError(f"{folder_id}: build reports {key} != 0")
        if built.get("outside_sha256_equal") is not True:
            raise PublisherError(f"{folder_id}: outside-mask hash is not preserved")

        applied = [str(v) for v in built.get("applied_slots") or []]
        preserved = [str(v) for v in built.get("preserved_slots") or []]
        if set(applied) & set(preserved):
            raise PublisherError(f"{folder_id}: applied and preserved slots overlap")
        if set(applied) | set(preserved) != set(cover.mask_slots):
            raise PublisherError(f"{folder_id}: slot decision does not cover every mask")

        changed = int(built.get("changed_pixels") or 0)
        replace = (
            built.get("selection_status") == "replace"
            and bool(applied)
            and changed > 0
        )
        output = f"out/png/{slug}.png" if (package / "out" / "png" / f"{slug}.png").is_file() else None
        records[folder_id] = {
            "slug": slug,
            "status": "replace" if replace else "keep_existing",
            "output": output,
            "sha256": built.get("png_sha256") if output else None,
            "applied_slots": applied if replace else [],
            "preserved_slots": preserved if replace else list(cover.mask_slots),
            "changed_pixels": changed if replace else 0,
            "reason": "ok" if replace else str(built.get("selection_status") or "keep"),
        }

    return {"result": "PASS", "total": len(records), "records": records}
