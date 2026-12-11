#!/usr/bin/env python3
"""Fail-closed refresh: reference-wall renders, preservation, no partial writes."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import refresh  # noqa: E402
import studios  # noqa: E402
import support  # noqa: E402
from tmdb_client import TMDBError  # noqa: E402

SLUGS = [s.slug for s in studios.STUDIOS]


class FakeTMDB:
    def __init__(self, *args, **kwargs):
        pass


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.publish = os.path.join(self.root, "covers", "studios")
        support.make_publish_dir(self.publish)
        self.work = os.path.join(self.root, "work")
        self.status = os.path.join(self.root, "status.json")
        self.report = os.path.join(self.root, "report.json")
        self.before = {s: support.sha(os.path.join(self.publish, s + ".webp"))
                       for s in SLUGS}

    def tearDown(self):
        self.tmp.cleanup()

    def _args(self, **over):
        base = dict(today="2026-12-11", publish_dir=self.publish,
                    work_dir=self.work, tmdb_key_file=None,
                    status=self.status, report=self.report,
                    summary=None, only=None, dry_run=False)
        base.update(over)

        class A:
            pass
        a = A()
        for k, v in base.items():
            setattr(a, k, v)
        return a

    def _fake_download(self, tmdb, studio, chosen, dest_dir):
        os.makedirs(dest_dir, exist_ok=True)
        out = []
        for i, row in enumerate(chosen):
            name = f"{i:02d}.jpg"
            open(os.path.join(dest_dir, name), "wb").write(b"\xff\xd8\xff" + bytes([i]))
            out.append({**row, "file": name, "sha256": "0" * 64})
        return out

    def _fake_render(self, studio, records, poster_dir, dest):
        Image.new("RGB", (1600, 900), (30, 30, 40)).save(
            dest, format="WEBP", lossless=True, quality=100)
        return {"status": "refreshed", "geometry": {}, "logo": {},
                "posters": records}

    def _patch(self, rows_by_slug, validate_ok=True):
        def fetch(tmdb, studio, today):
            value = rows_by_slug.get(studio.slug, support.tmdb_rows(18))
            if isinstance(value, Exception):
                raise value
            return value
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(mock.patch.object(refresh, "TMDB", FakeTMDB))
        stack.enter_context(mock.patch.object(refresh.selection, "fetch_rows", fetch))
        stack.enter_context(mock.patch.object(refresh, "download_posters", self._fake_download))
        stack.enter_context(mock.patch.object(refresh, "render_studio", self._fake_render))
        stack.enter_context(mock.patch.object(
            refresh, "validate",
            lambda *a, **k: {"ok": validate_ok,
                             "problems": [] if validate_ok else ["forced failure"]}))
        stack.enter_context(mock.patch.object(
            refresh, "verify_pinned_inputs", lambda: {"logos": {s: {} for s in SLUGS}}))
        return stack

    def _unchanged(self):
        return all(support.sha(os.path.join(self.publish, s + ".webp")) == self.before[s]
                   for s in SLUGS)

    def test_all_studios_refresh_and_validate(self):
        with self._patch({}):
            code = refresh.run(self._args())
        self.assertEqual(code, refresh.EXIT_OK)
        status = json.load(open(self.status))
        self.assertEqual(status["refreshed"], SLUGS)
        self.assertEqual(status["preserved"], [])
        self.assertTrue(status["ok"])
        self.assertFalse(self._unchanged(), "refreshed covers should be installed")

    def test_short_source_preserves_only_that_cover(self):
        rows = {"a24": support.tmdb_rows(3)}
        with self._patch(rows):
            code = refresh.run(self._args())
        self.assertEqual(code, refresh.EXIT_OK)
        status = json.load(open(self.status))
        self.assertEqual(status["preserved"], ["a24"])
        self.assertEqual(support.sha(os.path.join(self.publish, "a24.webp")),
                         self.before["a24"])
        self.assertNotEqual(support.sha(os.path.join(self.publish, "pixar.webp")),
                            self.before["pixar"])

    def test_tmdb_error_aborts_without_writing_anything(self):
        rows = {"a24": TMDBError("simulated outage")}
        with self._patch(rows):
            code = refresh.run(self._args())
        self.assertEqual(code, refresh.EXIT_HARD_ERROR)
        self.assertTrue(self._unchanged())
        status = json.load(open(self.status))
        self.assertFalse(status["ok"])

    def test_all_short_writes_nothing(self):
        rows = {slug: support.tmdb_rows(3) for slug in SLUGS}
        with self._patch(rows):
            code = refresh.run(self._args())
        self.assertEqual(code, refresh.EXIT_NOTHING_REFRESHED)
        self.assertTrue(self._unchanged())

    def test_failed_validation_writes_nothing(self):
        with self._patch({}, validate_ok=False):
            code = refresh.run(self._args())
        self.assertEqual(code, refresh.EXIT_VERIFY_FAILED)
        self.assertTrue(self._unchanged())

    def test_dry_run_validates_but_writes_no_cover(self):
        with self._patch({}):
            code = refresh.run(self._args(dry_run=True))
        self.assertEqual(code, refresh.EXIT_OK)
        self.assertTrue(self._unchanged())


if __name__ == "__main__":
    unittest.main()
