#!/usr/bin/env python3
"""Studio cover refresh: 14 covers, newest released TMDB posters, 12h CI.

Pipeline (fail closed, never half-written):

  1. verify the vendored pinned originals against ``assets/originals.json``;
  2. for each studio, ask TMDB discover for its company's newest released
     titles, keep 18 unique real posters (fewer => preserve that cover);
  3. download the posters, validate them as real portrait JPEGs;
  4. render the wall and replace ONLY the proven poster-interior mask of the
     pinned original (conservative exact mask; logo, label, frame and gaps
     stay byte-identical);
  5. validate every staged cover with an independent 8x geometry check;
  6. install only verified covers, atomically; every other studio keeps its
     previously published file byte for byte.

No logo or label is ever re-rendered, so the English labels cannot change.
No profile, Nuvio API or non-studio path is touched. The TMDB key is read
from ``TMDB_API_KEY`` (or ``--tmdb-key-file``) and is never printed, hashed
into a filename, or written to a report.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
import traceback

import numpy as np
from PIL import Image

import independent_masks as im
import selection
import studios
import studio_masks
import sync_covers
from tmdb_client import TMDB, TMDBError
from validate_covers import validate

HERE = os.path.dirname(os.path.abspath(__file__))
ORIGINALS = os.path.join(HERE, "assets", "original")
ORIGINALS_JSON = os.path.join(HERE, "assets", "originals.json")
LOGOS_JSON = os.path.join(HERE, "assets", "logos.json")
LABELS_JSON = os.path.join(HERE, "assets", "labels.json")
PINS_JSON = os.path.join(HERE, "assets", "mask_pins.json")
UA = {"User-Agent": "nuvio-studio-live/1.0"}

EXIT_OK = 0
EXIT_NOTHING_REFRESHED = 1
EXIT_HARD_ERROR = 2
EXIT_VERIFY_FAILED = 3


class InsufficientData(RuntimeError):
    """A single studio cannot be refreshed; its last good cover is kept."""


def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pixel_sha(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def _read_json(path: str):
    with open(path) as f:
        return json.load(f)


def load_pins() -> dict:
    return _read_json(PINS_JSON)["covers"]


def verify_pinned_inputs() -> dict:
    with open(ORIGINALS_JSON) as f:
        manifest = json.load(f)
    problems = []
    if sorted(manifest) != sorted(s.slug for s in studios.STUDIOS):
        problems.append("originals manifest does not list exactly the 14 studios")
    for slug, row in manifest.items():
        path = os.path.join(HERE, row["path"])
        if not os.path.isfile(path):
            problems.append(f"{slug}: pinned original missing")
        elif sha_file(path) != row["sha256"]:
            problems.append(f"{slug}: pinned original sha256 changed")
    with open(LABELS_JSON) as f:
        labels = json.load(f)
    if labels != {s.slug: s.title for s in studios.STUDIOS}:
        problems.append("English labels changed or missing")
    if problems:
        raise SystemExit("pinned inputs are not trustworthy: " + "; ".join(problems))
    return manifest


def _validate_poster(path: str) -> None:
    with open(path, "rb") as f:
        head = f.read(3)
    if head != b"\xff\xd8\xff":
        raise InsufficientData(f"poster is not JPEG: {os.path.basename(path)}")
    with Image.open(path) as probe:
        w, h = probe.size
        if w < 300 or h < 450 or w >= h:
            raise InsufficientData(
                f"poster {os.path.basename(path)} has implausible size {w}x{h}"
            )


def download_posters(tmdb: TMDB, studio: studios.Studio, chosen: list[dict],
                     dest_dir: str) -> list[dict]:
    os.makedirs(dest_dir, exist_ok=True)
    records = []
    for index, row in enumerate(chosen):
        dest = os.path.join(dest_dir, f"{index:02d}.jpg")
        try:
            tmdb.image(row["poster_path"], "w342", dest)
            _validate_poster(dest)
        except Exception as exc:
            raise InsufficientData(
                f"{studio.slug}: poster download failed "
                f"({type(exc).__name__} for {row['poster_path']})"
            ) from None
        records.append({**row, "file": os.path.relpath(dest, dest_dir),
                        "sha256": sha_file(dest)})
    if len(records) != selection.WANT:
        raise InsufficientData(f"{studio.slug}: only {len(records)} posters")
    return records


def render_studio(studio: studios.Studio, records: list[dict], poster_dir: str,
                  logos: dict, cov: np.ndarray, dest: str) -> dict:
    base = Image.open(os.path.join(ORIGINALS, studio.slug + ".webp")).convert("RGB")
    posters = [Image.open(os.path.join(poster_dir, r["file"])).convert("RGB")
               for r in records]
    wall = studio_masks.render_wall(posters, logos[studio.slug]["tint"])
    fit, box, info, A, S, protect = studio_masks.protection(logos[studio.slug])
    mask = studio_masks.replacement_mask(cov, protect)
    final, report = studio_masks.compose(
        np.asarray(base), wall, mask, S, protect, cov, studio.slug
    )
    tmp = dest + ".tmp"
    Image.fromarray(final).save(tmp, format="WEBP", lossless=True, quality=100, method=6)
    os.replace(tmp, dest)
    with Image.open(dest) as probe:
        decoded = np.asarray(probe.convert("RGB"))
    if decoded.shape != (im.H, im.W, 3):
        raise AssertionError(f"{studio.slug}: encoded cover is not 1600x900")
    if pixel_sha(decoded) != pixel_sha(final):
        raise AssertionError(f"{studio.slug}: lossless WebP did not round-trip")
    report.update({
        "status": "refreshed",
        "output_sha256": sha_file(dest),
        "pixel_sha256": pixel_sha(final),
        "logo_box": {"x": box[0], "y": box[1], "w": box[2], "h": box[3]},
        "selection": None,
        "posters": [{k: r[k] for k in ("id", "title", "release_date",
                                       "vote_count", "poster_path", "sha256")}
                    for r in records],
    })
    return report


def run(args) -> int:
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    work_dir = os.path.abspath(args.work_dir)
    cache_dir = os.path.join(work_dir, "tmdb-cache")
    staged_dir = os.path.join(work_dir, "staged")
    shutil.rmtree(staged_dir, ignore_errors=True)
    os.makedirs(staged_dir, exist_ok=True)
    os.makedirs(cache_dir, exist_ok=True)

    verify_pinned_inputs()
    with open(LOGOS_JSON) as f:
        logos = json.load(f)
    pins = load_pins()

    key = os.environ.get("TMDB_API_KEY", "")
    if not key and args.tmdb_key_file:
        with open(args.tmdb_key_file) as f:
            key = f.read().strip()
    tmdb = TMDB(key, cache_dir)

    wanted = ([s.strip() for s in args.only.split(",") if s.strip()]
              if args.only else [s.slug for s in studios.STUDIOS])
    expected = [s.slug for s in studios.STUDIOS]

    try:
        pre_hashes = sync_covers.snapshot(args.publish_dir, expected)
    except sync_covers.SyncError as exc:
        print(f"refusing to refresh: {exc}", file=sys.stderr)
        return EXIT_HARD_ERROR

    cov = studio_masks.tile_coverage()
    status = {
        "schema": "nuvio-studio-live/status-v1",
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "expected": len(expected),
        "selection_rule": "newest released per studio company source (not popularity)",
        "min_posters_required": selection.MIN_REQUIRED,
        "mask": {"ss": studio_masks.MASK_SS, "erode_px": studio_masks.ERODE_PX,
                 "frame_px": studio_masks.FRAME_PX,
                 "ink_dilate_px": studio_masks.INK_DILATE_PX},
        "labels": _read_json(LABELS_JSON),
        "covers": {},
        "refreshed": [], "preserved": [], "errors": [],
        "hard_errors": [], "dry_run": bool(args.dry_run),
    }

    hard_errors: list[str] = []
    for slug in wanted:
        studio = studios.BY_SLUG[slug]
        try:
            rows = selection.fetch_rows(tmdb, studio, today)
            chosen, sel_report = selection.select(rows, today, studio.media)
            poster_dir = os.path.join(work_dir, "posters", today.isoformat(), slug)
            records = download_posters(tmdb, studio, chosen, poster_dir)
            dest = os.path.join(staged_dir, slug + ".webp")
            report = render_studio(studio, records, poster_dir, logos, cov, dest)
            report["selection"] = sel_report
            report["pinned_replaced_px"] = pins[slug]["replaced_px"]
            if report["replaced_px"] != pins[slug]["replaced_px"]:
                raise AssertionError(f"{slug}: mask geometry drifted from the pin")
            status["covers"][slug] = report
            status["refreshed"].append(slug)
            print(f"  {slug:16s} refreshed  {len(records)} posters  "
                  f"{records[0]['release_date']} .. {records[-1]['release_date']}")
        except (selection.SelectionError, InsufficientData) as exc:
            status["covers"][slug] = {"status": "preserved", "reason": str(exc)}
            status["preserved"].append(slug)
            print(f"  {slug:16s} PRESERVED: {exc}")
        except TMDBError as exc:
            # An API/auth/network failure is not studio-specific: abort the
            # whole run and publish nothing.
            hard_errors.append(f"TMDB: {exc}")
            status["covers"][slug] = {"status": "error", "reason": str(exc)}
            status["errors"].append(slug)
            print(f"  {slug:16s} ERROR: {exc}")
            break
        except Exception as exc:
            hard_errors.append(f"{slug}: {type(exc).__name__}: {exc}")
            status["covers"][slug] = {"status": "error",
                                      "reason": f"{type(exc).__name__}: {exc}"}
            status["errors"].append(slug)
            print(f"  {slug:16s} ERROR: {type(exc).__name__}: {exc}")
            traceback.print_exc()

    # Studios not attempted (only/abort) are preserved, never dropped.
    for slug in expected:
        if slug not in status["covers"]:
            status["covers"][slug] = {"status": "preserved",
                                      "reason": "not attempted in this run"}
            status["preserved"].append(slug)

    status["hard_errors"] = hard_errors
    status["refreshed_count"] = len(status["refreshed"])
    status["preserved_count"] = len(status["preserved"])
    status["ok"] = False

    if hard_errors:
        status["problems"] = hard_errors
        finish(args, status, op_problem="hard error before publish; nothing was written")
        return EXIT_HARD_ERROR

    if not status["refreshed"]:
        status["problems"] = ["no studio had enough released titles; nothing was written"]
        finish(args, status, op_problem="nothing refreshed; nothing was written")
        return EXIT_NOTHING_REFRESHED

    missing = [s for s in status["preserved"] if pre_hashes.get(s) is None]
    if missing:
        status["problems"] = [
            "preserved studio has no last good published cover: " + ", ".join(missing)
        ]
        finish(args, status,
               op_problem="cannot guarantee a complete published set; nothing was written")
        return EXIT_HARD_ERROR

    pre_validate = validate(staged_dir, slugs=status["refreshed"], status=status)
    status["pre_validate"] = {"ok": pre_validate["ok"],
                              "problems": pre_validate["problems"]}
    if not pre_validate["ok"]:
        status["problems"] = pre_validate["problems"]
        finish(args, status, op_problem="staged covers failed independent validation; nothing was written")
        return EXIT_VERIFY_FAILED

    try:
        summary = sync_covers.sync(
            staged_dir, args.publish_dir, status["refreshed"], expected,
            dry_run=bool(args.dry_run),
        )
    except Exception as exc:
        status["problems"] = [f"sync refused: {type(exc).__name__}: {exc}"]
        finish(args, status, op_problem="sync refused; published set unchanged")
        return EXIT_HARD_ERROR
    status["sync"] = summary

    if not args.dry_run:
        post = validate(args.publish_dir, require_complete=True, status=status)
        status["post_validate"] = {"ok": post["ok"], "problems": post["problems"]}
        problems = list(post["problems"])
        for slug in status["preserved"]:
            path = os.path.join(args.publish_dir, slug + ".webp")
            if pre_hashes.get(slug) is None:
                problems.append(f"{slug}: preserved but had no last good cover")
            elif sha_file(path) != pre_hashes[slug]:
                problems.append(f"{slug}: preserved cover changed on disk")
        if problems:
            status["problems"] = problems
            finish(args, status, op_problem="post-sync validation failed")
            return EXIT_VERIFY_FAILED

    status["ok"] = True
    status["problems"] = []
    finish(args, status)
    return EXIT_OK


def finish(args, status: dict, op_problem: str | None = None) -> None:
    write_json(args.status, status)
    if args.report:
        write_json(args.report, {
            "generated": status["generated"], "today": status["today"],
            "selection_rule": status["selection_rule"],
            "refreshed": status["refreshed"], "preserved": status["preserved"],
            "problems": status.get("problems", []),
            "covers": {k: {kk: vv for kk, vv in v.items() if kk != "selection"}
                       for k, v in status["covers"].items()},
        })
    if args.summary:
        with open(args.summary, "a") as f:
            f.write("### Studio covers\n\n")
            if op_problem:
                f.write(f"{op_problem}\n\n")
            f.write(f"Refreshed **{status['refreshed_count']}/{status['expected']}**; "
                    f"kept last good **{status['preserved_count']}**"
                    + ("; dry run" if status["dry_run"] else "") + ".\n")
            if status["refreshed"]:
                f.write("\nRefreshed: " + ", ".join(status["refreshed"]) + "\n")
            preserved = [s for s in status["preserved"]]
            if preserved:
                f.write("\nKept last good: " + ", ".join(preserved) + "\n")
            for problem in status.get("problems", []):
                f.write(f"\n- {problem}\n")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--today", help="YYYY-MM-DD release cut-off (default: today UTC)")
    p.add_argument("--publish-dir", required=True,
                   help="directory that holds <slug>.webp (e.g. covers/studios)")
    p.add_argument("--work-dir", default=os.environ.get("STUDIO_LIVE_WORK_DIR")
                   or os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"),
                                   "studio-live-work"))
    p.add_argument("--tmdb-key-file", help="file with a TMDB v3 key (never logged)")
    p.add_argument("--status", required=True, help="status JSON to write")
    p.add_argument("--report", help="optional refresh report JSON")
    p.add_argument("--summary", help="append a Markdown summary here")
    p.add_argument("--only", help="comma separated slugs (local/tests)")
    p.add_argument("--dry-run", action="store_true",
                   help="render and validate, but do not write covers")
    args = p.parse_args(argv)
    os.makedirs(os.path.dirname(os.path.abspath(args.status)), exist_ok=True)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
