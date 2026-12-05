# Vendored selector provenance

These files are **unmodified copies** of the reviewed weekly-trending selector
from the local research workspace:

| Vendored file | Origin | SHA-256 |
|---|---|---|
| `decades_selection.py` | `work/decades-live-refresh/decades_selection.py` | `bf99927d579f96298b6fde508d1093b20ed00601cd22151259540cc21ee39bde` |
| `decades.json` | `work/decades-live-refresh/decades.json` | `9752c89c1307f28ee801fb163ca62fc1b9174eae4ccd02462a785c27e7a20f0d` |

`config/decades.json` is a byte-identical copy of the vendored config. The
integration layer (`decades_live/selection.py`) loads the vendored module by
path, pins both hashes, and fails closed if either file changes without a
deliberate update to `PINNED_SELECTOR_SHA256` / `PINNED_CONFIG_SHA256` and the
tests.

Why the selector is trusted:

- its only TMDB calls are `/trending/all/week` pages and `/{movie|tv}/{id}/images`;
- there is no popularity, discover, top-rated, now-playing, upcoming or
  new-release method on its client;
- untagged and foreign-language posters are rejected, never substituted;
- a decade that cannot reach the target is marked `preserve_existing` and never
  backfilled from another source.

The only integration change is outside the vendored files: both Nuvio profiles
are forced to the same `en` poster list in `decades_live/selection.py`, because
this integration publishes one shared English artwork set.
