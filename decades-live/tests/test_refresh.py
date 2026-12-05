"""End-to-end refresh entry point with the offline TMDB fake."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import refresh  # noqa: E402
from decades_live.pipeline import DECADE_ORDER, cover_filename  # noqa: E402
from decades_live.testing import build_bootstrap_covers  # noqa: E402
from decades_live.verify import verify_published_tree  # noqa: E402
from fixtures.fake_tmdb import FakeTMDBClient, FixturePosterSource  # noqa: E402

SECRET = "live-tmdb-key-do-not-leak-987"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RefreshEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bootstrap_base = Path(tempfile.mkdtemp(prefix="decades-live-refresh-bootstrap-"))
        cls.bootstrap = build_bootstrap_covers(cls.bootstrap_base / "bootstrap")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.bootstrap_base, ignore_errors=True)

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="decades-live-refresh-"))
        self.covers = self.base / "covers"
        shutil.copytree(self.bootstrap, self.covers)
        self.reports = self.base / "reports"
        self.scratch = self.base / "scratch"
        self.rendered = self.base / "rendered"
        self.before = {d: _sha(self.covers / cover_filename(d)) for d in DECADE_ORDER}

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def _args(self, *extra: str) -> list[str]:
        return [
            "--covers-dir",
            str(self.covers),
            "--report-dir",
            str(self.reports),
            "--scratch",
            str(self.scratch),
            "--save-rendered",
            str(self.rendered),
            *extra,
        ]

    def _run(self, *extra: str, key: str | None = SECRET) -> tuple[int, str]:
        env = dict(os.environ)
        if key is None:
            env.pop("TMDB_API_KEY", None)
        else:
            env["TMDB_API_KEY"] = key
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(refresh, "client_from_env", return_value=FakeTMDBClient()):
                with mock.patch.object(refresh, "ImageFetcher", side_effect=lambda *a, **k: FixturePosterSource()):
                    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                        code = refresh.main(self._args(*extra))
        return code, stdout.getvalue() + stderr.getvalue()

    def test_check_mode_reports_without_touching_the_published_set(self):
        code, output = self._run("--check")
        self.assertEqual(code, 0, output)
        self.assertEqual({d: _sha(self.covers / cover_filename(d)) for d in DECADE_ORDER}, self.before)
        status = json.loads((self.reports / "status.json").read_text())
        self.assertTrue(status["ok"])
        self.assertTrue(status["check"])
        self.assertTrue(status["validation_ok"])
        self.assertEqual(len(status["replaced"]), 7)
        self.assertEqual(len(status["preserved"]), 3)
        self.assertEqual(len(list(self.rendered.glob("*.png"))), 10)
        for name in ("selection.json", "summary.json", "validation.json", "status.json"):
            self.assertTrue((self.reports / name).is_file(), name)

    def test_install_mode_replaces_only_qualified_decades(self):
        code, output = self._run()
        self.assertEqual(code, 0, output)
        status = json.loads((self.reports / "status.json").read_text())
        self.assertTrue(status["ok"])
        self.assertFalse(status["check"])
        for decade in status["preserved"]:
            self.assertEqual(_sha(self.covers / cover_filename(decade)), self.before[decade], decade)
        for decade in status["replaced"]:
            self.assertNotEqual(_sha(self.covers / cover_filename(decade)), self.before[decade], decade)
        summary = json.loads((self.reports / "summary.json").read_text())
        report = verify_published_tree(self.covers, summary=summary)
        self.assertTrue(report["ok"], report)
        self.assertTrue((self.reports / "published.json").is_file())

    def test_missing_key_exits_before_any_report(self):
        code, output = self._run(key=None)
        self.assertEqual(code, 2, output)
        self.assertIn("TMDB_API_KEY is not set", output)
        self.assertFalse(self.reports.exists())

    def test_reports_never_contain_the_key(self):
        code, output = self._run("--check")
        self.assertEqual(code, 0, output)
        for path in self.reports.glob("*.json"):
            text = path.read_text()
            self.assertNotIn(SECRET, text, path.name)
            self.assertNotIn("api_key", text.lower(), path.name)
            self.assertNotIn("bearer ", text.lower(), path.name)

    def test_unexpected_error_is_redacted(self):
        with mock.patch.object(
            refresh, "run_selection", side_effect=RuntimeError(f"boom {SECRET}")
        ):
            code, output = self._run("--check")
        self.assertEqual(code, 1)
        self.assertNotIn(SECRET, output)
        status = json.loads((self.reports / "status.json").read_text())
        self.assertFalse(status["ok"])
        self.assertNotIn(SECRET, json.dumps(status))


if __name__ == "__main__":
    unittest.main()
