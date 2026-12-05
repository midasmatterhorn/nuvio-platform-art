# Decades live — shared English decade covers

Scheduled refresh for the ten Nuvio `Decades` folder covers (`folder-dc-1930` …
`folder-dc-2020`). Weekly TMDB trending posters replace only the four verified
poster tiles; the rest of each original cover — layout, left column, baked fade,
title block and typography — is preserved pixel-for-pixel. A decade without
enough qualifying posters keeps the **last successfully published cover**,
copied byte-for-byte and re-validated; it never reverts a previously refreshed
cover. The **original design cover** is used only at bootstrap, or when the
published cover is missing or fails validation.

The refresh entry point does not edit a Nuvio profile, call a Nuvio API, commit
or push, and it never writes credentials. Git publication is isolated in
`publish_covers.sh`, which the workflow calls only on `main`.

## Published paths and stable URLs

One PNG per decade, 700 × 394, lossless. Replaced covers need lossless PNG to
prove that pixels outside the masks are unchanged, and one extension keeps the
URLs stable whether a decade is replaced or preserved.

| Decade | File | URL |
|---|---|---|
| 1930s | `decades-live/covers/folder-dc-1930.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-1930.png` |
| 1940s | `decades-live/covers/folder-dc-1940.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-1940.png` |
| 1950s | `decades-live/covers/folder-dc-1950.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-1950.png` |
| 1960s | `decades-live/covers/folder-dc-1960.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-1960.png` |
| 1970s | `decades-live/covers/folder-dc-1970.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-1970.png` |
| 1980s | `decades-live/covers/folder-dc-1980.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-1980.png` |
| 1990s | `decades-live/covers/folder-dc-1990.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-1990.png` |
| 2000s | `decades-live/covers/folder-dc-2000.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-2000.png` |
| 2010s | `decades-live/covers/folder-dc-2010.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-2010.png` |
| 2020s | `decades-live/covers/folder-dc-2020.png` | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/decades-live/covers/folder-dc-2020.png` |

Both profiles (`baran`, `nihal`) should point at the **same ten URLs**. Setting
them is a manual profile change and is intentionally out of scope here.

The package ships a bootstrap `covers/` set: each PNG is a lossless,
pixel-identical encoding of the original design cover in `originals/`, recorded
in `originals/manifest.json`. The first refresh replaces only the decades whose
trending selection qualifies; after that, `covers/` is the live published set
and its bytes change when a decade is replaced. The tests rebuild a bootstrap
from `originals/` instead of assuming the live tree is still bootstrap.

`refresh.py` reads that same live `covers/` directory while it renders. When a
decade cannot be refreshed it copies the existing file to staging verbatim, so
the next install sees no byte change for that decade and a sparse trending week
can never downgrade a composite back to the original design cover.

## Selection contract

- Source is **only** TMDB `/trending/all/week`; `fallback` is always `none`.
- No popularity, discover, top-rated, now-playing, upcoming or new-release call
  exists in the vendored selector or this package.
- A poster must be language-tagged `en`; untagged and foreign posters are
  skipped, never substituted.
- Both profiles are forced to the same English list and asserted identical.
- Twelve qualifying titles are required per decade. If fewer qualify, that
  decade is preserved and no other decade is affected.
- Of the twelve, the first four in trending order fill `snow → robin →
  dracula → disney`. Only those four slots are rendered.
- Nothing is backfilled from another source and nothing is popular-fallback.
  A sparse decade keeps the cover already published; only a bootstrap run with
  no published cover uses the original design art.

## Preservation contract

For a decade that cannot be refreshed, in order:

1. the file `covers/folder-dc-YYYY.png` is read and **not decoded/re-encoded**;
2. it must be a regular, non-symlinked PNG of exactly 700 × 394;
3. every pixel outside the four verified masks and inside the baked fade must
   equal the original design cover, and original title pixels must not fall in
   a mask;
4. when 1–3 pass, those exact bytes are written to staging and later installed
   (they are already the published bytes, so the install is a no-op);
5. when the file is missing or fails 2–3, the original design cover is
   transcoded losslessly and used, with the rejection reason in the run report.

The install layer also re-checks the observed hash of every reused cover, so a
concurrent writer cannot be overwritten by a stale preserved copy. That check
aborts the run; it does not publish anything.

## Layout guarantee

The verified geometry from `work/decade-mask-proof` is vendored in
`proof/masks/` and reproduced from first principles in `decades_live/masks.py`:

| Slot | Region | Shared mask px | 1970 px |
|---|---|---:|---:|
| snow | top-centre short tile | 11,304 | **10,577** |
| robin | centre large tile | 33,032 | 33,032 |
| dracula | right large tile | 36,294 | 36,294 |
| disney | bottom-centre tile | 14,428 | 14,428 |
| union | | **95,058** | **94,331** |

The 1970s Snow bottom is the single verified per-cover fix (`183.0` instead of
`187.9`). The left column and baked fade are never written. A composite is
rejected before publication if one pixel outside the masks or inside the fade
zone differs, or if original title pixels fall inside a mask.

## Install

1. Copy `decades-live/` to the repository root.
2. Copy `.github/workflows/decades-live.yml` to `.github/workflows/`.
3. Confirm the repository secret `NUVIO_TMDB_API_KEY` exists (the workflow maps
   it to `TMDB_API_KEY` only for the refresh step).
4. Commit the package and workflow. The first scheduled run starts from the
   checked-in bootstrap covers.
5. To exercise it immediately, run **Actions → Refresh decade covers → Run
   workflow** with `dry_run: true`; then run without it to publish.

The workflow runs every 12 hours at `00:47` and `12:47` UTC
(`47 */12 * * *`) and can be dispatched manually. It uses concurrency group
`nuvio-public-art-writes`; the other art workflows in the repository should use
the same group so their publishing jobs cannot overlap. Even without a shared
group — the existing catalog job uses its own — a simultaneous push cannot
overwrite remote work: this job fetches and rebases before each retry, or aborts
if the same file genuinely conflicts.

## Safety model

1. Offline tests run before any network access; the pinned selector and config
   hashes are verified at load time.
2. The API key is read from the environment only, never from a CLI argument, and
   every report is scanned for the key, `api_key` and `bearer` before writing.
   Tracebacks are redacted.
3. Posters are downloaded only from `https://image.tmdb.org/t/p/…`, capped at
   12 MB, and validated as portrait, non-blank, decodable images.
