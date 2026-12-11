# Studio covers — live refresh (14 covers, every 12h)

Publishes the 14 English studio covers to
`covers/studios/<slug>.webp` in **midasmatterhorn/nuvio-platform-art** on the
default branch (`main`). Served at:

```
https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/covers/studios/<slug>.webp
```

The workflow (`.github/workflows/studio-live.yml`) runs at **00:13 and 12:13
UTC** and shares the repository-wide writer lock `nuvio-public-art-writes` with
the other publishing workflows, so two jobs never race commits.

## What a run does

1. Verifies the vendored pinned originals, labels and mask geometry.
2. Asks TMDB discover for each studio company's newest **released** titles
   (query `primary_release_date.lte` / `first_air_date.lte`, response
   `release_date` / `first_air_date`), keeps 18 unique real posters, drops
   future, undated, poster-less, duplicate and non-relative poster rows.
3. Downloads the posters, validates them as portrait JPEGs.
4. Renders the poster wall and replaces only the proven poster-interior mask
   of the pinned cover. Logo, English label, 2 px frame and gaps stay
   byte-identical.
5. Validates every staged cover independently at 8x, installs atomically, and
   keeps any studio whose source is short, bad or unverified byte for byte.
6. Publishes only `covers/studios/*.webp` with a guarded, non-force push.

Exit codes: `0` success (at least one refreshed), `1` nothing refreshed,
`2` hard error / sync refused, `3` independent validation failed.

## Triggers and gates

| Condition | Result |
| --- | --- |
| Fewer than 18 usable released titles | that cover is preserved |
| Poster 404 / not JPEG / implausible size | that cover is preserved |
| TMDB API/auth/network error | whole run aborts, nothing written |
| Mask invariant or WebP round-trip failure | whole run aborts, nothing written |
| Staged cover fails the 8x independent audit | whole run aborts, nothing written |
| Zero covers refreshed | job fails, nothing written |
| Some refreshed, some preserved | only verified refreshed files installed |
| Post-sync set is not exactly 14 regular WebPs | job fails, no publish |
| Dirty tree, symlink, deletion, unexpected path | publish script refuses |

`workflow_dispatch` accepts `dry_run` (default `false`): a dry run renders,
validates and uploads the artifact but writes no cover.

## Required secret

Repository → Settings → Secrets and variables → Actions →
`NUVIO_TMDB_API_KEY` (the same TMDB v3 key the other published-art workflows
use). The workflow refuses to run without it and never prints it.

## Manual check

1. Actions → **Refresh studio covers (12h)** → Run workflow with
   `dry_run = true`. Confirm the summary reports 14 covers, refreshed/preserved
   counts and the newest release dates; confirm no file is written.
2. Run with `dry_run = false`. Confirm the commit touches only
   `covers/studios/*.webp`, then fetch one raw URL.
3. Re-run `studio-live/tests` after any mask re-vendor.

## Limits

* Only poster interiors change. An upstream redesign of frame, label or mark
  is not picked up.
* The 18 newest released titles are not "trending"; sparse studios show older
  releases by design.
* GitHub delays or disables schedules on quiet public repositories. The job
  commits only changed covers; re-enable the schedule if it stops.
* This workflow never edits a Nuvio profile, never calls a Nuvio API and never
  force-pushes.
