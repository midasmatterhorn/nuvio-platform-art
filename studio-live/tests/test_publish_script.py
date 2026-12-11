#!/usr/bin/env python3
"""The publish script commits only validated covers and refuses unsafe trees."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import refresh
import studios
import template
from support import make_posters


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def records_for(directory: str, slug: str, count: int = 18) -> list[dict]:
    """Synthetic poster records in the shape refresh.render_studio expects."""
    paths = make_posters(directory, count=count, slug=slug)
    records = []
    for index, path in enumerate(paths):
        records.append({
            "id": 900000 + index,
            "title": f"{slug} fixture {index:02d}",
            "release_date": f"2026-{(index % 9) + 1:02d}-{(index % 27) + 1:02d}",
            "vote_count": 100 + index,
            "poster_path": f"/fixture-{index:02d}.jpg",
            "file": os.path.basename(path),
            "sha256": refresh.sha_file(path),
        })
    return records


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
        covers = os.path.join(cls.repo, "covers", "studios")
        os.makedirs(covers)

        # Seed all 14 studios with a cover rendered by the new reference-wall
        # template, so the publisher's complete-set validator accepts the tree.
        seed_posters = [Image.open(p).convert("RGB")
                        for p in make_posters(os.path.join(cls.tmp.name, "seed-posters"),
                                              count=18, slug="seed")]
        logo = Image.open(os.path.join(ROOT, "assets", "logos", "a24.png")).convert("RGBA")
        seed_image, _ = template.render_cover(seed_posters, logo)
        seed_path = os.path.join(cls.tmp.name, "seed.webp")
        seed_image.save(seed_path, format="WEBP", lossless=True, quality=100)
        for studio in studios.STUDIOS:
            shutil.copyfile(seed_path, os.path.join(covers, studio.slug + ".webp"))

        git(cls.repo, "add", "-A")
        git(cls.repo, "commit", "-q", "-m", "seed")
        git(cls.repo, "push", "-q", "-u", "origin", "v2")

        # one real refreshed cover, rendered by the same pipeline
        cls.fresh = os.path.join(cls.tmp.name, "fresh")
        os.makedirs(cls.fresh)
        poster_dir = os.path.join(cls.tmp.name, "posters")
        records = records_for(poster_dir, "a24")
        refresh.render_studio(studios.BY_SLUG["a24"], records, poster_dir,
                              os.path.join(cls.fresh, "a24.webp"))
        alt_dir = os.path.join(cls.tmp.name, "posters-alt")
        alt_records = records_for(alt_dir, "a24-alt")
        os.makedirs(os.path.join(cls.tmp.name, "fresh-alt"))
        refresh.render_studio(studios.BY_SLUG["a24"], alt_records, alt_dir,
                              os.path.join(cls.tmp.name, "fresh-alt", "a24.webp"))
        other_dir = os.path.join(cls.tmp.name, "posters-other")
        other_records = records_for(other_dir, "a24-other")
        os.makedirs(os.path.join(cls.tmp.name, "fresh-other"))
        refresh.render_studio(studios.BY_SLUG["a24"], other_records, other_dir,
                              os.path.join(cls.tmp.name, "fresh-other", "a24.webp"))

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
        git(self.repo, "clean", "-q", "-fd")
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

    def test_rebases_over_concurrent_upstream_work(self):
        self.reset_worktree()
        # advance origin/v2 from a second clone, as a concurrent job would
        other = os.path.join(self.tmp.name, "other")
        git(self.tmp.name, "clone", "-q", "-b", "v2", self.remote, other)
        shutil.copyfile(os.path.join(self.fresh, "a24.webp"),
                        os.path.join(other, "covers", "studios", "pixar.webp"))
        git(other, "-c", "user.name=Upstream", "-c", "user.email=up@example.invalid",
            "commit", "-qam", "concurrent pixar cover")
        git(other, "push", "-q", "origin", "v2")

        # no local identity: publish must supply it for commit and rebase
        git(self.repo, "config", "--unset", "user.name")
        git(self.repo, "config", "--unset", "user.email")
        try:
            before = git(self.repo, "rev-parse", "HEAD")
            shutil.copyfile(
                os.path.join(self.tmp.name, "fresh-alt", "a24.webp"),
                os.path.join(self.repo, "covers", "studios", "a24.webp"))
            result = self.run_publish()
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            after = git(self.repo, "rev-parse", "HEAD")
            changed = set(git(self.repo, "diff", "--name-only",
                              f"{before}..{after}").splitlines())
            self.assertEqual(changed, {"covers/studios/a24.webp",
                                       "covers/studios/pixar.webp"})
        finally:
            git(self.repo, "config", "user.name", "Test")
            git(self.repo, "config", "user.email", "test@example.invalid")

    def test_refuses_unrelated_modified_file(self):
        self.reset_worktree()
        before = git(self.repo, "rev-parse", "HEAD")
        with open(os.path.join(self.repo, "covers", "studios", "a24.webp"), "wb") as f:
            with open(os.path.join(self.tmp.name, "fresh-other", "a24.webp"), "rb") as src:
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

    def test_rebase_uses_the_bot_identity(self):
        with open(os.path.join(ROOT, "publish_covers.sh")) as f:
            script = f.read()
        self.assertRegex(
            script,
            re.compile(r'git -c user\.name="\$GIT_AUTHOR_NAME" '
                       r'-c user\.email="\$GIT_AUTHOR_EMAIL"\s*\\?\s+rebase'),
            "the rebase must carry the same bot identity as the commit",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
