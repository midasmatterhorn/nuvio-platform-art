# Vendored reference data

These files remove the prototype's runtime dependence on Nuvio, `outputs/` and
`work/animation-cover-assets/`. They were copied on **2026-12-05** and are read
only by this tool; the originals were not modified.

- `live-folders.json` — the 15 live anime/cartoon folder entries (folder IDs,
  labels, collections and source definitions) from
  `outputs/nuvio-live-cover-source-map.json`.
- `original-manifest.json` — the 15 matching rows (folder, file, titles) from
  `work/animation-cover-assets/manifest.json`; the two removed folders
  (`Boomerang`, `JETIX`) are intentionally absent.
- `current/` — copies of the 15 current 1400×788 covers from
  `work/nuvio-platform-art/cover-audit/`, used as the byte-for-byte
  reproduction baseline.
- `current-covers.json` — SHA-256, byte size and original source path for each
  vendored cover.
- `original-posters.json` + `original-posters/` — the exact poster bytes (155
  unique JPEGs) that reproduce the vendored covers byte-for-byte, indexed by
  folder/title/poster path and content SHA-256. This makes
  `verify-reproduction` deterministic and offline.

`tests/test_animation_covers.py` verifies that `sources.json` still matches
these files and that every vendored cover hash is unchanged.
