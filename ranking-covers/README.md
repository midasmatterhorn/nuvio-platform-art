# Shared ranking covers (Rotten Tomatoes + Metacritic)

Twice-daily refresh of the two shared English critic-ranking collection covers
in the public artwork repository. Both profiles consume the same two JPEGs; no
Turkish or per-profile variant is generated here.

## Published paths

| Cover | Repository path | Kind |
| --- | --- | --- |
| Rotten Tomatoes | `new-popular/rotten-tomatoes-v1.jpg` | 1400×788 JPEG, quality 93 |
| Metacritic | `new-popular/metacritic-v1.jpg` | 1400×788 JPEG, quality 93 |

These are the existing authored paths, so installing this package does not add
new artwork files or change any other asset.

## Sources

| Cover | Source at runtime |
| --- | --- |
| Rotten Tomatoes | the repository's live `verified-catalogs/catalog/movie/rt-top-250.json` (catalog `rt-top-250`, addon `com.nuvio.verifiedcurations`) |
| Metacritic | the live addon catalog `wl-e81a30bd-d39b-4dda-8870-47737bfc04d8-movie` from `com.stremlist.a41c568a2092365e` |

The Rotten Tomatoes catalog is **read from the checkout on every run**. It is
maintained by `refresh-catalogs.yml` in the same repository, so a newer catalog
is picked up by the next cover run. No snapshot is vendored in this package, and
a cover rendered from an older catalog is refused at publish time.

The Metacritic manifest endpoint can embed a private key. Its URL is read only
from the repository secret **`NUVIO_STREMLIST_MANIFEST_URL`**, held in memory,
never printed, and never written to a report, fixture or workflow. If it is
missing, the run fails before changing any cover.

TMDB is the authenticated release/type authority for titles the source dates
with a year only. Its key is read only from **`TMDB_API_KEY`** in the
environment; the repository secret **`NUVIO_TMDB_API_KEY`** is mapped to it (the
same secret the other published-art workflows use). It is held in memory, never
printed and never written to a report. Without it, same-year year-only titles
are excluded conservatively instead of being assumed released.

## Design

The poster wall matches the live collection-cover reference family
(`folder-np-new.png`, `trending-now.jpg`, `folder-np-top.png` and the English
decade covers):

| Property | Reference | This package |
| --- | --- | --- |
| Tile edges | -21.9° (measured -22.0°) | PIL rotate +21.9° |
| Tile | 2:3, 148.5×222.8 at 700w | 297×446 |
| Corner radius | 8 px at 700w | 16 px |
| Grid | 4 columns × 3 rows, staggered | same |
| Column pitch / stagger | 162.3 / 63.3 px at 700w | 348.4 / 126.6 px vectors |
| Row pitch | 236.7 px at 700w | 439.2 px vector |
| Title baseline | 87.3% of canvas height | last line at 87.3% |

The canvas (1400×788, `#0c0c0c`), left scrim, orange dot, Avenir Next Heavy
title typography and JPEG encoder settings are retained from the previous
ranking design. The title is bottom-anchored from committed grayscale glyph
masks, so Linux/CI does not need the proprietary Avenir Next font at runtime.
The dot is centred on the first title line, as in the reference.

Geometry provenance and the measured values are in
`fixtures/reference-contract.json` and in the task report at
`../REPORT.md`. Only the twelve poster tiles per cover change between runs.

## Selection rule

For each source independently:

1. Keep only entries the source dates through `released` or `releaseInfo`. A
   year inside a title is **never** used as release evidence.
2. Reject explicit future dates and future years. A source day at or before the
   run date is accepted; a past year is necessarily released.
3. A current-year year-only entry is ambiguous. With an authenticated TMDB
   lookup it is kept only when TMDB returns exactly one movie record (never a
   TV record), status `Released`, and an exact release date not in the future.
   Without TMDB, or without that proof, the entry is excluded.
4. Reject entries explicitly typed as anything but `movie`. When TMDB is
   configured, each selected entry without an explicit movie type is confirmed
   as a movie; a TV/series match is dropped and the next candidate is used.
5. Reject entries without an id, name, or http(s) poster.
6. Deduplicate by source id and poster URL.
7. Newest first by verified date (year-only past entries by year); ties keep
   source order.
8. Take 12. Fewer than 12 usable titles fails the run; posters are never padded
   or repeated. Selections are always existing members of the source ranking;
   nothing is imported from TMDB.

