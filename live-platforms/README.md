# Shared live platform covers

Scheduled refresh for the five platform collage covers (BBC, ITV, Channel 4,
AMC, FX). Both Nuvio profiles consume this one shared English artwork set; no
separate Turkish or per-profile image set is generated. Nuvio profile UI and
metadata are not touched by this package.

This directory is self-contained: the generator reads its configuration and
logos from here, and the tests use checked-in fixtures, so the workflow works in
a standalone checkout of `nihal-public-art`.

## Published paths and stable URLs

`covers/` holds the five shared English covers. Both profiles should point at
the same five URLs:

| Platform | Shared URL |
| --- | --- |
| BBC | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/BBC.jpg` |
| ITV | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/ITV.jpg` |
| Channel 4 | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/Channel-4.jpg` |
| AMC | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/AMC.jpg` |
| FX | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/FX.jpg` |

The checked-in covers are the current published artwork and seed the first
checkout; the first successful refresh replaces them with strictly `en`-tagged
selections. The URLs are stable on `main`, but GitHub's raw content CDN may serve
a cached copy briefly after a push. Whether Nuvio's own image cache refreshes on
each device still needs to be verified separately; this package does not claim to
solve cache invalidation.

## Poster selection

For each platform, the generator requests the newest released TV air dates or
movie release dates, bounded by today. It rejects future, undated, posterless,
and duplicate-poster results. It then asks TMDB for each title's images and
accepts only artwork explicitly tagged `en`. Untagged (null) and foreign-tagged
posters are rejected, because TMDB also leaves the language empty for art it has
not catalogued. The 12 newest unique English posters are used.

Language comes from TMDB's `iso_639_1` metadata; poster pixels are not
OCR-inspected. The package does not update Nuvio profiles or their metadata.

The rendering code is unchanged: each cover keeps its original 1400x788 layout,
left-side dark scrim, logo position, logo treatment, and colours; only the poster
tiles change. Logo assets are checked in under `assets/`.

## Scheduled workflow

`.github/workflows/live-platforms.yml` runs:

- every 12 hours at `00:37` and `12:37` UTC (`37 */12 * * *`);
- on `workflow_dispatch`, with an optional `dry_run` input.

GitHub Actions can delay scheduled runs, especially at busy times. The workflow
is idempotent, so a late run is harmless. GitHub may also disable a schedule
after a long period of repository inactivity; a manual dispatch re-enables it.
A manual `dry_run` still renders and validates the shared set but skips the
commit and push. Publishing only runs for `main`, so a dispatch from another
branch cannot publish branch work.

The workflow uses the existing encrypted repository secret
`NUVIO_TMDB_API_KEY`. It is exposed to the generator only as `TMDB_API_KEY`;
the value is never echoed or written to a file.

## Safety model

1. The source configuration and all five logos are validated before any request.
2. Symlinked cover files and a symlinked output root are refused before any
   request and again at commit time.
3. Posters are downloaded into a private temporary directory and checked for a
   real JPEG/PNG/WebP payload and sensible dimensions.
4. Every cover is rendered and validated at exactly 1400x788 before it can be
   installed.
5. All five covers are rendered first and then committed to the working tree
   together, with a rollback journal. A failed query, download, decode,
   validation or render leaves every previous file in place.
6. A second, independent validator checks the five on-disk files immediately
   before the publish step, including that each is a regular file rather than a
   symlink.
7. Only `live-platforms/covers/` is staged. The publish script refuses symlinked
   paths, other paths, deletions, and any staged change outside that directory.
   Diff, deletion, and commit-path checks use `git -c diff.renames=false`.
8. A commit is created only when image bytes actually changed. A no-op refresh
   exits without a commit. If a post-staging check refuses, the index is
   restored to its pre-publish state without touching unstaged edits.
9. The publish loop fetches and rebases onto the latest `origin/main` before
   each push attempt. It never force-pushes; a conflict aborts the run and
   leaves concurrent repository work intact. The live-platform and catalog
   workflows share the `nuvio-public-art-writes` concurrency group, so their
   publishing jobs cannot overlap.

If any step fails, the previously published images remain in the repository.

## Local run

```sh
export TMDB_API_KEY='...'   # keep it out of shell history if possible
python3 live-platforms/refresh_covers.py \
  --output-dir live-platforms/covers
python3 live-platforms/validate_covers.py live-platforms/covers
```

Install the runtime dependency with:

```sh
python3 -m pip install --requirement live-platforms/requirements.txt
```

Pillow is pinned because the golden layout fixtures are byte-for-byte renders.
Upgrade Pillow only together with regenerated golden fixtures.

## Tests

```sh
python3 -m unittest discover -s live-platforms/tests -v
```

The suite includes:

- byte-for-byte reproduction of the five golden fixtures from the checked-in
  12-poster fixtures and exact local logo bytes;
- source IDs and the single shared profile definition;
- newest-first date ordering, the no-future-date cut-off, and English-only image
  queries;
- rejection of untagged and foreign posters;
- output of only five covers at the shared root;
- API failure, image failure, corrupt poster data, and simulated commit failure
  leaving previous covers unchanged;
- API errors and tracebacks never containing the key;
- the pre-publish validator rejecting missing files, wrong dimensions, and
  symlinked covers;
- the generator rejecting symlinked cover files and a symlinked output root
  before any request.

The poster fixtures under `tests/fixtures/posters/` are the exact 12 posters per
platform that produced the golden covers under `tests/fixtures/expected/`. They
make the layout regression test independent of the live published files and of
any other workspace folder, so a successful refresh does not invalidate the
tests.
