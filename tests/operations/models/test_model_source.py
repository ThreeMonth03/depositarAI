"""Allocated-group model seeding stays private, descriptor-bound and pinned."""

from __future__ import annotations

import errno
import os
import stat
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.operations.models import model_source
from depositarai.private_files import DIRECTORY


class _TrackedCloses:
    def __init__(self, failures):
        self.failures = failures
        self.open_file = os.open
        self.close_file = os.close
        self.file_info = os.fstat
        self.owned = {}
        self.attempts = []

    @staticmethod
    def identity(info):
        return info.st_dev, info.st_ino, info.st_mode

    def open(self, path, flags, *args, **kwargs):
        fd = self.open_file(path, flags, *args, **kwargs)
        assert fd not in self.owned, "an owned FD was reused"
        self.owned[fd] = self.identity(self.file_info(fd))
        return fd

    def close(self, fd):
        assert fd not in self.attempts, "an owned close was retried"
        assert self.identity(self.file_info(fd)) == self.owned[fd]
        self.attempts.append(fd)
        self.close_file(fd)
        failure = self.failures.get(len(self.attempts) - 1)
        if failure is not None:
            raise failure

    def remaining(self):
        remaining = []
        for fd, expected in self.owned.items():
            try:
                info = self.file_info(fd)
            except OSError as error:
                if error.errno != errno.EBADF:
                    raise
            else:
                assert self.identity(info) == expected, "FD identity changed"
                remaining.append(fd)
        return remaining

    def release_remaining(self):
        for fd in self.remaining():
            self.close_file(fd)


class SearchModelSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-model-source-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.shared = self.root / "allocated"
        self.shared.mkdir(mode=0o1770)
        self.shared.chmod(0o1770)
        self.source = self.shared / "private-models"
        self.source.mkdir(mode=0o700)
        (self.source / "blobs").mkdir(mode=0o700)
        self.relative = "blobs/pinned-artifact"
        self.artifact = self.source / self.relative
        self.content = b"known pinned nonsecret model fixture\n"
        self.artifact.write_bytes(self.content)
        self.artifact.chmod(0o400)
        self.target = self.root / "private-target"
        self.target.mkdir(mode=0o700)
        self.destination = self.target / "staging"
        self.destination.write_bytes(b"")
        self.destination.chmod(0o600)

    @contextmanager
    def shared_metadata(self, *, uid=None, gid=None, source_uid=None):
        """Model a foreign allocated owner without needing chown or sudo."""
        shared = self.shared.stat()
        source = self.source.stat()
        real_stat, real_fstat = os.stat, os.fstat

        def altered(info):
            changes = {}
            if (info.st_dev, info.st_ino) == (shared.st_dev, shared.st_ino):
                changes["st_uid"] = (
                    os.geteuid() + 10000 if uid is None else uid
                )
                changes["st_gid"] = os.getegid() if gid is None else gid
            if source_uid is not None and (info.st_dev, info.st_ino) == (
                source.st_dev,
                source.st_ino,
            ):
                changes["st_uid"] = source_uid
            if not changes:
                return info
            fields = {
                name: getattr(info, name)
                for name in dir(info)
                if name.startswith("st_")
            }
            return SimpleNamespace(**{**fields, **changes})

        with (
            patch.object(
                model_source.os,
                "stat",
                side_effect=lambda *args, **kw: altered(
                    real_stat(*args, **kw)
                ),
            ),
            patch.object(
                model_source.os,
                "fstat",
                side_effect=lambda *args, **kw: altered(
                    real_fstat(*args, **kw)
                ),
            ),
        ):
            yield

    def read(self, relative="blobs/pinned-artifact"):
        """Find one file the way the model preparation does."""
        with model_source.open_source_root(self.source) as root:
            parent, name = root.relative_parent(relative)
            return os.stat(name, dir_fd=parent, follow_symlinks=False)

    @contextmanager
    def tracked_closes(self, failures):
        trace = _TrackedCloses(failures)
        with (
            patch.object(model_source.os, "open", side_effect=trace.open),
            patch.object(model_source.os, "close", side_effect=trace.close),
        ):
            try:
                yield trace
            finally:
                trace.release_remaining()

    def test_root_close_failure_releases_all_owned_descriptors(self):
        error = OSError(errno.EIO, "synthetic directory close failure")
        with self.tracked_closes({0: error}) as trace:
            with self.assertRaises(OSError) as raised:
                with model_source.open_source_root(self.source) as root:
                    root.relative_parent(self.relative)
                    expected = list(reversed(root.fds))
            self.assertIs(raised.exception, error)
            self.assertEqual(
                trace.remaining(), [], "root left an owned descriptor open"
            )
            self.assertEqual(trace.attempts, expected)

    def test_root_close_errors_follow_standard_exception_context(self):
        for fail_count in (1, 2):
            for body_fails in (False, True):
                with self.subTest(closes=fail_count, body=body_fails):
                    errors = [
                        OSError(errno.EIO, "synthetic first close failure"),
                        OSError(errno.ENOSPC, "synthetic last close failure"),
                    ][:fail_count]
                    body = RuntimeError("synthetic root body failure")
                    with self.tracked_closes(dict(enumerate(errors))) as trace:
                        with self.assertRaises(OSError) as raised:
                            with model_source.open_source_root(
                                self.source
                            ) as root:
                                root.relative_parent(self.relative)
                                expected = list(reversed(root.fds))
                                if body_fails:
                                    raise body
                        self.assertIs(raised.exception, errors[-1])
                        self.assertEqual(trace.remaining(), [])
                        self.assertEqual(trace.attempts, expected)
                        if body_fails:
                            self.assertIs(errors[0].__context__, body)
                            self.assertIs(
                                errors[-1].__context__,
                                errors[-2] if fail_count == 2 else body,
                            )
                        else:
                            self.assertIsNone(errors[-1].__context__)

    def test_private_root_owners_close_created_parents_after_failure(self):
        for create in (False, True):
            with self.subTest(create=create):
                error = OSError(errno.EIO, "synthetic delegated close failure")
                manager = (
                    model_source.create_private_root(self.target, "new-store")
                    if create
                    else model_source.open_private_root(self.target)
                )
                with self.tracked_closes({0: error}) as trace:
                    with self.assertRaises(OSError) as raised:
                        with manager as root:
                            root.relative_parent(
                                "a/b/file" if create else "staging",
                                private=True,
                                create=create,
                            )
                            expected = list(reversed(root.fds))
                    self.assertIs(raised.exception, error)
                    self.assertEqual(trace.remaining(), [])
                    self.assertEqual(trace.attempts, expected)
        self.assertTrue((self.target / "new-store/a/b").is_dir())
        self.assertEqual(self.destination.read_bytes(), b"")

    def test_foreign_sticky_group_ancestor_accepts_private_pinned_source(
        self,
    ):
        with self.shared_metadata():
            with model_source.open_source_root(self.source) as root:
                self.assertEqual(
                    self.source.stat().st_ino, os.fstat(root.fd).st_ino
                )
            self.read()
        self.assertEqual(0o1770, stat.S_IMODE(self.shared.stat().st_mode))
        self.assertEqual(0o700, stat.S_IMODE(self.source.stat().st_mode))
        self.assertEqual(0o400, stat.S_IMODE(self.artifact.stat().st_mode))

    def test_unsafe_modes_and_wrong_gid_are_rejected(
        self,
    ):
        cases = (
            (0o770, os.getegid()),
            (0o1777, os.getegid()),
            (0o1770, os.getegid() + 1),
        )
        for mode, gid in cases:
            with self.subTest(mode=oct(mode), gid=gid):
                self.shared.chmod(mode)
                with self.shared_metadata(gid=gid):
                    with self.assertRaisesRegex(
                        model_source.ModelSourceError,
                        "ancestor_unsafe.*chmod go-w",
                    ):
                        self.read()

    def test_allocated_source_root_requires_operator_owner_and_exact_0700(
        self,
    ):
        self.source.chmod(0o750)
        with self.shared_metadata():
            with self.assertRaisesRegex(
                model_source.ModelSourceError, "root_not_private"
            ):
                self.read()
        self.source.chmod(0o700)
        with self.shared_metadata(source_uid=0):
            with self.assertRaisesRegex(
                model_source.ModelSourceError, "root_not_private"
            ):
                self.read()

    def test_root_owned_sticky_legacy_ancestor_still_accepts_read_only_source(
        self,
    ):
        self.shared.chmod(0o1777)
        self.source.chmod(0o755)
        with self.shared_metadata(uid=0):
            self.read()

    def test_replaced_folders_are_rejected(self):
        for name in ("ancestor", "relative"):
            folder = (
                self.source / "blobs" if name == "relative" else self.shared
            )
            saved = folder.with_name(folder.name + "-saved")
            with self.subTest(folder=name), self.shared_metadata():
                with (
                    self.assertRaisesRegex(
                        model_source.ModelSourceError, "directory_changed"
                    ),
                    model_source.open_source_root(self.source) as root,
                ):
                    root.relative_parent(self.relative)
                    folder.rename(saved)
                    folder.mkdir(mode=0o700)
                folder.rmdir()
                saved.rename(folder)

    def test_a_folder_that_is_replaced_after_the_first_look_is_rejected(self):
        (self.source / "existing").mkdir(mode=0o700)
        for name, create in (("existing", False), ("new", True)):
            with (
                self.subTest(folder=name),
                self.shared_metadata(),
                model_source.open_source_root(self.source) as root,
            ):
                saved = self.root / name
                simulated_stat = os.stat

                def stat_then_replace(
                    path,
                    *args,
                    simulated_stat=simulated_stat,
                    saved=saved,
                    **options,
                ):
                    info = simulated_stat(path, *args, **options)
                    if path == saved.name and not saved.exists():
                        (self.source / path).rename(saved)
                        (self.source / path).mkdir(mode=0o700)
                    return info

                with (
                    patch.object(os, "stat", stat_then_replace),
                    self.assertRaisesRegex(
                        model_source.ModelSourceError, "directory_changed"
                    ),
                ):
                    root.relative_parent(
                        f"{name}/file", private=create, create=create
                    )
                self.assertTrue(saved.exists())

    def test_a_folder_that_is_replaced_after_it_opened_is_not_returned(self):
        folder = self.source / "blobs"
        real_open = os.open

        def open_then_replace(name, *args, **options):
            descriptor = real_open(name, *args, **options)
            if name == folder.name:
                folder.rename(self.root / folder.name)
                folder.mkdir(mode=0o700)
            return descriptor

        with (
            self.shared_metadata(),
            self.assertRaisesRegex(
                model_source.ModelSourceError, "directory_changed"
            ),
            model_source.open_source_root(self.source) as root,
            patch.object(os, "open", open_then_replace),
        ):
            root.relative_parent(self.relative)
            self.fail("the replaced folder was returned")

    def test_a_changed_folder_is_reported_before_its_unsafe_mode(self):
        real_open = os.open
        for folder in (self.root, self.source, self.source / "blobs"):

            def open_then_loosen(name, *args, folder=folder, **options):
                descriptor = real_open(name, *args, **options)
                if name == folder.name:
                    folder.chmod(0o777)
                return descriptor

            with (
                self.subTest(folder=folder.name),
                self.shared_metadata(),
                patch.object(os, "open", open_then_loosen),
                self.assertRaisesRegex(
                    model_source.ModelSourceError, "directory_changed"
                ),
                model_source.open_source_root(self.source) as root,
            ):
                root.relative_parent(self.relative)
            folder.chmod(0o700)

    def test_source_and_relative_paths_cannot_follow_links_or_escape(self):
        alias = self.root / "source-alias"
        alias.symlink_to(self.source, target_is_directory=True)
        with self.assertRaises((OSError, model_source.ModelSourceError)):
            with model_source.open_source_root(alias):
                pass
        for relative in ("../escape", "/absolute", "", None):
            with self.subTest(relative=relative), self.shared_metadata():
                with self.assertRaisesRegex(
                    model_source.ModelSourceError, "relative_path_invalid"
                ):
                    self.read(relative=relative)

    def test_an_unclear_root_path_has_one_fixed_error(self):
        for root in (
            *(True, b"/invalid", "/invalid\x00path"),
            *("relative", "/", "/tmp/../tmp"),
        ):
            with self.subTest(root=root):
                with self.assertRaisesRegex(
                    model_source.ModelSourceError, "root_path_invalid"
                ):
                    with model_source.open_source_root(root):
                        pass

    def test_private_parents_are_created_0700_at_every_depth_under_umask_0002(
        self,
    ):
        previous = os.umask(0o002)
        try:
            with model_source.create_private_root(
                self.target, "new-store"
            ) as root:
                first = root.relative_parent(
                    "manifests/registry/library/model/tag",
                    private=True,
                    create=True,
                )
                self.assertEqual(
                    first[0],
                    root.relative_parent(
                        "manifests/registry/library/model/other",
                        private=True,
                        create=True,
                    )[0],
                )
                for relative in root.directory_fds:
                    directory = root.root / relative
                    self.assertEqual(
                        stat.S_IMODE(directory.stat().st_mode), 0o700
                    )
                self.assertEqual(
                    root.relative_parent(
                        "blobs/sha256-test", private=True, create=True
                    )[1],
                    "sha256-test",
                )
        finally:
            os.umask(previous)

    def test_private_parents_reject_existing_nonprivate_modes_without_repair(
        self,
    ):
        for mode in (0o750, 0o755, 0o770, 0o775):
            with self.subTest(mode=oct(mode)):
                with model_source.create_private_root(
                    self.target, "mode-" + oct(mode)
                ) as root:
                    unsafe = root.root / "existing"
                    unsafe.mkdir(mode=mode)
                    unsafe.chmod(mode)
                    with self.assertRaises(model_source.ModelSourceError):
                        root.relative_parent(
                            "existing/deeper/file", private=True, create=True
                        )
                    self.assertEqual(stat.S_IMODE(unsafe.stat().st_mode), mode)
                    self.assertEqual(list(unsafe.iterdir()), [])

    def test_private_parent_symlink_is_not_followed_or_modified(self):
        with model_source.create_private_root(
            self.target, "linked-store"
        ) as root:
            alias = root.root / "alias"
            alias.symlink_to(self.source, target_is_directory=True)
            with self.assertRaises((OSError, model_source.ModelSourceError)):
                root.relative_parent(
                    "alias/new/file", private=True, create=True
                )
            self.assertFalse((self.source / "new").exists())
            self.assertTrue(alias.is_symlink())

    def test_private_cached_parent_and_root_replacement_are_rejected(self):
        with model_source.create_private_root(
            self.target, "cached-store"
        ) as root:
            root.relative_parent("nested/file", private=True, create=True)
            (root.root / "nested").rename(root.root / "saved")
            (root.root / "nested").mkdir(mode=0o700)
            with self.assertRaisesRegex(
                model_source.ModelSourceError, "directory_changed"
            ):
                root.relative_parent("nested/other", private=True, create=True)
            (root.root / "nested").rmdir()
            (root.root / "saved").rename(root.root / "nested")
        with self.assertRaisesRegex(
            model_source.ModelSourceError, "directory_changed"
        ):
            with model_source.create_private_root(
                self.target, "replaced-store"
            ) as root:
                root.root.rename(self.target / "saved-store")
                root.root.mkdir(mode=0o700)

    def test_private_creation_requires_explicit_policy_and_one_new_root_leaf(
        self,
    ):
        with model_source.open_private_root(self.target) as root:
            for options in (
                {"create": True},
                {"private": 1},
                {"private": True, "create": 1},
            ):
                with self.subTest(options=options):
                    with self.assertRaisesRegex(
                        model_source.ModelSourceError,
                        "creation_policy_invalid",
                    ):
                        root.relative_parent("new/file", **options)
            self.assertFalse((self.target / "new").exists())
        for name in (
            "",
            ".",
            "..",
            "../escaped",
            "/absolute",
            "a\x00b",
            "a\nb",
            None,
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(
                    model_source.ModelSourceError, "root_name_invalid"
                ):
                    with model_source.create_private_root(self.target, name):
                        pass
        with self.assertRaises(FileExistsError):
            with model_source.create_private_root(self.root, self.target.name):
                pass
        self.assertEqual(self.destination.read_bytes(), b"")

    def test_default_source_reading_preserves_0755_intermediate_contract(self):
        (self.source / "blobs").chmod(0o755)
        with self.shared_metadata():
            with model_source.open_source_root(self.source) as root:
                parent, name = root.relative_parent(self.relative)
                self.assertEqual(stat.S_IMODE(os.fstat(parent).st_mode), 0o755)
                self.assertEqual(name, self.artifact.name)

    def test_new_parent_fstat_failure_keeps_child_in_cleanup_owner(self):
        real_open, real_fstat = os.open, os.fstat
        error = OSError(errno.EIO, "synthetic child validation failure")
        child = None
        failed = False
        with model_source.create_private_root(
            self.target, "fault-store"
        ) as root:

            def open_child(name, flags, *args, **kwargs):
                nonlocal child
                fd = real_open(name, flags, *args, **kwargs)
                if name == "nested" and flags == DIRECTORY:
                    child = fd
                return fd

            def fail_child(fd):
                nonlocal failed
                if fd == child and not failed:
                    self.assertIn(fd, root.fds)
                    failed = True
                    raise error
                return real_fstat(fd)

            with (
                patch.object(model_source.os, "open", side_effect=open_child),
                patch.object(model_source.os, "fstat", side_effect=fail_child),
                self.assertRaises(OSError) as raised,
            ):
                root.relative_parent("nested/file", private=True, create=True)
            self.assertIs(raised.exception, error)
            self.assertTrue(failed)
            self.assertNotIn("nested", root.directory_fds)
            self.assertEqual(
                stat.S_IMODE((root.root / "nested").stat().st_mode), 0o700
            )
            owned = tuple(root.fds)
        for fd in owned:
            with self.subTest(fd=fd), self.assertRaises(OSError) as raised:
                real_fstat(fd)
            self.assertEqual(raised.exception.errno, errno.EBADF)


if __name__ == "__main__":
    unittest.main()
