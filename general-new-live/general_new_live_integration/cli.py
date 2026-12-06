"""Command-line entry points for the standalone integration package."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

from . import __version__, paths
from .compose import BuildOptions, build, read_json, write_json
from .geometry import sha256_file, validate_geometry
from .publish import audit_bundle, audit_tree, build_bundle, known_secret_from_env
from .selection import (
    IntegrationSelectionError,
    build_integration_selection,
    load_catalog,
    make_client,
    run_live_selection,
    sanitize_selector_manifest,
    selector_provenance,
    write_json as write_json_atomic,
)
from .verify import verify


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD") from exc


def _folders(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [item.strip() for item in value.split(",") if item.strip()]


def _download(url: str, destination: Path) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "general-new-live-integration/1.0 (+safe cover refresh)"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read()
    if not payload:
        raise RuntimeError("empty response")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_bytes(payload)
    temporary.replace(destination)
    return payload


def prepare_assets(force: bool = False) -> dict[str, Any]:
    """Ensure the 83 pinned source covers, masks, geometry and source map exist."""

    import hashlib

    paths.ensure_directories()
    records = read_json(paths.COVERS_CONFIG)
    downloaded = 0
    present = 0
    errors: list[str] = []
    for record in records:
        destination = paths.COVERS / f"{record['folder_id']}.jpg"
        if destination.is_file() and not force:
            digest = hashlib.sha256(destination.read_bytes()).hexdigest()
            if digest == record["cover_sha256"]:
                present += 1
                continue
        try:
            _download(record["cover_url"], destination)
            digest = hashlib.sha256(destination.read_bytes()).hexdigest()
            if digest != record["cover_sha256"]:
                errors.append(f"{record['folder_id']}: downloaded cover hash mismatch")
                continue
            downloaded += 1
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            errors.append(f"{record['folder_id']}: {exc}")
    geometry = validate_geometry()
    provenance = selector_provenance()
    summary = {
        "schema": "nuvio-general-new-live-integration/assets-v1",
        "covers_present": present,
        "covers_downloaded": downloaded,
        "covers_total": len(records),
        "geometry": geometry["result"],
        "selector_vendor": provenance["result"],
        "errors": errors,
        "result": "PASS" if not errors and geometry["result"] == "PASS" else "FAIL",
    }
    write_json(paths.CHECKS / "assets.json", summary)
    return summary


def command_prepare(args: argparse.Namespace) -> int:
    summary = prepare_assets(force=args.force)
    print(json.dumps(summary, indent=2))
    return 0 if summary["result"] == "PASS" else 1


def command_plan(args: argparse.Namespace) -> int:
    from .vendor.new_cover_source_selectors import SelectionOptions, build_plan

    catalog = load_catalog()
    options = SelectionOptions(
        today=args.today,
        tiles_per_folder=args.tiles,
        max_pages=args.max_pages,
        max_image_checks=args.max_image_checks,
    )
    options.validate()
    plan = build_plan(catalog, options)
    plan["selector_provenance"] = selector_provenance()
    plan["geometry"] = validate_geometry()
    write_json(paths.CHECKS / "plan.json", plan)
    print(
        f"folders={plan['summary']['folders']} sources={plan['summary']['sources']} "
        f"source_map_sha256={plan['source_map']['sha256']}"
    )
    print(f"plan={paths.CHECKS / 'plan.json'}")
    return 0


def command_select(args: argparse.Namespace) -> int:
    manifest, client, catalog = run_live_selection(
        today=args.today,
        tiles=args.tiles,
        max_pages=args.max_pages,
        max_image_checks=args.max_image_checks,
        verify_images=not args.no_verify_images,
        folder_ids=_folders(args.folders),
        key_file=args.key_file,
        key_property=args.key_property,
        env_var=args.env_var,
        generated_at=args.generated_at,
    )
    raw_path = paths.PROJECT_ROOT / "work" / "selector-manifest.json"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(manifest, raw_path)
    public_raw = sanitize_selector_manifest(manifest)
    write_json_atomic(public_raw, paths.CHECKS / "selector-raw.json")

    try:
        integration = build_integration_selection(
            manifest,
            client,
            poster_root=paths.POSTERS,
            reuse_existing=args.reuse_posters,
        )
    except IntegrationSelectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    integration["selector"] = {
        **integration.get("selector", {}),
        "provenance": selector_provenance(),
        "source_map_sha256": catalog.sha256,
        "collection_counts": catalog.collection_counts(),
        "request_stats": client.stats.to_dict(),
    }
    integration["delivery"] = {
        "shared_english_art": True,
        "profiles": "same 83 English covers for both profiles",
        "profile_specific_artifacts": 0,
        "uploads_performed": False,
        "profiles_changed": False,
    }
    write_json(paths.CHECKS / "selection.json", integration)
    summary = integration["summary"]
    print(
        f"folders={summary['folders']} replace={summary['replace']} "
        f"keep_existing={summary['keep_existing']} posters={summary['posters']} "
        f"downgraded={summary['downgraded_after_download']}"
    )
    print(
        "request_stats="
        + json.dumps(integration.get("selector", {}).get("request_stats") or {}, sort_keys=True)
    )
    print(f"selection={paths.CHECKS / 'selection.json'}")
    return 0


def command_build(args: argparse.Namespace) -> int:
    options = BuildOptions(
        strict_geometry=args.strict_geometry,
        jpeg_quality=args.jpeg_quality,
        only_folders=frozenset(_folders(args.folders) or []),
    )
    document = build(
        paths.CHECKS / "selection.json",
        output_root=paths.OUT,
        checks_root=paths.CHECKS,
        options=options,
    )
    summary = document["summary"]
    print(
        f"covers={summary['covers']} applied_slots={summary['slots_applied']}/"
        f"{summary['slots_total']} all_outside_exact={summary['all_outside_exact']} "
        f"all_label_exact={summary['all_label_exact']}"
    )
    return 0


def command_verify(args: argparse.Namespace) -> int:
    result = verify(
        paths.CHECKS / "selection.json",
        paths.CHECKS / "coverage.json",
        output_root=paths.OUT,
        checks_root=paths.CHECKS,
    )
    return 0 if result["summary"]["result"] == "PASS" else 1


def command_publish(args: argparse.Namespace) -> int:
    secret = known_secret_from_env(args.env_var)
    if not secret and args.key_file:
        client = make_client(
            key_file=args.key_file,
            key_property=args.key_property,
            env_var=args.env_var,
        )
        secret = client.credentials.secret
    result = build_bundle(
        output_dir=paths.DIST,
        bundle_date=args.bundle_date,
        allow_partial=args.allow_partial,
        known_secret=secret,
    )
    print(json.dumps({k: v for k, v in result.items() if k != "publication"}, indent=2))
    return 0


def command_audit(args: argparse.Namespace) -> int:
    if args.bundle:
        result = audit_bundle(args.bundle, known_secret=known_secret_from_env(args.env_var))
    else:
        root = Path(args.tree) if args.tree else paths.CHECKS
        result = audit_tree(
            root,
            known_secret=known_secret_from_env(args.env_var),
            allow_partial=True,
        )
    print(json.dumps(result, indent=2))
    return 0 if result["result"] == "PASS" else 1


def command_geometry(args: argparse.Namespace) -> int:
    result = validate_geometry()
    write_json(paths.CHECKS / "geometry.json", result)
    print(json.dumps(result, indent=2))
    return 0 if result["result"] == "PASS" else 1


def command_refresh(args: argparse.Namespace) -> int:
    select_args = argparse.Namespace(
        today=args.today,
        tiles=args.tiles,
        max_pages=args.max_pages,
        max_image_checks=args.max_image_checks,
        no_verify_images=args.no_verify_images,
        folders=args.folders,
        key_file=args.key_file,
        key_property=args.key_property,
        env_var=args.env_var,
        generated_at=args.generated_at,
        reuse_posters=args.reuse_posters,
    )
    code = command_select(select_args)
    if code:
        return code
    build_args = argparse.Namespace(
        strict_geometry=args.strict_geometry,
        jpeg_quality=98,
        folders=args.folders,
    )
    code = command_build(build_args)
    if code:
        return code
    code = command_verify(argparse.Namespace())
    if code:
        return code
    if args.no_publish:
        print("publication skipped (--no-publish)")
        return 0
    publish_args = argparse.Namespace(
        bundle_date=args.today.isoformat(),
        allow_partial=bool(args.folders),
        key_file=args.key_file,
        key_property=args.key_property,
        env_var=args.env_var,
    )
    code = command_publish(publish_args)
    if code:
        return code
    return 0


def command_summary(args: argparse.Namespace) -> int:
    coverage = read_json(paths.CHECKS / "coverage.json")
    verification = read_json(paths.CHECKS / "verify.json")
    selection = read_json(paths.CHECKS / "selection.json")
    geometry = validate_geometry()
    vendor = read_json(paths.VENDOR_MANIFEST)
    assets = read_json(paths.CHECKS / "assets.json") if (paths.CHECKS / "assets.json").exists() else None
    smoke_path = paths.EVIDENCE / "live-smoke" / "summary.json"
    smoke = read_json(smoke_path) if smoke_path.exists() else None
    bundles = sorted(paths.DIST.glob("general-new-live-covers-*.zip"))
    bundle = None
    if bundles:
        latest = bundles[-1]
        bundle = {
            "file": latest.name,
            "bytes": latest.stat().st_size,
            "sha256": sha256_file(latest),
        }
    summary = coverage.get("summary") or {}
    covers = coverage.get("covers") or {}
    preserved = [
        {
            "folder_id": fid,
            "label": rec["folder"],
            "collection": rec["collection"],
            "slot": slot,
            "status": rec["slots"][slot]["status"],
            "reason": rec["slots"][slot].get("skip_reason"),
        }
        for fid, rec in covers.items()
        for slot in rec.get("preserved_slots") or []
    ]
    report = {
        "schema": "nuvio-general-new-live-integration/run-summary-v1",
        "package_version": __version__,
        "today": selection.get("today"),
        "generated_at": selection.get("generated_at"),
        "provenance": {
            "source_map_sha256": (selection.get("selector") or {}).get("source_map", {}).get("sha256"),
            "selector_vendor": vendor,
            "selector_provenance": selector_provenance(),
            "geometry": geometry,
        },
        "assets": assets,
        "selection": {
            "selector_summary": (selection.get("selector") or {}).get("summary"),
            "integration_summary": selection.get("summary"),
            "request_stats": (selection.get("selector") or {}).get("request_stats"),
            "delivery": selection.get("delivery"),
        },
        "coverage": {
            "summary": summary,
            "preserved_slots": preserved,
        },
        "verification": verification.get("summary"),
        "live_smoke": smoke,
        "bundle": bundle,
        "safety": {
            "secrets_included": False,
            "profile_data_included": False,
            "profile_identifiers_included": False,
            "uploads_performed": False,
            "profiles_changed": False,
        },
    }
    write_json(paths.CHECKS / "run-summary.json", report)
    print(json.dumps(report, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="general-new-live-integration",
        description=(
            "Live newest-first English posters for the 83 Genres/Themes/World Cinema "
            "covers, composited only through the proved poster-slot masks."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    prepare = sub.add_parser("prepare", help="ensure pinned covers, masks and geometry")
    prepare.add_argument("--force", action="store_true")
    prepare.set_defaults(func=command_prepare)

    plan = sub.add_parser("plan", help="offline extraction of all 83 real source filters")
    plan.add_argument("--today", type=_parse_date, default=date.today())
    plan.add_argument("--tiles", type=int, default=4)
    plan.add_argument("--max-pages", type=int, default=3)
    plan.add_argument("--max-image-checks", type=int, default=24)
    plan.set_defaults(func=command_plan)

    geom = sub.add_parser("geometry", help="validate the proved masks and slot geometry")
    geom.set_defaults(func=command_geometry)

    select = sub.add_parser("select", help="run the live newest-first selector")
    select.add_argument("--today", type=_parse_date, default=date.today())
    select.add_argument("--tiles", type=int, default=4)
    select.add_argument("--max-pages", type=int, default=3)
    select.add_argument("--max-image-checks", type=int, default=24)
    select.add_argument("--folders", default=None, help="comma-separated folder ids")
    select.add_argument("--key-file", default=None)
    select.add_argument("--key-property", default=None)
    select.add_argument("--env-var", default="TMDB_API_KEY")
    select.add_argument("--generated-at", default=None)
    select.add_argument("--no-verify-images", action="store_true")
    select.add_argument(
        "--reuse-posters",
        action="store_true",
        help="offline only: reuse a cached poster file if it still decodes",
    )
    select.set_defaults(func=command_select)

    compose = sub.add_parser("build", help="composite selected posters through the masks")
    compose.add_argument("--folders", default=None)
    compose.add_argument("--strict-geometry", action="store_true")
    compose.add_argument("--jpeg-quality", type=int, default=98)
    compose.set_defaults(func=command_build)

    check = sub.add_parser("verify", help="independently verify layout and provenance")
    check.set_defaults(func=command_verify)

    publish = sub.add_parser("publish", help="build the safe public zip (offline)")
    publish.add_argument("--bundle-date", default=None)
    publish.add_argument("--allow-partial", action="store_true")
    publish.add_argument("--key-file", default=None)
    publish.add_argument("--key-property", default=None)
    publish.add_argument("--env-var", default="TMDB_API_KEY")
    publish.set_defaults(func=command_publish)

    audit = sub.add_parser("audit", help="audit a bundle or tree for secrets/profile data")
    audit.add_argument("--bundle", default=None)
    audit.add_argument("--tree", default=None)
    audit.add_argument("--env-var", default="TMDB_API_KEY")
    audit.set_defaults(func=command_audit)

    summary = sub.add_parser("summary", help="write the exact coverage/verification report")
    summary.set_defaults(func=command_summary)

    refresh = sub.add_parser("refresh", help="select + build + verify + publish in one run")
    refresh.add_argument("--today", type=_parse_date, default=date.today())
    refresh.add_argument("--tiles", type=int, default=4)
    refresh.add_argument("--max-pages", type=int, default=3)
    refresh.add_argument("--max-image-checks", type=int, default=24)
    refresh.add_argument("--folders", default=None)
    refresh.add_argument("--key-file", default=None)
    refresh.add_argument("--key-property", default=None)
    refresh.add_argument("--env-var", default="TMDB_API_KEY")
    refresh.add_argument("--generated-at", default=None)
    refresh.add_argument("--no-verify-images", action="store_true")
    refresh.add_argument(
        "--reuse-posters",
        action="store_true",
        help="offline only: reuse cached poster files",
    )
    refresh.add_argument("--strict-geometry", action="store_true")
    refresh.add_argument("--no-publish", action="store_true")
    refresh.set_defaults(func=command_refresh)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - the CLI reports a clean message
        # Never echo a credential.  The selector's errors are already redacted;
        # this generic handler keeps unexpected failures readable.
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
