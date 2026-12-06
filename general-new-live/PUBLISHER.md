# General live cover publisher (lossless PNG)

Installed beside the GitHub workflow `general-live.yml` in
`midasmatterhorn/nuvio-platform-art`.

- The workflow rebuilds the 83 covers and commits only
  `general-new-live/covers/<folder-id>.png`.
- Public URL for every cover:
  `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/general-new-live/covers/<folder-id>.png`
- The PNG is the canonical lossless composite and is byte-identical to
  the pinned original outside the four proved poster masks. A JPEG
  delivery copy cannot satisfy that proof because re-encoding changes
  pixels across the canvas.
- `checks/`, `evidence/`, `dist/`, `out/` and `work/` are generated and
  ignored; they are never committed.
- The source map is filtered to the 83 target folders and uses neutral
  folder-id labels; profile names and other folders are absent.
- A folder with no eligible poster set keeps its last published PNG.
- A missing Russia PNG is bootstrapped from its pinned original cover.
- No Nuvio profile is read or changed by this workflow.
