"""Live newest-first poster refresh for the 83 general Nuvio covers.

This package is the integration layer between two finished projects:

* ``work/new-cover-source-selectors`` — live TMDB newest-first selection using
  each folder's real ``New Movies`` / ``New Series`` DISCOVER filters;
* ``work/general-cover-masks`` — the proved four-slot mask compositor that
  changes only poster pixels and preserves the rest of the 700x394 artwork.

The selector library is vendored byte-identically under
``general_new_live_integration/vendor`` so the package is standalone and the
integration cannot silently drift from the finished selector.
"""

from __future__ import annotations

__version__ = "1.0.0"

SCHEMA = "nuvio-general-new-live-integration/v1"
