"""Exercise scratch expiry with disposable directories and mount fixtures."""

import os
import shlex
import sys
import tempfile
import time
import unittest
from configparser import ConfigParser
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from scripts.operations import cleanup_scratch as cleanup
from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.integration, pytest.mark.dedicated]

SERVICE = (
    repository_root()
    / "deploy/systemd/depositarai-scratch-cleanup.service.example"
)


class ScratchCleanupTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "scratch"
        self.root.mkdir(mode=0o700)
        self.now = int(time.time())
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.err = self.enterContext(redirect_stderr(StringIO()))

    def run_dir(self, name, *, days=8, regenerable="yes"):
        run = self.root / f"run-{name}"
        run.mkdir()
        marker = run / cleanup.MARKER
        marker.write_text(
            f"owner: agent\npurpose: build cache\nregenerable: {regenerable}\n"
        )
        self.age(run, days)
        return run

    def age(self, run, days=8):
        age = self.now - days * cleanup.DAY
        for path in (*run.rglob("*"), run):
            os.utime(path, (age, age), follow_symlinks=False)

    def cleanup(self, *flags, root=None):
        with patch.object(cleanup.time, "time", return_value=self.now):
            return cleanup.main([str(root or self.root), *flags])

    def test_only_old_opted_in_direct_children_are_removed(self):
        stale = self.run_dir("stale")
        (stale / "build-cache" / "nested").mkdir(parents=True)
        (stale / "build-cache" / "nested" / "rebuildable").touch()
        self.age(stale)
        protected = self.run_dir("protected", regenerable="no")
        recent = self.run_dir("recent", days=6)
        boundary = self.run_dir("boundary", days=7)
        unmarked = self.root / "run-unmarked"
        unmarked.mkdir()
        (unmarked / "nested").mkdir()
        (unmarked / "nested" / cleanup.MARKER).write_bytes(
            (stale / cleanup.MARKER).read_bytes()
        )
        unmatched = self.run_dir("foreign")
        unmatched = unmatched.rename(self.root / "foreign")
        self.assertEqual(self.cleanup(), 0)
        self.assertFalse(stale.exists())
        self.assertEqual(
            set(self.root.iterdir()),
            {protected, recent, boundary, unmarked, unmatched},
        )
        self.assertIn(f"Removed {str(stale)!r}", self.out.getvalue())

    def test_configurable_age_and_dry_run(self):
        stale = self.run_dir("recent", days=2)
        self.assertEqual(self.cleanup("--days", "1", "--dry-run"), 0)
        self.assertTrue(stale.is_dir())
        self.assertIn(f"Would remove {str(stale)!r}", self.out.getvalue())
        self.assertEqual(self.cleanup("--days", "1"), 0)
        self.assertFalse(stale.exists())

    def test_user_service_appends_records_in_the_private_state_directory(self):
        unit = ConfigParser(interpolation=None)
        unit.read(SERVICE, encoding="utf-8")
        service = unit["Service"]
        self.assertEqual(
            service["StateDirectory"], "depositarai-scratch-cleanup"
        )
        self.assertEqual(service["StateDirectoryMode"], "0700")
        self.assertEqual(service["UMask"], "0077")
        mode, path = shlex.split(service["ExecStart"])[-2:]
        self.assertEqual(
            (mode, path), ("--log-file", "${STATE_DIRECTORY}/cleanup.log")
        )
        state = self.base / service["StateDirectory"]
        state.mkdir(mode=0o700)
        log = state / "cleanup.log"

        self.assertEqual(self.cleanup(mode, str(log)), 0)
        empty_run = log.read_text(encoding="utf-8")
        self.assertIn("Scratch cleanup finished (status 0)", empty_run)
        stale = self.run_dir("stale")
        self.assertEqual(self.cleanup(mode, str(log)), 0)
        records = log.read_text(encoding="utf-8")
        self.assertTrue(records.startswith(empty_run))
        self.assertEqual(records.count("Scratch cleanup started"), 2)
        self.assertIn(f"Removed {str(stale)!r}", records)
        self.assertFalse(stale.exists())

    def test_rotates_during_cleanup_and_keeps_one_backup(self):
        log = self.base / "cleanup.log"
        log.write_text("previous run\n", encoding="utf-8")
        for index in range(20):
            self.run_dir(f"stale-{index}")
        limit = 512
        with patch.object(cleanup, "LOG_MAX_BYTES", limit):
            self.assertEqual(self.cleanup("--log-file", str(log)), 0)
        self.assertEqual(list(self.root.iterdir()), [])
        logs = set(self.base.glob("cleanup.log*"))
        self.assertEqual(logs, {log, log.with_suffix(".log.1")})
        for path in logs:
            self.assertLessEqual(path.stat().st_size, limit)
            self.assertNotIn("previous run", path.read_text(encoding="utf-8"))
        self.assertIn("status 0", log.read_text(encoding="utf-8"))

    def test_logs_failure_and_returns_the_cleanup_status(self):
        log = self.base / "cleanup.log"
        self.assertEqual(
            self.cleanup("--log-file", str(log), root=self.base / "missing"), 1
        )
        records = log.read_text(encoding="utf-8")
        self.assertIn("ERROR Scratch cleanup failed", records)
        self.assertIn("ERROR Scratch cleanup finished (status 1)", records)

    def test_unavailable_log_preserves_scratch(self):
        stale = self.run_dir("stale")
        log = self.base / "missing" / "cleanup.log"
        self.assertEqual(self.cleanup("--log-file", str(log)), 1)
        self.assertIn("Scratch cleanup log failed", self.err.getvalue())
        self.assertTrue(stale.is_dir())

    def test_malformed_marker_is_ignored(self):
        run = self.run_dir("bad")
        marker = run / cleanup.MARKER
        for content in (
            b"regenerable: yes\n",
            b"owner: agent\npurpose: cache\n"
            b"regenerable: yes\nregenerable: no\n",
            b"owner: agent\npurpose: \xff\nregenerable: yes\n",
        ):
            with self.subTest(content=content):
                marker.write_bytes(content)
                age = self.now - 8 * cleanup.DAY
                os.utime(marker, (age, age))
                self.assertEqual(self.cleanup(), 0)
                self.assertTrue(run.is_dir())

    def test_symlink_candidates_and_markers_are_ignored(self):
        marked = self.run_dir("real")
        target = self.base / "retained"
        marked.rename(target)
        (self.root / "run-alias").symlink_to(target, target_is_directory=True)
        unmarked = self.root / "run-unmarked"
        unmarked.mkdir()
        (unmarked / cleanup.MARKER).symlink_to(target / cleanup.MARKER)
        self.assertEqual(self.cleanup(), 0)
        self.assertTrue((self.root / "run-alias").is_symlink())
        self.assertTrue(unmarked.is_dir())
        self.assertTrue(target.is_dir())

    def test_linked_entries_preserve_the_run_and_the_receipt(self):
        stale = self.run_dir("stale")
        cache = stale / "build-cache"
        cache.mkdir()
        kept = self.base / "evidence"
        kept.mkdir()
        receipt = kept / "receipt"
        receipt.touch()
        link = cache / "linked"
        for make_link in (link.symlink_to, link.hardlink_to):
            with self.subTest(make_link=make_link):
                make_link(receipt)
                self.age(stale)
                self.assertEqual(self.cleanup(), 1)
                self.assertTrue(stale.is_dir())
                self.assertTrue(receipt.is_file())
                link.unlink()

    def test_out_of_layout_and_retained_artifacts_preserve_the_run(self):
        stale = self.run_dir("unexpected")
        (stale / "unknown").mkdir()
        self.age(stale)
        protected = self.run_dir("protected")
        cache = protected / "scan-cache"
        cache.mkdir()
        for name in ("receipts.json", "snapshot.gguf", ".sealed", "data"):
            with self.subTest(name=name):
                retained = cache / name
                retained.touch()
                self.age(protected)
                self.assertEqual(self.cleanup("--dry-run"), 1)
                self.assertEqual(self.cleanup(), 1)
                self.assertTrue(retained.is_file())
                self.assertTrue((stale / "unknown").is_dir())
                retained.unlink()

    def test_recent_payload_preserves_a_run_with_an_old_marker(self):
        stale = self.run_dir("stale")
        cache = stale / "test-fixtures"
        cache.mkdir()
        self.age(stale)
        recently_written = cache / "fixture"
        recently_written.touch()
        self.assertEqual(self.cleanup(), 1)
        self.assertTrue(recently_written.is_file())

    def test_refuses_root_with_symlink_ancestor(self):
        alias = self.base / "alias"
        alias.symlink_to(self.base, target_is_directory=True)
        stale = self.run_dir("stale")
        self.assertEqual(self.cleanup(root=alias / "scratch"), 1)
        self.assertTrue(stale.is_dir())

    def test_refuses_world_writable_scratch_root(self):
        self.root.chmod(0o777)
        self.assertEqual(self.cleanup(), 1)
        self.assertIn("writable only by that user", self.err.getvalue())

    def test_mount_boundary_preserves_entire_run_and_other_runs_expire(self):
        stale = self.run_dir("stale")
        outside = stale / "scan-cache"
        outside.mkdir()
        fixture = outside.stat()
        sibling = stale / "build-cache"
        sibling.mkdir()
        (sibling / "rebuildable").touch()
        self.age(stale)
        ordinary = self.run_dir("ordinary")
        actual_mount = cleanup.filesystem

        def mount(fd):
            if os.path.samestat(os.fstat(fd), fixture):
                return fixture.st_dev, "separate-mount-on-same-device"
            return actual_mount(fd)

        with patch.object(cleanup, "filesystem", mount):
            self.assertEqual(self.cleanup(), 1)
        self.assertTrue(sibling.exists())
        self.assertTrue(outside.is_dir())
        self.assertFalse(ordinary.exists())
        self.assertIn("mount boundary", self.err.getvalue())

    def test_fifo_marker_is_ignored_without_opening_it(self):
        run = self.run_dir("fifo")
        (run / cleanup.MARKER).unlink()
        os.mkfifo(run / cleanup.MARKER)
        self.assertEqual(self.cleanup(), 0)
        self.assertTrue(run.is_dir())

    def test_refuses_root_even_for_dry_run(self):
        with patch.object(cleanup.os, "geteuid", return_value=0):
            with self.assertRaises(SystemExit) as result:
                cleanup.main([str(self.root), "--dry-run"])
        self.assertEqual(result.exception.code, 2)
        self.assertIn("refusing to run as root", self.err.getvalue())
