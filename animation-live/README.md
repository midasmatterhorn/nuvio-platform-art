# Animation live covers

Scheduled refresh for the **15 live Cartoons and Anime collection covers** in
`midasmatterhorn/nuvio-platform-art`.

This package is the publish-side integration of `work/animation-live-refresh`.
It keeps the renderer's exact design and adds a conservative publisher:

- render into a private staging directory;
- validate every rendered file independently;
- keep the previous cover for any folder whose source/render fails;
- install only validated, changed files;
- commit only `animation-live/covers/`;
- rebase onto the latest `origin/main`, retry safely, and never force-push.

Both Nuvio profiles consume this one shared English URL set. No Turkish or
per-profile animation variant is generated here, and no profile is modified by
this package.

## Install into the public repository

Copy these two entries to the root of
`midasmatterhorn/nuvio-platform-art`:

```text
.github/workflows/animation-live.yml   -> .github/workflows/animation-live.yml
animation-live/                        -> animation-live/
```

For example, from a checkout of the public repository:

```sh
mkdir -p .github/workflows
cp /path/to/package/.github/workflows/animation-live.yml \
   .github/workflows/animation-live.yml
cp -R /path/to/package/animation-live ./animation-live
```

Then ensure the existing encrypted repository secret **`NUVIO_TMDB_API_KEY`**
is available (the same secret used by `live-platforms.yml`). Do not add a TMDB
key to a file. The workflow exposes the secret to the render step only, as
`TMDB_API_KEY`.

The package ships `animation-live/covers/` pre-seeded with the current 15
published designs (byte-identical to `cover-audit/`). The first refresh replaces
only files whose poster set actually changed.

### Updating an existing install

Do **not** copy the packaged `covers/` over a live `animation-live/covers/` on an
upgrade; that would roll the artwork back to the package seed. Copy the code,
assets, reference and tests only, for example:

```sh
rsync -a --exclude 'covers/' package/animation-live/ ./animation-live/
cp package/.github/workflows/animation-live.yml .github/workflows/animation-live.yml
```

## Published paths and shared URLs

All 15 files live under `animation-live/covers/` on `main`:

| Collection | Folder | Stable shared URL |
| --- | --- | --- |
| Cartoons | Morning cartoons | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-morning-cartoons.jpg` |
| Cartoons | Disney | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-disney.jpg` |
| Cartoons | Nickolodeon | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-nickolodeon.jpg` |
| Cartoons | Cartoon Network | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-cartoon-network.jpg` |
| Cartoons | Adult Animation | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-adult-animation.jpg` |
| Cartoons | NICKTOONS | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-nicktoons.jpg` |
| Cartoons | DISNEY XD | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-disney-xd.jpg` |
| Cartoons | TV Tokyo | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-tv-tokyo.jpg` |
| Cartoons | Teletoon | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/cartoons-teletoon.jpg` |
| Anime | Discover Anime | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/anime-discover-anime.jpg` |
| Anime | Shonen & Action Anime | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/anime-shonen-action-anime.jpg` |
| Anime | Studio Spotlight | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/anime-studio-spotlight.jpg` |
| Anime | Isekai & Fantasy Sagas | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/anime-isekai-fantasy-sagas.jpg` |
| Anime | Slice of Life & Romance | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/anime-slice-of-life-romance.jpg` |
| Anime | Sports & Competition Anime | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/animation-live/covers/anime-sports-competition-anime.jpg` |

The current profiles still point at commit-pinned `cover-audit/...` URLs. Moving
both profiles to these stable URLs is a **one-time manual profile change owned
by the profile worker**; this package does not write profile data. Until that
change is made, the scheduled commits keep `animation-live/covers/` ready but
clients continue to read the old pinned URLs.

`urls.json` contains the same 15 rows in machine-readable form for the profile
worker, including each current commit-pinned `cover-audit` URL as
`previous_url`.

## Schedule and serialization

`.github/workflows/animation-live.yml` runs:

- every 12 hours at `00:17` and `12:17` UTC (`17 */12 * * *`);
- on `workflow_dispatch`, with `dry_run` and `require_all` inputs.

It joins the existing shared concurrency group:

```yaml
concurrency:
  group: nuvio-public-art-writes
  cancel-in-progress: false