4. All ten covers are rendered into a private staging directory first. A
   decade that fails any check keeps its last valid published cover byte-for-
   byte (or the lossless original only at bootstrap); failures never abort other
   decades and never revert a previously refreshed cover.
5. An independent verifier re-checks the staged tree against the original
   covers without trusting the summary: exact file set, dimensions, masks, fade,
   titles, actions and hashes.
6. Installation snapshots destination hashes, aborts if a file changed during
   the run, writes atomically, and rolls back every replaced file on failure.
   The published tree is verified again after install; a failure restores the
   backup.
7. `publish_covers.sh` stages only `decades-live/covers/folder-dc-YYYY.png`,
   refuses symlinks, deletions, unexpected paths, staged changes outside the
   cover directory and a dirty tree elsewhere. The index is restored if a later
   check refuses.
8. Publication fetches and rebases onto `origin/main` before each of three push
   attempts and never force-pushes. A conflict aborts, leaving concurrent remote
   work intact.

## Local run and tests

```sh
python3 -m venv .venv
.venv/bin/pip install -r decades-live/requirements.txt

# Offline suite (94 tests, fixtures only, no key needed)
.venv/bin/python -m unittest discover -s decades-live/tests -v

# Validate the checked-in published set
.venv/bin/python decades-live/validate_covers.py decades-live/covers

# Full refresh without publishing (needs a real key)
export TMDB_API_KEY='...'
.venv/bin/python decades-live/refresh.py \
  --covers-dir decades-live/covers \
  --report-dir "$PWD/decades-live/reports/latest" \
  --check
```

`refresh.py` writes `selection.json`, `summary.json`, `validation.json` and
`status.json` to the report directory; the workflow uploads them as a run
artifact. Reports are gitignored and never committed.

## Limitations

1. **Live trending was not executed when this package was prepared** (no
   `TMDB_API_KEY` in that environment). Selection, fail-safe rendering,
   verification, installation and git publication were tested offline with the
   deterministic TMDB fake and synthetic poster fixtures; the real transport is the
   same reviewed selector already used by `work/decades-live-refresh`.
2. Sparse decades do **not** revert: 1930s and 1940s normally keep whatever
   cover is already published (bootstrap original until a qualifying week).
   A decade that was replaced earlier keeps that composite when it later drops
   below the threshold. The original design cover is used only when no valid
   published cover exists (bootstrap or a rejected file).
3. Only four of the twelve selected titles are placed; the other eight are
   recorded in the run report but unused. Coverage is ~34.5 % of each cover
   (34.2 % on 1970s), not the whole collage. See
   `work/decades-preservation-fix/README.md` for the evidence on why the
   remaining tiles cannot be added with the current verified masks.
4. Posters are centre-cropped to each tile’s aspect. Unusually wide or tall
   posters can lose edge text; validation rejects only non-portrait, blank,
   undersized or undecodable images.
5. Mask edges inherit the proof’s ±1–2 px JPEG/rounded-corner uncertainty;
   outside-mask equality is byte-exact.
6. The published format is PNG. A downstream JPEG conversion would recompress
   every pixel and invalidate the outside-mask guarantee.
7. The 1970s Snow fix is the only per-cover geometry change; all other covers
   share the same four masks.
8. The original bootstrap PNGs are pixel-identical to the original JPEGs but
   not byte-identical files. The originals are retained under `originals/` for
   provenance and verification; replaced live covers stay PNG and keep the
   outside-mask guarantee.
9. GitHub can delay scheduled runs, and disables schedules after long repository
   inactivity; a manual dispatch re-enables it. The job is idempotent.
10. `raw.githubusercontent.com` may serve a cached copy briefly after a push, and
    Nuvio’s own image cache may not refresh immediately. This package cannot
    force CDN or client cache invalidation.
11. TMDB artwork and trending order change over time, so a later run can select
    different titles and different poster images.
12. Poster and design artwork remains the property of its respective owners.
13. The Nuvio profile is not modified. Pointing both profiles at the ten URLs
    above is a manual step.
14. Publishing assumes `main` accepts a push from `github-actions[bot]`.
    Branch protection or a required-review rule that blocks the bot will make
    the publish step fail; the covers stay unchanged on the remote.
