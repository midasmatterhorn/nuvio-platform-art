#!/usr/bin/env python3
"""Normalise the editorial integration reports for the publisher.

The editorial verifier re-reads the current covers, the membership evidence,
the poster files and the outputs. Only a fully PASS result for all four covers
may reach the publisher; the build report supplies the canonical PNG hash and
the slot statistics.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from publisher_common import PublisherError, read_json


def load_records(package: Path, expected: Any) -> dict[str, Any]:
    package = Path(package).resolve()
    verify_document = read_json(package / "reports" / "verify.json")
    if verify_document.get("ok") is not True:
        raise PublisherError("editorial verifier is not OK")
    if verify_document.get("problems"):
        raise PublisherError("editorial verifier reported problems")
    verify_covers = verify_document.get("covers") or {}
    if not isinstance(verify_covers, dict):
        raise PublisherError("verify.json covers is not an object")

    build_document = read_json(package / "reports" / "build.json")
    build_covers = build_document.get("covers") or {}
    if not isinstance(build_covers, dict):
        raise PublisherError("build.json covers is not an object")

    records: dict[str, Any] = {}
    for folder_id, cover in expected.covers.items():
        slug = cover.slug
        verified = verify_covers.get(slug)
        if not isinstance(verified, dict):
            raise PublisherError(f"{folder_id}: verifier has no record for {slug}")
        if verified.get("outside_mask_differing_pixels") not in (0, None):
            raise PublisherError(f"{folder_id}: changed pixels outside the masks")
        if verified.get("safe_area_intersection") not in (0, None):
            raise PublisherError(f"{folder_id}: title/dot safe area was painted")

        built = build_covers.get(slug)
        if not isinstance(built, dict):
            raise PublisherError(f"{folder_id}: build has no record for {slug}")
        slots = built.get("slots") or {}
        if built.get("status") == "replace":
            if slots.get("outside_mask_differing_pixels") not in (0, None):
                raise PublisherError(f"{folder_id}: build changed pixels outside the masks")
            if len([slot for slot in slots if slot in cover.mask_slots]) != len(cover.mask_slots):
                raise PublisherError(f"{folder_id}: build did not report every mask slot")
            for slot in cover.mask_slots:
                if int((slots.get(slot) or {}).get("changed_pixels") or 0) <= 0:
                    raise PublisherError(f"{folder_id}: slot {slot} reports no change")
        if (
            verified.get("canonical_sha256")
            and built.get("canonical_sha256")
            and verified["canonical_sha256"] != built["canonical_sha256"]
        ):
            raise PublisherError(f"{folder_id}: verifier/build canonical hashes differ")

        changed = sum(
            int((slots.get(slot) or {}).get("changed_pixels") or 0)
            for slot in cover.mask_slots
        )
        canonical = package / "out" / "canonical" / f"{slug}.png"
        replace = built.get("status") == "replace" and canonical.is_file() and changed > 0
        records[folder_id] = {
            "slug": slug,
            "status": "replace" if replace else "keep_existing",
            "output": f"out/canonical/{slug}.png" if replace else None,
            "sha256": built.get("canonical_sha256") if replace else None,
            "applied_slots": list(cover.mask_slots) if replace else [],
            "preserved_slots": [] if replace else list(cover.mask_slots),
            "changed_pixels": changed if replace else 0,
            "reason": "ok" if replace else str(built.get("reason") or "keep_existing"),
        }

    return {"result": "PASS", "total": len(records), "records": records}
