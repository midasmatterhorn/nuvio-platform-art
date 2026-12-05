#!/usr/bin/env python3
"""Refresh the ten shared English decade covers from weekly TMDB trending.

This is the only entry point the scheduled workflow calls. It:

1. requires ``TMDB_API_KEY`` in the environment (never accepts it on the CLI);
2. runs the vendored weekly-trending selector for both English profiles;
3. renders every decade into a private staging directory. A decade whose
   trending selection is insufficient keeps the cover already published,
   copied byte-for-byte and re-validated; only at bootstrap is the original
   design cover used;
4. verifies the staged set independently against the original design covers;
5. installs the set with rollback and concurrent-change detection unless
   ``--check`` is set;
6. writes selection/summary/validation/status reports for the run artifact.

It never commits, pushes, edits a Nuvio profile or writes the API key anywhere.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from decades_live.images import ImageFetcher, resolve_scratch_dir
from decades_live.pipeline import (
    DECADE_ORDER,
    PRESERVED_FROM_ORIGINAL,
    PRESERVED_FROM_PUBLISHED,
    PipelineError,
    expected_cover_names,
    render_published_set,
)
from decades_live.publish import (
    PublishError,
    install_staged,
    prune,
    restore_from_backup,
)
from decades_live.selection import (
    COVERS_DIR,
    ORIGINALS_DIR,
    IntegrationError,
    client_from_env,
    run_selection,
    vendor_info,
)
from decades_live.verify import verify_published_tree

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_REPORT_DIR = PACKAGE_DIR / "reports" / "latest"


def _redact(text: str, secret: str | None) -> str:
    if secret and secret in text:
        return text.replace(secret, "[redacted]")
    return text


def _write_report(path: Path, payload: dict, *, secret: str | None) -> None:
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    lowered = text.lower()
    if "api_key" in lowered or "bearer " in lowered:
        raise PipelineError(f"refusing to write credential material to {path.name}")
    if secret and secret in text:
        raise PipelineError(f"refusing to write the live API key to {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="refresh.py",
        description="Refresh the shared English decade covers from weekly TMDB trending.",
    )
    parser.add_argument("--covers-dir", default=str(COVERS_DIR))
    parser.add_argument("--originals-dir", default=str(ORIGINALS_DIR))
    parser.add_argument("--report-dir")
    parser.add_argument("--save-rendered", help="copy the verified staged PNGs here for review")
    parser.add_argument("--scratch", help="download cache directory")
    parser.add_argument("--today", help="ISO date override for deterministic runs")
    parser.add_argument("--max-pages", type=int, default=500)
    parser.add_argument("--max-workers", type=int, default=8)
    parser.add_argument("--min-posters", type=int, default=12)
    parser.add_argument(
        "--check",
        action="store_true",
        help="render, verify and report without installing into the covers directory",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    secret = os.environ.get("TMDB_API_KEY")
    if not secret:
        print(
            "refresh.py: TMDB_API_KEY is not set; refusing to refresh (no fallback source).",
            file=sys.stderr,
        )
        return 2

    covers_dir = Path(args.covers_dir)
    originals_dir = Path(args.originals_dir)
    report_dir = Path(args.report_dir) if args.report_dir else DEFAULT_REPORT_DIR
    scratch, scratch_reason = resolve_scratch_dir(args.scratch)
    staging = Path(tempfile.mkdtemp(prefix="decades-live-stage-", dir=str(scratch)))
    backup = Path(tempfile.mkdtemp(prefix="decades-live-backup-", dir=str(scratch)))
    status: dict = {
        "version": 1,
        "started_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "trending-only",
        "fallback": "none",
        "check": bool(args.check),
        "covers_dir": str(covers_dir),
        "scratch_reason": scratch_reason,
        "vendor": vendor_info(),
        "credential_present": True,
        "replaced": [],
        "preserved": [],
        "installed": [],
        "changed": [],
        "validation_ok": False,
    }
    try:
        client = client_from_env()
        manifest = run_selection(
            client,
            today=date.fromisoformat(args.today) if args.today else None,
            max_pages=args.max_pages,
            max_workers=args.max_workers,
            secret=secret,
        )
        _write_report(report_dir / "selection.json", manifest, secret=secret)

        summary = render_published_set(
            manifest,
            staging_dir=staging,
            image_source=ImageFetcher(scratch),
            originals_dir=originals_dir,
            published_dir=covers_dir,
            min_posters=args.min_posters,
            secret=secret,
        )
        _write_report(report_dir / "summary.json", summary, secret=secret)

        validation = verify_published_tree(staging, originals_dir=originals_dir, summary=summary)
        _write_report(report_dir / "validation.json", validation, secret=secret)
        status["validation_ok"] = bool(validation["ok"])
        status["validation_passed"] = validation.get("passed")
        status["validation_failed"] = validation.get("failed")
        status["replaced"] = [
            decade for decade in DECADE_ORDER if summary["decades"][decade]["action"] == "replaced"
        ]
        status["preserved"] = [
            decade for decade in DECADE_ORDER if summary["decades"][decade]["action"] == "preserved"
        ]
        status["preserved_from_published"] = [
            decade
            for decade in DECADE_ORDER
            if summary["decades"][decade].get("preserved_from") == PRESERVED_FROM_PUBLISHED
        ]
        status["preserved_from_original"] = [
            decade
            for decade in DECADE_ORDER
            if summary["decades"][decade].get("preserved_from") == PRESERVED_FROM_ORIGINAL
        ]
        if not validation["ok"]:
            for entry in validation["checks"]:
                if not entry["ok"]:
                    print(f"FAIL: {entry['name']}: {entry['detail']}", file=sys.stderr)
            raise PipelineError("staged covers failed independent verification")

        if args.save_rendered:
            saved = Path(args.save_rendered)
            if saved.exists() and any(saved.iterdir()):
                raise PipelineError(f"--save-rendered directory is not empty: {saved}")
            saved.mkdir(parents=True, exist_ok=True)
            for name in expected_cover_names():
                (saved / name).write_bytes((staging / name).read_bytes())

        reused_guards = {
            summary["decades"][decade]["output_file"]: summary["decades"][decade]["source_sha256"]
            for decade in DECADE_ORDER
            if summary["decades"][decade].get("preserved_from") == PRESERVED_FROM_PUBLISHED
        }
        result = install_staged(
            staging,
            covers_dir,
            expected_names=expected_cover_names(),
            backup_dir=backup,
            dry_run=bool(args.check),
            require_current_sha256=reused_guards or None,
        )
        status["installed"] = result["installed"]
        status["changed"] = result["changed"]
        status["dry_run"] = result["dry_run"]

        if not args.check and result["installed"]:
            published_validation = verify_published_tree(
                covers_dir, originals_dir=originals_dir, summary=summary
            )
            _write_report(report_dir / "published.json", published_validation, secret=secret)
            if not published_validation["ok"]:
                restore_from_backup(
                    covers_dir, backup, expected_names=expected_cover_names()
                )
                raise PipelineError("published covers failed post-install verification; rolled back")

        status["ok"] = True
        print(
            json.dumps(
                {
                    "ok": True,
                    "check": bool(args.check),
                    "replaced": status["replaced"],
                    "preserved": status["preserved"],
                    "preserved_from_published": status.get("preserved_from_published", []),
                    "preserved_from_original": status.get("preserved_from_original", []),
                    "installed": status["installed"],
                    "changed": status["changed"],
                    "validation_passed": status["validation_passed"],
                },
                indent=2,
            )
        )
        return 0
    except (PipelineError, IntegrationError, PublishError, ValueError) as exc:
        status["ok"] = False
        status["error"] = _redact(f"{type(exc).__name__}: {exc}", secret)
        print(f"refresh.py: {status['error']}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - never leak a key in an unexpected error
        status["ok"] = False
        status["error"] = _redact(f"{type(exc).__name__}: {exc}", secret)
        print(f"refresh.py: {status['error']}", file=sys.stderr)
        return 1
    finally:
        status["finished_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            _write_report(report_dir / "status.json", status, secret=secret)
        except Exception as exc:  # noqa: BLE001 - report write must not mask the result
            print(f"refresh.py: could not write status report: {type(exc).__name__}", file=sys.stderr)
        prune(staging)
        prune(backup)


if __name__ == "__main__":
    raise SystemExit(main())
