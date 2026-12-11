#!/usr/bin/env python3
"""Publisher contract: atomic copies, preserved last-good, no deletions."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import sync_covers
from support import SLUGS, make_publish_dir


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.publish = os.path.join(self.root, "covers", "studios")
        self.staged = os.path.join(self.root, "staged")
        os.makedirs(self.staged)
        make_publish_dir(self.publish)

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_refreshed_files_are_copied_and_others_preserved(self):
        before = sync_covers.snapshot(self.publish, SLUGS)
        for slug in ("a24", "pixar"):
            with open(os.path.join(self.staged, slug + ".webp"), "wb") as f:
                f.write(b"NEW-" + slug.encode())
        result = sync_covers.sync(self.staged, self.publish, ["a24", "pixar"], SLUGS)
        self.assertEqual(sorted(result["copied"]), ["a24", "pixar"])
        self.assertEqual(result["preserved"], [s for s in SLUGS if s not in ("a24", "pixar")])
        after = sync_covers.snapshot(self.publish, SLUGS)
        self.assertNotEqual(after["a24"], before["a24"])
        self.assertNotEqual(after["pixar"], before["pixar"])
        for slug in result["preserved"]:
            self.assertEqual(after[slug], before[slug], slug)
        # the files are exactly the expected 14, nothing deleted
        self.assertEqual(sorted(os.listdir(self.publish)),
                         sorted(s + ".webp" for s in SLUGS))

    def test_staged_set_must_match_refreshed_set(self):
        with open(os.path.join(self.staged, "a24.webp"), "wb") as f:
            f.write(b"NEW")
        with self.assertRaises(sync_covers.SyncError):
            sync_covers.sync(self.staged, self.publish, ["a24", "pixar"], SLUGS)

    def test_dry_run_copies_nothing(self):
        before = sync_covers.snapshot(self.publish, SLUGS)
        with open(os.path.join(self.staged, "a24.webp"), "wb") as f:
            f.write(b"NEW")
        result = sync_covers.sync(self.staged, self.publish, ["a24"], SLUGS,
                                  dry_run=True)
        self.assertEqual(result["copied"], ["a24"])
        self.assertEqual(sync_covers.snapshot(self.publish, SLUGS), before)

    def test_symlinked_publish_path_is_refused(self):
        os.remove(os.path.join(self.publish, "a24.webp"))
        os.symlink(os.path.join(self.publish, "pixar.webp"),
                   os.path.join(self.publish, "a24.webp"))
        with open(os.path.join(self.staged, "a24.webp"), "wb") as f:
            f.write(b"NEW")
        with self.assertRaises(sync_covers.SyncError):
            sync_covers.sync(self.staged, self.publish, ["a24"], SLUGS)

    def test_missing_publish_directory_is_refused(self):
        with self.assertRaises(sync_covers.SyncError):
            sync_covers.sync(self.staged, os.path.join(self.root, "absent"), [], SLUGS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
