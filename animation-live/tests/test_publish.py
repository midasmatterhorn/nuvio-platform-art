"""Publisher, validator, design-seed and git-concurrency tests.

Everything here is offline. Git tests use a temporary bare repository as
``origin``; no test contacts GitHub, a real remote, TMDB, or a production URL.
The shell publisher is exercised as a subprocess, including concurrent pushes
from a second clone.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageOps

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

import publish_covers as pc  # noqa: E402
import validate_covers as vc  # noqa: E402

REFERENCE = BASE / "reference" / "current"
EXPECTED = list(vc.EXPECTED_FILES)
COVER_DIR = "animation-live/covers"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def hashes(directory: Path) -> dict[str, str]:
    directory = Path(directory)
    return {name: sha256(directory / name) for name in EXPECTED if (directory / name).is_file()}


def make_cover(path: Path, seed: int = 0) -> None:
    """Write a valid 1400x788 JPEG with enough detail for the validator."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    gradient = Image.linear_gradient("L").resize((vc.WIDTH, vc.HEIGHT), Image.Resampling.BILINEAR)
    if seed:
        gradient = gradient.point(lambda value: (value + seed * 17) % 256)
    red = gradient
    green = gradient.rotate(90, resample=Image.Resampling.BILINEAR)
    blue = ImageOps.invert(gradient)
    Image.merge("RGB", (red, green, blue)).save(path, format="JPEG", quality=92, optimize=True)


def seed_tree(root: Path) -> Path:
    destination = Path(root) / "covers"
    shutil.copytree(REFERENCE, destination)
    return destination


