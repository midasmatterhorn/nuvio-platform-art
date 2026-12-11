"""Newest-released poster selection for one studio (fail closed).

Rule (per studio, from the folder's own "Latest" source):
  1. ask TMDB discover for the studio's company id(s), movie or tv type,
     sorted by the source's date field descending;
  2. keep entries with a real release date on or before the run date, an id,
     a non-empty name, and a real TMDB poster path (relative ``/x.jpg``);
  3. drop duplicates by TMDB id and by poster path;
  4. order newest first; ties break on vote count then id (determinism only);
  5. require exactly ``WANT`` unique posters (18). Fewer is an error, never a
     silently repeated wall.

Nothing here sorts by popularity. The ``vote_count`` floor only mirrors the
folder's own source floor (25 movies, 15 series); it is not a ranking.

This module is a corrected, stricter descendant of
``work/studio-live-refresh/selection.py``: the earlier check
``poster.startswith(("http://", "https://"))`` rejected TMDB's real relative
paths, and its 12-poster floor allowed a visibly repeated wall. Both are
fixed here, and the minimum is the full wall (18).
"""
from __future__ import annotations

import datetime as dt

PAGE_SIZE = 20
MAX_PAGES = 4
WANT = 18
MIN_REQUIRED = 18
FLOOR = {"movie": 25, "tv": 15}
SORT = {"movie": "primary_release_date.desc", "tv": "first_air_date.desc"}
DATE_FIELD = {"movie": "primary_release_date", "tv": "first_air_date"}
# TMDB uses the query field name for the .lte filter but returns `release_date`
# / `first_air_date` in each result row. They are not interchangeable.
RESPONSE_DATE = {"movie": "release_date", "tv": "first_air_date"}


class SelectionError(RuntimeError):
    pass


def _valid_date(value: str | None) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _poster_path(value) -> str:
    """Accept only a real TMDB relative poster path; never an absolute URL."""
    path = (value or "").strip()
    if not path.startswith("/") or len(path) < 5:
        return ""
    if ".." in path or "\\" in path:
        return ""
    return path


def fetch_rows(tmdb, studio, today: dt.date) -> list[dict]:
    media = studio.media
    rows: list[dict] = []
    companies = "|".join(str(c) for c in studio.companies)
    for page in range(1, MAX_PAGES + 1):
        data = tmdb.get(
            f"discover/{media}",
            with_companies=companies,
            sort_by=SORT[media],
            **{f"{DATE_FIELD[media]}.lte": today.isoformat()},
            **{"vote_count.gte": FLOOR[media]},
            include_adult="false",
            language="en-US",
            page=page,
        ) or {}
        batch = data.get("results") or []
        rows.extend(batch)
        if len(rows) >= 80 or page >= (data.get("total_pages") or 1):
            break
    return rows


def select(rows: list[dict], today: dt.date, media: str = "movie",
           want: int = WANT, min_required: int = MIN_REQUIRED) -> tuple[list[dict], dict]:
    """Return (selected posters, report). Raises when the source is unusable.

    ``min_required`` defaults to the full wall so an under-filled source can
    never publish a cover with repeated posters.
    """
    date_key = RESPONSE_DATE[media]
    name_key = "title" if media == "movie" else "name"

    seen_ids: set[int] = set()
    seen_posters: set[str] = set()
    usable: list[dict] = []
    rejected = {"future": 0, "no_date": 0, "no_poster": 0, "no_name": 0,
                "duplicate": 0}

    for row in rows:
        rid = row.get("id")
        name = (row.get(name_key) or "").strip()
        poster = _poster_path(row.get("poster_path"))
        released = _valid_date(row.get(date_key))
        if released is None:
            rejected["no_date"] += 1
            continue
        if released > today:
            rejected["future"] += 1
            continue
        if not rid or not name:
            rejected["no_name"] += 1
            continue
        if not poster:
            rejected["no_poster"] += 1
            continue
        if rid in seen_ids or poster in seen_posters:
            rejected["duplicate"] += 1
            continue
        seen_ids.add(rid)
        seen_posters.add(poster)
        usable.append({
            "id": int(rid),
            "title": name,
            "release_date": released.isoformat(),
            "vote_count": int(row.get("vote_count") or 0),
            "poster_path": poster,
        })

    usable.sort(key=lambda r: (r["release_date"], r["vote_count"], r["id"]),
                reverse=True)
    chosen = usable[:want]
    if len(chosen) < min_required:
        raise SelectionError(
            f"only {len(chosen)} usable released titles (need {min_required}); "
            "preserving the last good cover"
        )
    report = {
        "source_rows": len(rows),
        "usable": len(usable),
        "selected": len(chosen),
        "want": want,
        "min_required": min_required,
        "rejected": rejected,
        "newest": chosen[0]["release_date"],
        "oldest_selected": chosen[-1]["release_date"],
        "selection_rule": "release date descending (not popularity)",
    }
    return chosen, report
