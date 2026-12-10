"""CLI: plan, select, build, verify.

Nothing is published.  Every write stays inside ``work/editorial-live-refresh``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from . import build, verify
from .config import (
    COVERS,
    COVER_BY_ID,
    EVIDENCE,
    OUT,
    POSTERS_DIR,
    REPORTS,
    ROOT,
    SLOT_ORDER,
    ContractError,
    cover_asset,
    read_json,
    sha256_file,
    verify_asset_hashes,
    write_json,
)
from .selection import (
    assert_selection_is_membership,
    fetch_and_validate,
    filter_candidates,
    selection_record,
    write_posters,
)
from .sources import Candidate, load_membership
from .stremlist import StremlistClient, StremlistError
from .tmdb import TmdbClient, TmdbError, load_key

DEFAULT_ADDONS = Path.home() / "Library/Application Support/Nuvio/nuvio_addons.properties"


def _today(value: str | None) -> date:
    if value:
        return date.fromisoformat(value)
    return date.today()


def _clients(args):
    tmdb = None
    try:
        key = load_key(key_file=args.tmdb_key_file, property_name=args.tmdb_key_property)
        tmdb = TmdbClient(key)
    except TmdbError:
        tmdb = None
    strem = None
    try:
        strem = StremlistClient(args.nuvio_addons_properties or DEFAULT_ADDONS)
    except Exception:
        strem = None
    return tmdb, strem


def cmd_plan(args) -> int:
    verify_asset_hashes()
    source_map = read_json(ROOT / "assets" / "source-map.json")
    plan = {
        "schema": "nuvio-editorial-live-refresh/plan-v1",
        "covers": [],
        "slots": list(SLOT_ORDER),
        "policy": "newest real release date inside the folder's own membership; no popularity fallback, no fabricated titles",
    }
    for cover in COVERS:
        row = next(r for r in source_map if r["folder_id"] == cover.folder_id)
        plan["covers"].append(
            {
                "id": cover.id,
                "folder_id": cover.folder_id,
                "label": cover.label,
                "canvas": list(cover.canvas),
                "output": cover.output_name,
                "source": cover.source,
                "source_definition": row,
                "current_cover": str(cover_asset(cover.id).relative_to(ROOT)),
                "current_sha256": sha256_file(cover_asset(cover.id)),
                "proved_slots": list(SLOT_ORDER),
                "unproved_slots_preserved": 8,
            }
        )
    write_json(REPORTS / "plan.json", plan)
    print(f"plan: {len(COVERS)} covers, {len(SLOT_ORDER)} proved slots each")
    for entry in plan["covers"]:
        print(f"  {entry['id']}: {entry['canvas'][0]}x{entry['canvas'][1]} {entry['output']} -> {entry['source']}")
    return 0


def _keep(cover, reason: str, membership: dict | None = None) -> dict:
    return {
        "cover": cover.id,
        "folder_id": cover.folder_id,
        "label": cover.label,
        "canvas": list(cover.canvas),
        "as_of": None,
        "status": "keep_existing",
        "reason": reason,
        "membership": membership or {},
        "rejected": {},
        "selected": [],
        "skipped": [],
    }


def cmd_select(args) -> int:
    today = _today(args.today)
    verify_asset_hashes()
    tmdb, strem = _clients(args)
    selection = {
        "schema": "nuvio-editorial-live-refresh/selection-v1",
        "as_of": today.isoformat(),
        "policy": {
            "membership": "each folder's own configured source only",
            "order": "real release date descending; popularity is provenance only",
            "fallbacks": "none (no popularity, discover-new, trending, or external substitute)",
            "slots": list(SLOT_ORDER),
            "minimum_posters": 4,
        },
        "covers": {},
    }
    candidates_by_cover = {}
    for cover in COVERS:
        if args.membership_pages and cover.source == "tmdb_discover":
            from dataclasses import replace

            cover = replace(cover, membership_pages=int(args.membership_pages))
        print(f"select {cover.id} ...", flush=True)
        try:
            candidates, membership = load_membership(
                cover,
                tmdb=tmdb,
                stremlist=strem,
                today=today.isoformat(),
            )
        except (TmdbError, StremlistError, ContractError) as exc:
            selection["covers"][cover.id] = _keep(cover, f"source_unavailable:{type(exc).__name__}:{exc}")
            print(f"  keep existing: {type(exc).__name__}")
            continue
        candidates_by_cover[cover.id] = candidates
        membership["count"] = len(candidates)
        if cover.source == "tmdb_collections" and membership.get("errors"):
            selection["covers"][cover.id] = _keep(cover, "collection_lookup_incomplete", membership)
            print(f"  keep existing: {len(membership['errors'])} collection lookup errors")
            continue

        valid, rejected = filter_candidates(candidates, today)
        poster_dir = POSTERS_DIR / cover.id
        chosen, skipped = fetch_and_validate(
            valid,
            poster_dir=poster_dir,
            today=today,
        )
        if len(chosen) == 4:
            write_posters(chosen, poster_dir)
        entry = selection_record(cover, chosen, membership, rejected, skipped, today)
        if len(chosen) == 4:
            assert_selection_is_membership(entry, candidates)
        selection["covers"][cover.id] = entry
        print(
            f"  membership={len(candidates)} valid={len(valid)} "
            f"selected={len(chosen)} status={entry['status']}"
        )
        if chosen:
            for item in chosen:
                print(f"    {item.rank}. [{item.slot}] {item.candidate.release_date} {item.candidate.title}")

    write_json(REPORTS / "selection.json", selection)
    write_json(EVIDENCE / "membership.json", {
        "schema": "nuvio-editorial-live-refresh/membership-v1",
        "as_of": today.isoformat(),
        "covers": {
            cid: [
                {
                    "source_id": c.source_id,
                    "title": c.title,
                    "poster_url": c.poster_url,
                    "release_date": c.release_date,
                    "precision": c.precision,
                }
                for c in rows
            ]
            for cid, rows in candidates_by_cover.items()
        },
    })
    write_json(EVIDENCE / "selection-candidates.json", {
        "schema": "nuvio-editorial-live-refresh/candidates-v1",
        "as_of": today.isoformat(),
        "counts": {k: len(v) for k, v in candidates_by_cover.items()},
    })
    replace = sum(1 for e in selection["covers"].values() if e["status"] == "replace")
    print(f"selection written: {replace}/4 replace, {4 - replace}/4 keep existing")
    if args.require_all and replace != 4:
        return 3
    return 0 if replace else 2


def cmd_build(args) -> int:
    selection_path = Path(args.selection) if args.selection else REPORTS / "selection.json"
    report = build.build_all(selection_path)
    write_json(REPORTS / "build.json", report)
    print("build written")
    for cid, row in report["covers"].items():
        print(f"  {cid}: {row['status']}")
    return 0


def cmd_verify(args) -> int:
    selection_path = Path(args.selection) if args.selection else REPORTS / "selection.json"
    selection = read_json(selection_path)
    build_path = REPORTS / "build.json"
    build_report = read_json(build_path) if build_path.is_file() else None
    candidates_by_cover = None
    membership_path = EVIDENCE / "membership.json"
    if membership_path.is_file():
        raw = read_json(membership_path)
        candidates_by_cover = {}
        for cid, rows in raw.get("covers", {}).items():
            candidates_by_cover[cid] = [
                Candidate(
                    media_type="unknown",
                    source_id=row["source_id"],
                    title=row["title"],
                    release_date=row["release_date"],
                    precision=row.get("precision", "day"),
                    poster_url=row["poster_url"],
                    source_kind="evidence",
                    source_index=0,
                )
                for row in rows
            ]
    problems = verify.verify_selection(selection, candidates_by_cover=candidates_by_cover)
    output_problems, detail = verify.verify_outputs(selection, build_report)
    problems.extend(output_problems)
    report_files = [REPORTS / "plan.json", selection_path, build_path, EVIDENCE / "selection-candidates.json", membership_path]
    problems.extend(verify.scan_for_secrets([p for p in report_files if p.is_file()]))
    result = {
        "schema": "nuvio-editorial-live-refresh/verify-v1",
        "ok": not problems,
        "problems": problems,
        "covers": detail,
    }
    write_json(REPORTS / "verify.json", result)
    if problems:
        print("VERIFY FAILED")
        for problem in problems:
            print("  -", problem)
        return 1
    print("verify: PASS")
    return 0


def cmd_run(args) -> int:
    for step in (cmd_plan, cmd_select, cmd_build, cmd_verify):
        code = step(args)
        if code not in (0,):
            return code
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="editorial-live-refresh")
    parser.add_argument("--today", help="fixed release cut-off (YYYY-MM-DD)")
    parser.add_argument("--tmdb-key-file", help="explicit TMDB properties file")
    parser.add_argument("--tmdb-key-property", default="tmdb_api_key_1")
    parser.add_argument("--nuvio-addons-properties", help="Nuvio addon properties for the Stremlist manifest")
    parser.add_argument("--membership-pages", type=int, help="Trending Now discover pages per media type (default 5)")
    parser.add_argument("--selection", help="selection manifest path")
    parser.add_argument("--require-all", action="store_true", help="fail if any cover must keep existing")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "select", "build", "verify", "run"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    os.chdir(ROOT)
    handlers = {
        "plan": cmd_plan,
        "select": cmd_select,
        "build": cmd_build,
        "verify": cmd_verify,
        "run": cmd_run,
    }
    return handlers[args.command](args)
