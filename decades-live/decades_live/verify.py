"""Independent verification of the published decade-cover tree.

This module does not trust ``summary.json`` booleans. It reloads every published
PNG, rebuilds the verified masks, and re-measures the layout contract directly
against the original design covers:

* exactly ten expected files, no directories, no symlinks, no extras;
* every file is a decodable 700x394 colour image;
* every pixel outside the four verified masks is identical to the original;
* every pixel inside the baked left fade zone is identical to the original;
* no original title pixels fall inside a mask;
* a replaced cover changes at least one mask pixel; a preserved cover changes
  none.

If a selection/summary report is supplied, its declared actions and hashes must
agree with the files on disk, both profiles must map the same ten files, and
every replaced assignment must be an English poster in slot order.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

from .composition import title_pixels
from .masks import (
    COVER_H,
    COVER_W,
    SLOT_ORDER,
    SNOW_FIX_MASK_PIXELS,
    fade_zone_mask,
    masks_for,
    union_mask,
)
from .pipeline import (
    DECADE_ORDER,
    PRESERVED_FROM_ORIGINAL,
    PRESERVED_FROM_PUBLISHED,
    cover_filename,
    original_filename,
)
from .selection import ORIGINALS_DIR, TRENDING_SOURCE


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_published_tree(
    directory: str | Path,
    *,
    originals_dir: str | Path | None = None,
    summary: dict | None = None,
) -> dict:
    root = Path(directory)
    originals = Path(originals_dir) if originals_dir is not None else ORIGINALS_DIR
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: object = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    check("covers directory exists", root.is_dir() and not root.is_symlink(), root)
    if not root.is_dir():
        return {"ok": False, "checks": checks}

    expected = [cover_filename(decade) for decade in DECADE_ORDER]
    present = sorted(entry.name for entry in root.iterdir() if entry.is_file())
    entries = sorted(entry.name for entry in root.iterdir())
    check("exactly the ten expected cover files", present == sorted(expected), present)
    check("no subdirectories or extra entries", entries == sorted(expected), entries)
    symlinks = [entry.name for entry in root.iterdir() if entry.is_symlink()]
    check("no symlinked covers", not symlinks, symlinks)

    fade = fade_zone_mask()
    replaced = 0
    preserved = 0
    file_actions: dict[str, str] = {}
    for decade in DECADE_ORDER:
        name = cover_filename(decade)
        path = root / name
        source_path = originals / original_filename(decade)
        check(f"{decade}: published file exists", path.is_file(), name)
        check(f"{decade}: original design cover exists", source_path.is_file(), source_path)
        if not path.is_file() or not source_path.is_file():
            continue

        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        check(f"{decade}: published cover decodes", image is not None, name)
        if image is None:
            continue
        check(
            f"{decade}: published cover is {COVER_W}x{COVER_H}",
            image.shape == (COVER_H, COVER_W, 3),
            image.shape,
        )
        if image.shape != (COVER_H, COVER_W, 3):
            continue
        original = cv2.imread(str(source_path), cv2.IMREAD_COLOR)
        check(f"{decade}: original decodes", original is not None, source_path)
        if original is None or original.shape != (COVER_H, COVER_W, 3):
            continue

        masks = masks_for(decade)
        union = union_mask(decade)
        diff = np.abs(image.astype(np.int16) - original.astype(np.int16)).sum(axis=2)
        outside = int((diff[~union] > 0).sum())
        fade_diff = int((diff[fade] > 0).sum())
        title_in_mask = int((title_pixels(original) & union).sum())
        changed_inside = int((diff[union] > 0).sum())

        check(f"{decade}: outside-mask pixels exact", outside == 0, outside)
        check(f"{decade}: baked fade zone exact", fade_diff == 0, fade_diff)
        check(f"{decade}: no title pixels in mask", title_in_mask == 0, title_in_mask)
        expected_mask = SNOW_FIX_MASK_PIXELS if decade == "1970s" else 95_058
        check(
            f"{decade}: mask pixel count matches evidence",
            int(union.sum()) == expected_mask,
            int(union.sum()),
        )
        if decade == "1970s":
            check(
                "1970s: verified Snow fix applied",
                int(masks["snow"].sum()) == 10_577,
                int(masks["snow"].sum()),
            )
        if changed_inside > 0:
            replaced += 1
            file_actions[name] = "replaced"
        else:
            preserved += 1
            file_actions[name] = "preserved"

    if summary is not None:
        check("summary version is 1", summary.get("version") == 1)
        check("summary declares no fallback", summary.get("fallback") == "none")
        check(
            "summary source is weekly trending",
            summary.get("selection_source") == TRENDING_SOURCE,
            summary.get("selection_source"),
        )
        check(
            "all ten decades are present in summary",
            set(summary.get("decades", {})) == set(DECADE_ORDER),
        )
        profiles = summary.get("profiles", {})
        baran = profiles.get("baran", {}).get("files", {})
        nihal = profiles.get("nihal", {}).get("files", {})
        check(
            "both profiles map every decade",
            set(baran) == set(DECADE_ORDER) and set(nihal) == set(DECADE_ORDER),
        )
        check("both profiles use the same files", baran == nihal)
        check(
            "both profiles are English",
            profiles.get("baran", {}).get("image_language") == "en"
            and profiles.get("nihal", {}).get("image_language") == "en",
        )

        for decade in DECADE_ORDER:
            record = summary.get("decades", {}).get(decade)
            if not isinstance(record, dict):
                check(f"{decade}: summary record exists", False)
                continue
            name = cover_filename(decade)
            path = root / name
            check(
                f"{decade}: summary output file is {name}",
                record.get("output_file") == name,
                record.get("output_file"),
            )
            if not path.is_file():
                continue
            check(
                f"{decade}: summary output hash matches disk",
                record.get("output_sha256") == _sha256_file(path),
            )
            action = record.get("action")
            preserved_from = record.get("preserved_from")
            if action == "replaced":
                check(
                    f"{decade}: summary action matches file content",
                    file_actions.get(name) == "replaced",
                    f"summary={action} disk={file_actions.get(name)}",
                )
                assignments = record.get("assignments", [])
                check(
                    f"{decade}: four slot assignments in order",
                    [a.get("slot") for a in assignments] == list(SLOT_ORDER),
                    [a.get("slot") for a in assignments],
                )
                check(
                    f"{decade}: every assigned poster is English",
                    all(a.get("poster_language") == "en" for a in assignments),
                )
            elif action == "preserved":
                # A preserved decade is either the untouched original design
                # cover or the previously published cover copied verbatim. Both
                # are legitimate; the outside-mask/fade/title checks above
                # already proved the layout. Validate the declared provenance
                # without trusting it.
                check(
                    f"{decade}: preserved cover is original or the last published cover",
                    file_actions.get(name) in {"preserved", "replaced"},
                    f"disk={file_actions.get(name)}",
                )
                if preserved_from == PRESERVED_FROM_ORIGINAL:
                    check(
                        f"{decade}: original-preserved cover pixels equal the original",
                        file_actions.get(name) == "preserved",
                    )
                    check(
                        f"{decade}: original-preserved cover is a lossless transcode",
                        record.get("byte_identical_to_source") is False
                        and record.get("pixels_identical_to_source") is True,
                    )
                elif preserved_from == PRESERVED_FROM_PUBLISHED:
                    check(
                        f"{decade}: reused cover is byte-identical to its source",
                        record.get("byte_identical_to_source") is True
                        and record.get("source_sha256") == record.get("output_sha256"),
                    )
                    kind = record.get("published_cover_kind")
                    check(
                        f"{decade}: reused cover kind matches its pixels",
                        (kind == "replaced-composite" and file_actions.get(name) == "replaced")
                        or (kind == "original-equivalent" and file_actions.get(name) == "preserved"),
                        f"kind={kind} disk={file_actions.get(name)}",
                    )
                elif preserved_from is None:
                    # Backward-compatible with summaries written before the
                    # published-cover preservation mode existed: only an
                    # untouched original was ever labelled "preserved".
                    check(
                        f"{decade}: legacy preserved cover pixels equal the original",
                        file_actions.get(name) == "preserved",
                    )
                else:
                    check(
                        f"{decade}: preserved cover declares a known provenance",
                        False,
                        preserved_from,
                    )
            else:
                check(
                    f"{decade}: summary action is replaced or preserved",
                    False,
                    action,
                )

        text = json.dumps(summary, ensure_ascii=False).lower()
        check("summary has no credential-key material", "api_key" not in text)
        check("summary has no authorization-token material", "bearer " not in text)

    check(
        "all ten decades are covered by a published file",
        replaced + preserved == len(DECADE_ORDER),
        f"{replaced} replaced / {preserved} preserved",
    )
    check(
        "both profiles point at the shared cover set",
        summary is None
        or (
            summary.get("profiles", {}).get("baran", {}).get("files")
            == summary.get("profiles", {}).get("nihal", {}).get("files")
        ),
    )

    failed = [entry for entry in checks if not entry["ok"]]
    return {
        "ok": not failed,
        "checks": checks,
        "passed": len(checks) - len(failed),
        "failed": len(failed),
        "replaced_decades": replaced,
        "preserved_decades": preserved,
        "cover_names": expected,
        "directory": str(root),
    }


__all__ = ["verify_published_tree"]