## Safety model

1. Both covers render fully in memory first; files are replaced atomically only
   if both succeed. Any source, download, decode or render failure leaves every
   existing cover untouched.
2. `refresh.py verify` checks the outputs, hashes, dimensions, detail, report
   integrity, live-catalog binding, selection membership, verified release
   ordering/type and secret hygiene.
3. `validate_covers.py` is an independent pre-publish gate over the exact files
   and the current live catalog.
4. `publish_covers.sh` runs only on `main`, refuses symlinks, deletions,
   unexpected paths and any dirty or untracked file outside the two covers,
   snapshots/restores the git index on refusal, and commits only:
   `new-popular/rotten-tomatoes-v1.jpg` and `new-popular/metacritic-v1.jpg`.
5. It fetches and rebases onto the latest `origin/main` before each of up to
   three push attempts. It **never force-pushes**. If another writer changed a
   cover, the rebase aborts and that writer's bytes stay on the remote.
6. If a concurrent catalog refresh makes the rendered covers stale, the
   post-rebase validation aborts the push; the next scheduled run rebuilds from
   the new catalog.
7. The workflow joins the existing `nuvio-public-art-writes` concurrency group
   with `cancel-in-progress: false`, so it cannot overlap the platform-cover or
   catalog jobs.
8. It never calls a Nuvio API, edits a profile, uploads to Nuvio, or changes
   `verified-catalogs`.

## Workflow

`.github/workflows/ranking-covers.yml`:

- runs every 12 hours at 00:07 and 12:07 UTC (`7 */12 * * *`);
- supports `workflow_dispatch` with a `dry_run` boolean;
- installs Pillow, runs the offline tests, `reproduce`, `check-sources`,
  `refresh`, `verify` and `validate_covers.py` before any commit;
- uploads both covers and the evidence reports as an artifact;
- publishes only from `main` and only when `dry_run` is false;
- uses `secrets.NUVIO_STREMLIST_MANIFEST_URL` only for the private addon and
  `secrets.NUVIO_TMDB_API_KEY` (exposed as `TMDB_API_KEY`) only for release/type
  verification; both are passed as environment values and never echoed.

## Local run

```sh
python3 -m pip install --requirement ranking-covers/requirements.txt

# prove the design layer against the committed golden renders
python3 ranking-covers/refresh.py reproduce \
  --report-dir /tmp/ranking-reports --scratch-dir /tmp/ranking-scratch

# validate the vendored folder map and the live catalog in this checkout
python3 ranking-covers/refresh.py --repo-root . check-sources \
  --report-dir /tmp/ranking-reports

# private addon URL, only in the environment
export NUVIO_STREMLIST_MANIFEST_URL='…'

# optional but recommended: authenticated TMDB release/type verification
export TMDB_API_KEY='…'

python3 ranking-covers/refresh.py --repo-root . refresh \
  --report-dir /tmp/ranking-reports

python3 ranking-covers/refresh.py --repo-root . verify \
  --report-dir /tmp/ranking-reports

python3 ranking-covers/validate_covers.py --repo-root . \
  --report-dir /tmp/ranking-reports

RANKING_REPORT_DIR=/tmp/ranking-reports bash ranking-covers/publish_covers.sh
```

Reports default to a temporary directory so a local run cannot dirty the
checkout. Report directories inside `new-popular/` are refused.

Optional: `--today YYYY-MM-DD` fixes the release cut-off for a reproducible run.
`--text-mode mask|font|auto` selects the title renderer; the default is `auto`.

Maintenance: `python3 ranking-covers/refresh.py build-masks` regenerates the
title masks on macOS if the title strings or Pillow version change. There is no
build-time network dependency.

## Tests

```sh
python3 -m unittest discover -s ranking-covers/tests -v
```

81 offline tests cover:

- the audited reference contract: 2:3 tiles, 21.9° rotation, 4×3 staggered grid,
  87.3% title baseline, canvas, scrim, dot and mask anchoring;
- title masks vs. direct Avenir Next rendering, and safe failure when both are
  missing;
- newest-first verified selection: title years ignored, current-year year-only
  titles excluded without proof, TMDB day/status/movie-type rules, future
  rejection, deduplication, stable ties and the insufficient-source failure;
- live repository catalog resolution: path confinement, traversal rejection,
  symlink rejection, catalog-id match;
- refresh writing exactly one English set at the two published paths,
  all-or-nothing failure, refusal to write outside `new-popular/`, and refusal
  to put reports inside it;
