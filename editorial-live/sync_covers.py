#!/usr/bin/env python3
"""Copy only verified lossless PNG outputs into the published directory.

This is the bridge between an integration build and the public art repository.
It is fail-closed:

* it refuses to run unless the integration's own verifier is PASS for the full
  expected cover set;
* it copies a new PNG only for a cover the integration actually replaced;
* it keeps the already-published PNG when the source is sparse, a collection
  lookup is incomplete, fewer than four posters were found, zero slots changed,
  or any error occurred -- a later empty run can never revert a good cover;
* on the first deployment it bootstraps from the canonical output, or from the
  pinned original when the integration did not write one;
* every new PNG must be outside-mask pixel-identical to the pinned original;
  a preserved slot must additionally be unchanged inside its own mask;
* it never deletes a published file and refuses unexpected files or symlinks.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

from publisher_common import (
    PublisherError,
    PixelProof,
    bootstrap_png,
    copy_atomic,
    load_expected,
    read_json,
    sha256_file,
    validate_png_file,
    write_atomic,
    write_json_atomic,
)

SCHEMA = "nuvio-cover-publisher/sync-png-v1"


def _load_adapter(package_dir: Path):
    adapter_path = package_dir / "publisher_adapter.py"
    if not adapter_path.is_file():
        raise PublisherError(f"publisher adapter is missing: {adapter_path}")
    spec = importlib.util.spec_from_file_location("publisher_adapter", adapter_path)
    if spec is None or spec.loader is None:
        raise PublisherError("cannot load publisher_adapter.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["publisher_adapter"] = module
    spec.loader.exec_module(module)
    return module


def _load_config(package_dir: Path) -> dict[str, Any]:
    config = read_json(package_dir / "publisher.json")
    if config.get("schema") != "nuvio-cover-publisher/config-v1":
        raise PublisherError("unexpected publisher.json schema")
    if not isinstance(config.get("expected_count"), int):
        raise PublisherError("publisher.json expected_count is required")
    if config.get("image_format") != "png":
        raise PublisherError("publisher.json must declare png output")
    return config


def _inside(package_dir: Path, relative: str) -> Path:
    path = (package_dir / relative).resolve()
    try:
        path.relative_to(package_dir)
    except ValueError as exc:
        raise PublisherError(f"path escapes the package: {relative}") from exc
    return path


def sync(
    package_dir: str | Path,
    *,
    covers_dir: str | Path | None = None,
    report_path: str | Path | None = None,
) -> dict[str, Any]:
    package = Path(package_dir).resolve()
    config = _load_config(package)
    expected = load_expected(
        config["expected_index"], expected_count=config["expected_count"], package_dir=package
    )
    adapter = _load_adapter(package)
    normalized = adapter.load_records(package, expected)
    if normalized.get("result") != "PASS":
        raise PublisherError("refusing to publish: the integration verifier is not PASS")
    records = normalized.get("records")
    if not isinstance(records, dict) or set(records) != set(expected.covers):
        raise PublisherError(
            "refusing to publish: integration records do not match the expected set"
        )
    if normalized.get("total") != config["expected_count"]:
        raise PublisherError(
            "refusing to publish: the integration did not verify the full cover set"
        )

    covers = Path(covers_dir) if covers_dir else package / config["published_directory"]
    if covers.is_symlink():
        raise PublisherError(f"refusing to publish: cover directory is a symlink: {covers}")
    if covers.exists() and not covers.is_dir():
        raise PublisherError(f"refusing to publish: cover path is not a directory: {covers}")
    covers.mkdir(parents=True, exist_ok=True)

    expected_files = {row.file for row in expected}
    actual_entries = {path.name: path for path in covers.iterdir()}
    extra = sorted(name for name in actual_entries if name not in expected_files)
    if extra:
        raise PublisherError(
            "refusing to publish: unexpected files in the cover directory: "
            + ", ".join(extra[:8])
        )

    proof = PixelProof(package, expected)
    updated: list[str] = []
    unchanged: list[str] = []
    preserved_last_good: list[str] = []
    bootstrapped: list[str] = []
    verified_slots: dict[str, list[str]] = {}

    for cover in expected:
        record = records[cover.folder_id]
        published = covers / cover.file
        output = record.get("output")
        output_path = _inside(package, output) if output else None
        applied = [slot for slot in record.get("applied_slots") or [] if slot in cover.mask_slots]
        preserved = [slot for slot in record.get("preserved_slots") or [] if slot in cover.mask_slots]
        changed = int(record.get("changed_pixels") or 0)
        replace = (
            record.get("status") == "replace"
            and output_path is not None
            and applied
            and changed > 0
        )

        if replace:
            assert output_path is not None
            info = validate_png_file(output_path, cover.canvas)
            recorded_sha = record.get("sha256")
            if recorded_sha and info["sha256"] != recorded_sha:
                raise PublisherError(
                    f"{cover.folder_id}: PNG output changed after the build report"
                )
            proof.check(cover, output_path, preserved_slots=preserved)
            verified_slots[cover.folder_id] = preserved
            if published.is_file() and not published.is_symlink():
                if sha256_file(published) == info["sha256"]:
                    unchanged.append(cover.folder_id)
                else:
                    copy_atomic(output_path, published)
                    updated.append(cover.folder_id)
            else:
                if published.exists() or published.is_symlink():
                    raise PublisherError(
                        f"{cover.folder_id}: published path is not a regular file"
                    )
                copy_atomic(output_path, published)
                updated.append(cover.folder_id)
            continue

        # No eligible poster set / no applied slot / unchanged output / any
        # integration error: keep the last good published PNG when present.
        if published.is_file() and not published.is_symlink():
            validate_png_file(published, cover.canvas)
            proof.check(cover, published)
            preserved_last_good.append(cover.folder_id)
            continue
        if published.exists() or published.is_symlink():
            raise PublisherError(
                f"{cover.folder_id}: published path is not a regular file"
            )

        # First deployment: prefer the canonical output if it exists.
        if output_path is not None and output_path.is_file() and not output_path.is_symlink():
            info = validate_png_file(output_path, cover.canvas)
            recorded_sha = record.get("sha256")
            if recorded_sha and info["sha256"] != recorded_sha:
                raise PublisherError(
                    f"{cover.folder_id}: bootstrap PNG changed after the build report"
                )
            proof.check(cover, output_path, preserved_slots=preserved)
            verified_slots[cover.folder_id] = preserved
            copy_atomic(output_path, published)
            bootstrapped.append(cover.folder_id)
            continue

        original = _inside(package, cover.original)
        data = bootstrap_png(original, cover.canvas)
        write_atomic(published, data)
        validate_png_file(published, cover.canvas)
        proof.check(cover, published)
        bootstrapped.append(cover.folder_id)

    document = {
        "schema": SCHEMA,
        "publisher": config.get("name"),
        "image_format": "PNG",
        "published_directory": str(covers),
        "published_total": len(expected.covers),
        "updated": updated,
        "unchanged": unchanged,
        "preserved_last_good": preserved_last_good,
        "bootstrapped": bootstrapped,
        "preserved_slots_verified": verified_slots,
        "summary": {
            "expected": len(expected.covers),
            "updated": len(updated),
            "unchanged": len(unchanged),
            "preserved_last_good": len(preserved_last_good),
            "bootstrapped": len(bootstrapped),
            "pixel_proof": True,
            "result": "PASS",
        },
        "safety": {
            "deletions": 0,
            "evidence_committed": False,
            "secrets_included": False,
            "profile_data_included": False,
            "uploads_performed": False,
            "profiles_changed": False,
        },
    }
    destination = Path(report_path) if report_path else package / "checks" / "publisher-sync.json"
    try:
        destination.resolve().relative_to(package)
    except ValueError as exc:
        raise PublisherError("the sync report must stay inside the package") from exc
    write_json_atomic(destination, document)
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--covers-dir", default=None)
    parser.add_argument("--report", default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        document = sync(args.package_dir, covers_dir=args.covers_dir, report_path=args.report)
    except PublisherError as exc:
        print(f"Sync refused: {exc}", file=sys.stderr)
        return 1
    summary = document["summary"]
    print(
        f"covers={summary['expected']} updated={summary['updated']} "
        f"unchanged={summary['unchanged']} "
        f"preserved_last_good={summary['preserved_last_good']} "
        f"bootstrapped={summary['bootstrapped']} pixel_proof=PASS"
    )
    print(f"report={args.report or Path(args.package_dir) / 'checks' / 'publisher-sync.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
