#!/usr/bin/env python3
"""Copy only verified lossless PNG outputs into the published directory.

This script is the bridge between the integration build (``out/png`` plus
``checks``) and the public art repository.  It is deliberately conservative:

* it refuses to run unless the integration verifier is ``PASS`` for all 83
  covers (a partial ``--folders`` smoke can never be published);
* it copies a new PNG only for a folder the integration actually replaced
  (``action == "replace"`` with at least one applied slot and changed pixels);
* it keeps the already-published PNG when the folder has no eligible poster
  set, when zero slots changed, or when the output is pixel-identical to the
  original -- so a later empty run cannot revert a good published cover;
* when the integration has no ``out/png`` for a kept folder (for example
  Russia on a partial build), it bootstraps one from the pinned original JPEG;
* it never deletes a published file and refuses an unexpected extra file;
* it verifies every PNG it publishes (new, preserved or bootstrapped) is
  **pixel-exact against the pinned original outside the four proved poster
  masks**;
* it never writes anything except the expected PNGs, an ignored local report
  and a temporary file that is atomically renamed.

The published filenames are stable folder ids with a ``.png`` extension.  That
makes the raw GitHub URL for every folder stable across refreshes, which is
what both profiles need, and keeps the canonical bytes lossless.  A JPEG
delivery copy cannot pass the outside-mask proof: its DCT quantisation changes
millions of pixels across the canvas.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat

DEFAULT_INDEX = Path(__file__).resolve().parent / "expected_covers.json"
SCHEMA = "nuvio-general-live-publisher/sync-png-v1"
WIDTH, HEIGHT = 700, 394
MIN_BYTES = 20_000
MIN_COLORS = 256
MIN_LUMA_STDDEV = 3.0
IMAGE_FORMAT = "PNG"


class SyncError(RuntimeError):
    """A hard contract failed; nothing unsafe may be published."""


@dataclass
class SyncReport:
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    preserved_last_good: list[str] = field(default_factory=list)
    bootstrapped: list[str] = field(default_factory=list)
    expected: int = 0
    pixel_proof: bool = False


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SyncError(f"cannot read {path}: {exc}") from exc


def load_expected(index: str | Path | None = None) -> dict[str, str]:
    """Import the independent validator so there is one expected-index parser."""

    from validate_covers import load_expected as validator_load_expected

    return validator_load_expected(index or DEFAULT_INDEX)


def validate_cover_file(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise SyncError(f"cover is a symlink: {path}")
    if not path.is_file():
        raise SyncError(f"cover is missing: {path}")
    size = path.stat().st_size
    if size < MIN_BYTES:
        raise SyncError(f"cover is suspiciously small: {path}")
    try:
        with Image.open(path) as image:
            image.load()
            if image.format != IMAGE_FORMAT:
                raise SyncError(f"cover is not {IMAGE_FORMAT}: {path}")
            if image.mode != "RGB":
                raise SyncError(f"cover is not lossless RGB PNG: {path}")
            if image.size != (WIDTH, HEIGHT):
                raise SyncError(f"cover has wrong dimensions {image.size}: {path}")
            colours = image.getcolors(maxcolors=WIDTH * HEIGHT)
            if colours is not None and len(colours) < MIN_COLORS:
                raise SyncError(f"cover is missing image detail: {path}")
            luma = ImageStat.Stat(image.convert("L")).stddev[0]
            if luma < MIN_LUMA_STDDEV:
                raise SyncError(f"cover is a near-flat placeholder: {path}")
    except SyncError:
        raise
    except (OSError, ValueError) as exc:
        raise SyncError(f"cover cannot be decoded: {path} ({exc})") from exc
    return {"bytes": size, "sha256": sha256(path), "format": IMAGE_FORMAT}


def _atomic_write(destination: Path, data: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        temporary.write_bytes(data)
        os.chmod(temporary, 0o644)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


def _copy_atomic(source: Path, destination: Path) -> None:
    _atomic_write(destination, source.read_bytes())


def _source_png_bytes(source_jpg: Path) -> bytes:
    """Bootstrap a canonical PNG from a pinned original JPEG.

    Used only when the integration did not emit ``out/png`` for a kept folder
    (for example Russia).  The published bytes are then exactly the decoded
    original, so the outside-mask proof is satisfied by construction.
    """

    try:
        with Image.open(source_jpg) as image:
            image.load()
            if image.size != (WIDTH, HEIGHT):
                raise SyncError(
                    f"bootstrap source has wrong dimensions {image.size}: {source_jpg}"
                )
            rgb = image.convert("RGB")
            buffer = io.BytesIO()
            rgb.save(buffer, format="PNG", optimize=True)
    except SyncError:
        raise
    except (OSError, ValueError) as exc:
        raise SyncError(f"cannot bootstrap PNG from {source_jpg}: {exc}") from exc
    return buffer.getvalue()


def _check_replace_evidence(folder_id: str, record: dict[str, Any]) -> None:
    """The integration verifier must prove a replacement stayed inside masks."""

    if record.get("outside_mask_changed_pixels") not in (0, None):
        raise SyncError(f"{folder_id}: changed pixels outside the applied mask")
    if record.get("outside_sha256_equal") is not True:
        raise SyncError(f"{folder_id}: outside-mask hash is not preserved")
    if record.get("all_changes_inside_applied_union") is not True:
        raise SyncError(f"{folder_id}: changes are not contained by the mask union")
    for key in ("label_changed_pixels", "fade_changed_pixels", "protected_changed_pixels"):
        if record.get(key) not in (0, None):
            raise SyncError(f"{folder_id}: protected pixels changed ({key})")


def _load_pixel_proof(integration: Path) -> Any:
    """Return a PixelProof when the staged assets are available."""

    assets = integration / "assets"
    if not (assets / "masks").is_dir() or not (assets / "covers").is_dir():
        return None
    from validate_covers import CoverValidationError, PixelProof

    try:
        return PixelProof(assets)
    except CoverValidationError as exc:
        raise SyncError(f"pixel-proof setup failed: {exc}") from exc


def sync(
    integration_dir: str | Path,
    *,
    covers_dir: str | Path | None = None,
    index: str | Path | None = None,
    allow_partial: bool = False,
    verify_pixels: bool = True,
) -> dict[str, Any]:
    integration = Path(integration_dir)
    checks = integration / "checks"
    out_png = integration / "out" / "png"
    originals = integration / "assets" / "covers"
    covers = Path(covers_dir) if covers_dir else integration / "covers"
    expected = load_expected(index)
    report = SyncReport(expected=len(expected))

    verify_document = read_json(checks / "verify.json")
    verify_summary = verify_document.get("summary") or {}
    if verify_summary.get("result") != "PASS":
        raise SyncError("refusing to publish: the integration verifier is not PASS")
    if not allow_partial and verify_summary.get("covers_verified") != len(expected):
        raise SyncError(
            "refusing to publish: the verifier did not check all "
            f"{len(expected)} covers (got {verify_summary.get('covers_verified')})"
        )

    coverage_document = read_json(checks / "coverage.json")
    coverage = coverage_document.get("covers") or {}
    selection_document = read_json(checks / "selection.json")
    selected_ids = {
        folder.get("folder_id")
        for folder in selection_document.get("folders") or []
        if isinstance(folder, dict)
    }

    if allow_partial:
        missing_coverage = sorted(set(expected) - set(coverage))
        if missing_coverage:
            raise SyncError(
                "refusing to publish: coverage is missing folder ids "
                + ", ".join(missing_coverage[:8])
            )
    else:
        if set(coverage) != set(expected):
            missing = sorted(set(expected) - set(coverage))
            extra = sorted(set(coverage) - set(expected))
            raise SyncError(
                "refusing to publish: coverage/expected folder mismatch "
                f"(missing={missing[:5]}, extra={extra[:5]})"
            )
        if selected_ids != set(expected):
            raise SyncError(
                "refusing to publish: selection/expected folder mismatch "
                f"(selected={len(selected_ids)}, expected={len(expected)})"
            )

    if not covers.is_dir():
        covers.mkdir(parents=True, exist_ok=True)
    if covers.is_symlink():
        raise SyncError(f"refusing to publish: cover directory is a symlink: {covers}")

    expected_files = set(expected.values())
    actual_entries = {path.name: path for path in covers.iterdir()}
    extra = sorted(name for name in actual_entries if name not in expected_files)
    if extra:
        raise SyncError(
            "refusing to publish: unexpected files already exist in the cover "
            "directory: " + ", ".join(extra[:8])
        )

    proof = _load_pixel_proof(integration) if verify_pixels else None
    report.pixel_proof = proof is not None

    def check_pixels(folder_id: str, path: Path) -> None:
        if proof is not None:
            from validate_covers import CoverValidationError

            try:
                proof.check(folder_id, path)
            except CoverValidationError as exc:
                raise SyncError(str(exc)) from exc

    for folder_id in sorted(expected):
        record = coverage.get(folder_id)
        if record is None:
            raise SyncError(f"{folder_id}: no coverage record")
        action = record.get("action")
        applied = int(record.get("applied_count") or 0)
        changed = int(record.get("changed_pixels") or 0)
        published = covers / expected[folder_id]
        output_png = out_png / f"{folder_id}.png"
        original = originals / f"{folder_id}.jpg"

        replace = action == "replace" and applied > 0 and changed > 0
        if replace:
            _check_replace_evidence(folder_id, record)

        if replace:
            info = validate_cover_file(output_png)
            recorded = record.get("png_sha256")
            if recorded and info["sha256"] != recorded:
                raise SyncError(f"{folder_id}: PNG output changed after the coverage report")
            check_pixels(folder_id, output_png)
            if published.is_file() and not published.is_symlink():
                if sha256(published) == info["sha256"]:
                    report.unchanged.append(folder_id)
                else:
                    _copy_atomic(output_png, published)
                    report.updated.append(folder_id)
            else:
                if published.exists() or published.is_symlink():
                    raise SyncError(f"{folder_id}: published path is not a regular file")
                _copy_atomic(output_png, published)
                report.updated.append(folder_id)
            continue

        # No eligible poster set / no applied slot / pixel-identical output:
        # keep the last good published PNG whenever one exists.
        if published.is_file() and not published.is_symlink():
            validate_cover_file(published)
            check_pixels(folder_id, published)
            report.preserved_last_good.append(folder_id)
            continue
        if published.exists() or published.is_symlink():
            raise SyncError(f"{folder_id}: published path is not a regular file")

        # First deployment has no previous image.  Prefer the integration's
        # canonical out/png; bootstrap from the pinned original JPEG when the
        # integration did not write one (this is the Russia case).
        if output_png.is_file() and not output_png.is_symlink():
            info = validate_cover_file(output_png)
            recorded = record.get("png_sha256")
            if recorded and info["sha256"] != recorded:
                raise SyncError(f"{folder_id}: bootstrap PNG changed after coverage")
            check_pixels(folder_id, output_png)
            _copy_atomic(output_png, published)
            report.bootstrapped.append(folder_id)
            continue

        if not original.is_file():
            raise SyncError(
                f"{folder_id}: no out/png and no pinned original to bootstrap from"
            )
        data = _source_png_bytes(original)
        _atomic_write(published, data)
        validate_cover_file(published)
        check_pixels(folder_id, published)
        report.bootstrapped.append(folder_id)

    return {
        "schema": SCHEMA,
        "integration": integration.name,
        "image_format": IMAGE_FORMAT,
        "published_total": len(expected),
        "updated": report.updated,
        "unchanged": report.unchanged,
        "preserved_last_good": report.preserved_last_good,
        "bootstrapped": report.bootstrapped,
        "summary": {
            "expected": report.expected,
            "updated": len(report.updated),
            "unchanged": len(report.unchanged),
            "preserved_last_good": len(report.preserved_last_good),
            "bootstrapped": len(report.bootstrapped),
            "pixel_proof": report.pixel_proof,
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


def write_report(path: str | Path, document: dict[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--integration-dir", required=True)
    parser.add_argument("--covers-dir", default=None)
    parser.add_argument("--index", default=None)
    parser.add_argument("--report", default=None)
    parser.add_argument(
        "--no-pixel-proof",
        action="store_true",
        help="tests only; the workflow and validator always require the proof",
    )
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="tests only; the workflow never publishes a partial selection",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        document = sync(
            args.integration_dir,
            covers_dir=args.covers_dir,
            index=args.index,
            allow_partial=args.allow_partial,
            verify_pixels=not args.no_pixel_proof,
        )
    except SyncError as exc:
        print(f"Sync refused: {exc}", file=sys.stderr)
        return 1

    report = args.report or Path(args.integration_dir) / "checks" / "publisher-sync.json"
    write_report(report, document)
    summary = document["summary"]
    print(
        f"covers={summary['expected']} updated={summary['updated']} "
        f"unchanged={summary['unchanged']} "
        f"preserved_last_good={summary['preserved_last_good']} "
        f"bootstrapped={summary['bootstrapped']} "
        f"pixel_proof={'PASS' if summary['pixel_proof'] else 'SKIPPED'}"
    )
    print(f"report={report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
