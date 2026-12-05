# Kitchen launcher covers

Four black cards for the kitchen tablet launcher, one per app: **Nuvio**,
**YouTube**, **YouTube Music** and **Google TV**. Each is `1549x1760` px
(`704x800` CSS px at zoom `2.2`): logo + wordmark in the upper third and a
14-degree fan of current artwork below.

The approved visual design lives in `template/cover-source.html`; `cover.html`
is the single-cover export version. Tile sizes, fan offsets, fades and wordmark
sizes are copied from it unchanged.

## Run locally

Playwright needs its own virtualenv and Chromium. Do not install globally:

```sh
python3.12 -m venv /Volumes/Extreme\ APFS/scratch/kitchen-venv
/Volumes/Extreme\ APFS/scratch/kitchen-venv/bin/pip install pillow playwright
/Volumes/Extreme\ APFS/scratch/kitchen-venv/bin/playwright install chromium

# First build with no network: seed art from the dev SSD.
/Volumes/Extreme\ APFS/scratch/kitchen-venv/bin/python kitchen-launcher/scripts/build_covers.py --offline

# Live build (TMDB needs the secret; Apple/Deezer/YouTube need no key).
NUVIO_TMDB_API_KEY=... /Volumes/Extreme\ APFS/scratch/kitchen-venv/bin/python kitchen-launcher/scripts/build_covers.py

# Unit tests (no network).
python3 -m unittest discover -s kitchen-launcher/scripts -p 'test_*.py'
```

`--offline` uses `/Volumes/Extreme APFS/scratch/kitchen-seed/{nuvio,googletv,music,yt}`
and never touches the network. `--out DIR` writes the PNGs and `manifest.json`
somewhere else; `.build-state.json` and `.last-run` stay in `kitchen-launcher/`.

Outputs: `covers/{nuvio,youtube,ytmusic,googletv}.png` plus
`covers/manifest.json`; the build also writes `.build-state.json` (tile URLs per
cover) and `.last-run` (UTC ISO timestamp).

## Sources

| Cover | Source | Artwork |
| --- | --- | --- |
| Nuvio | TMDB `/trending/movie/week` + `/trending/tv/week` (`NUVIO_TMDB_API_KEY`) | 6 films interleaved with 6 series, `w342` posters |
| Google TV | the next 12 TMDB trending films after Nuvio's six | `w342` posters, never the same title as Nuvio |
| YouTube Music | Apple Top Albums for `us,gb,de,jp,tr` (no key), scored `26 - rank` and deduped, then Deezer's global chart to fill | `600x600` Apple art; `cover_xl` from Deezer |
| YouTube | Apple Top Music Videos for `us,gb,de,jp,tr` (no key), scored `26 - rank` and deduped; each entry is found on YouTube by logged-out search (the artist's own channel first, there the most watched upload; another channel only with a full title match and 200k+ views). YouTube's own trending and chart pages require a sign-in and cannot be read. Entries without a findable video, and dark thumbnails, are skipped; empty slots come from the fixed list of well-known music videos | `maxresdefault`, `hqdefault` fallback; thumbnails with mean brightness below 58 are dropped |

TMDB's key is read from the environment and is never printed or logged; failed
requests report only an exception type. Artwork is fetched only from the
allow-listed hosts (`api.themoviedb.org`, `image.tmdb.org`,
`rss.marketingtools.apple.com`, `*.mzstatic.com`, `api.deezer.com`,
`*.dzcdn.net`, `i.ytimg.com`), and redirects are checked against the same list.

## Fallback and safety

- Any source can fail without stopping the run. A cover whose source produced
  fewer than 6 tiles reuses the URLs in `.build-state.json` from the previous
  build. Covers that succeeded use the new tiles.
- Every downloaded tile is saved under our own index name
  (`tiles/<cover>/<NN>.jpg`), never under a name from the network. Local paths
  are built only from the cover allow-list and a numeric tile index.
- Rendering serves a temporary staging folder over `http://127.0.0.1`; `file://`
  is never used. The page waits for every image (`naturalWidth > 0`) before the
  element screenshot.
- Before publishing, all four PNGs must open with PIL, be exactly `1549x1760`
  and have mean brightness above 12. Only then is `manifest.json` written, with
  a sha256 per file, so the tablet can reject a missing or half-written cover.
  A failed validation exits non-zero and leaves the previous manifest in place.

## Workflow

`.github/workflows/kitchen-covers.yml` runs every 6 hours (`23 */6 * * *`: 00:23, 06:23, 12:23, 18:23 UTC) and
on `workflow_dispatch`. It installs Pillow + Playwright + Chromium, runs the
unit tests, builds the covers with `NUVIO_TMDB_API_KEY` from repository secrets,
then commits and pushes only `kitchen-launcher/covers`,
`kitchen-launcher/.build-state.json` and `kitchen-launcher/.last-run`, and only
when they changed. Timeout: 20 minutes.
