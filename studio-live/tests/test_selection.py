#!/usr/bin/env python3
"""Selection contract: newest released only, 18 real unique posters, fail closed."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import selection  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "tmdb")
TODAY = dt.date(2026, 12, 11)


def load_fixture(name: str) -> list[dict]:
    with open(os.path.join(FIXTURES, name)) as f:
        return json.load(f)["results"]


class SelectionTests(unittest.TestCase):
    def test_real_tmdb_response_selects_18_newest_released(self):
        for name in ("a24-page1.json", "20th-century-page1.json"):
            rows = load_fixture(name)
            chosen, report = selection.select(rows, TODAY, "movie")
            self.assertEqual(len(chosen), 18, name)
            self.assertEqual(report["selected"], 18)
            dates = [r["release_date"] for r in chosen]
            self.assertEqual(dates, sorted(dates, reverse=True), name)
            self.assertTrue(all(d <= TODAY.isoformat() for d in dates), name)
            self.assertEqual(len({r["id"] for r in chosen}), 18, name)
            self.assertEqual(len({r["poster_path"] for r in chosen}), 18, name)
            for row in chosen:
                self.assertTrue(row["poster_path"].startswith("/"), name)
                self.assertTrue(row["title"].strip(), name)

    def test_future_unreleased_and_bad_paths_are_excluded(self):
        rows = load_fixture("a24-page1.json")
        rows = rows + [
            {"id": 1, "title": "Future", "release_date": "2027-01-01",
             "poster_path": "/future.jpg", "vote_count": 9999},
            {"id": 2, "title": "No Date", "release_date": None,
             "poster_path": "/nodate.jpg", "vote_count": 100},
            {"id": 3, "title": "Absolute Path",
             "release_date": "2026-01-01",
             "poster_path": "https://example.invalid/x.jpg", "vote_count": 100},
            {"id": 4, "title": "Traversal", "release_date": "2026-01-01",
             "poster_path": "/../secret.jpg", "vote_count": 100},
            {"id": rows[0]["id"], "title": "Duplicate Id",
             "release_date": "2026-01-01",
             "poster_path": "/different.jpg", "vote_count": 100},
            {"id": 99, "title": "Duplicate Poster",
             "release_date": "2026-01-01",
             "poster_path": rows[1]["poster_path"], "vote_count": 100},
        ]
        chosen, report = selection.select(rows, TODAY, "movie")
        ids = {r["id"] for r in chosen}
        self.assertNotIn(1, ids)
        self.assertNotIn(2, ids)
        self.assertNotIn(3, ids)
        self.assertNotIn(4, ids)
        self.assertNotIn(99, ids)
        self.assertEqual(report["rejected"]["future"], 1)
        self.assertTrue(report["rejected"]["duplicate"] >= 1)

    def test_insufficient_source_fails_closed(self):
        with self.assertRaises(selection.SelectionError):
            selection.select([], TODAY)
        with self.assertRaises(selection.SelectionError):
            selection.select(load_fixture("a24-page1.json")[:17], TODAY)
        # 17 usable + 10 future rows is still 17 usable: never publish a short wall.
        short = load_fixture("a24-page1.json")[:17] + [
            {"id": 7000 + i, "title": f"Future {i}",
             "release_date": "2027-02-01", "poster_path": f"/f{i}.jpg",
             "vote_count": 500} for i in range(10)
        ]
        with self.assertRaises(selection.SelectionError):
            selection.select(short, TODAY)

    def test_tie_break_is_deterministic(self):
        rows = [
            {"id": 3, "title": "C", "release_date": "2026-05-01",
             "poster_path": "/c.jpg", "vote_count": 10},
            {"id": 2, "title": "B", "release_date": "2026-05-01",
             "poster_path": "/b.jpg", "vote_count": 50},
            {"id": 1, "title": "A", "release_date": "2026-05-01",
             "poster_path": "/a.jpg", "vote_count": 50},
        ]
        chosen, _ = selection.select(rows, TODAY, "movie", want=3, min_required=3)
        self.assertEqual([r["id"] for r in chosen], [2, 1, 3])


if __name__ == "__main__":
    unittest.main(verbosity=2)