- reproduction against the committed golden renders without modifying the
  legacy shipped covers, plus the reference-geometry contract;
- verification passing for a fresh set and rejecting tampered covers, covers
  rendered from a catalog that has since changed, unverified same-year
  selections, or selections that no longer match live-catalog membership;
- the independent validator rejecting stale or unverified covers;
- a clean-copy run from a temporary repository with no sibling files;
- missing-secret safe failure with no output replacement and no token in output;
- real loopback HTTP transport (manifest, catalog, posters) with a fake token in the
  URL that never reaches stdout, stderr or a report; a mismatched manifest fails
  with the previous covers intact;
- real loopback TMDB transport (find + movie details) proving the API key is
  required, TV-only matches are rejected, unreleased/future/undated movies are
  excluded, and the key never reaches an error or report;
- publish simulation against a local bare remote: only the two covers are
  committed, unrelated files are preserved, a concurrent write is rebased over,
  a concurrent cover edit aborts the push, a concurrent catalog refresh aborts
  as stale, untracked or pre-staged unrelated files are refused, the index is
  restored, and no force push exists anywhere;
- a whole-package scan for addon tokens.

## Limitations

1. **Profile URLs are currently pinned to a commit.** The live inventory points
   at
   `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/2fc6f6b/…`.
   Publishing new bytes to `main` does not change those pinned URLs. The owner
   must repoint the two cover/hero URLs at `refs/heads/main` (or another stable
   ref) in Nuvio. This package deliberately does not write Nuvio.
2. **The shared English set is not Nihal's folder cover.** Nihal's folder cover
   URLs currently use `turkish-covers/…`; this package leaves them untouched.
   The two English files serve Baran's covers and both profiles' heroes.
3. **Rotten Tomatoes dates are year-only.** The verified catalog provides
   `releaseInfo: "YYYY"`. A past year is treated as released; a current-year
   entry is kept only with an authenticated TMDB `Released` proof and exact
   date, otherwise it is excluded. Ordering within a past year is still
   year-granular, so "newest" there means newest verified year, not exact day.
4. **TMDB is an external dependency for current-year promotion.** If
   `TMDB_API_KEY` is absent, invalid, rate-limited or lacks a match, same-year
   year-only titles are conservatively excluded; the run can still succeed from
   older verified titles. TMDB outages therefore do not fail a cover, but they
   can keep a just-released current-year title out until a later run resolves
   it. Selected entries without an explicit `type` are TMDB-verified when the
   key is present; without it they rely on the bound movie catalog.
5. **Metacritic's newest is only newest in that list.** The addon's "All-time
   90+" catalog reaches from 2026 back to 2012; it is not a general
   new-release feed.
6. **No live Stremlist test in staging.** The private secret was unavailable, so
   the Metacritic transport was exercised with fixtures and a synthetic catalog.
   The real secret must be set before the first production run.
7. **Title masks are pinned.** They are pixel-identical to Avenir Next Heavy for
   the current titles and `Pillow==13.0.0`. A typography or Pillow upgrade needs
   masks regenerated on macOS.
8. **Poster bytes drift.** TMDB may re-encode the same URL; reproduction bounds
   the Rotten Tomatoes poster delta and proves the design layer exactly.
   Metacritic's CDN bytes reproduced at zero pixels in the shipped run.
9. **No client cache invalidation.** GitHub's raw CDN may serve stale bytes
   briefly, and Nuvio's per-device image cache is unverified. A stable URL is not
   proof that a device refreshed.
10. **No retry inside the render.** A transient poster/CDN failure aborts the
   whole run and leaves the old covers; the next scheduled run retries. Only the
   push loop retries.
11. **Catalog freshness depends on another workflow.** If `refresh-catalogs.yml`
    fails, covers use the last good catalog; this package never fetches or edits
    catalogs.
12. **Schedules can be delayed or disabled.** GitHub may delay busy runs or
    disable a long-inactive schedule; a manual dispatch re-enables it.
13. **Branch protection may block the bot push.** The workflow needs `main` to
    allow GitHub Actions writes. No force push and no bypass are attempted.
14. **Every changed byte adds a commit.** A run whose renders are byte-identical
    exits without a commit. Repository growth is small (two JPEGs per change).
15. **Content is source-trusted.** Posters are decoded and dimension-checked,
    not OCR-inspected for language or content.
