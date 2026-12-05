"""Publish layer: atomic install, rollback, symlink refusal, concurrency guards."""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decades_live import publish  # noqa: E402
from decades_live.pipeline import expected_cover_names  # noqa: E402
from decades_live.publish import (  # noqa: E402
    PublishError,
    install_staged,
    restore_from_backup,
    sha256_file,
)

NAMES = expected_cover_names()


def make_set(root: Path, tag: bytes) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(NAMES):
        (root / name).write_bytes(tag + b":" + name.encode() + b":" + bytes([index]))


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="decades-live-publish-"))
        self.staging = self.base / "staging"
        self.destination = self.base / "covers"
        self.backup = self.base / "backup"
        make_set(self.staging, b"new")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def test_installs_every_changed_cover(self):
        make_set(self.destination, b"old")
        result = install_staged(self.staging, self.destination, expected_names=NAMES)
        self.assertEqual(sorted(result["installed"]), sorted(NAMES))
        for name in NAMES:
            self.assertEqual(sha256_file(self.destination / name), sha256_file(self.staging / name))

    def test_creates_a_missing_destination_directory(self):
        result = install_staged(self.staging, self.destination, expected_names=NAMES)
        self.assertEqual(len(result["installed"]), len(NAMES))
        self.assertTrue(self.destination.is_dir())

    def test_no_op_when_bytes_are_identical(self):
        make_set(self.destination, b"new")
        result = install_staged(self.staging, self.destination, expected_names=NAMES)
        self.assertEqual(result["installed"], [])
        self.assertEqual(sorted(result["unchanged"]), sorted(NAMES))

    def test_dry_run_never_touches_the_destination(self):
        make_set(self.destination, b"old")
        before = {name: sha256_file(self.destination / name) for name in NAMES}
        result = install_staged(
            self.staging, self.destination, expected_names=NAMES, dry_run=True
        )
        self.assertTrue(result["dry_run"])
        self.assertEqual(sorted(result["changed"]), sorted(NAMES))
        self.assertEqual(
            {name: sha256_file(self.destination / name) for name in NAMES}, before
        )

    def test_refuses_an_extra_staged_file(self):
        (self.staging / "notes.txt").write_text("unexpected")
        with self.assertRaises(PublishError):
            install_staged(self.staging, self.destination, expected_names=NAMES)

    def test_refuses_a_missing_staged_file(self):
        (self.staging / NAMES[0]).unlink()
        with self.assertRaises(PublishError):
            install_staged(self.staging, self.destination, expected_names=NAMES)

    def test_refuses_a_symlinked_staged_cover(self):
        target = self.base / "target.bin"
        target.write_bytes(b"outside")
        (self.staging / NAMES[0]).unlink()
        (self.staging / NAMES[0]).symlink_to(target)
        with self.assertRaises(PublishError):
            install_staged(self.staging, self.destination, expected_names=NAMES)

    def test_refuses_a_symlinked_destination_root(self):
        real = self.base / "real-covers"
        real.mkdir()
        self.destination.symlink_to(real)
        with self.assertRaises(PublishError):
            install_staged(self.staging, self.destination, expected_names=NAMES)

    def test_concurrent_change_aborts_and_rolls_back(self):
        make_set(self.destination, b"old")
        original = {name: sha256_file(self.destination / name) for name in NAMES}
        target = self.destination / NAMES[1]
        real = publish.sha256_file
        calls = {"dest": 0}

        def fake(path):
            if Path(path) == target:
                calls["dest"] += 1
                if calls["dest"] >= 2:
                    return "0" * 64
            return real(path)

        with mock.patch.object(publish, "sha256_file", side_effect=fake):
            with self.assertRaises(PublishError):
                install_staged(self.staging, self.destination, expected_names=NAMES)

        self.assertEqual({name: sha256_file(self.destination / name) for name in NAMES}, original)

    def test_backup_restore_restores_and_deletes(self):
        make_set(self.backup, b"old")
        (self.backup / NAMES[-1]).unlink()  # this cover was new in the install
        make_set(self.destination, b"new")
        restore_from_backup(self.destination, self.backup, expected_names=NAMES)
        for name in NAMES[:-1]:
            self.assertEqual((self.destination / name).read_bytes(), b"old:" + name.encode() + b":" + bytes([NAMES.index(name)]))
        self.assertFalse((self.destination / NAMES[-1]).exists())


if __name__ == "__main__":
    unittest.main()
