"""Publish simulation against a local bare remote.

These tests exercise the real shell publisher: branch guard, index snapshot,
staging restrictions, rebase-onto-latest, retry behaviour and refusal paths. No
network, no GitHub, no Nuvio API is used. The remote is a temporary bare git
repository that plays the role of origin/main.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import ranking_covers as rc  # noqa: E402
import refresh  # noqa: E402

COVERS = ("metacritic-v1.jpg", "rotten-tomatoes-v1.jpg")


def git(repo: Path, *args: str, check: bool = True, env: dict | None = None):
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result


def git_bytes(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True
    ).stdout


def fake_posters() -> list[Image.Image]:
    return [
        Image.new("RGB", (500, 750), ((30 + index * 9) % 256, 80, 170))
        for index in range(12)
    ]


def fake_catalog(cover: str) -> list[dict]:
    return [
        {
            "id": f"{cover}-{index}",
            "name": f"{cover} title {index}",
            "poster": f"https://img.example/{cover}/{index}.jpg",
            "released": f"{2026 - (index % 5)}-0{1 + index % 9}-0{1 + index % 8}T00:00:00.000Z",
        }
        for index in range(14)
    ]


class PublishSimulationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.remote = self.root / "remote.git"
        self.repo = self.root / "repo"
        self.reports = self.root / "reports"

        git(self.root, "init", "--bare", "-b", "main", str(self.remote))
        git(self.root, "clone", str(self.remote), str(self.repo))
        git(self.repo, "checkout", "-B", "main")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "user.email", "test@example.com")

        shutil.copytree(HERE, self.repo / "ranking-covers", ignore=shutil.ignore_patterns("__pycache__"))

        catalog_dir = self.repo / "verified-catalogs" / "catalog" / "movie"
        catalog_dir.mkdir(parents=True)
        self.catalog = catalog_dir / "rt-top-250.json"
        self.catalog.write_text(
            json.dumps(
                {
                    "metas": [
                        {
                            "id": f"tt{index:07d}",
                            "type": "movie",
                            "name": f"Live title {index}",
                            "poster": f"https://img.example/live/{index}.jpg",
                            "releaseInfo": str(2026 - index // 4),
                        }
                        for index in range(40)
                    ]
                }
            )
        )

        covers = self.repo / "new-popular"
        covers.mkdir()
        self.old = {}
        for model, name in (
            ("baran-metacritic.jpg", "metacritic-v1.jpg"),
            ("baran-rotten-tomatoes.jpg", "rotten-tomatoes-v1.jpg"),
        ):
            payload = (HERE / "fixtures" / "reference" / model).read_bytes()
            (covers / name).write_bytes(payload)
            self.old[name] = payload

        (self.repo / "README.md").write_text("public artwork repository\n")
        (self.repo / "notes").mkdir()
        (self.repo / "notes" / "keep.txt").write_text("unrelated work\n")

        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-m", "Initial public repository")
        self.initial = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "push", "-u", "origin", "main")

    def tearDown(self):
        self.temp.cleanup()

    # -- helpers ---------------------------------------------------------
    def _render_covers(self):
        def loader(_repo, _folder, binding, **_kwargs):
            if binding["cover"] == "rotten-tomatoes":
                metas = json.loads(self.catalog.read_text(encoding="utf-8"))["metas"]
            else:
                metas = fake_catalog(binding["cover"])
            return metas, {
                "kind": binding["kind"],
                "catalog_id": binding["catalog_id"],
                "catalog_name": "fixture",
            }

        with mock.patch.object(rc, "load_folder_catalog", side_effect=loader), mock.patch.object(
            refresh, "_download", return_value=fake_posters()[0]
        ):
            code = refresh.main(
                [
                    "--repo-root",
                    str(self.repo),
                    "refresh",
                    "--today",
                    "2026-12-05",
                    "--report-dir",
                    str(self.reports),
                ]
            )
        self.assertEqual(code, 0)

    def _publish(self):
        env = dict(os.environ)
        env["RANKING_REPORT_DIR"] = str(self.reports)
        env["GITHUB_RUN_ID"] = "simulated"
        return subprocess.run(
            ["bash", "ranking-covers/publish_covers.sh"],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )

    def _clone_other(self) -> Path:
        other = self.root / f"other-{len(list(self.root.glob('other-*')))}"
        git(self.root, "clone", str(self.remote), str(other))
        git(other, "config", "user.name", "Other")
        git(other, "config", "user.email", "other@example.com")
        return other

    def _push_from_other(self, relative: str, payload: bytes, message: str):
        other = self._clone_other()
        target = other / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        git(other, "add", "--", relative)
        git(other, "commit", "-m", message)
        git(other, "push", "origin", "main")

    # -- tests -----------------------------------------------------------
    def test_publishes_only_the_two_covers_and_preserves_other_files(self):
        self._render_covers()
        result = self._publish()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        remote_head = git(self.repo, "rev-parse", "origin/main").stdout.strip()
        self.assertNotEqual(remote_head, self.initial)
        self.assertEqual(git(self.repo, "rev-list", "--count", "origin/main").stdout.strip(), "2")
        changed = git(
            self.repo, "show", "--pretty=format:", "--name-only", "origin/main"
        ).stdout.split()
        self.assertEqual(sorted(changed), sorted(f"new-popular/{name}" for name in COVERS))
        for name in COVERS:
            self.assertEqual(
                git_bytes(self.repo, "show", f"origin/main:new-popular/{name}"),
                (self.repo / "new-popular" / name).read_bytes(),
            )
        self.assertEqual(
            git(self.repo, "show", "origin/main:notes/keep.txt").stdout, "unrelated work\n"
        )
        self.assertEqual(
            git(self.repo, "show", "origin/main:README.md").stdout,
            "public artwork repository\n",
        )

    def test_rebases_over_a_concurrent_write_and_keeps_it(self):
        self._render_covers()
        self._push_from_other("notes/concurrent.txt", b"concurrent work\n", "Concurrent write")
        result = self._publish()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            git(self.repo, "show", "origin/main:notes/concurrent.txt").stdout,
            "concurrent work\n",
        )
        self.assertTrue(
            git(self.repo, "merge-base", "--is-ancestor", self.initial, "origin/main").returncode == 0
        )
        # The concurrent commit and the cover commit are both preserved linearly.
        self.assertEqual(git(self.repo, "rev-list", "--count", "origin/main").stdout.strip(), "3")

    def test_refuses_to_overwrite_a_concurrent_cover_change(self):
        self._render_covers()
        theirs = b"different cover from another writer"
        self._push_from_other("new-popular/metacritic-v1.jpg", theirs, "Concurrent cover")
        result = self._publish()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        remote = git_bytes(self.repo, "show", "origin/main:new-popular/metacritic-v1.jpg")
        self.assertEqual(remote, theirs)
        self.assertIn("Could not rebase", result.stderr + result.stdout)

    def test_refuses_stale_covers_after_a_concurrent_catalog_refresh(self):
        self._render_covers()
        payload = self.catalog.read_text()
        payload = payload[:-2] + ',{"id":"tt9999999","type":"movie","name":"New","poster":"https://img.example/new.jpg","releaseInfo":"2027"}]}'
        self._push_from_other(
            "verified-catalogs/catalog/movie/rt-top-250.json",
            payload.encode(),
            "Concurrent catalog refresh",
        )
        result = self._publish()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("stale", result.stdout + result.stderr)
        remote_cover = git_bytes(self.repo, "show", "origin/main:new-popular/metacritic-v1.jpg")
        self.assertEqual(remote_cover, self.old["metacritic-v1.jpg"])

    def test_generated_pycache_does_not_block_publish(self):
        self._render_covers()
        for path in (
            self.repo / "ranking-covers" / "__pycache__" / "refresh.cpython-312.pyc",
            self.repo / "ranking-covers" / "tests" / "__pycache__" / "test_core.cpython-312.pyc",
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"generated bytecode")
        result = self._publish()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_refuses_untracked_files_outside_the_cover_set(self):
        self._render_covers()
        (self.repo / "notes" / "local-scratch.txt").write_text("scratch\n")
        result = self._publish()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            git(self.repo, "rev-parse", "origin/main").stdout.strip(), self.initial
        )

    def test_refuses_preexisting_staged_changes_outside_the_cover_set(self):
        self._render_covers()
        (self.repo / "README.md").write_text("locally edited\n")
        git(self.repo, "add", "README.md")
        result = self._publish()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            git(self.repo, "rev-parse", "origin/main").stdout.strip(), self.initial
        )
        # The index is restored to its pre-publish state: the user's staged edit
        # is still staged, and the two covers were not added.
        staged = git(self.repo, "diff", "--cached", "--name-only").stdout.split()
        self.assertEqual(staged, ["README.md"])

    def test_no_force_push_anywhere(self):
        script = (HERE / "publish_covers.sh").read_text()
        self.assertNotIn("--force", script)
        self.assertNotIn("push -f", script)
        self.assertNotIn("sudo", script)


if __name__ == "__main__":
    unittest.main()
