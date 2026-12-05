"""Render the ten published decade covers into a fresh staging directory.

Safety model
------------
* The selection manifest must be a pure TMDB ``/trending/all/week`` manifest
  with ``fallback: none``. There is no popularity, discover or new-release path
  and no non-trending mode in this package.
* A decade is re-rendered only when the selector action is ``replace``, at least
  ``min_posters`` (default 12) titles were selected, and at least four distinct
  poster images download and validate.
* Otherwise the decade is published from its original design cover, encoded to
  PNG losslessly, so the ten stable URLs exist and every pixel matches the
  original. No popularity fallback and no previous trending composite is used.
* Every composite is rejected unless every pixel outside the four masks and the
  whole baked-fade zone are byte-identical to the decoded original.
* Nothing here publishes, commits, pushes, writes a Nuvio profile or writes an
  API key. Installation is a separate, tested step.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from .composition import (
    CompositionError,
    PosterValidationError,
    compose_cover,
)
from .images import ImageError, PosterSource
from .masks import SLOT_ORDER, decade_year
from .selection import (
    ENGLISH_LANGUAGE,
    ORIGINALS_DIR,
    TRENDING_SOURCE,
    assert_shared_english,
)

DECADE_ORDER: tuple[str, ...] = (
    "1930s",
    "1940s",
    "1950s",
    "1960s",
    "1970s",
    "1980s",
    "1990s",
    "2000s",
    "2010s",
    "2020s",
)
MIN_SLOTS = len(SLOT_ORDER)
COVER_W = 700
COVER_H = 394


class PipelineError(RuntimeError):
    """Raised when a safe render cannot be produced."""


def cover_filename(decade: str | int) -> str:
    return f"folder-dc-{decade_year(decade)}.png"


def original_filename(decade: str | int) -> str:
    return f"folder-dc-{decade_year(decade)}.jpg"


def expected_cover_names() -> list[str]:
    return [cover_filename(decade) for decade in DECADE_ORDER]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(destination: Path, data: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        f".{destination.name}.tmp-{os.getpid()}-{os.urandom(4).hex()}"
    )
    try:
        temporary.write_bytes(data)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def _scan_for_secrets(value: object, *, secret: str | None = None) -> None:
    text = json.dumps(value, ensure_ascii=False)
    lowered = text.lower()
    if "api_key" in lowered or "bearer " in lowered:
        raise PipelineError("output metadata contains API credential material")
    if secret and secret in text:
        raise PipelineError("output metadata contains the live API key")


def load_selection(path: str | Path) -> dict:
    try:
        selection = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineError(f"cannot read selection manifest: {exc}") from None
    if not isinstance(selection, dict):
        raise PipelineError("selection manifest must be a JSON object")
    return selection


def validate_selection(selection: dict) -> str:
    """Validate the trending-only manifest shape; return ``"trending"``."""
    if selection.get("version") != 1:
        raise PipelineError("unsupported selection manifest version")
    if selection.get("fallback") != "none":
        raise PipelineError("selection manifest declares a fallback source")
    if selection.get("source") != TRENDING_SOURCE:
        raise PipelineError(
            f"selection source must be {TRENDING_SOURCE!r}; got {selection.get('source')!r}"
        )

    profiles = selection.get("profiles")
    if not isinstance(profiles, dict) or set(profiles) != {"baran", "nihal"}:
        raise PipelineError("selection must contain baran and nihal profiles")
    for name in ("baran", "nihal"):
        decades = profiles[name].get("decades")
        if not isinstance(decades, dict) or set(decades) != set(DECADE_ORDER):
            raise PipelineError(f"{name}: selection must contain all ten decades")
    assert_shared_english(selection, require_english_tag=True)
    _scan_for_secrets(selection)
    return "trending"


def _prepare_staging(staging_dir: Path) -> None:
    if staging_dir.exists() and any(staging_dir.iterdir()):
        raise PipelineError(f"staging directory is not empty: {staging_dir}")
    staging_dir.mkdir(parents=True, exist_ok=True)


def read_original(decade: str, originals_dir: str | Path | None = None) -> tuple[np.ndarray, Path]:
    root = Path(originals_dir) if originals_dir is not None else ORIGINALS_DIR
    path = root / original_filename(decade)
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None or image.shape != (COVER_H, COVER_W, 3):
        raise PipelineError(f"cannot read the {COVER_W}x{COVER_H} original cover: {path}")
    return image, path


def _encode_png(image: np.ndarray, *, what: str) -> bytes:
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise CompositionError(f"PNG encoding failed for {what}")
    data = encoded.tobytes()
    if cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) is None:
        raise CompositionError(f"PNG round-trip failed for {what}")
    return data


def _preserve(
    decade: str,
    source_cover: np.ndarray,
    source_path: Path,
    staging_dir: Path,
    *,
    reason: str,
    extra: dict | None = None,
) -> dict:
    """Publish the original design cover, losslessly, for a preserved decade."""
    name = cover_filename(decade)
    data = _encode_png(source_cover, what=f"{decade} original transcode")
    _atomic_write_bytes(staging_dir / name, data)
    record = {
        "decade": decade,
        "action": "preserved",
        "reason": reason,
        "output_file": name,
        "output_format": "png-lossless",
        "output_sha256": _sha256_bytes(data),
        "source_file": str(source_path),
        "source_sha256": _sha256_bytes(source_path.read_bytes()),
        "byte_identical_to_source": False,
        "pixels_identical_to_source": True,
        "preserved_from": "lossless transcode of the original design cover",
        "slots": {},
        "assignments": [],
    }
    if extra:
        record.update(extra)
    return record


def _render_decade(
    decade: str,
    block: dict,
    source_cover: np.ndarray,
    source_path: Path,
    staging_dir: Path,
    image_source: PosterSource,
    *,
    min_posters: int,
) -> dict:
    selected = block.get("selected")
    action = block.get("action")
    if not isinstance(selected, list):
        selected = []

    if action != "replace":
        return _preserve(
            decade,
            source_cover,
            source_path,
            staging_dir,
            reason=f"selector action is {action!r}; existing artwork retained",
        )
    if len(selected) < max(min_posters, MIN_SLOTS):
        return _preserve(
            decade,
            source_cover,
            source_path,
            staging_dir,
            reason=(
                f"only {len(selected)} selected posters; {max(min_posters, MIN_SLOTS)} required"
            ),
        )

    chosen: list[tuple[dict, np.ndarray]] = []
    used_paths: set[str] = set()
    failures: list[dict] = []
    for entry in selected:
        if len(chosen) >= MIN_SLOTS:
            break
        if not isinstance(entry, dict):
            failures.append({"reason": "malformed selection entry"})
            continue
        poster_path = entry.get("poster_path")
        if not isinstance(poster_path, str) or not poster_path:
            failures.append({"tmdb_id": entry.get("tmdb_id"), "reason": "missing poster_path"})
            continue
        if poster_path in used_paths:
            failures.append({"tmdb_id": entry.get("tmdb_id"), "reason": "duplicate poster_path"})
            continue
        if entry.get("poster_language") != ENGLISH_LANGUAGE:
            failures.append(
                {
                    "tmdb_id": entry.get("tmdb_id"),
                    "reason": f"poster language {entry.get('poster_language')!r}",
                }
            )
            continue
        url = entry.get("poster_url")
        if not isinstance(url, str) or not url:
            failures.append({"tmdb_id": entry.get("tmdb_id"), "reason": "missing poster_url"})
            continue
        try:
            image = image_source.load(url)
        except (ImageError, PosterValidationError) as exc:
            failures.append({"tmdb_id": entry.get("tmdb_id"), "reason": str(exc)})
            continue
        except Exception as exc:  # noqa: BLE001 - a broken source must not abort the run
            failures.append(
                {
                    "tmdb_id": entry.get("tmdb_id"),
                    "reason": f"{type(exc).__name__}: {exc}",
                }
            )
            continue
        used_paths.add(poster_path)
        chosen.append((entry, image))

    if len(chosen) < MIN_SLOTS:
        return _preserve(
            decade,
            source_cover,
            source_path,
            staging_dir,
            reason=(
                f"only {len(chosen)} of {MIN_SLOTS} poster tiles downloaded and validated"
            ),
            extra={"image_failures": failures},
        )

    posters = {slot: chosen[index][1] for index, slot in enumerate(SLOT_ORDER)}
    try:
        result = compose_cover(source_cover, posters, decade)
        name = cover_filename(decade)
        data = _encode_png(result.composite, what=decade)
        _atomic_write_bytes(staging_dir / name, data)
    except Exception as exc:  # noqa: BLE001 - fail safe, keep the original
        return _preserve(
            decade,
            source_cover,
            source_path,
            staging_dir,
            reason=f"render failed safely: {type(exc).__name__}: {exc}",
            extra={"image_failures": failures},
        )

    report = result.to_report()
    report.update(
        {
            "decade": decade,
            "action": "replaced",
            "reason": None,
            "output_file": name,
            "output_format": "png-lossless",
            "output_sha256": _sha256_bytes(data),
            "source_file": str(source_path),
            "source_sha256": _sha256_bytes(source_path.read_bytes()),
            "byte_identical_to_source": False,
            "pixels_identical_to_source": False,
            "image_failures": failures,
            "assignments": [
                {
                    "slot": slot,
                    "tmdb_id": chosen[index][0].get("tmdb_id"),
                    "media_type": chosen[index][0].get("media_type"),
                    "title": chosen[index][0].get("title"),
                    "release_date": chosen[index][0].get("release_date"),
                    "poster_path": chosen[index][0].get("poster_path"),
                    "poster_language": chosen[index][0].get("poster_language"),
                    "trending_rank": chosen[index][0].get("trending_rank"),
                }
                for index, slot in enumerate(SLOT_ORDER)
            ],
        }
    )
    return report


def render_published_set(
    selection: dict,
    *,
    staging_dir: str | Path,
    image_source: PosterSource,
    originals_dir: str | Path | None = None,
    min_posters: int = 12,
    secret: str | None = None,
) -> dict:
    """Render every decade into ``staging_dir``; preserve on any failure."""
    if not isinstance(min_posters, int) or min_posters < MIN_SLOTS:
        raise PipelineError(f"min_posters must be an integer >= {MIN_SLOTS}")
    mode = validate_selection(selection)
    _scan_for_secrets(selection, secret=secret)
    target = Path(staging_dir)
    _prepare_staging(target)
    originals = Path(originals_dir) if originals_dir is not None else ORIGINALS_DIR

    decades: dict[str, dict] = {}
    for decade in DECADE_ORDER:
        source_cover, source_path = read_original(decade, originals)
        block = selection["profiles"]["baran"]["decades"][decade]
        decades[decade] = _render_decade(
            decade,
            block,
            source_cover,
            source_path,
            target,
            image_source,
            min_posters=min_posters,
        )
        print(
            f"{decade}: {decades[decade]['action']}"
            + (
                ""
                if decades[decade]["reason"] is None
                else f" ({decades[decade]['reason']})"
            )
        )

    files = {decade: decades[decade]["output_file"] for decade in DECADE_ORDER}
    replaced = [d for d in DECADE_ORDER if decades[d]["action"] == "replaced"]
    preserved = [d for d in DECADE_ORDER if decades[d]["action"] == "preserved"]
    image_stats = image_source.stats() if hasattr(image_source, "stats") else {}
    summary = {
        "version": 1,
        "mode": mode,
        "selection_source": selection.get("source"),
        "fallback": "none",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "image_language": ENGLISH_LANGUAGE,
        "image_language_verified": mode == "trending",
        "shared_english_images": True,
        "min_posters": min_posters,
        "cover_format": "png-lossless",
        "cover_names": expected_cover_names(),
        "mask_evidence": {
            "source": "work/decade-mask-proof (corrected four-slot proof)",
            "slot_order": list(SLOT_ORDER),
            "shared_mask_pixels": 95_058,
            "snow_fix_1970_mask_pixels": 94_331,
            "snow_fix_1970_bottom": 183.0,
        },
        "profiles": {
            "baran": {
                "image_language": ENGLISH_LANGUAGE,
                "image_language_verified": mode == "trending",
                "files": dict(files),
            },
            "nihal": {
                "image_language": ENGLISH_LANGUAGE,
                "image_language_verified": mode == "trending",
                "files": dict(files),
            },
        },
        "decades": decades,
        "validation": {
            "replaced_decades": replaced,
            "preserved_decades": preserved,
            "all_replaced_outside_exact": all(
                decades[d].get("outside_differing_pixels") == 0 for d in replaced
            ),
            "all_replaced_fade_exact": all(
                decades[d].get("fade_differing_pixels") == 0 for d in replaced
            ),
            "all_replaced_title_clean": all(
                decades[d].get("title_pixels_in_mask") == 0 for d in replaced
            ),
            "profiles_share_same_files": True,
        },
        "image_source": image_stats,
    }
    summary["validation"]["all_checks_pass"] = all(
        [
            summary["validation"]["all_replaced_outside_exact"],
            summary["validation"]["all_replaced_fade_exact"],
            summary["validation"]["all_replaced_title_clean"],
            summary["validation"]["profiles_share_same_files"],
        ]
    )
    _scan_for_secrets(summary, secret=secret)
    return summary
