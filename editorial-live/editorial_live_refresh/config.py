"""Static contract for the four editorial New & Popular covers.

Everything here is derived from the four real folder records in
``assets/source-map.json`` (an exact copy of the four rows from
``outputs/nuvio-live-cover-source-map.json``).  The renderer never invents a
source, a title, or a poster URL.

Only the four poster slots proved in ``work/decade-mask-proof`` are touched.
The remaining eight tiles are deliberately preserved; see README.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
OUT = ROOT / "out"
REPORTS = ROOT / "reports"
EVIDENCE = ROOT / "evidence"

SOURCE_MAP = ASSETS / "source-map.json"
ASSET_MANIFEST = ASSETS / "manifest.json"
MASKS_DIR = ASSETS / "masks"
COVERS_DIR = ASSETS / "covers"
POSTERS_DIR = OUT / "posters"
CANONICAL_DIR = OUT / "canonical"

ROTATION_DEG = -21.9
CANONICAL_W, CANONICAL_H = 700, 394
SLOT_ORDER = ("robin", "dracula", "snow", "disney")
MASK_ERODE_PX = 1

# Rectified-space tile rectangles, copied from the corrected English decades
# proof (work/decade-mask-proof).  These four slots are the only proved masks.
TILES: dict[str, tuple[float, float, float, float]] = {
    "snow": (352.3, -35.0, 500.9, 187.9),
    "robin": (352.5, 201.7, 501.0, 424.5),
    "dracula": (514.8, 265.0, 677.5, 488.4),
    "disney": (352.5, 439.0, 501.0, 685.0),
}

# The orange dot + title safe area on the 700x394 covers.  These rectangles
# must never be painted.  The 1400x788 Top Picks cover uses the doubled values.
PROTECTED_RECTS_700 = (
    (0, 300, 352, 394),   # title + dot + glow
    (0, 0, 60, 394),      # left-most fade strip
)


@dataclass(frozen=True)
class Cover:
    id: str
    folder_id: str
    label: str
    source: str
    canvas: tuple[int, int]
    output_format: str
    membership_pages: int | None = None
    list_id: int | None = None
    addon_id: str | None = None
    catalog_ids: tuple[str, ...] = ()

    @property
    def scale(self) -> int:
        return self.canvas[0] // CANONICAL_W

    @property
    def output_name(self) -> str:
        return LIVE_OUTPUT_NAMES.get(self.id, f"{self.id}.{self.output_format}")

    @property
    def protected_rects(self) -> tuple[tuple[int, int, int, int], ...]:
        return tuple(
            (x0 * self.scale, y0 * self.scale, x1 * self.scale, y1 * self.scale)
            for x0, y0, x1, y1 in PROTECTED_RECTS_700
        )


COVERS: tuple[Cover, ...] = (
    Cover(
        id="trending-now",
        folder_id="folder-np-pop",
        label="Trending Now",
        source="tmdb_discover",
        canvas=(700, 394),
        output_format="jpg",
        membership_pages=5,
    ),
    Cover(
        id="top-picks",
        folder_id="folder-byitt4",
        label="Top Picks",
        source="tmdb_list",
        canvas=(1400, 788),
        output_format="png",
        list_id=8704342,
    ),
    Cover(
        id="top-rated",
        folder_id="folder-np-top",
        label="Top Rated on IMDb",
        source="stremlist",
        canvas=(700, 394),
        output_format="jpg",
        addon_id="com.stremlist.a41c568a2092365e",
        catalog_ids=(
            "wl-f5aa0e74-88d7-40ff-9ab8-c4520fa3d9ca-movie",
            "wl-95952dde-dd32-4024-9a8f-97ccefe35782-series",
        ),
    ),
    Cover(
        id="movie-series",
        folder_id="folder-np-seri",
        label="Movie Series",
        source="tmdb_collections",
        canvas=(700, 394),
        output_format="jpg",
    ),
)

COVER_BY_ID = {c.id: c for c in COVERS}
COVER_BY_FOLDER = {c.folder_id: c for c in COVERS}
SLOT_COUNT = len(SLOT_ORDER)

# The live artifact names.  These are the basenames of the four current URLs,
# so a future publish step can map them without guessing.
LIVE_OUTPUT_NAMES = {
    "trending-now": "new-popular-trending-now.jpg",
    "top-picks": "top-picks-v1.png",
    "top-rated": "new-popular-top-rated-on-imdb.jpg",
    "movie-series": "new-popular-movie-series.jpg",
}


class ContractError(RuntimeError):
    """A failure whose message contains no credential or private URL."""


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_source_map() -> dict[str, dict]:
    rows = read_json(SOURCE_MAP)
    if not isinstance(rows, list):
        raise ContractError("source map is not a list")
    by_folder = {r.get("folder_id"): r for r in rows if isinstance(r, dict)}
    missing = [c.folder_id for c in COVERS if c.folder_id not in by_folder]
    if missing:
        raise ContractError(f"source map is missing folders: {missing}")
    return by_folder


def cover_asset(cid: str) -> Path:
    cover = COVER_BY_ID[cid]
    for name in ("trending-now.jpg", "top-rated.jpg", "movie-series.jpg", "top-picks.png"):
        if name.startswith(cid):
            return COVERS_DIR / name
    raise ContractError(f"no current cover asset for {cid}")


def verify_asset_hashes() -> dict:
    """Fail closed if the vendored source map, covers or masks drifted."""
    manifest = read_json(ASSET_MANIFEST)
    checks = {}
    for key, record in manifest["masks"].items():
        actual = sha256_file(ROOT / record["file"])
        checks[f"mask:{key}"] = actual == record["sha256"]
        if actual != record["sha256"]:
            raise ContractError(f"mask {key} does not match its pinned hash")
    for key, record in manifest["covers"].items():
        actual = sha256_file(ROOT / record["file"])
        checks[f"cover:{key}"] = actual == record["sha256"]
        if actual != record["sha256"]:
            raise ContractError(f"current cover {key} does not match its pinned hash")
    sm_actual = sha256_file(SOURCE_MAP)
    checks["source-map"] = sm_actual == manifest["source_map"]["sha256"]
    if not checks["source-map"]:
        raise ContractError("vendored source map does not match its pinned hash")
    return checks
