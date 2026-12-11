#!/usr/bin/env python3
"""The publish script commits only validated covers and refuses unsafe trees."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import refresh
import studios
import studio_masks
from support import make_posters


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class PublishScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.remote = os.path.join(cls.tmp.name, "remote.git")
        git(cls.tmp.name, "init", "--bare", "-q", cls.remote)
        cls.repo = os.path.join(cls.tmp.name, "repo")
        git(cls.tmp.name, "clone", "-q", cls.remote, cls.repo)
        git(cls.repo, "config", "user.name", "Test")
        git(cls.repo, "config", "user.email", "test@example.invalid")
        git(cls.repo, "checkout", "-q", "-b", "v2")
        os.makedirs(os.path.join(cls.repo, "covers", "studios"))
        for slug in [s.slug for s in studios.STUDIOS]:
            with open(os.path.join(ROOT, "assets", "original", slug + ".webp"), "rb") as f:
                data = f.read()
            with open(os.path.join(cls.repo, "covers", "studios", slug + ".webp"), "wb") as f:
                f.write(data)
        git(cls.repo, "add", "-A")
        git(cls.repo, "commit", "-q", "-m", "seed")
        git(cls.repo, "push", "-q", "-u", "origin", "v2")

        # one real refreshed cover, rendered by the same pipeline
        cls.cov = studio_masks.tile_coverage()
        cls.fresh = os.path.join(cls.tmp.name, "fresh")
        os.makedirs(cls.fresh)
        poster_dir = os.path.join(cls.tmp.name, "posters")
        records = make_posters(poster_dir, "a24", 18)
        with open(os.path.join(ROOT, "assets", "logos.json")) as f:
            logos = json.load(f)
        refresh.render_studio(studios.BY_SLUG["a24"], records, poster_dir, logos,
                              cls.cov, os.path.join(cls.fresh, "a24.webp"))
        alt_dir = os.path.join(cls.tmp.name, "posters-alt")
        alt_records = make_posters(alt_dir, "a24-alt", 18)
        os.makedirs(os.path.join(cls.tmp.name, "fresh-alt"))
        refresh.render_studio(studios.BY_SLUG["a24"], alt_records, alt_dir, logos,
                              cls.cov, os.path.join(cls.tmp.name, "fresh-alt", "a24.webp"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_publish(self):
        env = dict(os.environ)
        env.update({
            "COVER_REPO_ROOT": self.repo,
            "COVER_PACKAGE_DIR": ROOT,
            "COVER_PYTHON": sys.executable,
            "COVER_PUBLISH_DIR": "covers/studios",
            "COVER_ALLOWED_BRANCH": "v2",
        })
        return subprocess.run(["bash", os.path.join(ROOT, "publish_covers.sh")],
                              cwd=self.repo, env=env, capture_output=True, text=True)

    def reset_worktree(self):
        git(self.repo, "checkout", "-q", "--", ".")
        git(self.repo, "clean", "-q", "-fd", "covers/studios")
        git(self.repo, "reset", "-q", "--hard", "origin/v2")

    def test_publishes_only_the_changed_cover(self):
        self.reset_worktree()
        before = git(self.repo, "rev-parse", "HEAD")
        with open(os.path.join(self.repo, "covers", "studios", "a24.webp"), "wb") as f:
            with open(os.path.join(self.fresh, "a24.webp"), "rb") as src:
                f.write(src.read())
        result = self.run_publish()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        after = git(self.repo, "rev-parse", "HEAD")
        self.assertNotEqual(before, after)
        changed = git(self.repo, "diff", "--name-only", f"{before}..{after}")
        self.assertEqual(changed, "covers/studios/a24.webp")

    def test_refuses_unrelated_modified_file(self):
        self.reset_worktree()
        before = git(self.repo, "rev-parse", "HEAD")
        with open(os.path.join(self.repo, "covers", "studios", "a24.webp"), "wb") as f:
            with open(os.path.join(self.tmp.name, "fresh-alt", "a24.webp"), "rb") as src:
                f.write(src.read())
        with open(os.path.join(self.repo, "unrelated.txt"), "w") as f:
            f.write("concurrent work\n")
        result = self.run_publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing", result.stderr)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), before)

    def test_refuses_symlinked_cover(self):
        self.reset_worktree()
        path = os.path.join(self.repo, "covers", "studios", "a24.webp")
        os.remove(path)
        os.symlink(os.path.join(self.repo, "covers", "studios", "pixar.webp"), path)
        result = self.run_publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink", result.stderr.lower())

    def test_refuses_wrong_branch(self):
        self.reset_worktree()
        git(self.repo, "checkout", "-q", "-b", "feature")
        try:
            result = self.run_publish()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Refusing to publish from", result.stderr)
        finally:
            git(self.repo, "checkout", "-q", "v2")
            git(self.repo, "branch", "-q", "-D", "feature")


if __name__ == "__main__":
    unittest.main(verbosity=2)
