# Editorial New & Popular live cover publisher (lossless PNG)

Installed beside the GitHub workflow `editorial-live.yml` in
`midasmatterhorn/nuvio-platform-art`.

- The workflow rebuilds Trending Now, Top Picks, Top Rated on IMDb and
  Movie Series from each folder's own source, and commits only
  `editorial-live/covers/<folder-id>.png`.
- Public URL for every cover: `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/editorial-live/covers/<folder-id>.png`.
- The PNG is the canonical lossless composite and is byte-identical to
  the pinned original outside the proved poster masks.
- Top Picks keeps its 1400x788 canvas with exactly doubled masks.
- The source map is filtered to the four target folders with neutral
  folder-id labels; no profile name or other folder is published.
- A sparse source, incomplete collection lookup, missing poster or any
  error keeps the last published PNG. Nothing is ever deleted.
- The private Stremlist manifest URL exists only as the repository
  secret NUVIO_STREMLIST_MANIFEST_URL; it is never written here.
- No Nuvio profile is read or changed by this workflow.
