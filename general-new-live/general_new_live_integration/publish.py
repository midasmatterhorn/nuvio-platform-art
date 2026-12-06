"""Safe publication bundle builder and secret/profile audit.

A public artifact contains only the 83 finished covers, the public checks and a
publication manifest.  It never contains:

* the TMDB credential or any key file;
* Nuvio profile settings, profile names, IDs, PINs, or the inventory;
* the raw source map, source covers, downloaded posters, OCR cache, or caches;
* absolute local paths.

The builder is offline.  It does not upload anywhere and it never edits a Nuvio
profile.  A GitHub Actions workflow can upload the resulting zip as a workflow
artifact if a maintainer chooses to enable that step.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import __version__, paths
from .compose import read_json, write_json
from .geometry import validate_geometry
from .selection import selector_provenance

SCHEMA = "nuvio-general-new-live-integration/publication-v1"
BUNDLE_PREFIX = "general-new-live-covers"

_SECRET_PATTERNS = (
    re.compile(r"api_key\s*=", re.I),
    re.compile(r"authorization\s*:\s*bearer", re.I),
    re.compile(r"\bbearer\s+[A-Za-z0-9._-]{10,}"),
    re.compile(r"\bTMDB_API_KEY\b", re.I),
    re.compile(r"\btmdb_api_key_[0-9]\b", re.I),
    re.compile(r"\bnuvio_[a-z0-9_]+\b", re.I),
    re.compile(r"\bprofile_(?:id|name|pin)\b", re.I),
    re.compile(r"\b(?:password|passwd|secret)\s*[:=]", re.I),
    re.compile(r"\btoken\s*[:=]", re.I),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\b[0-9a-f]{32}\b"),
    re.compile(r"/Users/[^\s\"']+"),
    re.compile(r"/Volumes/[^\s\"']+"),
    re.compile(r"file://"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)

_TEXT_SUFFIXES = {".json", ".csv", ".md", ".txt", ".yml", ".yaml", ".py", ".toml"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _text_files(root: Path) -> Iterable[Path]:
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in _TEXT_SUFFIXES:
            yield path


def audit_tree(
    root: str | Path,
    *,
    known_secret: str | None = None,
    allow_partial: bool = False,
) -> dict[str, Any]:
    """Scan a staged public artifact for secrets, profile data and local paths."""

    root = Path(root)
    findings: list[dict[str, str]] = []
    warnings: list[str] = []
    files = [path for path in root.rglob("*") if path.is_file()]
    for path in _text_files(root):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern in _SECRET_PATTERNS:
            for match in pattern.finditer(text):
                snippet = text[max(0, match.start() - 20) : match.end() + 20]
                findings.append(
                    {
                        "file": path.relative_to(root).as_posix(),
                        "pattern": pattern.pattern,
                        "snippet": snippet.replace("\n", " ")[:160],
                    }
                )
        if known_secret and known_secret in text:
            findings.append(
                {
                    "file": path.relative_to(root).as_posix(),
                    "pattern": "known credential",
                    "snippet": "<redacted>",
                }
            )

    # Profile configuration is never part of a public cover bundle.
    for path in files:
        name = path.name.lower()
        if name.startswith("nuvio_") or "profiles" in name or "settings" in name:
            findings.append(
                {
                    "file": path.relative_to(root).as_posix(),
                    "pattern": "profile/settings filename",
                    "snippet": path.name,
                }
            )

    if not allow_partial:
        pngs = list((root / "covers" / "png").glob("*.png")) if (root / "covers" / "png").is_dir() else []
        if len(pngs) != 83:
            findings.append(
                {
                    "file": "covers/png",
                    "pattern": "coverage count",
                    "snippet": f"expected 83 PNGs, found {len(pngs)}",
                }
            )

    publication = root / "PUBLICATION.json"
    if publication.is_file():
        document = read_json(publication)
        for key in ("profile_data_included", "secrets_included", "uploads_performed", "profiles_changed"):
            if document.get("safety", {}).get(key) not in (False, "none", 0):
                warnings.append(f"PUBLICATION.json safety.{key} is not a negative value")
    elif not allow_partial:
        findings.append(
            {"file": "PUBLICATION.json", "pattern": "missing manifest", "snippet": ""}
        )

    return {
        "root": root.name,
        "files": len(files),
        "result": "PASS" if not findings else "FAIL",
        "findings": findings,
        "warnings": warnings,
    }


def _public_selection(selection: Mapping[str, Any]) -> dict[str, Any]:
    document = json.loads(json.dumps(selection))
    for folder in document.get("folders") or []:
        for poster in folder.get("posters") or []:
            poster.pop("file", None)
    return document


def _public_coverage(coverage: Mapping[str, Any]) -> dict[str, Any]:
    document = json.loads(json.dumps(coverage))
    for cover in (document.get("covers") or {}).values():
        for slot in (cover.get("slots") or {}).values():
            slot.pop("poster_file", None)
    return document


def _public_readme(publication: Mapping[str, Any]) -> str:
    summary = publication["coverage"]
    geometry = publication["geometry"]
    lines = [
        "# General live covers — publication bundle",
        "",
        "Live newest-first English posters composited into the four proved poster",
        "slots of the 83 Genres / Themes / World Cinema covers. The original",
        "700 × 394 layout, labels, dot, fade and every poster outside the four",
        "slots are preserved.",
        "",
        "## Coverage",
        "",
        f"- Covers: **{summary['covers']}** "
        f"(Genres {summary['collections'].get('Genres', 0)}, "
        f"Themes {summary['collections'].get('Themes', 0)}, "
        f"World Cinema {summary['collections'].get('World Cinema', 0)})",
        f"- Selector replace / keep: **{summary['selector_replace']} / "
        f"{summary['selector_keep_existing']}**",
        f"- Applied poster slots: **{summary['slots_applied']} / {summary['slots_total']}** "
        f"({summary['slot_coverage_of_all_slots'] * 100:.1f}% of all possible slots)",
        f"- Applied / selected posters: **{summary['posters_applied']} / "
        f"{summary['posters_selected_available']}** "
        f"({summary['poster_coverage_of_selected_posters'] * 100:.1f}%)",
        f"- Covers with all four slots refreshed: **{summary['covers_all_four']}**",
        f"- Covers preserving old artwork: **{summary['covers_zero_change']}**",
        "",
        "Layout proof: outside-mask changed pixels **0**, label/dot changed pixels",
        "**0**, left-fade changed pixels **0**, protected-area changed pixels **0**,",
        f"and masked area is **{geometry['mask_union_fraction_of_canvas'] * 100:.2f}%**",
        "of the canvas at most (before per-slot erosion).",
        "",
        "## Files",
        "",
        "- `covers/png/` — canonical lossless 700 × 394 composites.",
        "- `covers/jpg/` — delivery JPEGs. Kept covers are byte-identical to the",
        "  original shipped JPEG; refreshed covers are quality 98 / 4:4:4.",
        "- `checks/coverage.json` / `coverage.csv` — per-cover slot decisions and",
        "  pixel proofs.",
        "- `checks/selection.json` — poster provenance (TMDB URL, hash, dimensions).",
        "- `checks/verify.json` — independent verifier result.",
        "- `PUBLICATION.json` — counts, geometry provenance and safety declaration.",
        "- `SHA256SUMS.txt` — integrity of every file in this bundle.",
        "",
        "## Limits",
        "",
        "- Only four poster slots per cover are in scope; this is a poster refresh,",
        "  not a full cover redesign.",
        "- Slots whose geometry is not proved keep their original poster.",
        "- English is TMDB's `iso_639_1 == \"en\"` tag plus a full decode, not OCR.",
        "- A folder with no complete verified poster set keeps its old artwork.",
        "- JPEG delivery is not byte-exact outside the masks; the PNG is canonical.",
        "",
        "## Safety",
        "",
        "This bundle contains no TMDB credential, no Nuvio profile settings, no",
        "profile identifiers and no absolute local paths. It did not change any",
        "profile, and the build did not upload anything.",
        "",
    ]
    return "\n".join(lines)


def build_bundle(
    *,
    output_dir: str | Path | None = None,
    bundle_date: str | None = None,
    allow_partial: bool = False,
    known_secret: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic public zip from already-verified outputs."""

    dist = Path(output_dir or paths.DIST)
    dist.mkdir(parents=True, exist_ok=True)
    verify_document = read_json(paths.CHECKS / "verify.json")
    verify_summary = verify_document.get("summary") or {}
    if verify_summary.get("result") != "PASS":
        raise RuntimeError("refusing to publish: independent verification is not PASS")
    selection = read_json(paths.CHECKS / "selection.json")
    coverage = read_json(paths.CHECKS / "coverage.json")
    covers = coverage.get("covers") or {}
    if not allow_partial and len(covers) != 83:
        raise RuntimeError(f"refusing to publish: expected 83 covers, found {len(covers)}")

    stamp = bundle_date or selection.get("today") or datetime.now(timezone.utc).date().isoformat()
    name = f"{BUNDLE_PREFIX}-{stamp}"
    staging = Path(tempfile.mkdtemp(prefix="publication-", dir=dist))
    try:
        (staging / "covers" / "png").mkdir(parents=True)
        (staging / "covers" / "jpg").mkdir(parents=True)
        (staging / "checks").mkdir(parents=True)
        for fid in sorted(covers):
            png = paths.OUT / "png" / f"{fid}.png"
            jpg = paths.OUT / "jpg" / f"{fid}.jpg"
            if not png.is_file() or not jpg.is_file():
                raise RuntimeError(f"refusing to publish: missing output for {fid}")
            shutil.copyfile(png, staging / "covers" / "png" / png.name)
            shutil.copyfile(jpg, staging / "covers" / "jpg" / jpg.name)

        write_json(staging / "checks" / "selection.json", _public_selection(selection))
        write_json(staging / "checks" / "coverage.json", _public_coverage(coverage))
        write_json(staging / "checks" / "verify.json", verify_document)
        shutil.copyfile(paths.CHECKS / "coverage.csv", staging / "checks" / "coverage.csv")

        geometry = validate_geometry()
        summary = coverage.get("summary") or {}
        collection_counts = {
            name: (summary.get("by_collection", {}).get(name, {}) or {}).get("covers", 0)
            for name in ("Genres", "Themes", "World Cinema")
        }
        publication = {
            "schema": SCHEMA,
            "package_version": __version__,
            "generated_at": f"{stamp}T00:00:00Z",
            "today": selection.get("today"),
            "shared_english_art": True,
            "profile_specific_artifacts": 0,
            "coverage": {
                "covers": summary.get("covers"),
                "collections": collection_counts,
                "selector_replace": summary.get("selector_replace"),
                "selector_keep_existing": summary.get("selector_keep_existing"),
                "action_replace": summary.get("action_replace"),
                "action_keep_existing": summary.get("action_keep_existing"),
                "slots_total": summary.get("slots_total"),
                "slots_applied": summary.get("slots_applied"),
                "slots_preserved": summary.get("slots_preserved"),
                "slot_coverage_of_all_slots": summary.get("slot_coverage_of_all_slots"),
                "posters_selected_available": summary.get("posters_selected_available"),
                "posters_applied": summary.get("posters_applied"),
                "poster_coverage_of_selected_posters": summary.get(
                    "poster_coverage_of_selected_posters"
                ),
                "covers_all_four": summary.get("covers_all_four"),
                "covers_zero_change": summary.get("covers_zero_change"),
                "slot_status_counts": summary.get("slot_status_counts"),
                "preserved_reasons": summary.get("preserved_reasons"),
                "all_outside_exact": summary.get("all_outside_exact"),
                "all_protected_exact": summary.get("all_protected_exact"),
                "all_label_exact": summary.get("all_label_exact"),
                "all_fade_exact": summary.get("all_fade_exact"),
                "jpeg_outside_max_abs": summary.get("jpeg_outside_max_abs"),
                "min_dhash_distance": summary.get("min_dhash_distance"),
            },
            "geometry": {
                "canvas": geometry["canvas"],
                "rotation_deg": geometry["rotation_deg"],
                "mask_pixels": geometry["mask_pixels"],
                "mask_union_pixels": geometry["mask_union_pixels"],
                "mask_union_fraction_of_canvas": geometry["mask_union_fraction_of_canvas"],
                "masks_disjoint": geometry["masks_disjoint"],
                "protected_rects": geometry["protected_rects"],
            },
            "provenance": {
                "selector": selector_provenance(),
                "geometry": "work/general-cover-masks + work/decade-mask-proof (copied read-only)",
                "source_map_sha256": (selection.get("selector") or {}).get("source_map", {}).get("sha256"),
            },
            "safety": {
                "secrets_included": False,
                "profile_data_included": False,
                "profile_identifiers_included": False,
                "absolute_paths_included": False,
                "uploads_performed": False,
                "profiles_changed": False,
                "source_covers_included": False,
                "downloaded_posters_included": False,
                "source_map_included": False,
            },
        }
        write_json(staging / "PUBLICATION.json", publication)
        (staging / "README.md").write_text(_public_readme(publication), encoding="utf-8")

        audit = audit_tree(staging, known_secret=known_secret, allow_partial=allow_partial)
        audit["root"] = "publication"
        # The audit runs before its own manifest and SHA256SUMS.txt are written;
        # report the final bundle count, not just the pre-manifest count.
        audit["files"] = len([p for p in staging.rglob("*") if p.is_file()]) + 2
        audit["note"] = "files includes PUBLICATION_AUDIT.json and SHA256SUMS.txt"
        write_json(staging / "PUBLICATION_AUDIT.json", audit)
        if audit["result"] != "PASS":
            raise RuntimeError(
                "refusing to publish: public artifact audit failed: "
                + json.dumps(audit["findings"][:5])
            )

        # Checksums cover every payload file except the checksum file itself.
        sum_lines = []
        for path in sorted(staging.rglob("*")):
            if path.is_file() and path.name != "SHA256SUMS.txt":
                from .geometry import sha256_file

                sum_lines.append(f"{sha256_file(path)}  {path.relative_to(staging).as_posix()}")
        (staging / "SHA256SUMS.txt").write_text("\n".join(sum_lines) + "\n", encoding="utf-8")

        archive = dist / f"{name}.zip"
        temporary = archive.with_suffix(".zip.tmp")
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for path in sorted(staging.rglob("*")):
                if path.is_file():
                    relative = path.relative_to(staging).as_posix()
                    info = zipfile.ZipInfo(relative, date_time=(2020, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o644 << 16
                    zf.writestr(info, path.read_bytes())
        temporary.replace(archive)
        from .geometry import sha256_file

        return {
            "schema": SCHEMA,
            "bundle": archive.as_posix(),
            "bundle_name": archive.name,
            "bundle_sha256": sha256_file(archive),
            "bundle_bytes": archive.stat().st_size,
            "audit": audit,
            "publication": publication,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def audit_bundle(
    bundle: str | Path,
    *,
    output_dir: str | Path | None = None,
    known_secret: str | None = None,
) -> dict[str, Any]:
    """Extract a bundle into a temporary directory and audit it."""

    bundle = Path(bundle)
    temporary = Path(tempfile.mkdtemp(prefix="audit-", dir=output_dir or paths.DIST))
    try:
        with zipfile.ZipFile(bundle) as zf:
            zf.extractall(temporary)
        return audit_tree(temporary, known_secret=known_secret)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def known_secret_from_env(variable: str = "TMDB_API_KEY") -> str | None:
    value = os.environ.get(variable, "").strip()
    return value or None
