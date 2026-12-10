# Platforms + New Releases live cover publisher (lossless PNG)

Installed beside the GitHub workflow `platforms-live.yml` in
`midasmatterhorn/nuvio-platform-art`.

- The workflow rebuilds the ten 700x394 covers from each folder's own
  date-descending New Movies / New Series source.
- It commits only `platforms-live/covers/<folder-id>.png`.
- Public URL for every cover: `https://raw.githubusercontent.com/midasmatterhorn/nuvio-platform-art/main/platforms-live/covers/<folder-id>.png`.
- The PNG is the canonical lossless composite and is byte-identical to
  the pinned original outside the proved poster masks. A JPEG delivery
  copy cannot satisfy that proof.
- The source map is filtered to the ten target folders with neutral
  folder-id labels; no profile name or other folder is published.
- A folder with no eligible poster set, or any source error, keeps its
  last published PNG. Nothing is ever deleted or blanked.
- No Nuvio profile is read or changed by this workflow.
