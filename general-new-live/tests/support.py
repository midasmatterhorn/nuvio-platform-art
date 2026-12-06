"""Offline fixtures for the integration tests.

Everything is generated in a temporary directory.  No network, no credential
and no Nuvio profile file is used.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_cover(path: Path, seed: int = 7) -> np.ndarray:
    """A deterministic 700x394 BGR cover with a visible label-like block."""

    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:394, 0:700]
    base = np.zeros((394, 700, 3), dtype=np.float32)
    base[..., 0] = 30 + 80 * (x / 700)
    base[..., 1] = 20 + 60 * (y / 394)
    base[..., 2] = 40 + 40 * ((x + y) / (700 + 394))
    # A few poster-like rectangles so edge probes have real structure.
    for index in range(6):
        x0 = 70 + index * 95
        y0 = 40 + (index % 3) * 90
        base[y0 : y0 + 170, x0 : x0 + 70] = rng.integers(20, 230, size=(170, 70, 3))
    # Folder label / dot safe area.
    image = np.clip(base, 0, 255).astype(np.uint8)
    cv2.rectangle(image, (10, 330), (330, 390), (18, 18, 18), -1)
    cv2.circle(image, (24, 360), 8, (0, 140, 255), -1)
    cv2.putText(
        image,
        "TEST",
        (45, 375),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.1,
        (245, 245, 245),
        2,
        cv2.LINE_AA,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return image


def make_poster(path: Path, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:750, 0:500]
    image = np.zeros((750, 500, 3), dtype=np.uint8)
    image[..., 0] = (x * 255 // 500 + seed * 9) % 256
    image[..., 1] = (y * 255 // 750 + seed * 17) % 256
    image[..., 2] = ((x + y) * 255 // 1250 + seed * 23) % 256
    cv2.rectangle(image, (30, 30), (470, 120), (10, 10, 10), -1)
    cv2.putText(
        image,
        f"POSTER {seed}",
        (40, 95),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.2,
        (250, 250, 250),
        2,
        cv2.LINE_AA,
    )
    noise = rng.integers(0, 18, size=image.shape, dtype=np.uint8)
    image = np.clip(image.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return image


def make_fixture(root: Path, *, folders: int = 2) -> dict:
    """Create covers, posters, selection and coverage manifests."""

    covers_dir = root / "covers"
    posters_dir = root / "posters"
    covers = []
    selection_folders = []
    for index in range(folders):
        fid = f"folder-test-{index}"
        cover_path = covers_dir / f"{fid}.jpg"
        make_cover(cover_path, seed=10 + index)
        covers.append(
            {
                "folder_id": fid,
                "folder": f"Test {index}",
                "collection": "Genres" if index == 0 else "Themes",
                "cover_url": f"https://example.invalid/{fid}.jpg",
                "cover_sha256": sha256(cover_path),
                "cover_bytes": cover_path.stat().st_size,
            }
        )
        posters = []
        for rank, slot in enumerate(("snow", "robin", "dracula", "disney"), start=1):
            poster_path = posters_dir / fid / f"{rank:02d}-{slot}.jpg"
            make_poster(poster_path, seed=100 + index * 10 + rank)
            posters.append(
                {
                    "rank": rank,
                    "slot": slot,
                    "tmdb_id": 900000 + index * 10 + rank,
                    "media_type": "movie",
                    "title": f"Fixture {index} {rank}",
                    "release_date": "2026-12-01",
                    "original_language": "en",
                    "iso_639_1": "en",
                    "url": f"https://image.tmdb.org/t/p/w500/fixture-{index}-{rank}.jpg",
                    "english_poster": {
                        "iso_639_1": "en",
                        "file_path": f"/fixture-{index}-{rank}.jpg",
                        "width": 500,
                        "height": 750,
                        "aspect_ratio": 0.6667,
                        "url": f"https://image.tmdb.org/t/p/w500/fixture-{index}-{rank}.jpg",
                        "original_url": f"https://image.tmdb.org/t/p/original/fixture-{index}-{rank}.jpg",
                    },
                    "metadata_width": 500,
                    "metadata_height": 750,
                    "file": str(poster_path),
                    "width": 500,
                    "height": 750,
                    "aspect": 0.6667,
                    "mode": "RGB",
                    "mean": 120.0,
                    "std": 60.0,
                    "bytes": poster_path.stat().st_size,
                    "sha256": sha256(poster_path),
                    "reused": False,
                }
            )
        selection_folders.append(
            {
                "folder_id": fid,
                "collection": "Genres" if index == 0 else "Themes",
                "label": f"Test {index}",
                "status": "replace",
                "selector_status": "replace",
                "selector_reason": "ok",
                "action": "replace",
                "reason": "ok",
                "posters": posters,
                "errors": [],
            }
        )

    covers_path = root / "covers.json"
    covers_path.write_text(json.dumps(covers, indent=2) + "\n")
    selection = {
        "schema": "nuvio-general-new-live-integration/selection-v1",
        "generated_at": "2026-12-06T00:00:00Z",
        "today": "2026-12-06",
        "tiles_per_folder": 4,
        "policy": {"fallbacks": "none"},
        "selector": {
            "schema": "nuvio-new-cover-source-selection/v1",
            "summary": {"folders": folders, "replace": folders, "keep_existing": 0},
            "source_map": {"sha256": "e16b333eaf9a7c3690860ed92fce0444a9b27edd304d5fbfa4301fb9fe2803e8"},
            "request_stats": {},
            "provenance": {"result": "PASS"},
        },
        "delivery": {"shared_english_art": True, "profiles": "both"},
        "summary": {
            "folders": folders,
            "selector_replace": folders,
            "selector_keep_existing": 0,
            "replace": folders,
            "keep_existing": 0,
            "downgraded_after_download": 0,
            "posters": folders * 4,
            "downloaded": folders * 4,
            "reused": 0,
        },
        "folders": selection_folders,
    }
    selection_path = root / "selection.json"
    selection_path.write_text(json.dumps(selection, indent=2) + "\n")
    return {
        "root": root,
        "covers": covers_dir,
        "covers_config": covers_path,
        "posters": posters_dir,
        "selection": selection_path,
        "document": selection,
    }


def proved_rows() -> dict[str, list[dict]]:
    """Edge rows that the real ``slot_status`` classifies as proved."""

    rows = {}
    for slot, guesses in {
        "snow": (("left", 352.3), ("right", 500.9), ("bottom", 187.9)),
        "robin": (
            ("left", 352.5),
            ("right", 501.0),
            ("top", 201.7),
            ("bottom", 424.5),
        ),
        "dracula": (
            ("left", 514.8),
            ("right", 677.5),
            ("top", 265.0),
            ("bottom", 488.4),
        ),
        "disney": (("left", 352.5), ("right", 501.0), ("top", 439.0)),
    }.items():
        rows[slot] = [
            {
                "edge": name,
                "declared": guess,
                "measured": guess,
                "delta": 0.0,
                "snr": 8.0,
                "peak": 100.0,
                "weak": False,
            }
            for name, guess in guesses
        ]
    return rows
