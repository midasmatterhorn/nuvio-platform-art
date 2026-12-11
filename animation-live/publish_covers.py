#!/usr/bin/env python3
"""Render -> validate -> install the 15 unified animation covers.

Safety model:

* every folder is rendered into a staging directory first;
* a folder whose posters / logo / label asset is missing is reported and its
  existing published file is left untouched (fail closed);
* only the 15 expected JPEG filenames can be installed;
* installation is an atomic per-file replace; nothing is ever deleted;
* ``--check`` renders and validates but installs nothing;
* ``--require-all`` turns any folder failure into a non-zero exit.

The script never talks to Nuvio, never changes cover URLs and never uploads.
Publishing to git is a separate, explicitly gated step
(``publish_covers.sh``).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import animation_unified as U  # noqa: E402


def _install(staging: Path, destination: Path, filenames: Sequence[str]) -> list[str]:
    """Atomically replace only known covers; never delete or add files."""
    if destination.exists() and destination.is_symlink():
        raise U.CoverError(f"refusing to install into a symlinked directory: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    allowed = set(filenames)
    existing = {p.name for p in destination.iterdir()}
    unexpected = sorted(existing - allowed)
    if unexpected:
        raise U.CoverError(
            "refusing to install: unexpected files in the cover directory: "
            + ", ".join(unexpected[:8])
        )
    installed = []
    for name in filenames:
        source = staging / name
        if not source.is_file():
            continue
        target = destination / name
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        shutil.copyfile(source, tmp)
        tmp.replace(target)
        installed.append(name)
    return installed


def _validate_directory(directory: Path, scale: int, *, allow_missing: bool = False) -> dict[str, Any]:
    import importlib.util

    path = Path(__file__).resolve().parent / "validate_covers.py"
    spec = importlib.util.spec_from_file_location("validate_covers", path)
    if spec is None or spec.loader is None:
        raise U.CoverError("cannot load validate_covers.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["validate_covers"] = module
    spec.loader.exec_module(module)
    return module.validate_directory(directory, scale=scale, allow_missing=allow_missing)


def run(args: argparse.Namespace) -> int:
    config = U.load_config()
    filenames = [str(folder["file"]) for folder in config["folders"]]
    scale = args.scale
    destination = Path(args.output_dir)
    report: dict[str, Any] = {
        "generated_at": date.today().isoformat(),
        "scale": scale,
        "dry_run": bool(args.check),
        "requested": len(filenames),
        "succeeded": 0,
        "failed": 0,
        "installed": [],
        "would_install": [],
        "failures": [],
    }

    with tempfile.TemporaryDirectory(prefix="animation-unified-") as staging_name:
        staging = Path(staging_name)
        today = args.today or date.today().isoformat()

        if args.selection:
            selection = U.load_selection_record(Path(args.selection))
            poster_cache = Path(args.poster_cache) if args.poster_cache else None
            for folder in config["folders"]:
                name = folder["folder"]
                try:
                    if name not in selection:
                        raise U.CoverError(f"{name} is absent from the selection record.")
                    image, used = U.render_folder_offline(
                        folder,
                        selection[name],
                        poster_cache=poster_cache,
                        label_mode=args.label_mode,
                        scale=scale,
                    )
                    digest = U.write_cover_atomic(staging / str(folder["file"]), image)
                    report["succeeded"] += 1
                    report.setdefault("covers", []).append(
                        {"folder": name, "file": folder["file"], "sha256": digest, "posters": used}
                    )
                    print(f"{name}: rendered")
                except (U.CoverError, OSError) as exc:
                    report["failed"] += 1
                    report["failures"].append({"folder": name, "error": str(exc)})
                    print(f"{name}: FAILED - {exc}", file=sys.stderr)
        else:
            key = U.load_api_key(key_file=args.api_key_file)
            cache = Path(args.cache_dir) if args.cache_dir else Path(tempfile.gettempdir()) / "animation-unified-cache"
            client = U.TmdbClient(key, cache_dir=cache)
            for folder in config["folders"]:
                name = folder["folder"]
                try:
                    selected = U.select_folder_posters(client, folder, today)
                    needed = U.required_poster_count()
                    posters = [
                        U.poster_from_bytes(client.poster_bytes_for(candidate.poster_path), source=name)
                        for candidate in selected[:needed]
                    ]
                    image = U.render_cover(folder, posters, label_mode=args.label_mode, scale=scale)
                    digest = U.write_cover_atomic(staging / str(folder["file"]), image)
                    report["succeeded"] += 1
                    report.setdefault("covers", []).append(
                        {
                            "folder": name,
                            "file": folder["file"],
                            "sha256": digest,
                            "newest": selected[0].title,
                            "newest_date": selected[0].date,
                            "posters": [
                                {"tile": list(tile), "title": c.title, "date": c.date, "path": c.poster_path}
                                for tile, c in zip(U.ordered_visible_tiles(), selected)
                            ],
                        }
                    )
                    print(f"{name}: rendered newest={selected[0].title} ({selected[0].date})")
                except (U.CoverError, OSError) as exc:
                    report["failed"] += 1
                    report["failures"].append({"folder": name, "error": str(exc)})
                    print(f"{name}: FAILED - {exc}", file=sys.stderr)

        staging_validation = (
            _validate_directory(staging, scale, allow_missing=True) if report["succeeded"] else None
        )
        if staging_validation is not None and staging_validation["valid"] != report["succeeded"]:
            raise U.CoverError("staging validation did not match the rendered set")

        if args.check:
            report["would_install"] = sorted(p.name for p in staging.glob("*.jpg"))
        else:
            report["installed"] = _install(staging, destination, filenames)

        if args.save_rendered:
            target = Path(args.save_rendered)
            target.mkdir(parents=True, exist_ok=True)
            for path in sorted(staging.glob("*.jpg")):
                shutil.copyfile(path, target / path.name)

    if args.status:
        U._json_write(Path(args.status), report)
    if args.report:
        U._json_write(Path(args.report), report)
    print(
        f"rendered={report['succeeded']} failed={report['failed']} "
        f"installed={len(report['installed'])} would_install={len(report['would_install'])}"
    )
    if report["failed"] and args.require_all:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--status", type=Path)
    parser.add_argument("--save-rendered", type=Path)
    parser.add_argument("--check", action="store_true", help="render and validate only")
    parser.add_argument("--require-all", action="store_true")
    parser.add_argument("--scale", type=int, choices=[1, 2], default=1)
    parser.add_argument("--label-mode", choices=["overlay", "font"], default="overlay")
    parser.add_argument("--api-key-file", type=Path)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--selection", type=Path, help="offline selection record")
    parser.add_argument("--poster-cache", type=Path, help="offline sha256(<poster_path>).img cache")
    parser.add_argument("--today", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except U.CoverError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
