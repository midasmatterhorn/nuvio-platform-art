# Test fixtures

- `posters/<platform>/0.jpg` … `11.jpg` are the exact 12 poster inputs used to
  produce the five shared English golden covers.
- `expected/<platform>.jpg` are the byte-for-byte golden renders at 1400x788.

They are checked in so the layout regression tests run without network access or
any folder outside this repository. They contain no credentials, profile data or
user data.
