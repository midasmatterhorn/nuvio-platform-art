#!/usr/bin/env python3
"""Sync contract: atomic copies, preserved last-good, no deletions."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import sync_covers  # noqa: E402
from support import SLUGS, make_publish_dir  # noqa: E402


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.publish = os.path.join(self.tmp.name, "covers", "studios")
        self.staged = os.path.join(self.tmp.name, "staged")
        os.makedirs(self.staged)
        make_publish_dir(self.publish)
        self.refreshed = SLUGS[:3]
        for slug in self.refreshed:
            with open(os.path.join(self.publish, slug + ".webp"), "rb") as f:
                data = f.read() + b"new"
            with open(os.path.join(self.staged, slug + ".webp"), "wb") as f:
                f.write(data)

    def tearDown(self):
        self.tmp.cleanup()

    def test_refreshed_copied_and_preserved_untouched(self):
        before = {s: sync_covers.sha_file(os.path.join(self.publish, s + ".webp"))
                  for s in SLUGS}
        summary = sync_covers.sync(self.staged, self.publish, self.refreshed, SLUGS)
        self.assertEqual(summary["present"], len(SLUGS))
        self.assertEqual(sorted(summary["copied"]), sorted(self.refreshed))
        for slug in self.refreshed:
            self.assertNotEqual(
                sync_covers.sha_file(os.path.join(self.publish, slug + ".webp")),
                before[slug])
        for slug in SLUGS[len(self.refreshed):]:
            self.assertEqual(
                sync_covers.sha_file(os.path.join(self.publish, slug + ".webp")),
                before[slug])

    def test_missing_published_file_is_refused(self):
        os.remove(os.path.join(self.publish, SLUGS[-1] + ".webp"))
        with self.assertRaises(sync_covers.SyncError):
            sync_covers.sync(self.staged, self.publish, self.refreshed, SLUGS)

    def test_staged_set_must_equal_refreshed_set(self):
        with open(os.path.join(self.staged, "extra.webp"), "wb") as f:
            f.write(b"x")
        with self.assertRaises(sync_covers.SyncError):
            sync_covers.sync(self.staged, self.publish, self.refreshed, SLUGS)


if __name__ == "__main__":
    unittest.main()