```

`live-platforms.yml` and `refresh-catalogs.yml` already use this group, so their
publishing jobs cannot overlap with this one. `kitchen-covers.yml` uses its own
`kitchen-covers` group and is **not** serialized with these jobs. Fixing that
requires editing a file owned by another worker, so this package only documents
it.

GitHub Actions can delay scheduled runs and can disable a schedule after long
repository inactivity; a manual dispatch re-enables it. Every run is idempotent.
If `main` is branch-protected, allow the GitHub Actions bot to push (the existing
publishing workflows already rely on this) or the final push will be rejected.

## What changes and what does not

Kept exactly (proved by the copied `verify-reproduction` command and tests):

- 1400x788 canvas, per-folder palette, white/colour scrim, 270x370 tiles,
  radius 14, 13° rotation, four-column offsets/skew and JPEG quality 92;
- original label typography/layout or official network logo, tint and position;
- the original title manifest and live source filters.

Replaced only:

- the twelve poster tiles, newest released first, bounded by today.

The packaged seed files in `covers/` were byte-identical to
`reference/current/` at package build time, and `reference/current/` is
byte-identical to the currently published `cover-audit/` set. After the first
refresh, `covers/` is expected to differ while `reference/current/` stays as the
immutable reproduction baseline.

## Failure behaviour

1. A folder that cannot produce twelve distinct released posters writes **no
   file** for that folder.
2. The publisher validates all rendered files. Missing files are treated as
   failed folders; their previously published file stays untouched.
3. A present but invalid file is a hard error (renderer/validator bug), so the
   whole install aborts before any file is replaced.
4. `--require-all` changes the policy to all-or-nothing: any failed folder aborts
   the publish and no cover is replaced.
5. Installation snapshots all 15 destination files, re-checks them immediately
   before replacement, and rolls back every replaced file if any step fails.
   A concurrently changed destination file aborts the install instead of being
   overwritten.

The default (`require_all` false) keeps a 12-hour schedule useful even when one
TMDB source is temporarily unavailable. A failed folder is reported in the job
summary and the workflow artifact.

## Safety model of the git publisher

`publish_covers.sh` is adapted from `live-platforms/publish_covers.sh`:

1. Only runs from `main`.
2. Refuses local commits not already on `origin/main`.
3. Refuses symlinked covers, symlinked directories and tracked symlink entries.
4. Runs the independent validator (`validate_covers.py`) before staging.
5. Stages only `animation-live/covers/`; refuses deletions, unexpected paths,
   pre-staged files outside that directory, modified tracked files outside it,
   and untracked files outside it.
6. Creates a commit only when cover bytes changed.
7. Fetches and rebases onto the latest `origin/main` before each push.
8. Never force-pushes. A rebase conflict aborts, preserves concurrent work, and
   leaves the publisher's commit local.
9. If another run already published identical bytes, the rebased commit becomes
   empty and the run exits successfully without pushing.

## Credentials and private files

- The workflow reads only `secrets.NUVIO_TMDB_API_KEY` and only the render step
  receives it, as `TMDB_API_KEY`.
- The key is never echoed, written to a report/status/artifact, or placed in a
  URL cache filename.
- No `.env`, private key, token, profile export, or machine settings file is
  included. `.gitignore` excludes runtime caches and common credential files.
- The vendored folder IDs, labels and TMDB source filters are required to
  identify the same 15 folders and select posters. They contain no token, key,
  watch history, or profile export.
- Tests scan the production files for credential-shaped strings and private
  file names.

## Local commands

```sh
# Install the only runtime dependency.
python3 -m pip install --requirement animation-live/requirements.txt

# Offline tests, including the git publisher and concurrency simulation.
python3 -m unittest discover -s animation-live/tests -v

# Prove the current 15 covers reproduce byte-for-byte (offline).
python3 animation-live/animation_covers.py verify-reproduction \
  --report /tmp/reproduction-report.json

# Render, validate and install (needs TMDB_API_KEY).
TMDB_API_KEY=... python3 animation-live/publish_covers.py \
  --output-dir animation-live/covers \
  --report /tmp/refresh-report.json \
  --status /tmp/publish-status.json

