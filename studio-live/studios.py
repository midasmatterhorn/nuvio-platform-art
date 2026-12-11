"""The 14 live Studios folders and the exact upstream art constants.

Company ids and media types are copied from the public generator that produced
the live covers (`mali-king/nuvio-collections`, `build/spec.py`, `STUDIOS`), so
a refresh reads the same company-specific TMDB source the folder itself uses.

`logo` values reproduce `build/logos.py` exactly:
  * ``n3:...``      a raster mark from the luckynumb3rs stremio-perfect-setup pack
  * ``company:ID``  TMDB /company/ID/images, resolved with the upstream scoring
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

CDN = "https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main"
N3 = "https://raw.githubusercontent.com/luckynumb3rs/stremio-perfect-setup/main/collections/"


@dataclass(frozen=True)
class Studio:
    slug: str
    title: str
    companies: tuple[int, ...]
    media: str = "movie"
    logo: str = ""
    logo_mode: str | None = None      # None = upstream auto (colour if visible, else white)
    logo_scale: float = 1.0
    tint: str | None = None           # None = dominant colour of the resolved logo


# `tint` overrides are the upstream TINT entries for studios. Everything else
# uses the logo's own dominant colour, exactly as covers.py does.
STUDIOS: tuple[Studio, ...] = (
    Studio("a24", "A24", (41077,), logo="company:41077"),
    Studio("marvel-studios", "Marvel Studios", (420,), logo="n3:studios__cover__marvel"),
    Studio("searchlight", "Searchlight Pictures", (127929, 43), logo="company:127929",
           tint="#d9a53a"),
    Studio("warner-bros", "Warner Bros.", (174,), logo="company:174", logo_scale=1.12),
    Studio("blumhouse", "Blumhouse", (3172,), logo="company:3172", tint="#c0392b"),
    Studio("pixar", "Pixar", (3,), logo="n3:studios__title__pixar", tint="#3b82f6"),
    Studio("lucasfilm", "Lucasfilm", (1,), logo="company:1"),
    Studio("studio-ghibli", "Studio Ghibli", (10342,), logo="company:10342",
           tint="#3a86d8"),
    Studio("universal", "Universal Pictures", (33,), logo="company:33", logo_mode="white"),
    Studio("20th-century", "20th Century Studios", (127928, 25), logo="company:127928",
           tint="#d9a53a"),
    Studio("paramount", "Paramount Pictures", (4,), logo="company:4", logo_mode="white"),
    Studio("dc", "DC", (9993, 184898, 128064), logo="n3:studios__cover__dc"),
    Studio("sony-pictures", "Sony Pictures", (5, 2251), logo="company:5"),
    Studio("lionsgate", "Lionsgate", (1632,), logo="company:1632"),
)

BY_SLUG = {s.slug: s for s in STUDIOS}


def cover_url(slug: str) -> str:
    return f"{CDN}/covers/studios/{slug}.webp"


def n3_url(name: str) -> str:
    """`studios__cover__marvel` -> collections/studios/cover/marvel.png"""
    return N3 + name.replace("__", "/") + ".png"


def as_dicts() -> list[dict]:
    return [asdict(s) for s in STUDIOS]
