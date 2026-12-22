"""Model snapshots and interrupted transfers using disposable directories."""

import os
import shutil
import signal
import stat
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from search.operations import config, model_cache, model_integrity, state
from search.operations.config import MODEL_ROLES, ModelDigests, validate_config
from tests.unit.deployment.test_composition import product

pytestmark = pytest.mark.unit


class ModelFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="model-cache-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        paths = {role: self.root / role for role in MODEL_ROLES}
        for role, root in paths.items():
            root.mkdir(mode=0o700)
            (root / "empty").mkdir(mode=0o700)
            (root / "nested").mkdir(mode=0o700)
            (root / "nested/model").write_bytes(role.encode() * 8)
        self.config = replace(
            product(),
            state_root=self.root / "state",
            **{f"{role}_model_root": root for role, root in paths.items()},
        )
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)

    def copy(self):
        return model_cache.sync_model_cache(self.config, self.cache)

    def target(self, report):
        generation = self.cache / report["generation"]
        return replace(
            self.config,
            model_digests=ModelDigests(**report["model_digests"]),
            **{
                f"{role}_model_root": generation / role for role in MODEL_ROLES
            },
        )


class ModelCacheTests(ModelFixture):
    def retry_after_timeout(self):
        deadline = time.monotonic() + 2
        while True:
            try:
                return self.copy()
            except model_cache.ModelCacheError as error:
                # The timed-out worker may still be releasing the cache lock.
                if str(error) != "product_model_cache_busy":
                    raise
                if time.monotonic() >= deadline:
                    raise
            time.sleep(0.01)

    def test_resumes_partial_file_without_touching_product_state(self):
        transfer = model_cache._write_remaining

        def blocked_read(fd, size):
            time.sleep(3)
            return read(fd, size)

        read = os.read

        def interrupt(src, dst, *, start, size):
            transfer(src, dst, start=start, size=5)
            with patch.object(os, "read", blocked_read):
                transfer(src, dst, start=5, size=size)

        def resume(src, dst, *, start, size):
            if os.fstat(src).st_ino == source_inode and start != 5:
                raise AssertionError("the verified prefix was discarded")
            transfer(src, dst, start=start, size=size)

        source_inode = (
            (self.config.api_model_root / "nested/model").stat().st_ino
        )

        with state.locked_state(self.config, create=True):
            with (
                patch.object(model_cache, "_write_remaining", interrupt),
                patch.object(model_integrity, "SOURCE_TIMEOUT_SECONDS", 0.5),
                self.assertRaisesRegex(
                    ValueError, "product_model_source_timeout"
                ),
            ):
                self.copy()
            (staged,) = self.cache.iterdir()
            self.assertTrue(staged.name.endswith(".partial"))
            self.assertEqual(
                b"apiap", (staged / "api/nested/model").read_bytes()
            )
            with patch.object(model_cache, "_write_remaining", resume):
                report = self.retry_after_timeout()
        self.assertFalse(staged.exists())
        target = self.target(report)
        self.assertEqual(
            target.model_digests, model_integrity.model_digests(target)
        )
        self.assertEqual(
            0o400,
            stat.S_IMODE(
                (target.api_model_root / "nested/model").stat().st_mode
            ),
        )
        self.assertTrue((target.api_model_root / "empty").is_dir())
        for directory in (
            target.api_model_root.parent,
            target.api_model_root,
            target.api_model_root / "empty",
            target.api_model_root / "nested",
        ):
            self.assertEqual(0o500, stat.S_IMODE(directory.stat().st_mode))
        self.assertEqual("reused", self.copy()["status"])

    def test_stalled_source_listing_returns_and_keeps_published_generation(
        self,
    ):
        previous = self.target(self.copy()).api_model_root.parent
        original = os.listdir
        source_ino = self.config.api_model_root.stat().st_ino

        def stalled(path):
            if isinstance(path, int) and os.fstat(path).st_ino == source_ino:
                signal.pause()
            return original(path)

        with (
            patch.object(os, "listdir", stalled),
            patch.object(model_integrity, "SOURCE_TIMEOUT_SECONDS", 0.25),
            patch.object(model_integrity.select, "poll") as poll,
            patch.object(
                model_integrity,
                "_retire_worker",
                wraps=model_integrity._retire_worker,
            ) as retire,
            self.assertRaisesRegex(ValueError, "product_model_source_timeout"),
        ):
            poll.return_value.poll.return_value = []
            self.copy()
        poll.return_value.poll.assert_called_once_with(250)
        retire.assert_called_once()
        self.assertEqual([previous], list(self.cache.iterdir()))
        self.assertEqual("reused", self.retry_after_timeout()["status"])

    def test_completed_worker_releases_cache_lock_before_exit(self):
        write = os.write
        retire = model_integrity._retire_worker
        workers = []

        def wait_after_reply(fd, data):
            written = write(fd, data)
            if stat.S_ISFIFO(os.fstat(fd).st_mode):
                time.sleep(3)
            return written

        try:
            with (
                patch.object(os, "write", wait_after_reply),
                patch.object(
                    model_integrity, "_retire_worker", workers.append
                ),
            ):
                self.assertEqual("published", self.copy()["status"])
                self.assertEqual("reused", self.copy()["status"])
        finally:
            for pid in workers:
                retire(pid)

    def test_publish_rechecks_inode_after_rename(self):
        rename = os.rename

        def swap(source, target, **descriptors):
            rename(source, target, **descriptors)
            published = self.cache / target
            displaced = self.cache / "displaced"
            rename(published, displaced)
            shutil.copytree(displaced, published)

        with (
            patch.object(model_cache.os, "rename", swap),
            self.assertRaisesRegex(ValueError, "cache_inventory_mismatch"),
        ):
            self.copy()

    def test_reuse_checks_directory_and_file_permissions(self):
        target = self.target(self.copy())
        for path, bad_mode, original in (
            (target.api_model_root / "nested", 0o755, 0o500),
            (target.embedding_model_root / "nested/model", 0o600, 0o400),
        ):
            with self.subTest(mode=bad_mode):
                path.chmod(bad_mode)
                try:
                    with self.assertRaisesRegex(ValueError, "tree_unreadable"):
                        self.copy()
                finally:
                    path.chmod(original)

    def test_destination_requires_persistent_local_storage(self):
        for filesystem in ("nfs4", "tmpfs"):
            with (
                self.subTest(filesystem=filesystem),
                patch.object(
                    config, "_mounts", return_value=[(self.cache, filesystem)]
                ),
                self.assertRaisesRegex(ValueError, "cache_storage_not_local"),
            ):
                self.copy()
        self.assertEqual([], list(self.cache.iterdir()))

    def test_failed_generation_does_not_change_previous_cache(self):
        prior = self.target(self.copy())
        marker = prior.api_model_root / "nested/model"
        inode, contents = marker.stat().st_ino, marker.read_bytes()
        (self.config.api_model_root / "nested/model").write_bytes(b"changed")
        with (
            patch.object(model_cache, "_write_remaining", side_effect=OSError),
            self.assertRaisesRegex(ValueError, "cache_io_failed"),
        ):
            self.copy()
        self.assertEqual(
            (inode, contents), (marker.stat().st_ino, marker.read_bytes())
        )
        self.assertEqual(
            [marker.parents[2]], sorted(self.cache.glob("models-*"))
        )

    def test_changed_bound_source_and_unsafe_source_fail_before_publication(
        self,
    ):
        digests = model_integrity.model_digests(self.config)
        self.config = replace(self.config, model_digests=digests)
        model = self.config.api_model_root / "nested/model"
        model.write_bytes(b"x" * model.stat().st_size)
        with self.assertRaisesRegex(
            ValueError, "product_model_digest_mismatch"
        ):
            self.copy()
        model.unlink()
        model.symlink_to(self.config.embedding_model_root / "nested/model")
        with self.assertRaisesRegex(
            ValueError, "product_model_cache_io_failed"
        ):
            self.copy()
        self.assertEqual([], list(self.cache.iterdir()))

    def test_concurrent_sync_and_overlapping_destination_are_rejected(self):
        with model_cache._cache_directory(self.cache):
            with self.assertRaisesRegex(
                ValueError, "product_model_cache_busy"
            ):
                self.copy()
        with self.assertRaisesRegex(ValueError, "product_model_cache_overlap"):
            model_cache.sync_model_cache(
                self.config, self.config.api_model_root
            )

    def test_digest_configuration_has_exact_roles_and_lowercase_sha256(self):
        value = self.target(self.copy()).to_dict()
        self.assertEqual(value, validate_config(value).to_dict())
        valid = value["model_digests"]
        for digests in (
            None,
            {},
            {**valid, "api": "A" * 64},
            {**valid, "extra": "0" * 64},
        ):
            with (
                self.subTest(digests=digests),
                self.assertRaisesRegex(
                    ValueError, "product_model_digests_invalid"
                ),
            ):
                validate_config({**value, "model_digests": digests})