# Render and validate without modifying the published files.
TMDB_API_KEY=... python3 animation-live/publish_covers.py \
  --output-dir animation-live/covers --check

# Install an already-rendered directory (tests/manual review).
python3 animation-live/publish_covers.py \
  --staging-dir /tmp/rendered --output-dir animation-live/covers

# Prefer an explicit key file over a literal in shell history:
python3 animation-live/publish_covers.py \
  --api-key-file /secure/path/tmdb.key --output-dir animation-live/covers

# Independent file gate.
python3 animation-live/validate_covers.py animation-live/covers

# Commit and push only changed covers (from main, clean tree).
bash animation-live/publish_covers.sh
```

## Tests included

The renderer's original test suite is copied unchanged and still proves:

- configuration/source/title parity with the vendored live data;
- exact tile geometry, 1400x788 output, deterministic rendering;
- label overlays render without the macOS font;
- only poster-tile pixels change between poster sets;
- all 15 current covers reproduce byte-for-byte from vendored inputs;
- API errors and tracebacks never contain the key.

`tests/test_publish.py` adds:

- the immutable reference set matches its recorded current-design hashes, and
  the mutable `covers/` set remains valid after refreshes;
- the independent validator rejects missing, wrong-size, non-JPEG, tiny,
  unexpected, and symlinked files;
- one changed cover installs without touching the other 14;
- a failed folder keeps its old file, and `--require-all` aborts cleanly;
- the real install path plus the real git publisher complete end-to-end: one
  changed cover is committed and one failed folder keeps its old bytes;
- a concurrent destination change aborts without overwriting;
- a simulated install failure rolls back every replaced file;
- the key never appears in status/report output and no private files exist;
- real git publishing against a temporary **bare local** origin:
  - only the changed cover is committed;
  - no-op runs create no commit;
  - non-main branches, deletions, symlinks, modified/untracked/pre-staged
    unrelated files are refused;
  - a concurrent unrelated push is preserved;
  - concurrent changes to different covers both survive;
  - a same-cover conflict fails without force-pushing;
  - an identical concurrent change becomes an idempotent no-op;
- workflow static checks: 12-hour cron, shared concurrency group, secret usage,
  test/proof ordering, no force push, main-only publish gate.

The git tests use `git init --bare` in a temporary directory. They never contact
GitHub or any real remote and never push to production.

## Limitations

- **Profile URL switch is manual.** The scheduled job cannot make clients read
  the new paths; both profiles must be updated once to the shared URLs above.
- **Client cache invalidation is not solved.** A stable `main` URL does not prove
  that Nuvio refreshes its image cache on desktop, phone and TV. Verify each
  device; GitHub's raw CDN may also serve a cached copy briefly after a push.
- **`kitchen-covers.yml` is not in the shared concurrency group.** It can still
  overlap. Changing it is outside this package.
- **English is metadata-level.** The renderer requests `en-US` metadata and the
  default TMDB poster; pixels are not OCR-checked. A textless or untagged poster
  can still contain unverified text. The stricter `en`-tagged image gate used by
  `live-platforms/` is not applied here because it would change the established
  animation poster-selection behaviour.
- **TMDB is the only artwork source.** If TMDB changes a primary poster, the
  rendered cover changes. The offline reproduction proof uses vendored baseline
  bytes and remains deterministic.
- **The 12-hour schedule is best-effort.** GitHub can delay or disable scheduled
  runs; a manual dispatch recovers.
- **Pillow is pinned to 13.0.0.** Upgrade only with regenerated golden fixtures;
  JPEG bytes can differ across Pillow/libjpeg builds.
- **CI fails closed.** If the byte-for-byte reproduction test or the independent
  validator fails on the runner, nothing is committed. A platform-specific JPEG
  encoding difference is therefore a blocked publish, not a bad publish.
- **No profile, Nuvio, or upload API is touched.** This is a repository
  publisher only.
- **No push is performed by tests.** Real publication happens only in the
  workflow on `main` with the repository secret.

## Coordination

This package was built in `work/animation-publish-integration` only. It copies
the renderer and assets read-only from `work/animation-live-refresh` and models
the publisher on `work/nihal-public-art/live-platforms/publish_covers.sh`; no
file under either directory was modified. Copy the packaged files into the
public repository only after review.
