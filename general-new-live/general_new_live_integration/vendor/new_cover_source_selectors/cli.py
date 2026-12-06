"""CLI for the new-cover source selector.

Examples
--------
    python3 run.py plan
    python3 run.py select --folders folder-g6,folder-g14 --tiles 4 \
        --key-file "$HOME/Library/Application Support/Nuvio/nuvio_tmdb_settings.properties" \
        --key-property tmdb_api_key_1
    python3 run.py verify --manifest out/selection.json
    python3 run.py export-integration --manifest out/selection.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from .credentials import TmdbCredentials, resolve_credentials
from .errors import SelectorError
from .integration import integration_document
from .selector import (
    SelectionOptions,
    build_plan,
    select_folders,
    verify_manifest,
    write_json_atomic,
)
from .source_map import load_source_catalog
from .tmdb import TmdbClient

ROOT = Path(__file__).resolve().parents[1]


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD") from exc


def _safe_output(path: str | Path) -> Path:
    resolved = Path(path).expanduser().resolve()
    root = ROOT.resolve()
    if resolved != root and root not in resolved.parents:
        raise SelectorError(f"refusing to write outside {root}")
    return resolved


def _options(args: argparse.Namespace) -> SelectionOptions:
    return SelectionOptions(
        today=args.today,
        tiles_per_folder=args.tiles,
        max_pages=args.max_pages,
        max_image_checks=args.max_image_checks,
        verify_images=not args.no_verify_images,
        download_dir=_safe_output(args.download_posters) if args.download_posters else None,
        generated_at=args.generated_at,
    )


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source-map", default=str(ROOT.parents[1] / "outputs" / "nuvio-live-cover-source-map.json"))
    parser.add_argument("--today", type=_parse_date, default=date.today())
    parser.add_argument(
        "--allow-partial-map",
        action="store_true",
        help="test/fixture only: accept fewer than 83 target folders",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="new-cover-source-selector")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="offline extraction of all 83 folder requests")
    _add_common(plan)
    plan.add_argument("--output", default=str(ROOT / "evidence" / "source-plan.json"))
    plan.add_argument("--tiles", type=int, default=4)
    plan.add_argument("--max-pages", type=int, default=3)
    plan.add_argument("--max-image-checks", type=int, default=24)
    plan.add_argument("--generated-at", default=None)
    plan.add_argument("--no-verify-images", action="store_true")
    plan.add_argument("--download-posters", default=None)
    plan.add_argument("--quiet", action="store_true")

    select = sub.add_parser("select", help="live newest-first selection")
    _add_common(select)
    select.add_argument("--output", default=str(ROOT / "out" / "selection.json"))
    select.add_argument("--folders", default=None, help="comma-separated folder ids")
    select.add_argument("--tiles", type=int, default=4)
    select.add_argument("--max-pages", type=int, default=3)
    select.add_argument("--max-image-checks", type=int, default=24)
    select.add_argument("--key-file", default=None)
    select.add_argument("--key-property", default=None)
    select.add_argument("--env-var", default="TMDB_API_KEY")
    select.add_argument("--download-posters", default=None)
    select.add_argument("--generated-at", default=None)
    select.add_argument("--no-verify-images", action="store_true")
    select.add_argument("--quiet", action="store_true")

    verify = sub.add_parser("verify", help="validate a manifest against the source map")
    _add_common(verify)
    verify.add_argument("--manifest", required=True)
    verify.add_argument("--key-file", default=None)
    verify.add_argument("--key-property", default=None)
    verify.add_argument("--env-var", default="TMDB_API_KEY")

    export = sub.add_parser("export-integration", help="write the compact consumer contract")
    _add_common(export)
    export.add_argument("--manifest", required=True)
    export.add_argument("--output", default=str(ROOT / "out" / "integration.json"))

    return parser


def _print_summary(document: dict, *, quiet: bool) -> None:
    if quiet:
        return
    summary = document.get("summary") or {}
    if "sources" in summary and "replace" not in summary:
        print(f"folders={summary.get('folders')} sources={summary.get('sources')}")
        return
    print(
        "folders={folders} replace={replace} keep_existing={keep_existing} "
        "posters={posters_selected} errors={folders_with_errors}".format(
            folders=summary.get("folders"),
            replace=summary.get("replace"),
            keep_existing=summary.get("keep_existing"),
            posters_selected=summary.get("posters_selected"),
            folders_with_errors=summary.get("folders_with_errors"),
        )
    )


def main(
    argv: list[str] | None = None,
    *,
    transport: object | None = None,
    client: TmdbClient | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        catalog = load_source_catalog(
            args.source_map, strict_counts=not args.allow_partial_map
        )

        if args.command == "plan":
            options = _options(args)
            document = build_plan(catalog, options)
            path = write_json_atomic(document, _safe_output(args.output))
            _print_summary(document, quiet=args.quiet)
            if not args.quiet:
                print(f"plan={path}")
            return 0

        if args.command == "select":
            options = _options(args)
            if client is None:
                credentials = resolve_credentials(
                    key_file=args.key_file,
                    key_property=args.key_property,
                    env_variable=args.env_var,
                )
                client = TmdbClient(credentials, transport=transport)
            folder_ids = None
            if args.folders:
                folder_ids = [item.strip() for item in args.folders.split(",") if item.strip()]
            document = select_folders(catalog, client, options, folder_ids)
            path = write_json_atomic(document, _safe_output(args.output))
            _print_summary(document, quiet=args.quiet)
            if not args.quiet:
                print(f"selection={path}")
                print(
                    "request_stats="
                    + json.dumps(document.get("request_stats"), sort_keys=True)
                )
            return 0

        if args.command == "verify":
            try:
                manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise SelectorError(f"cannot read manifest: {args.manifest}") from exc
            credentials = None
            if args.key_file:
                credentials = resolve_credentials(
                    key_file=args.key_file,
                    key_property=args.key_property,
                    env_variable=args.env_var,
                )
            elif os.environ.get(args.env_var, "").strip():
                credentials = TmdbCredentials.from_env(args.env_var)
            errors = verify_manifest(manifest, catalog, credentials=credentials)
            if errors:
                for error in errors:
                    print(f"FAIL: {error}", file=sys.stderr)
                return 1
            print("PASS: manifest satisfies the selector contract")
            return 0

        if args.command == "export-integration":
            try:
                manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise SelectorError(f"cannot read manifest: {args.manifest}") from exc
            document = integration_document(manifest)
            path = write_json_atomic(document, _safe_output(args.output))
            print(f"integration={path}")
            return 0

        raise SelectorError(f"unknown command: {args.command}")
    except SelectorError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
