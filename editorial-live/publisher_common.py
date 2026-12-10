#!/usr/bin/env python3
"""Shared runtime contract for the two lossless PNG cover publishers.

Both deployed publishers install this file beside an ``expected_covers.json``
index, a small per-package ``publisher_adapter.py``, ``sync_covers.py``,
``validate_covers.py`` and ``publish_covers.sh``.

The contract is deliberately strict:

* every published file is a lossless RGB PNG of the exact canvas size;
* every published pixel outside the proved poster masks is byte-identical to
  the pinned original cover that ships with the integration;
* a preserved slot never changes inside its own mask either;
* the expected set is fixed (10 or 4 covers), so a partial or renamed set can
  never be published;
* masks, originals and the expected index are hash-pinned.

No network, profile, credential or repository write happens here.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from PIL import Image, ImageStat

EXPECTED_SCHEMA = "nuvio-cover-publisher/expected-png-v1"
IMAGE_FORMAT = "PNG"
IMAGE_SUFFIX = ".png"
MIN_BYTES = 20_000
MIN_COLORS = 256
MIN_LUMA_STDDEV = 3.0
FOLDER_ID_RE = re.compile(r"^[a-z0-9-]+$")
SLUG_RE = re.compile(r"^[a-z0-9-]+$")


class PublisherError(RuntimeError):
    """A hard contract failed; nothing unsafe may be published."""


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: str | Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PublisherError(f"cannot read {path}: {exc}") from exc


def write_json_atomic(path: str | Path, document: Any) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_text(
        json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    temporary.replace(destination)


def _atomic_write(destination: Path, data: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        temporary.write_bytes(data)
        os.chmod(temporary, 0o644)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


def copy_atomic(source: str | Path, destination: str | Path) -> None:
    _atomic_write(Path(destination), Path(source).read_bytes())


def write_atomic(destination: str | Path, data: bytes) -> None:
    _atomic_write(Path(destination), data)


def decode_rgb(path: str | Path) -> Any:
    """Decode an image as 8-bit RGB using Pillow (same decoder as the proof)."""

    import numpy as np

    try:
        with Image.open(path) as image:
            image.load()
            return np.asarray(image.convert("RGB")).copy()
    except (OSError, ValueError) as exc:
        raise PublisherError(f"cannot decode {path}: {exc}") from exc


@dataclass(frozen=True)
class ExpectedCover:
    folder_id: str
    slug: str
    file: str
    url: str
    canvas: tuple[int, int]
    original: str
    original_sha256: str
    mask_slots: tuple[str, ...]
    mask_files: tuple[str, ...]
    mask_sha256: tuple[str, ...]

    @property
    def width(self) -> int:
        return self.canvas[0]

    @property
    def height(self) -> int:
        return self.canvas[1]


@dataclass(frozen=True)
class ExpectedIndex:
    path: Path
    base_url: str
    covers: dict[str, ExpectedCover]

    def __iter__(self) -> Iterable[ExpectedCover]:
        return iter(sorted(self.covers.values(), key=lambda row: row.folder_id))


def load_expected(
    path: str | Path, *, expected_count: int, package_dir: str | Path | None = None
) -> ExpectedIndex:
    index_path = Path(path)
    if package_dir is not None and not index_path.is_absolute():
        index_path = (Path(package_dir) / index_path).resolve()
    document = read_json(index_path)
    if document.get("schema") != EXPECTED_SCHEMA:
        raise PublisherError(f"unexpected expected-index schema in {index_path}")
    if document.get("format") != "png" or document.get("content_type") != "image/png":
        raise PublisherError("expected index must describe PNG files only")
    base_url = document.get("base_url")
    if not isinstance(base_url, str) or not base_url.startswith("https://"):
        raise PublisherError("expected index base_url must be a stable HTTPS URL")
    rows = document.get("covers")
    if not isinstance(rows, list) or len(rows) != expected_count:
        found = len(rows) if isinstance(rows, list) else "non-list"
        raise PublisherError(
            f"expected index must list exactly {expected_count} covers, found {found}"
        )

    covers: dict[str, ExpectedCover] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise PublisherError("every expected cover must be an object")
        folder_id = row.get("folder_id")
        slug = row.get("slug")
        if not isinstance(folder_id, str) or not FOLDER_ID_RE.match(folder_id):
            raise PublisherError(f"unsafe folder id: {folder_id!r}")
        if not isinstance(slug, str) or not SLUG_RE.match(slug):
            raise PublisherError(f"unsafe slug: {slug!r}")
        if folder_id in covers:
            raise PublisherError(f"duplicate folder id: {folder_id}")
        filename = row.get("file")
        if filename != f"{folder_id}{IMAGE_SUFFIX}":
            raise PublisherError(f"{folder_id}: file must be {folder_id}{IMAGE_SUFFIX}")
        if row.get("format") != "png" or row.get("content_type") != "image/png":
            raise PublisherError(f"{folder_id}: row must be image/png")
        if row.get("url") != f"{base_url}/{filename}":
            raise PublisherError(f"{folder_id}: row url does not match base_url")
        canvas = row.get("canvas")
        if (
            not isinstance(canvas, list)
            or len(canvas) != 2
            or not all(isinstance(v, int) and 0 < v <= 4096 for v in canvas)
        ):
            raise PublisherError(f"{folder_id}: canvas must be [width, height]")
        original = row.get("original")
        original_sha = row.get("original_sha256")
        if not isinstance(original, str) or not isinstance(original_sha, str):
            raise PublisherError(f"{folder_id}: original path and hash are required")
        if not re.fullmatch(r"[0-9a-f]{64}", original_sha):
            raise PublisherError(f"{folder_id}: original_sha256 is invalid")
        slots = row.get("mask_slots")
        files = row.get("mask_files")
        hashes = row.get("mask_sha256")
        if not isinstance(slots, list) or not slots or not all(
            isinstance(v, str) and SLUG_RE.match(v) for v in slots
        ):
            raise PublisherError(f"{folder_id}: mask_slots are invalid")
        if not isinstance(files, list) or len(files) != len(slots):
            raise PublisherError(f"{folder_id}: mask_files are invalid")
        if not isinstance(hashes, list) or len(hashes) != len(slots):
            raise PublisherError(f"{folder_id}: mask_sha256 are invalid")
        if not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in hashes):
            raise PublisherError(f"{folder_id}: mask_sha256 values are invalid")
        covers[folder_id] = ExpectedCover(
            folder_id=folder_id,
            slug=slug,
            file=filename,
            url=row["url"],
            canvas=(int(canvas[0]), int(canvas[1])),
            original=original,
            original_sha256=original_sha,
            mask_slots=tuple(slots),
            mask_files=tuple(files),
            mask_sha256=tuple(hashes),
        )
    if len({row.file for row in covers.values()}) != expected_count:
        raise PublisherError("expected filenames are not unique")
    return ExpectedIndex(path=index_path, base_url=base_url, covers=covers)


def validate_png_file(path: str | Path, canvas: tuple[int, int]) -> dict[str, Any]:
    target = Path(path)
    if target.is_symlink():
        raise PublisherError(f"cover is a symlink: {target}")
    if not target.is_file():
        raise PublisherError(f"cover is not a regular file: {target}")
    if target.stat().st_size < MIN_BYTES:
        raise PublisherError(f"cover is suspiciously small: {target}")
    try:
        with Image.open(target) as image:
            image.load()
            if image.format != IMAGE_FORMAT:
                raise PublisherError(f"cover is not {IMAGE_FORMAT}: {target}")
            if image.mode != "RGB":
                raise PublisherError(
                    f"cover is not lossless RGB PNG (mode {image.mode}): {target}"
                )
            if image.size != tuple(canvas):
                raise PublisherError(
                    f"cover has wrong dimensions {image.size}, expected {tuple(canvas)}: {target}"
                )
            colours = image.getcolors(maxcolors=canvas[0] * canvas[1])
            if colours is not None and len(colours) < MIN_COLORS:
                raise PublisherError(f"cover is missing image detail: {target}")
            luma = ImageStat.Stat(image.convert("L")).stddev[0]
            if luma < MIN_LUMA_STDDEV:
                raise PublisherError(f"cover is a near-flat placeholder: {target}")
    except PublisherError:
        raise
    except (OSError, ValueError) as exc:
        raise PublisherError(f"cover cannot be decoded: {target} ({exc})") from exc
    return {"bytes": target.stat().st_size, "sha256": sha256_file(target)}


def bootstrap_png(original: str | Path, canvas: tuple[int, int]) -> bytes:
    """Encode the pinned original as a lossless RGB PNG (first deployment only)."""

    source = Path(original)
    if not source.is_file():
        raise PublisherError(f"bootstrap original is missing: {source}")
    try:
        with Image.open(source) as image:
            image.load()
            if image.size != tuple(canvas):
                raise PublisherError(
                    f"bootstrap original has wrong dimensions {image.size}: {source}"
                )
            rgb = image.convert("RGB")
            buffer = io.BytesIO()
            rgb.save(buffer, format="PNG", optimize=True)
    except PublisherError:
        raise
    except (OSError, ValueError) as exc:
        raise PublisherError(f"cannot bootstrap PNG from {source}: {exc}") from exc
    return buffer.getvalue()


class PixelProof:
    """Prove a published PNG is exact outside the proved poster masks.

    The pinned original is decoded from the same integration asset tree that
    produced the canonical PNG, so a correct composite is pixel-identical
    outside the masks. A JPEG delivery copy cannot pass: DCT quantisation
    changes pixels across the whole canvas.
    """

    def __init__(self, package_dir: str | Path, index: ExpectedIndex):
        self.package_dir = Path(package_dir).resolve()
        self.index = index
        self._masks: dict[str, tuple[Any, Any]] = {}

    def _resolve(self, relative: str) -> Path:
        path = (self.package_dir / relative).resolve()
        try:
            path.relative_to(self.package_dir)
        except ValueError as exc:
            raise PublisherError(f"path escapes the package: {relative}") from exc
        return path

    def masks(self, cover: ExpectedCover) -> tuple[Any, Any]:
        """Return (union, per-slot masks) for one cover, verifying pin hashes."""

        import numpy as np

        if cover.folder_id in self._masks:
            return self._masks[cover.folder_id]
        per_slot = {}
        union = np.zeros((cover.height, cover.width), dtype=bool)
        total = 0
        for slot, relative, digest in zip(
            cover.mask_slots, cover.mask_files, cover.mask_sha256
        ):
            path = self._resolve(relative)
            if not path.is_file():
                raise PublisherError(f"{cover.folder_id}: mask is missing: {path}")
            if sha256_file(path) != digest:
                raise PublisherError(f"{cover.folder_id}: mask SHA-256 changed: {slot}")
            try:
                with Image.open(path) as image:
                    image.load()
                    if image.size != (cover.width, cover.height):
                        raise PublisherError(
                            f"{cover.folder_id}: mask {slot} has wrong dimensions "
                            f"{image.size}"
                        )
                    mask = np.asarray(image.convert("L")) > 127
            except PublisherError:
                raise
            except (OSError, ValueError) as exc:
                raise PublisherError(
                    f"{cover.folder_id}: mask {slot} cannot be decoded ({exc})"
                ) from exc
            per_slot[slot] = mask
            union |= mask
            total += int(mask.sum())
        if int(union.sum()) != total:
            raise PublisherError(f"{cover.folder_id}: poster masks overlap")
        self._masks[cover.folder_id] = (union, per_slot)
        return union, per_slot

    def check(
        self,
        cover: ExpectedCover,
        published: str | Path,
        *,
        preserved_slots: Sequence[str] = (),
    ) -> dict[str, Any]:
        import numpy as np

        original = self._resolve(cover.original)
        if not original.is_file():
            raise PublisherError(
                f"{cover.folder_id}: pinned original is missing: {original}"
            )
        if sha256_file(original) != cover.original_sha256:
            raise PublisherError(f"{cover.folder_id}: pinned original SHA-256 changed")
        union, per_slot = self.masks(cover)
        rendered = decode_rgb(published)
        source = decode_rgb(original)
        if rendered.shape != source.shape:
            raise PublisherError(
                f"{cover.folder_id}: published/original shapes differ: "
                f"{rendered.shape} vs {source.shape}"
            )
        changed = np.any(rendered != source, axis=2)
        outside = int((changed & ~union).sum())
        if outside:
            raise PublisherError(
                f"{cover.folder_id}: {outside} pixels changed outside the proved "
                "poster masks"
            )
        for slot in preserved_slots:
            if slot not in per_slot:
                raise PublisherError(f"{cover.folder_id}: unknown preserved slot {slot}")
            inside = int((changed & per_slot[slot]).sum())
            if inside:
                raise PublisherError(
                    f"{cover.folder_id}: preserved slot {slot} changed {inside} pixels"
                )
        return {
            "folder_id": cover.folder_id,
            "outside_changed_pixels": 0,
            "preserved_slots_checked": list(preserved_slots),
            "mask_union_pixels": int(union.sum()),
            "outside_pixels": int((~union).sum()),
        }
