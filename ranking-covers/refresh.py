#!/usr/bin/env python3
"""Ranking cover refresh integrated with the public artwork repository.

Publishes one shared English set for the two critic-ranking folders:

    new-popular/rotten-tomatoes-v1.jpg
    new-popular/metacritic-v1.jpg

The Rotten Tomatoes source is read on every run from the repository's live
``verified-catalogs/catalog/movie/rt-top-250.json`` (refreshed by the catalog
workflow), never from a vendored snapshot. The Metacritic source is the live
addon catalog; its manifest URL can carry a private key and is read only from
``NUVIO_STREMLIST_MANIFEST_URL`` (GitHub secret in CI).

Both sources often date titles only by year. A current-year year-only entry is
not assumed released: it is resolved through authenticated TMDB metadata
(``TMDB_API_KEY`` only, never printed) to an exact ``Released`` movie date, or
conservatively excluded. Release dates are never inferred from titles.

Commands
--------
prepare            cache the exact posters the shipped covers were built from
reproduce          re-render those inputs and prove the design layer is intact
refresh            replace only the poster tiles with the newest releases in
                   each folder's own source, writing one English set
verify             validate outputs, reports, live-source binding, secret hygiene
check-sources      validate the vendored folder map and the live catalog
sync-source-map    update the vendored folder map from an external export
build-masks        regenerate the Avenir Next title masks (macOS, maintenance)

Nothing here calls a Nuvio API, edits a profile, or publishes an image itself.
Addon URLs are never printed or written to a report or fixture.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

import ranking_covers as rc

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
SOURCE_MAP = Path("sources/source-map.json")
ASSETS = HERE / "assets"
SHIPPED = {
    "rotten-tomatoes": Path("fixtures/reference/baran-rotten-tomatoes.jpg"),
    "metacritic": Path("fixtures/reference/baran-metacritic.jpg"),
}
SHIPPED_NIHAL = {
    "rotten-tomatoes": Path("fixtures/reference/nihal-rotten-tomatoes.jpg"),
    "metacritic": Path("fixtures/reference/nihal-metacritic.jpg"),
}
FIXTURES = HERE / "fixtures"
INPUTS_FILE = FIXTURES / "inputs.json"

PUBLISH_DIR = "new-popular"
OUTPUT_FILES = {
    "rotten-tomatoes": "rotten-tomatoes-v1.jpg",
    "metacritic": "metacritic-v1.jpg",
}
DEFAULT_REPORT_DIR = Path(tempfile.gettempdir()) / "ranking-covers-artifacts" / "reports"
DEFAULT_SCRATCH_DIR = Path(tempfile.gettempdir()) / "ranking-covers-artifacts" / "scratch"

FOLDER_ROTTEN_TOMATOES = "folder-df5ec105-6952-4f81-a110-2c0e771636c3"
FOLDER_METACRITIC = "folder-8ad4d8c4-5bee-4b47-b365-0063f7f40119"
BOUND_FOLDERS = (FOLDER_ROTTEN_TOMATOES, FOLDER_METACRITIC)

MIN_COVER_BYTES = 8_000
MIN_COVER_COLORS = 256

_SECRET_RE = {
    "stremlist_token": re.compile(r"sl_[A-Za-z0-9]{6,}"),
    "api_key_query": re.compile(r"(?i)(?:apikey|api_key|token|secret)="),
    "manifest_path": re.compile(r"/manifest\.json"),
}


def here_path(relative: str | Path) -> Path:
    return HERE / Path(relative)


def _inside(base: Path, candidate: Path) -> bool:
    try:
        Path(candidate).resolve().relative_to(Path(base).resolve())
        return True
    except ValueError:
        return False


def _guarded(base: Path, candidate: Path, label: str) -> Path:
    candidate = Path(candidate)
    if not candidate.is_absolute():
        candidate = Path(base) / candidate
    if not _inside(base, candidate):
        raise rc.RefreshError(f"{label} must stay inside {base}")
    return candidate


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256(path: Path) -> str:
    return _sha256_bytes(Path(path).read_bytes())


def _row_release_date(row: Mapping[str, Any]) -> date | None:
    if row.get("release_precision") != "day":
        return None
    try:
        return date.fromisoformat(str(row.get("release") or "")[:10])
    except ValueError:
        return None


def _row_release_year(row: Mapping[str, Any]) -> int | None:
    value = row.get("release_year")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        temp_path.write_bytes(payload)
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _bindings() -> dict[str, dict[str, Any]]:
    return rc.load_bindings(HERE / "bindings.json")


def _folders(source_map: Path | None = None) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    path = Path(source_map) if source_map is not None else HERE / SOURCE_MAP
    if not path.is_file():
        raise rc.RefreshError("the vendored folder source map is missing")
    folders = rc.load_source_map(path)
    bindings = _bindings()
    missing = [folder_id for folder_id in bindings if folder_id not in folders]
    if missing:
        raise rc.RefreshError("a bound folder is missing from the source map")
    return folders, bindings


def _publish_dir(repo_root: Path) -> Path:
    return Path(repo_root).resolve() / PUBLISH_DIR


def _check_output_dir(repo_root: Path, output_dir: Path) -> Path:
    resolved = Path(output_dir).resolve()
    expected = _publish_dir(repo_root)
    if resolved != expected:
        raise rc.RefreshError(
            f"output directory must be the repository's {PUBLISH_DIR}/ directory"
        )
    return resolved


def _check_report_dir(repo_root: Path, report_dir: Path) -> Path:
    resolved = Path(report_dir).resolve()
    if _inside(_publish_dir(repo_root), resolved):
        raise rc.RefreshError("reports must not be written inside the published directory")
    return resolved


def _repo_catalog_record(binding: Mapping[str, Any], repo_root: Path) -> dict[str, Any]:
    relative = str(binding.get("path") or "")
    path = rc.resolve_repo_catalog_path(Path(repo_root), relative)
    return {
        "kind": "repo_verified_catalog",
        "path": relative,
        "sha256": _sha256(path),
    }


def _download(url: str) -> Image.Image:
    return rc.fetch_poster(url, timeout=25)


def _tmdb_resolver() -> rc.TMDBResolver | None:
    """Build a TMDB resolver from the environment, or return None.

    The key is read only from ``TMDB_API_KEY`` and is never printed, passed on
    a command line, or written to a report. Without it, same-year year-only
    titles are conservatively excluded.
    """
    key = os.environ.get("TMDB_API_KEY")
    if not key or not key.strip():
        return None
    return rc.TMDBResolver(
        key,
        api_base=os.environ.get("TMDB_API_BASE") or None,
    )


def _record_tmdb_stats(report: dict[str, Any], resolver: rc.TMDBResolver | None) -> None:
    """Record aggregate lookup counters only; never the key or a URL."""
    if resolver is None:
        return
    report.setdefault("tmdb_metadata", {})
    report["tmdb_metadata"].update(
        {"available": True, "lookups": resolver.lookups, "errors": resolver.errors}
    )


# --- prepare ----------------------------------------------------------------
def _prepare(args: argparse.Namespace) -> int:
    folders, bindings = _folders()
    originals: dict[str, Any] = {}
    for folder_id, binding in bindings.items():
        cover = str(binding["cover"])
        folder = folders[folder_id]
        print(f"[{cover}] reading original inputs from folder {folder_id}")
        metas, catalog = rc.load_folder_catalog(
            args.repo_root, folder, binding, local_root=args.repo_root
        )
        rows = []
        cover_dir = FIXTURES / "posters" / cover
        cover_dir.mkdir(parents=True, exist_ok=True)
        for position, meta in enumerate(metas[: rc.POSTERS_PER_COVER]):
            url = str(meta.get("poster") or "")
            if not url:
                raise rc.RefreshError(f"{cover}: original input {position} has no poster")
            payload = rc.fetch_poster_payload(url, timeout=25)
            with Image.open(io.BytesIO(payload)) as source:
                extension = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[source.format]
            target = cover_dir / f"{position:02d}{extension}"
            target.write_bytes(payload)
            rows.append(
                {
                    "position": position,
                    "id": str(meta.get("id") or ""),
                    "name": str(meta.get("name") or ""),
                    "release": meta.get("released") or meta.get("releaseInfo"),
                    "poster": url,
                    "file": str(target.relative_to(HERE)),
                    "sha256": _sha256(target),
                }
            )
        if len(rows) != rc.POSTERS_PER_COVER:
            raise rc.RefreshError(f"{cover}: original source has fewer than 12 posters")
        originals[cover] = {
            "folder_id": folder_id,
            "label": binding.get("label"),
            "catalog": catalog,
            "posters": rows,
            "reference": str(SHIPPED[cover]),
        }
    rc.write_json(
        INPUTS_FILE,
        {
            "version": 1,
            "purpose": "poster inputs of the shipped critic ranking covers, captured from the same source URLs; TMDB bytes may be a later CDN encoding",
            "prepared_at": rc.utc_now(),
            "covers": originals,
        },
    )
    print(f"wrote {INPUTS_FILE.relative_to(HERE)}")
    return 0


def _load_fixture_inputs() -> dict[str, Any]:
    if not INPUTS_FILE.is_file():
        raise rc.RefreshError("fixtures are missing; run: python refresh.py prepare")
    return json.loads(INPUTS_FILE.read_text(encoding="utf-8"))


def _fixture_posters(cover: str, entry: Mapping[str, Any]) -> list[Image.Image]:
    images = []
    for row in entry["posters"]:
        path = HERE / str(row["file"])
        if not path.is_file():
            raise rc.RefreshError(f"fixture poster is missing for {cover}")
        with Image.open(path) as image:
            images.append(image.convert("RGB"))
    return images


def _tile_mask() -> Image.Image:
    """Binary mask of every composited tile, for design-vs-poster diff proof."""
    mask = Image.new("L", rc.CANVAS, 0)
    for index in range(rc.TILE_COUNT):
        tile_mask = Image.new("L", rc.TILE_SIZE, 0)
        ImageDraw.Draw(tile_mask).rounded_rectangle(
            (0, 0, rc.TILE_SIZE[0] - 1, rc.TILE_SIZE[1] - 1),
            radius=rc.TILE_RADIUS,
            fill=255,
        )
        rotated = tile_mask.rotate(
            rc.TILE_ROTATION, resample=Image.Resampling.BICUBIC, expand=True
        )
        solid = rotated.point(lambda value: 255 if value > 0 else 0)
        mask.paste(255, rc.tile_paste_position(index, rotated.size), solid)
    return mask


def _diff_metrics(rendered: Image.Image, reference: Image.Image) -> dict[str, Any]:
    if rendered.size != reference.size:
        return {"fatal": f"size {rendered.size} != {reference.size}"}
    diff = ImageChops.difference(rendered.convert("RGB"), reference.convert("RGB"))
    histogram = diff.histogram()
    total = reference.size[0] * reference.size[1]
    mean = sum(index * histogram[index] for index in range(256)) / total
    changed = total - histogram[0]
    over_15 = sum(histogram[index] for index in range(16, 256))
    peak = max(index for index in range(256) if histogram[index])
    bbox = diff.getbbox()

    outside_tiles = 0
    if bbox is not None:
        grown = _tile_mask().filter(ImageFilter.MaxFilter(33))
        outside = ImageChops.multiply(diff.convert("L"), ImageChops.invert(grown))
        outside_tiles = sum(outside.histogram()[1:])

    return {
        "size": list(reference.size),
        "mean_abs": round(mean, 5),
        "changed_pixels": changed,
        "changed_percent": round(100 * changed / total, 4),
        "pixels_over_15": over_15,
        "peak_channel_delta": peak,
        "diff_bbox": list(bbox) if bbox else None,
        "diff_pixels_outside_tiles": outside_tiles,
    }


# --- reproduce --------------------------------------------------------------
GOLDEN = {
    "rotten-tomatoes": Path("fixtures/golden/rotten-tomatoes.jpg"),
    "metacritic": Path("fixtures/golden/metacritic.jpg"),
}
REFERENCE_CONTRACT = Path("fixtures/reference-contract.json")


def _load_reference_contract() -> dict[str, Any]:
    path = here_path(REFERENCE_CONTRACT)
    if not path.is_file():
        raise rc.RefreshError("the reference geometry contract is missing")
    try:
        contract = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise rc.RefreshError("the reference geometry contract is not valid JSON") from None
    if not isinstance(contract, dict):
        raise rc.RefreshError("the reference geometry contract is malformed")
    return contract


def _design_checks(contract: Mapping[str, Any]) -> dict[str, bool]:
    """Assert the portable renderer still encodes the audited reference."""
    tile_width, tile_height = rc.TILE_SIZE
    return {
        "reference_tile_rotation": rc.TILE_ROTATION
        == float(contract["rotation_deg_pil"]),
        "reference_edge_angle": round(-rc.TILE_ROTATION, 3)
        == round(float(contract["rotation_deg_pinned"]), 3),
        "reference_tile_size": [tile_width, tile_height]
        == list(contract["tile_size_at_1400"]),
        "reference_tile_aspect": abs(tile_width / tile_height - 2 / 3) <= 0.01,
        "reference_grid": (rc.COLUMNS, rc.ROWS, rc.TILE_COUNT) == (4, 3, 12),
        "reference_title_baseline": abs(
            rc.TITLE_BASELINE_FRACTION - float(contract["title_baseline_fraction"])
        )
        <= 0.001,
    }


def _reproduce(args: argparse.Namespace) -> int:
    fixture = _load_fixture_inputs()
    contract = _load_reference_contract()
    report_dir = Path(args.report_dir)
    scratch_dir = Path(args.scratch_dir)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "version": 2,
        "checked_at": rc.utc_now(),
        "purpose": "prove the shared design layer matches the committed golden render",
        "text_mode": args.text_mode,
        "reference_contract": dict(contract),
        "design_checks": _design_checks(contract),
        "covers": {},
    }
    failures: list[str] = []

    for name, passed in report["design_checks"].items():
        if not passed:
            failures.append(f"design: {name}")

    for cover in ("rotten-tomatoes", "metacritic"):
        entry = fixture["covers"][cover]
        posters = _fixture_posters(cover, entry)
        rendered = rc.render_cover(
            posters, cover, text_mode=args.text_mode, font_path=args.font
        )
        rendered_path = scratch_dir / f"reproduced-{cover}.jpg"
        rc.save_cover(rendered, rendered_path)
        with Image.open(rendered_path) as stored:
            rendered_stored = stored.convert("RGB")

        golden_path = here_path(GOLDEN[cover])
        if not golden_path.is_file():
            raise rc.RefreshError(f"golden reference is missing for {cover}")
        with Image.open(golden_path) as golden_image:
            golden = golden_image.convert("RGB")
        metrics = _diff_metrics(rendered_stored, golden)

        nihal_path = here_path(SHIPPED_NIHAL[cover])
        nihal_identical = nihal_path.is_file() and _sha256(nihal_path) == _sha256(
            here_path(SHIPPED[cover])
        )

        mask = rc.load_title_mask(cover)
        mask_box = mask.getbbox()
        mask_baseline = (
            round(mask_box[3] / rc.CANVAS[1], 4) if mask_box is not None else None
        )

        diff_path = scratch_dir / f"diff-{cover}.png"
        ImageOps.autocontrast(
            ImageChops.difference(rendered_stored, golden)
        ).save(diff_path)

        checks = {
            "size_exact": metrics.get("size") == list(rc.CANVAS),
            "golden_pixels_identical": metrics.get("changed_pixels") == 0,
            "title_mask_baseline_at_reference": mask_baseline is not None
            and abs(mask_baseline - float(contract["title_baseline_fraction"])) <= 0.001,
            "profiles_share_one_english_file": bool(nihal_identical),
        }

        report["covers"][cover] = {
            "golden": str(GOLDEN[cover]),
            "legacy_shipped_reference": str(SHIPPED[cover]),
            "fixture_inputs": entry.get("posters"),
            "metrics": metrics,
            "title_mask_baseline_fraction": mask_baseline,
            "checks": checks,
            "reproduced": str(rendered_path),
            "diff_image": str(diff_path),
            "result": "pass" if all(checks.values()) else "fail",
        }
        failed = [name for name, passed in checks.items() if not passed]
        if failed:
            failures.append(f"{cover}: {', '.join(failed)}")
        print(f"[{cover}] {report['covers'][cover]['result']} {metrics}")

    report["passed"] = not failures
    report["failures"] = failures
    rc.write_json(report_dir / "reproduction.json", report)
    print(f"wrote {(report_dir / 'reproduction.json')}")
    return 0 if not failures else 1


# --- refresh ----------------------------------------------------------------
def _refresh(args: argparse.Namespace) -> int:
    today = date.fromisoformat(args.today) if args.today else date.today()
    repo_root = Path(args.repo_root).resolve()
    output_dir = _check_output_dir(repo_root, Path(args.output_dir))
    report_dir = _check_report_dir(repo_root, Path(args.report_dir))
    folders, bindings = _folders()
    resolver = _tmdb_resolver()

    report: dict[str, Any] = {
        "version": 2,
        "generated_at": rc.utc_now(),
        "as_of": today.isoformat(),
        "language": "en",
        "text_mode": args.text_mode,
        "profiles": {
            "1": "Baran (English)",
            "2": "Nihal (the same English set; no Turkish variant built)",
        },
        "policy": (
            "Newest genuinely released movies available in each folder's own "
            "source; release dates are never inferred from titles; same-year "
            "year-only entries require an authenticated TMDB release proof or "
            "are excluded; non-movie entries are rejected; 12 unique real "
            "posters; the layout, scrim, dot, typography and geometry are "
            "unchanged."
        ),
        "tmdb_metadata": {"available": resolver is not None},
        "rt_catalog": _repo_catalog_record(bindings[FOLDER_ROTTEN_TOMATOES], repo_root),
        "sources": {},
        "covers": {},
        "results": {},
    }
    failures: list[str] = []
    pending: dict[str, tuple[Image.Image, Path, dict[str, Any]]] = {}

    for folder_id, binding in bindings.items():
        cover = str(binding["cover"])
        folder = folders[folder_id]
        try:
            metas, catalog = rc.load_folder_catalog(
                repo_root, folder, binding, local_root=repo_root
            )
            selection_stats: dict[str, int] = {}
            selected = rc.select_latest_releases(
                metas, today=today, resolver=resolver, stats=selection_stats
            )
            posters = [_download(selection.poster_url) for selection in selected]
            rendered = rc.render_cover(
                posters, cover, text_mode=args.text_mode, font_path=args.font
            )
            record = {
                "folder_id": folder_id,
                "label": binding.get("label"),
                "catalog": {
                    "kind": catalog.get("kind"),
                    "addon_id": binding.get("addon_id"),
                    "catalog_id": catalog.get("catalog_id"),
                    "catalog_name": catalog.get("catalog_name"),
                },
                "selection_stats": selection_stats,
                "posters": [
                    rc.selection_record(selection, position)
                    for position, selection in enumerate(selected)
                ],
                "size": list(rendered.size),
            }
            if str(binding.get("kind")) == "repo_verified_catalog":
                report["sources"][cover] = {
                    "kind": "repo_verified_catalog",
                    "path": str(binding.get("path")),
                    "sha256": report["rt_catalog"]["sha256"],
                    "metas": len(metas),
                }
            else:
                report["sources"][cover] = {
                    "kind": "addon_catalog",
                    "addon_id": binding.get("addon_id"),
                    "catalog_id": catalog.get("catalog_id"),
                    "catalog_name": catalog.get("catalog_name"),
                }
            pending[cover] = (
                rendered,
                output_dir / OUTPUT_FILES[cover],
                record,
            )
            report["results"][cover] = "ready"
        except rc.RefreshError as exc:
            report["results"][cover] = "fail"
            failures.append(f"{cover}: {rc.redact(str(exc))}")
            print(f"[{cover}] failed: {rc.redact(str(exc))}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - never leak URLs or config
            report["results"][cover] = "fail"
            failures.append(f"{cover}: unexpected {type(exc).__name__}")
            print(f"[{cover}] failed: unexpected {type(exc).__name__}", file=sys.stderr)

    if failures:
        # All-or-nothing: leave every existing cover untouched.
        report["failures"] = failures
        report["passed"] = False
        _record_tmdb_stats(report, resolver)
        report_dir.mkdir(parents=True, exist_ok=True)
        rc.write_json(report_dir / "selection.json", report)
        return 1

    for cover, (rendered, destination, record) in pending.items():
        rc.save_cover(rendered, destination)
        record["output"] = str(destination.relative_to(repo_root))
        record["sha256"] = _sha256(destination)
        report["covers"][cover] = record
        report["results"][cover] = "ok"
        print(f"[{cover}] wrote new-popular/{destination.name}")

    report["failures"] = []
    report["passed"] = True
    _record_tmdb_stats(report, resolver)
    report_dir.mkdir(parents=True, exist_ok=True)
    rc.write_json(report_dir / "selection.json", report)
    return 0


# --- verify -----------------------------------------------------------------
def _secret_offenders(roots: list[Path]) -> list[str]:
    offenders: list[str] = []
    for root in roots:
        root = Path(root)
        if not root.exists():
            continue
        files = [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()]
        for path in files:
            if path.suffix.lower() not in {".json", ".md", ".txt", ".yml", ".yaml"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for label, pattern in _SECRET_RE.items():
                if pattern.search(text):
                    offenders.append(f"{path}:{label}")
    return offenders


def _verify(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    report_dir = _check_report_dir(repo_root, Path(args.report_dir))
    selection_path = report_dir / "selection.json"
    checks: dict[str, Any] = {}
    errors: list[str] = []

    def check(name: str, passed: bool, detail: Any = None) -> None:
        checks[name] = {"passed": bool(passed), "detail": detail}
        if not passed:
            errors.append(name)

    if not selection_path.is_file():
        check("selection_report_exists", False, "run refresh first")
        payload: dict[str, Any] = {}
    else:
        payload = json.loads(selection_path.read_text(encoding="utf-8"))
        check("selection_report_exists", True)
        check("refresh_passed", payload.get("passed") is True, payload.get("failures"))
        check("language_is_english", payload.get("language") == "en", payload.get("language"))
        check(
            "two_profiles_share_one_set",
            sorted(str(key) for key in (payload.get("profiles") or {})) == ["1", "2"],
            payload.get("profiles"),
        )

    covers = payload.get("covers") or {}
    sources = payload.get("sources") or {}
    try:
        as_of = date.fromisoformat(str(payload.get("as_of") or "")[:10])
    except ValueError:
        as_of = None
    check("as_of_is_parseable", as_of is not None, payload.get("as_of"))

    # The Rotten Tomatoes set must come from the repository's current live file,
    # not from a snapshot. This is what makes 12-hour publishing safe after the
    # weekly catalog job changes the catalog.
    binding = _bindings().get(FOLDER_ROTTEN_TOMATOES) or {}
    expected_rel = str(binding.get("path") or "")
    try:
        live_path = rc.resolve_repo_catalog_path(repo_root, expected_rel)
        live_sha = _sha256(live_path)
        live_exists = True
    except rc.RefreshError as exc:
        live_exists = False
        live_sha = None
        live_error = str(exc)
    rt_source = sources.get("rotten-tomatoes") or {}
    rt_recorded = payload.get("rt_catalog") or {}
    check("rt_catalog_is_repository_file", live_exists, expected_rel if not live_exists else None)
    if not live_exists:
        check("rt_catalog_matches_live_file", False, live_error)
    else:
        check("rt_catalog_matches_live_file", rt_recorded.get("sha256") == live_sha, {
            "recorded": rt_recorded.get("sha256"),
            "live": live_sha,
        })
        check(
            "rt_source_is_live_catalog",
            rt_source.get("kind") == "repo_verified_catalog"
            and rt_source.get("path") == expected_rel
            and rt_source.get("sha256") == live_sha,
            rt_source,
        )
        try:
            live_metas = json.loads(live_path.read_text(encoding="utf-8")).get("metas") or []
        except (ValueError, AttributeError):
            live_metas = []
        rt_posters = (covers.get("rotten-tomatoes") or {}).get("posters") or []
        membership_errors: list[str] = []
        for row in rt_posters:
            index = row.get("source_index")
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(live_metas):
                membership_errors.append(f"{row.get('id')}: source_index out of range")
                continue
            if str(live_metas[index].get("id")) != str(row.get("id")):
                membership_errors.append(f"{row.get('id')}: does not match live catalog index")
        check(
            "rt_selection_matches_live_membership",
            not membership_errors,
            membership_errors,
        )

    mc_binding = _bindings().get(FOLDER_METACRITIC) or {}
    mc_source = sources.get("metacritic") or {}
    check(
        "metacritic_source_is_live_addon",
        mc_source.get("kind") == "addon_catalog"
        and mc_source.get("addon_id") == mc_binding.get("addon_id")
        and mc_source.get("catalog_id") == mc_binding.get("catalog_id"),
        mc_source,
    )

    for cover in rc.TITLES:
        record = covers.get(cover) or {}
        expected_output = str(Path(PUBLISH_DIR) / OUTPUT_FILES[cover])
        output = repo_root / expected_output
        check(
            f"{cover}_output_recorded",
            record.get("output") == expected_output,
            record.get("output"),
        )
        check(f"{cover}_output_present", output.is_file(), expected_output)
        if not output.is_file():
            continue
        check(f"{cover}_not_symlink", not output.is_symlink(), expected_output)
        check(f"{cover}_sha256_matches", _sha256(output) == record.get("sha256"), record.get("sha256"))
        check(f"{cover}_min_bytes", output.stat().st_size >= MIN_COVER_BYTES, output.stat().st_size)
        try:
            with Image.open(output) as image:
                image.load()
                check(f"{cover}_jpeg", image.format == "JPEG", image.format)
                check(f"{cover}_canvas", image.size == rc.CANVAS, list(image.size))
                colors = image.convert("RGB").getcolors(maxcolors=rc.CANVAS[0] * rc.CANVAS[1])
                check(
                    f"{cover}_detail",
                    bool(colors) and len(colors) >= MIN_COVER_COLORS,
                    len(colors) if colors else 0,
                )
        except Exception:
            check(f"{cover}_jpeg", False, "not a readable image")
        posters = record.get("posters") or []
        check(f"{cover}_twelve_posters", len(posters) == rc.POSTERS_PER_COVER, len(posters))
        ids = [row.get("id") for row in posters]
        check(f"{cover}_unique_ids", len(set(ids)) == len(ids), ids)
        check(
            f"{cover}_positions",
            [row.get("position") for row in posters] == list(range(rc.POSTERS_PER_COVER)),
        )
        check(
            f"{cover}_verified_releases",
            bool(posters) and all(row.get("verified_release") is True for row in posters),
            [row.get("id") for row in posters if row.get("verified_release") is not True],
        )
        check(
            f"{cover}_movie_types",
            all(str(row.get("type") or "movie").strip().lower() == "movie" for row in posters),
            [row.get("type") for row in posters],
        )
        releases = [str(row.get("release") or "") for row in posters]
        check(f"{cover}_newest_first", releases == sorted(releases, reverse=True), releases)
        if as_of is not None:
            unverified_same_year = [
                row.get("id")
                for row in posters
                if _row_release_year(row) is not None
                and _row_release_date(row) is None
                and _row_release_year(row) >= as_of.year
            ]
            check(
                f"{cover}_no_unverified_same_year",
                not unverified_same_year,
                unverified_same_year,
            )
            future = [
                row.get("id")
                for row in posters
                if _row_release_date(row) is not None and _row_release_date(row) > as_of
            ]
            check(f"{cover}_no_future_releases", not future, future)

    published = sorted(path.name for path in _publish_dir(repo_root).glob("*-v1.jpg"))
    check(
        "exactly_two_shared_covers",
        published == sorted(OUTPUT_FILES.values()),
        published,
    )

    reproduction_path = report_dir / "reproduction.json"
    if reproduction_path.is_file():
        reproduction = json.loads(reproduction_path.read_text(encoding="utf-8"))
        check("reproduction_passed", reproduction.get("passed") is True, reproduction.get("failures"))
    else:
        check("reproduction_passed", False, "run reproduce first")

    scan_roots = [report_dir, HERE / "sources", HERE / "assets", HERE / "fixtures"]
    workflow = repo_root / ".github" / "workflows" / "ranking-covers.yml"
    if workflow.is_file():
        scan_roots.append(workflow)
    offenders = _secret_offenders(scan_roots)
    checks["secret_scan"] = {"passed": not offenders, "detail": offenders}
    if offenders:
        errors.append("secret_scan")

    report = {
        "version": 2,
        "checked_at": rc.utc_now(),
        "passed": not errors,
        "checks": checks,
        "errors": errors,
    }
    report_dir.mkdir(parents=True, exist_ok=True)
    rc.write_json(report_dir / "verification.json", report)
    print(f"verification {'passed' if report['passed'] else 'failed'}: {report_dir / 'verification.json'}")
    return 0 if report["passed"] else 1


# --- maintenance ------------------------------------------------------------
def _build_masks(args: argparse.Namespace) -> int:
    assets_dir = _guarded(HERE, Path(args.assets_dir), "assets directory")
    assets_dir.mkdir(parents=True, exist_ok=True)
    font_path = Path(args.font or rc.TITLE_FONT_PATH)
    if not font_path.is_file():
        raise rc.RefreshError(
            "the Avenir Next title font is missing; run build-masks on macOS or "
            "point --font at a licensed copy"
        )
    records: dict[str, Any] = {}
    for cover in rc.TITLES:
        mask = rc.render_title_mask(cover, font_path=font_path)
        destination = assets_dir / f"title-{cover}.png"
        fd, temp_name = tempfile.mkstemp(
            prefix=destination.name + ".", suffix=".tmp", dir=str(assets_dir)
        )
        os.close(fd)
        try:
            mask.save(temp_name, format="PNG", optimize=True)
            os.replace(temp_name, destination)
        finally:
            if Path(temp_name).exists():
                Path(temp_name).unlink()
        records[cover] = {
            "file": str(destination.relative_to(HERE)),
            "sha256": _sha256(destination),
            "size": list(mask.size),
            "mode": mask.mode,
        }
        print(f"[{cover}] wrote {destination.relative_to(HERE)}")
    rc.write_json(
        assets_dir / "title-masks.json",
        {
            "version": rc.TITLE_MASK_VERSION,
            "generated_at": rc.utc_now(),
            "font_path": str(font_path),
            "font_size": rc.TITLE_FONT_SIZE,
            "font_index": rc.TITLE_FONT_INDEX,
            "spacing": rc.TITLE_SPACING,
            "pillow": getattr(Image, "__version__", "unknown"),
            "masks": records,
            "note": "Exact glyph coverage from Avenir Next Heavy. Proven pixel-identical to direct font drawing by tests.",
        },
    )
    print(f"wrote {(assets_dir / 'title-masks.json')}")
    return 0


def _sync_source_map(args: argparse.Namespace) -> int:
    external_path = Path(args.external_source_map)
    if not external_path.is_file():
        raise rc.RefreshError("external source map is missing")
    external = json.loads(external_path.read_text(encoding="utf-8"))
    if not isinstance(external, list):
        raise rc.RefreshError("external source map is not a list")
    by_id = {str(entry.get("folder_id")): entry for entry in external}
    missing = [folder_id for folder_id in BOUND_FOLDERS if folder_id not in by_id]
    if missing:
        raise rc.RefreshError("the external source map no longer contains a bound folder")
    selected = [by_id[folder_id] for folder_id in BOUND_FOLDERS]
    payload = json.dumps(selected, indent=2, ensure_ascii=False) + "\n"
    for label, pattern in _SECRET_RE.items():
        if pattern.search(payload):
            raise rc.RefreshError(f"external source map contains a private value ({label})")
    _write_bytes_atomic(HERE / SOURCE_MAP, payload.encode("utf-8"))
    print(f"wrote {SOURCE_MAP}")
    return 0


def _check_sources(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    report_dir = _check_report_dir(repo_root, Path(args.report_dir))
    today = date.today()
    vendored_map = json.loads((HERE / SOURCE_MAP).read_text(encoding="utf-8"))
    vendored_by_id = {str(entry.get("folder_id")): entry for entry in vendored_map}

    checks: dict[str, Any] = {}
    errors: list[str] = []

    def check(name: str, passed: bool, detail: Any = None) -> None:
        checks[name] = {"passed": bool(passed), "detail": detail}
        if not passed:
            errors.append(name)

    for folder_id in BOUND_FOLDERS:
        check(f"{folder_id}_vendored", folder_id in vendored_by_id)
    bindings = _bindings()
    check(
        "vendored_bindings_match",
        all(binding_id in vendored_by_id for binding_id in bindings),
    )
    for folder_id, binding in bindings.items():
        if folder_id in vendored_by_id:
            try:
                rc.validate_binding(vendored_by_id[folder_id], binding)
                check(f"{folder_id}_binding_valid", True)
            except rc.RefreshError as exc:
                check(f"{folder_id}_binding_valid", False, str(exc))

    if args.external_source_map:
        external_path = Path(args.external_source_map)
        if not external_path.is_file():
            check("external_source_map_read", False, str(external_path))
        else:
            external = json.loads(external_path.read_text(encoding="utf-8"))
            external_by_id = {str(entry.get("folder_id")): entry for entry in external}
            for folder_id in BOUND_FOLDERS:
                check(
                    f"{folder_id}_matches_current_source_map",
                    external_by_id.get(folder_id) == vendored_by_id.get(folder_id),
                )

    binding = bindings.get(FOLDER_ROTTEN_TOMATOES) or {}
    resolver = _tmdb_resolver()
    try:
        rt_path = rc.resolve_repo_catalog_path(repo_root, str(binding.get("path") or ""))
        payload = json.loads(rt_path.read_text(encoding="utf-8"))
        metas = payload.get("metas") if isinstance(payload, Mapping) else None
        check("live_rt_catalog_read", isinstance(metas, list), str(binding.get("path")))
        if isinstance(metas, list):
            check("live_rt_catalog_size", len(metas) >= 100, len(metas))
            check(
                "live_rt_catalog_posters",
                all(str(row.get("poster") or "") for row in metas),
            )
            check(
                "live_rt_catalog_types",
                all(
                    not str(row.get("type") or "").strip()
                    or str(row.get("type")).strip().lower() == "movie"
                    for row in metas
                    if isinstance(row, Mapping)
                ),
            )
            try:
                selection_stats: dict[str, int] = {}
                selected = rc.select_latest_releases(
                    metas,
                    today=today,
                    resolver=resolver,
                    stats=selection_stats,
                )
                check("live_rt_catalog_has_twelve", len(selected) == rc.POSTERS_PER_COVER, len(selected))
                check(
                    "live_rt_catalog_verified_releases",
                    all(
                        item.precision == "day" or item.release_year < today.year
                        for item in selected
                    ),
                    [
                        {"id": item.identifier, "release": item.release_year, "precision": item.precision}
                        for item in selected
                    ],
                )
                checks["live_rt_selection_policy"] = {
                    "passed": True,
                    "detail": dict(selection_stats),
                }
            except rc.RefreshError as exc:
                check("live_rt_catalog_has_twelve", False, rc.redact(str(exc)))
        checks["live_rt_catalog"] = {
            "passed": True,
            "detail": {
                "path": str(binding.get("path")),
                "sha256": _sha256(rt_path),
                "tmdb_available": resolver is not None,
                "tmdb_lookups": resolver.lookups if resolver is not None else 0,
                "tmdb_errors": resolver.errors if resolver is not None else 0,
            },
        }
    except rc.RefreshError as exc:
        check("live_rt_catalog_read", False, str(exc))

    report = {
        "version": 2,
        "checked_at": rc.utc_now(),
        "passed": not errors,
        "checks": checks,
        "errors": errors,
    }
    report_dir.mkdir(parents=True, exist_ok=True)
    rc.write_json(report_dir / "source-check.json", report)
    print(f"source check {'passed' if report['passed'] else 'failed'}")
    return 0 if report["passed"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="public repository checkout (default: the parent of this package)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("prepare", help="cache the shipped covers' exact poster inputs")

    reproduce = sub.add_parser("reproduce", help="verify the design layer against the shipped covers")
    reproduce.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))
    reproduce.add_argument("--scratch-dir", default=str(DEFAULT_SCRATCH_DIR))
    reproduce.add_argument("--text-mode", choices=("auto", "mask", "font"), default="auto")
    reproduce.add_argument("--font", default=None, help="licensed Avenir Next file for --text-mode font")

    refresh = sub.add_parser("refresh", help="render the live English cover set")
    refresh.add_argument("--today", default=None, help="override the release cut-off (YYYY-MM-DD)")
    refresh.add_argument("--output-dir", default=None)
    refresh.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))
    refresh.add_argument("--text-mode", choices=("auto", "mask", "font"), default="auto")
    refresh.add_argument("--font", default=None, help="licensed Avenir Next file for --text-mode font")

    verify = sub.add_parser("verify", help="validate outputs, reports, live source and secret hygiene")
    verify.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))

    masks = sub.add_parser("build-masks", help="regenerate title masks (needs Avenir Next)")
    masks.add_argument("--font", default=None)
    masks.add_argument("--assets-dir", default=str(ASSETS))

    sync = sub.add_parser("sync-source-map", help="refresh the vendored folder definitions")
    sync.add_argument("--external-source-map", type=Path, required=True)

    check = sub.add_parser("check-sources", help="validate the vendored map and the live catalog")
    check.add_argument("--external-source-map", type=Path, default=None)
    check.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))

    args = parser.parse_args(argv)

    try:
        if args.command == "prepare":
            return _prepare(args)
        if args.command == "reproduce":
            return _reproduce(args)
        if args.command == "refresh":
            args.repo_root = Path(args.repo_root).resolve()
            if args.output_dir is None:
                args.output_dir = str(_publish_dir(args.repo_root))
            return _refresh(args)
        if args.command == "verify":
            return _verify(args)
        if args.command == "build-masks":
            return _build_masks(args)
        if args.command == "sync-source-map":
            return _sync_source_map(args)
        if args.command == "check-sources":
            return _check_sources(args)
    except rc.RefreshError as exc:
        print(f"error: {rc.redact(str(exc))}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
