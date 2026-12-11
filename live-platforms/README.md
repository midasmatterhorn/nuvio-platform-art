# Shared live platform covers — New Releases reference layout

Scheduled refresh for the five platform covers (BBC, ITV, Channel 4, AMC, FX).
Both Nuvio profiles consume this one shared English artwork set; no separate
Turkish or per-profile image set is generated. Nuvio profile UI and metadata are
not touched by this package.

This directory is self-contained: the generator reads its configuration, logos
and geometry from here, and the tests use checked-in fixtures, so the workflow
works in a standalone checkout of `nuvio-platform-art`.

## Layout

Every cover now matches the approved New Releases reference
(`platforms-live/covers/folder-np-new.png`) instead of the old 13-degree
collage:

| Property | Value |
| --- | --- |
| Canvas | 1400x788 (2x the 700x394 reference) |
| Wall tilt | -21.9 degrees |
| Prominent slots | four, pinned to the reference rectangles |
| Left treatment | dark left-to-right gradient, soft corner falloff |
| Brand layer | authentic platform logo at LEFT MIDDLE, real brand colour |
| Label | none — the reference "New Releases" text and accent dot are not drawn |

The four prominent slots use the exact rectangles proved in
`work/decade-mask-proof/checks/edge_geometry.json` and pinned in
`platforms-live/config/geometry.json`:

| Slot | Reference rectangle (1x, rectified space) | Poster rank |
| --- | --- | --- |
| robin | 352.5, 201.7, 501.0, 424.5 | 1 (newest) |
| dracula | 514.8, 265.0, 677.5, 488.4 | 2 |
| disney | 352.5, 439.0, 501.0, 685.0 | 3 |
| snow | 352.3, -35.0, 500.9, 187.9 | 4 |

The rest of the wall is the same -21.9 degree lattice filled with the remaining
selected posters, so the wall reaches the right and bottom edges exactly like the
reference. No generated art is used: every tile is real TMDB poster artwork.

Brand colours:

| Platform | Logo asset | Colour |
| --- | --- | --- |
| BBC | `assets/BBC.png` | `#FFFFFF` |
| ITV | `assets/ITV.png` | `#DEEB52` (ITVX lime) |
| Channel 4 | `assets/Channel-4.png` | original asset green (`#AAFF89`) |
| AMC | `assets/AMC.png` | `#FFC72C` (AMC gold) |
| FX | `assets/FX.png` | `#FFFFFF` |

The logo box is 430x190 at 1400x788, anchored at x=76 and vertically centred,
matching the established live-platform card read.

## Published paths and stable URLs

`covers/` holds the five shared English covers. Both profiles point at the same
five URLs:

| Platform | Shared URL |
| --- | --- |
| BBC | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/BBC.jpg` |
| ITV | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/ITV.jpg` |
| Channel 4 | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/Channel-4.jpg` |
| AMC | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/AMC.jpg` |
| FX | `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/live-platforms/covers/FX.jpg` |

Output paths are unchanged. `main` keeps the same URLs; GitHub's raw CDN may
serve a cached copy briefly. Nuvio's own image cache behaviour is unchanged by
this package.

## Poster selection

For each platform the generator requests the newest released TV air dates or
movie release dates from the configured TMDB network/provider/company sources,
bounded by today. It rejects future, undated, posterless and duplicate results,
then asks TMDB for each title's images and accepts only artwork explicitly
tagged `en`. Untagged (null) and foreign-tagged posters are rejected. It selects
up to 20 unique posters (minimum 12 to replace a cover). The four newest posters
go to the four prominent slots; the rest fill the wall.

Language comes from TMDB's `iso_639_1` metadata; poster pixels are not
OCR-inspected. The package does not update Nuvio profiles or their metadata.

## Scheduled workflow

`.github/workflows/live-platforms.yml` is unchanged:

- every 12 hours at `00:37` and `12:37` UTC (`37 */12 * * *`);
- on `workflow_dispatch`, with an optional `dry_run` input.

It installs `live-platforms/requirements.txt`, runs this package's tests,
refreshes the five covers, runs `validate_covers.py`, uploads an artifact and
publishes only from `main`. The workflow uses the existing encrypted repository
secret `NUVIO_TMDB_API_KEY`, exposed as `TMDB_API_KEY` only to the render step.
The value is never echoed or written to a file.

## Safety model

1. Configuration, logo colours, all five logos and the geometry are validated
   before any request.
2. Symlinked cover files and a symlinked output root are refused before any
   request and again at commit time.
3. Posters are downloaded into a private temporary directory and checked for a
   real JPEG/PNG/WebP payload and sensible dimensions.
4. Every cover is rendered at exactly 1400x788 and validated in memory: the wall
   must reach the right and bottom edges, each prominent slot must hold a visible
   poster, the logo must be at left middle in its brand colour, and no
   "New Releases" label or accent dot may be present.
5. All five covers are rendered first and then committed together with a
   rollback journal. A failed query, download, decode, render, layout gate or
   commit leaves every previous file in place.
6. `validate_covers.py` independently repeats the file, geometry, logo and label
   gates over the five on-disk files immediately before publish.
7. Only `live-platforms/covers/` is staged. The publish script refuses
   symlinked paths, other paths, deletions and force-pushes, and rebases onto the
   latest `origin/main` before each push attempt.

If any step fails, the previously published images remain in the repository.

## Local run

```sh
export TMDB_API_KEY='...'   # keep it out of shell history if possible
python3 live-platforms/refresh_covers.py --output-dir live-platforms/covers
python3 live-platforms/validate_covers.py live-platforms/covers
```

Install the runtime dependency with:

```sh
python3 -m pip install --requirement live-platforms/requirements.txt
```

Pillow is pinned because the tests assert pixel geometry. Upgrade Pillow only
together with re-run geometry tests.

## Tests

```sh
python3 -m unittest discover -s live-platforms/tests -v
```

`tests/fixtures/expected/` still holds the old 13-degree golden JPEGs. No test
references them after this change and they can be deleted during deployment.

The suite includes:

- the four slot masks against the checked-in New Releases reference masks
  (IoU >= 0.97, bounding boxes within 1 px);
- a marker-poster render proving rank 1-4 actually paint the four pinned slots;
- wall coverage gates that reject a black right or bottom edge (the previous
  affine regression);
- left-middle logo position and brand-colour proof for all five platforms;
- a label detector that catches the reference accent dot and text if drawn;
- source IDs, the single shared profile, newest-first sizing, the 20/12 poster
  rules, English-only image queries and rejection of untagged/foreign art;
- API, image, render and commit failures leaving previous covers unchanged;
- the independent `validate_covers.py` rejecting missing, wrong-size, symlinked,
  black-edged, label-dotted, logo-less and flat-slot covers.