def run(cmd: list[str], cwd: Path, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.update(
        {
            "GIT_AUTHOR_NAME": "Test Worker",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test Worker",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    result = subprocess.run(
        cmd,
        cwd=str(cwd),
        text=True,
        capture_output=True,
        env=environment,
        timeout=120,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"command failed: {' '.join(cmd)}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return run(["git", *args], repo, check=check)


def remote_show(remote: Path, path: str) -> bytes:
    return subprocess.run(
        ["git", "--git-dir", str(remote), "show", f"main:{path}"],
        cwd=str(remote.parent),
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout


def remote_log(remote: Path) -> list[str]:
    return run(["git", "--git-dir", str(remote), "log", "--format=%s", "main"], remote.parent).stdout.splitlines()


def show_names(repo: Path, rev: str = "HEAD") -> list[str]:
    output = git(repo, "-c", "diff.renames=false", "show", "--pretty=format:", "--name-only", rev).stdout
    return [line for line in output.splitlines() if line.strip()]


def init_remote_with_package(root: Path) -> tuple[Path, Path]:
    """Create a bare origin and a seed checkout containing the package scripts."""
    remote = root / "origin.git"
    git(root, "init", "--bare", "--initial-branch=main", str(remote))
    seed = root / "seed"
    seed.mkdir()
    git(root, "init", "--initial-branch=main", "seed")

    package_target = seed / "animation-live"
    package_target.mkdir()
    for name in ("validate_covers.py", "publish_covers.sh"):
        shutil.copy2(BASE / name, package_target / name)
    (seed / "README.md").write_text("public repository fixture\n", encoding="utf-8")
    covers = seed / COVER_DIR
    covers.mkdir(parents=True)
    for name in EXPECTED:
        shutil.copy2(REFERENCE / name, covers / name)

    git(seed, "add", ".")
    git(seed, "commit", "-m", "initial artwork")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-u", "origin", "main")
    return remote, seed


def clone_remote(remote: Path, destination: Path) -> Path:
    git(destination.parent, "clone", "--quiet", str(remote), str(destination))
    return destination


def publisher_env() -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            "GIT_AUTHOR_NAME": "Test Worker",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test Worker",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    return environment


def run_publisher(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "animation-live/publish_covers.sh"],
        cwd=str(repo),
        text=True,
        capture_output=True,
        env=publisher_env(),
        timeout=120,
    )


# ---------------------------------------------------------------------------
# Design seed and independent validator
# ---------------------------------------------------------------------------


class SeedDesignTests(unittest.TestCase):
    def test_reference_design_matches_recorded_hashes(self):
        """The immutable reference set is the exact current published design."""
        index = json.loads((BASE / "reference" / "current-covers.json").read_text(encoding="utf-8"))
        recorded = {entry["file"]: entry["sha256"] for entry in index["files"]}
        self.assertEqual(set(recorded), set(EXPECTED))
        for name in EXPECTED:
            with self.subTest(name=name):
                self.assertEqual(sha256(REFERENCE / name), recorded[name])

    def test_published_set_is_valid_after_any_refresh(self):
        """covers/ is mutable; it must always remain a valid 15-file set."""
        checked = vc.validate_all(BASE / "covers")
        self.assertEqual([path.name for path in checked], EXPECTED)

    def test_publisher_and_validator_agree_on_the_fifteen_names(self):
        self.assertEqual(pc.expected_files(), EXPECTED)
        self.assertEqual(sorted(pc.expected_files()), sorted(name for name in EXPECTED))

    def test_url_manifest_covers_all_fifteen_shared_urls(self):
        manifest = json.loads((BASE / "urls.json").read_text(encoding="utf-8"))
        rows = manifest["covers"]
        self.assertEqual(sorted(row["file"] for row in rows), sorted(EXPECTED))
        self.assertEqual(len({row["url"] for row in rows}), 15)
        self.assertEqual(len({row["previous_url"] for row in rows}), 15)
        for row in rows:
            self.assertEqual(row["url"], f"{manifest['base_url']}/{row['file']}")
            self.assertEqual(row["previous_url"], f"{manifest['previous_base_url']}/{row['file']}")


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.covers = seed_tree(self.root)

    def tearDown(self):
        self.temporary.cleanup()

    def test_missing_cover_is_rejected(self):
        (self.covers / EXPECTED[0]).unlink()
        with self.assertRaises(vc.CoverValidationError):
            vc.validate_all(self.covers)

    def test_wrong_dimensions_are_rejected(self):
        Image.new("RGB", (1399, 788), (10, 20, 30)).save(self.covers / EXPECTED[0], "JPEG")
        with self.assertRaises(vc.CoverValidationError):
            vc.validate_all(self.covers)

    def test_non_jpeg_is_rejected(self):
        Image.new("RGB", (vc.WIDTH, vc.HEIGHT), (10, 20, 30)).save(self.covers / EXPECTED[0], "PNG")
        with self.assertRaises(vc.CoverValidationError):
            vc.validate_all(self.covers)

    def test_symlinked_cover_is_rejected(self):
        target = self.root / "outside.jpg"
        make_cover(target)
        path = self.covers / EXPECTED[0]
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises(vc.CoverValidationError):
            vc.validate_all(self.covers)
        self.assertTrue(path.is_symlink())
        self.assertTrue(target.is_file())

    def test_unexpected_file_is_rejected(self):
        (self.covers / "unrelated.jpg").write_bytes(b"not part of the set")
        with self.assertRaises(vc.CoverValidationError):
            vc.validate_all(self.covers)

    def test_tiny_or_flat_file_is_rejected(self):
        (self.covers / EXPECTED[0]).write_bytes(b"tiny")
        with self.assertRaises(vc.CoverValidationError):
            vc.validate_all(self.covers)

    def test_symlinked_root_is_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        link = self.root / "linked"
        link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(vc.CoverValidationError):
            vc.validate_all(link)


# ---------------------------------------------------------------------------
# Install semantics: preserve old outputs, rollback, concurrency
# ---------------------------------------------------------------------------


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.destination = seed_tree(self.root)
        self.staging = Path(self.root) / "staging"
        shutil.copytree(REFERENCE, self.staging)
        self.baseline = hashes(self.destination)

    def tearDown(self):
        self.temporary.cleanup()

    def test_identical_staging_is_a_noop(self):
        result = pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertEqual(result["installed"], [])
        self.assertEqual(len(result["unchanged"]), 15)
        self.assertFalse(result["changed"])
        self.assertEqual(hashes(self.destination), self.baseline)

    def test_only_changed_files_are_replaced(self):
        changed = EXPECTED[0]
        make_cover(self.staging / changed, seed=1)
        expected_new = sha256(self.staging / changed)
        result = pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertEqual(result["installed"], [changed])
        self.assertEqual(sha256(self.destination / changed), expected_new)
        for name in EXPECTED[1:]:
            self.assertEqual(sha256(self.destination / name), self.baseline[name])

    def test_failed_folder_keeps_its_previous_file(self):
        failed = EXPECTED[1]
        changed = EXPECTED[2]
        (self.staging / failed).unlink()
        make_cover(self.staging / changed, seed=2)
        result = pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertIn(failed, result["missing"])
        self.assertEqual(sha256(self.destination / failed), self.baseline[failed])
        self.assertIn(changed, result["installed"])

    def test_require_all_aborts_before_replacing_anything(self):
        (self.staging / EXPECTED[0]).unlink()
        make_cover(self.staging / EXPECTED[1], seed=3)
        with self.assertRaises(pc.PublishError):
            pc.install_staged_covers(
                self.staging, self.destination, EXPECTED, require_all=True
            )
        self.assertEqual(hashes(self.destination), self.baseline)

    def test_missing_previous_cover_for_a_failed_folder_aborts(self):
        failed = EXPECTED[0]
        (self.staging / failed).unlink()
        (self.destination / failed).unlink()
        with self.assertRaises(pc.PublishError):
            pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertFalse((self.destination / failed).exists())
        for name in EXPECTED[1:]:
            self.assertEqual(sha256(self.destination / name), self.baseline[name])

    def test_dry_run_reports_changes_without_touching_files(self):
        make_cover(self.staging / EXPECTED[0], seed=4)
        result = pc.install_staged_covers(
            self.staging, self.destination, EXPECTED, dry_run=True
        )
        self.assertTrue(result["changed"])
        self.assertIn(EXPECTED[0], result["would_install"])
        self.assertEqual(result["installed"], [])
        self.assertEqual(hashes(self.destination), self.baseline)

    def test_unexpected_staging_file_is_rejected(self):
        (self.staging / "unrelated.jpg").write_bytes(b"junk")
        with self.assertRaises(pc.PublishError):
            pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertEqual(hashes(self.destination), self.baseline)

    def test_empty_staging_is_rejected(self):
        empty = Path(self.root) / "empty"
        empty.mkdir()
        with self.assertRaises(pc.PublishError):
            pc.install_staged_covers(empty, self.destination, EXPECTED)
        self.assertEqual(hashes(self.destination), self.baseline)

    def test_concurrent_destination_change_aborts_without_overwriting(self):
        changed = EXPECTED[0]
        concurrent = EXPECTED[1]
        make_cover(self.staging / changed, seed=5)
        concurrent_bytes = b"another worker's newer cover"
        real_sha = pc._sha256
        fired = {"done": False}

        def racing_sha(path: Path) -> str:
            if not fired["done"] and Path(path).name == changed:
                fired["done"] = True
                (self.destination / concurrent).write_bytes(concurrent_bytes)
            return real_sha(path)

        with mock.patch.object(pc, "_sha256", side_effect=racing_sha):
            with self.assertRaises(pc.PublishError):
                pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertEqual((self.destination / concurrent).read_bytes(), concurrent_bytes)
        self.assertEqual(sha256(self.destination / changed), self.baseline[changed])

    def test_install_failure_rolls_back_every_replaced_file(self):
        first, second = EXPECTED[0], EXPECTED[1]
        make_cover(self.staging / first, seed=6)
        make_cover(self.staging / second, seed=7)
        real_replace = pc.os.replace
        calls = {"count": 0}

        def flaky_replace(source, target):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("simulated install failure")
            return real_replace(source, target)

        with mock.patch.object(pc.os, "replace", side_effect=flaky_replace):
            with self.assertRaises(pc.PublishError):
                pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertEqual(hashes(self.destination), self.baseline)

    def test_symlinked_destination_cover_is_refused(self):
        outside = Path(self.root) / "outside.jpg"
        make_cover(outside)
        path = self.destination / EXPECTED[0]
        path.unlink()
        path.symlink_to(outside)
        with self.assertRaises(pc.PublishError):
            pc.install_staged_covers(self.staging, self.destination, EXPECTED)
        self.assertTrue(path.is_symlink())
        self.assertTrue(outside.is_file())

    def test_missing_output_directory_is_created_and_validated(self):
        destination = Path(self.root) / "new-covers"
        result = pc.install_staged_covers(self.staging, destination, EXPECTED)
        self.assertEqual(len(result["installed"]), 15)
        vc.validate_all(destination)


# ---------------------------------------------------------------------------
# Credential and package hygiene
# ---------------------------------------------------------------------------


class CredentialHygieneTests(unittest.TestCase):
    def test_render_requires_a_key_before_touching_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = seed_tree(root)
            baseline = hashes(destination)
            with mock.patch.dict(os.environ, {}, clear=True):
                os.environ.pop("TMDB_API_KEY", None)
                with self.assertRaises(pc.PublishError):
                    pc.publish(destination, report_path=root / "report.json")
            self.assertEqual(hashes(destination), baseline)

    def test_status_and_report_never_contain_the_key(self):
        secret = "super-secret-tmdb-key-value-123456"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = seed_tree(root)
            staging = Path(root) / "staging"
            shutil.copytree(REFERENCE, staging)
            status = root / "status.json"
            with mock.patch.dict(os.environ, {"TMDB_API_KEY": secret}):
                pc.publish(
                    destination,
                    staging_dir=staging,
                    status_path=status,
                    report_path=root / "report.json",
                )
            self.assertNotIn(secret, status.read_text(encoding="utf-8"))
            self.assertFalse((root / "report.json").exists())

    def test_package_has_no_private_files_or_obvious_secrets(self):
        forbidden_names = {".env", ".netrc", "id_rsa", "known_hosts"}
        forbidden_suffixes = {".pem", ".key", ".p12", ".pfx"}
        for path in BASE.rglob("*"):
            if ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.is_file():
                self.assertNotIn(path.name, forbidden_names, str(path))
                self.assertNotIn(path.suffix.lower(), forbidden_suffixes, str(path))

        production = [
            BASE / "publish_covers.py",
            BASE / "publish_covers.sh",
            BASE / "validate_covers.py",
            BASE / "README.md",
            BASE / "requirements.txt",
            BASE / "sources.json",
            BASE / "urls.json",
            BASE.parent / ".github" / "workflows" / "animation-live.yml",
        ]
        patterns = [
            re.compile(r"(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}"),
            re.compile(r"sk-[A-Za-z0-9]{20,}"),
            re.compile(r"AKIA[0-9A-Z]{16}"),
            re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
            re.compile(r"TMDB_API_KEY\s*=\s*['\"]?[A-Za-z0-9_-]{20,}"),
            re.compile(r"api_key=[A-Za-z0-9]{20,}"),
        ]
        for path in production:
            text = path.read_text(encoding="utf-8")
            for pattern in patterns:
                self.assertIsNone(pattern.search(text), f"possible secret in {path}: {pattern}")


# ---------------------------------------------------------------------------
# Git publisher against a temporary bare origin
# ---------------------------------------------------------------------------


class GitPublisherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.remote, self._seed = init_remote_with_package(self.root)
        self.repo = clone_remote(self.remote, self.root / "publisher")

    def tearDown(self):
        self.temporary.cleanup()

    def test_publishes_only_the_changed_cover(self):
        changed = EXPECTED[0]
        make_cover(self.repo / COVER_DIR / changed, seed=11)
        untouched = sha256(self.repo / COVER_DIR / EXPECTED[1])
        result = run_publisher(self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(show_names(self.repo), [f"{COVER_DIR}/{changed}"])
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{changed}"), (self.repo / COVER_DIR / changed).read_bytes())
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{EXPECTED[1]}"), (self.repo / COVER_DIR / EXPECTED[1]).read_bytes())
        self.assertEqual(sha256(self.repo / COVER_DIR / EXPECTED[1]), untouched)
        self.assertEqual(remote_show(self.remote, "README.md"), b"public repository fixture\n")

    def test_no_change_is_a_clean_noop(self):
        before = len(remote_log(self.remote))
        result = run_publisher(self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No cover image changes", result.stdout)
        self.assertEqual(len(remote_log(self.remote)), before)

    def test_refuses_a_non_main_branch(self):
        git(self.repo, "checkout", "-b", "feature")
        make_cover(self.repo / COVER_DIR / EXPECTED[0], seed=12)
        result = run_publisher(self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected main", result.stderr)
        self.assertEqual(len(remote_log(self.remote)), 1)

    def test_refuses_modified_files_outside_the_cover_set(self):
        (self.repo / "README.md").write_text("edited elsewhere\n", encoding="utf-8")
        result = run_publisher(self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the cover set", result.stderr)
        self.assertEqual(len(remote_log(self.remote)), 1)

    def test_refuses_untracked_files_outside_the_cover_set(self):
        (self.repo / "notes.txt").write_text("scratch\n", encoding="utf-8")
        result = run_publisher(self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("untracked files outside", result.stderr)
        self.assertEqual(len(remote_log(self.remote)), 1)

    def test_refuses_pre_staged_unrelated_file_and_restores_the_index(self):
        (self.repo / "README.md").write_text("staged elsewhere\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        result = run_publisher(self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected paths are staged", result.stderr)
        staged = git(self.repo, "diff", "--cached", "--name-only").stdout.splitlines()
        self.assertEqual(staged, ["README.md"])
        self.assertEqual(len(remote_log(self.remote)), 1)

    def test_refuses_a_deleted_cover(self):
        (self.repo / COVER_DIR / EXPECTED[0]).unlink()
        result = run_publisher(self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing cover", result.stderr)
        self.assertEqual(len(remote_log(self.remote)), 1)

    def test_refuses_a_symlinked_cover(self):
        path = self.repo / COVER_DIR / EXPECTED[0]
        path.unlink()
        path.symlink_to(self.repo / COVER_DIR / EXPECTED[1])
        result = run_publisher(self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink", result.stderr)
        self.assertEqual(len(remote_log(self.remote)), 1)

    def test_concurrent_unrelated_push_is_preserved(self):
        other = clone_remote(self.remote, self.root / "other")
        (other / "other-worker.txt").write_text("concurrent work\n", encoding="utf-8")
        git(other, "add", "other-worker.txt")
        git(other, "commit", "-m", "other worker")
        git(other, "push", "origin", "main")

        changed = EXPECTED[0]
        make_cover(self.repo / COVER_DIR / changed, seed=13)
        result = run_publisher(self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(remote_show(self.remote, "other-worker.txt"), b"concurrent work\n")
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{changed}"), (self.repo / COVER_DIR / changed).read_bytes())
        self.assertEqual(len(remote_log(self.remote)), 3)

    def test_concurrent_different_cover_changes_both_survive(self):
        other = clone_remote(self.remote, self.root / "other")
        other_cover = EXPECTED[0]
        publisher_cover = EXPECTED[1]
        make_cover(other / COVER_DIR / other_cover, seed=14)
        other_bytes = (other / COVER_DIR / other_cover).read_bytes()
        git(other, "add", f"{COVER_DIR}/{other_cover}")
        git(other, "commit", "-m", "other worker cover")
        git(other, "push", "origin", "main")

        make_cover(self.repo / COVER_DIR / publisher_cover, seed=15)
        publisher_bytes = (self.repo / COVER_DIR / publisher_cover).read_bytes()
        result = run_publisher(self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{other_cover}"), other_bytes)
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{publisher_cover}"), publisher_bytes)

    def test_concurrent_same_cover_conflict_fails_without_force(self):
        other = clone_remote(self.remote, self.root / "other")
        conflict = EXPECTED[0]
        make_cover(other / COVER_DIR / conflict, seed=16)
        other_bytes = (other / COVER_DIR / conflict).read_bytes()
        git(other, "add", f"{COVER_DIR}/{conflict}")
        git(other, "commit", "-m", "other worker cover")
        git(other, "push", "origin", "main")
        before = len(remote_log(self.remote))

        make_cover(self.repo / COVER_DIR / conflict, seed=17)
        result = run_publisher(self.repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not rebase", result.stderr)
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{conflict}"), other_bytes)
        self.assertEqual(len(remote_log(self.remote)), before)
        # The publisher's commit stays local; nothing was forced onto the remote.
        self.assertEqual(git(self.repo, "rev-list", "--count", "origin/main..HEAD").stdout.strip(), "1")

    def test_identical_concurrent_change_becomes_an_idempotent_noop(self):
        other = clone_remote(self.remote, self.root / "other")
        same = EXPECTED[0]
        make_cover(other / COVER_DIR / same, seed=18)
        expected_bytes = (other / COVER_DIR / same).read_bytes()
        git(other, "add", f"{COVER_DIR}/{same}")
        git(other, "commit", "-m", "other worker cover")
        git(other, "push", "origin", "main")
        before = len(remote_log(self.remote))

        (self.repo / COVER_DIR / same).write_bytes(expected_bytes)
        result = run_publisher(self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already on origin", result.stdout)
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{same}"), expected_bytes)
        self.assertEqual(len(remote_log(self.remote)), before)
        self.assertEqual(git(self.repo, "rev-list", "--count", "origin/main..HEAD").stdout.strip(), "0")

    def test_staged_publish_then_git_publish_end_to_end(self):
        """Exercise the real install path and the real git publisher together."""
        staging = self.root / "staged-render"
        shutil.copytree(REFERENCE, staging)
        failed = EXPECTED[0]
        changed = EXPECTED[1]
        failed_bytes = (self.repo / COVER_DIR / failed).read_bytes()
        (staging / failed).unlink()
        make_cover(staging / changed, seed=19)
        expected_bytes = (staging / changed).read_bytes()

        status = self.root / "status.json"
        result = pc.publish(
            self.repo / COVER_DIR,
            staging_dir=staging,
            status_path=status,
        )
        self.assertIn(changed, result["installed"])
        self.assertIn(failed, result["missing"])
        self.assertEqual((self.repo / COVER_DIR / failed).read_bytes(), failed_bytes)

        published = run_publisher(self.repo)
        self.assertEqual(published.returncode, 0, published.stderr)
        self.assertEqual(show_names(self.repo), [f"{COVER_DIR}/{changed}"])
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{changed}"), expected_bytes)
        self.assertEqual(remote_show(self.remote, f"{COVER_DIR}/{failed}"), failed_bytes)

    def test_script_never_uses_a_force_push(self):
        text = (BASE / "publish_covers.sh").read_text(encoding="utf-8")
        self.assertNotIn("push --force", text)
        self.assertNotIn("push -f", text)
        self.assertNotIn("--force", text)
        self.assertIn("git push --quiet origin \"HEAD:$ALLOWED_BRANCH\"", text)


# ---------------------------------------------------------------------------
# Workflow static safety checks
# ---------------------------------------------------------------------------


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (BASE.parent / ".github" / "workflows" / "animation-live.yml").read_text(encoding="utf-8")

    def test_runs_every_twelve_hours(self):
        self.assertIn('cron: "17 */12 * * *"', self.workflow)

    def test_shares_the_existing_publish_concurrency_group(self):
        self.assertIn("group: nuvio-public-art-writes", self.workflow)
        self.assertIn("cancel-in-progress: false", self.workflow)

    def test_uses_only_the_repository_secret(self):
        self.assertIn("${{ secrets.NUVIO_TMDB_API_KEY }}", self.workflow)
        self.assertNotIn("api_key:", self.workflow)
        self.assertNotIn('TMDB_API_KEY: "', self.workflow)

    def test_renders_tests_and_reproduction_before_publishing(self):
        test_index = self.workflow.index("Test renderer and publisher")
        proof_index = self.workflow.index("Prove the current 15 covers reproduce")
        publish_index = self.workflow.index("Publish changed covers")
        self.assertLess(test_index, publish_index)
        self.assertLess(proof_index, publish_index)

    def test_never_force_pushes_or_runs_on_pull_request(self):
        self.assertNotIn("pull_request", self.workflow)
        self.assertNotIn("--force", self.workflow)
        self.assertNotIn("push --force", self.workflow)

    def test_publish_is_gated_to_main_and_not_dry_run(self):
        publish_block = self.workflow[self.workflow.index("Publish changed covers"):]
        self.assertIn("success() &&", publish_block)
        self.assertIn("github.ref == 'refs/heads/main'", publish_block)
        self.assertIn("github.event.inputs.dry_run != 'true'", publish_block)

    def test_artifact_cannot_include_credentials(self):
        self.assertIn("${{ runner.temp }}/animation-rendered/*.jpg", self.workflow)
        self.assertNotIn("secrets.", self.workflow.split("Upload validated artwork")[1])


if __name__ == "__main__":
    unittest.main()
