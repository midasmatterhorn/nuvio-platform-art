#!/usr/bin/env python3
"""End-to-end fail-closed behaviour with a fake TMDB (no network)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import refresh
import support
import sync_covers


def args_for(root: str, *, only: str | None = None, dry_run: bool = False):
    return types.SimpleNamespace(
        today="2026-12-11",
        publish_dir=os.path.join(root, "covers", "studios"),
        work_dir=os.path.join(root, "work"),
        tmdb_key_file=None,
        status=os.path.join(root, "status.json"),
        report=os.path.join(root, "report.json"),
        summary=os.path.join(root, "summary.md"),
        only=only,
        dry_run=dry_run,
    )


class RefreshFailClosedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.publish = os.path.join(self.root, "covers", "studios")
        support.make_publish_dir_from_originals(
            self.publish, os.path.join(ROOT, "assets", "original")
        )
        self.before = sync_covers.snapshot(self.publish, support.SLUGS)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, fake_class, **kwargs):
        original = refresh.TMDB
        refresh.TMDB = fake_class
        try:
            return refresh.run(args_for(self.root, **kwargs))
        finally:
            refresh.TMDB = original

    def test_success_refreshes_only_the_requested_studio(self):
        class Fake(support.FakeTMDB):
            ROWS = support.tmdb_rows(20, future=3)

        code = self._run(Fake, only="a24")
        self.assertEqual(code, refresh.EXIT_OK)
        status = json.load(open(os.path.join(self.root, "status.json")))
        self.assertTrue(status["ok"])
        self.assertEqual(status["refreshed"], ["a24"])
        self.assertEqual(len(status["preserved"]), 13)
        after = sync_covers.snapshot(self.publish, support.SLUGS)
        self.assertNotEqual(after["a24"], self.before["a24"])
        for slug in status["preserved"]:
            self.assertEqual(after[slug], self.before[slug], slug)
        self.assertEqual(status["covers"]["a24"]["changed_outside_mask"], 0)
        self.assertEqual(status["min_posters_required"], 18)

    def test_insufficient_titles_preserve_every_cover(self):
        class Short(support.FakeTMDB):
            ROWS = support.tmdb_rows(17)

        code = self._run(Short, only="a24")
        self.assertEqual(code, refresh.EXIT_NOTHING_REFRESHED)
        status = json.load(open(os.path.join(self.root, "status.json")))
        self.assertFalse(status["ok"])
        self.assertEqual(status["refreshed"], [])
        self.assertTrue(all(row["status"] == "preserved"
                            for row in status["covers"].values()))
        self.assertEqual(sync_covers.snapshot(self.publish, support.SLUGS), self.before)

    def test_tmdb_error_aborts_without_writing(self):
        class Failing(support.FailingTMDB):
            ROWS = support.tmdb_rows(20)

        code = self._run(Failing, only="a24")
        self.assertEqual(code, refresh.EXIT_HARD_ERROR)
        status = json.load(open(os.path.join(self.root, "status.json")))
        self.assertFalse(status["ok"])
        self.assertTrue(status["hard_errors"])
        self.assertNotIn("api_key", json.dumps(status).lower())
        self.assertEqual(sync_covers.snapshot(self.publish, support.SLUGS), self.before)

    def test_dry_run_renders_and_validates_but_writes_no_cover(self):
        class Fake(support.FakeTMDB):
            ROWS = support.tmdb_rows(20)

        code = self._run(Fake, only="a24", dry_run=True)
        self.assertEqual(code, refresh.EXIT_OK)
        status = json.load(open(os.path.join(self.root, "status.json")))
        self.assertTrue(status["dry_run"])
        self.assertTrue(status["pre_validate"]["ok"])
        self.assertEqual(sync_covers.snapshot(self.publish, support.SLUGS), self.before)

    def test_tampered_pinned_original_is_refused(self):
        with open(refresh.ORIGINALS_JSON) as f:
            manifest = json.load(f)
        manifest["a24"]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "originals.json")
            with open(path, "w") as f:
                json.dump(manifest, f)
            original = refresh.ORIGINALS_JSON
            refresh.ORIGINALS_JSON = path
            try:
                with self.assertRaises(SystemExit):
                    refresh.verify_pinned_inputs()
            finally:
                refresh.ORIGINALS_JSON = original


if __name__ == "__main__":
    unittest.main(verbosity=2)
