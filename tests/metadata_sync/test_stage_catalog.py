"""Real sealed metadata, private receipts and CLI contracts without Docker."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai.operations import cli
from depositarai.operations.metadata_sync import receipts, stage_catalog
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from depositarai.operations.metadata_sync.receipts import locked_state
from depositarai.operations.shared import persistent_usage
from depositarai.site import SITE
from tests.metadata_sync.fixtures import keyset_page

REVISION = "a" * 40


def dataset():
    return {
        "id": "00000000-0000-4000-8000-000000000001",
        "name": "test-dataset",
        "title": "Public metadata",
        "private": False,
        "state": "active",
        "type": "dataset",
        "resources": [],
    }


class ProductLifecycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-product-lifecycle-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state_root = self.root / "product"
        self.rows, self.fetch_calls = [dataset()], 0
        self.addCleanup(patch.stopall)
        patch.object(stage_catalog, "revision", return_value=REVISION).start()

    def fetch(self, after_id, rows, _deadline):
        self.fetch_calls += 1
        return keyset_page(self.rows, after_id, rows)

    def operation(self, store):
        return receipts.operation(
            store, REVISION, record_failure=lambda *_arguments: None
        )

    def sync(self, **options):
        return stage_catalog.sync_metadata(
            self.state_root, fetch=self.fetch, **options
        )

    def records(self):
        """Return the published candidate and every operation receipt."""
        with locked_state(self.state_root) as store:
            return (
                store.read("candidate.json"),
                receipts.operation_receipts(store),
            )

    def test_first_and_repeat_sync_do_not_invent_an_active_release(self):
        first, second = self.sync(), self.sync()
        self.assertEqual(8, self.fetch_calls)
        self.assertFalse(first["active_changed"])
        self.assertTrue(second["unchanged"])
        self.assertEqual(
            "previous_staged_metadata", second["comparison_baseline"]
        )
        candidate, receipts = self.records()
        self.assertEqual(REVISION, candidate["source_revision"])
        self.assertEqual(
            [("sync", "staged", False)] * 2,
            [
                (item["operation"], item["status"], item["active_changed"])
                for item in receipts
            ],
        )
        self.assertFalse((self.state_root / "active.json").exists())

    def test_only_a_site_with_a_filter_repeats_the_download(self):
        first, second = dataset(), {**dataset(), "title": "Changed"}
        for site, scans, expected in (
            (SITE, [first, second], None),
            (
                replace(SITE, filter="organization:parks"),
                [first, second, second, second],
                1,
            ),
        ):
            remaining = iter(scans)

            def fetch(after_id, rows, _deadline):
                if after_id is None:
                    self.rows = [next(remaining)]
                return keyset_page(self.rows, after_id, rows)

            with (
                self.subTest(filter=site.filter),
                patch.object(stage_catalog, "SITE", site),
                patch.object(self, "fetch", fetch),
                patch("time.sleep"),
            ):
                if expected is None:
                    with self.assertRaises(MetadataSourceError):
                        self.sync()
                else:
                    self.assertEqual(expected, self.sync()["retry_count"])

    def test_download_failure_keeps_previous_candidate(self):
        first = self.sync()
        with self.assertRaises(ValueError):
            stage_catalog.sync_metadata(
                self.state_root,
                fetch=lambda *args: {"count": 2, "results": []},
            )
        candidate, receipts = self.records()
        self.assertEqual(first["bundle_id"], candidate["bundle_id"])
        self.assertIn("failed", {item["status"] for item in receipts})

    def test_invalid_profile_set_keeps_previous_candidate_for_sync(
        self,
    ):
        from depositarai.operations.documents.sets import ProfileSetError

        first = self.sync()
        invalid = self.root / ("profile-set-" + "a" * 64 + ".json")
        invalid.write_bytes(b"{}")
        invalid.chmod(0o600)
        with self.assertRaises(ProfileSetError):
            self.sync(selection=ProfileSelection(profile_set=invalid))
        self.assertEqual(first["bundle_id"], self.records()[0]["bundle_id"])

    def test_profile_baseline_reaches_sync_without_candidate_loss(
        self,
    ):
        from depositarai.operations.documents.sets import ProfileSetError
        from depositarai.operations.metadata_sync import sync as catalog_sync

        first = self.sync()
        baseline = Path(first["bundle_path"])
        previous = (self.state_root / "candidate.json").read_bytes()
        invalid = self.root / ("profile-set-" + "b" * 64 + ".json")
        invalid.write_bytes(b"{}")
        invalid.chmod(0o600)
        with patch.object(
            catalog_sync, "sync", wraps=catalog_sync.sync
        ) as sync:
            with self.assertRaises(ProfileSetError):
                self.sync(
                    selection=ProfileSelection(
                        profile_set=invalid, profile_baseline_bundle=baseline
                    ),
                )
            # The wrong set is refused before a download can start.
            sync.assert_not_called()
        self.assertEqual(
            previous,
            (self.state_root / "candidate.json").read_bytes(),
        )

    def test_product_marker_preserves_the_staged_baseline(self):
        first = self.sync()
        marker = self.state_root / "product.json"
        marker.write_text('{"configuration_sha256": "of the old settings"}')
        self.assertEqual(
            "previous_staged_metadata", self.sync()["comparison_baseline"]
        )
        self.assertEqual(first["bundle_id"], self.records()[0]["bundle_id"])

    def test_only_a_private_folder_outside_the_checkout_is_used(self):
        shared, private = self.root / "shared", self.root / "private"
        shared.mkdir(mode=0o755)
        private.mkdir(mode=0o700)
        link = self.root / "link"
        link.symlink_to(private)
        inside = stage_catalog.ROOT / "sync-state"
        for path, message in (
            (Path("relative"), "path_unsafe"),
            (link, "path_unsafe"),
            (shared, "directory_unsafe"),
            (inside, "not_dedicated"),
            (stage_catalog.ROOT.parent, "not_dedicated"),
        ):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(ValueError, message),
            ):
                stage_catalog.sync_metadata(path, fetch=self.fetch)
        self.assertFalse(inside.exists())
        self.assertEqual([], list(private.iterdir()))
        with self.assertRaises(FileNotFoundError):
            stage_catalog.sync_metadata(
                self.root / "missing" / "state", fetch=self.fetch
            )

    def test_a_new_folder_needs_a_private_parent_and_is_not_the_home(self):
        shared = self.root / "shared"
        shared.mkdir(mode=0o755)
        with self.assertRaisesRegex(ValueError, "directory_unsafe"):
            stage_catalog.sync_metadata(shared / "state", fetch=self.fetch)
        self.assertEqual([], list(shared.iterdir()))
        home = self.root / "home"
        home.mkdir(mode=0o700)
        with (
            patch.dict(os.environ, HOME=str(home)),
            self.assertRaisesRegex(ValueError, "not_dedicated"),
        ):
            stage_catalog.sync_metadata(home, fetch=self.fetch)
        self.assertEqual([], list(home.iterdir()))

    def test_a_wrong_option_writes_nothing(self):
        for option, message in (
            ({"cache_ttl_seconds": -1}, "TTL: expected 0 to 604800"),
            (
                {"selection": ProfileSelection(profile_set=[])},
                "profile_set: expected a path",
            ),
        ):
            with (
                self.subTest(option=option),
                self.assertRaisesRegex(ValueError, message),
            ):
                self.sync(**option)
            self.assertFalse(self.state_root.exists())

    def test_unmarked_nonempty_directory_is_not_adopted(self):
        self.state_root.mkdir(mode=0o700)
        (self.state_root / "user-data").touch()
        with self.assertRaisesRegex(ValueError, "unmarked_nonempty"):
            self.sync()
        self.assertTrue((self.state_root / "user-data").is_file())

    def test_a_lock_does_not_make_foreign_files_acceptable(self):
        self.sync()
        notes = self.state_root / "notes.txt"
        notes.write_text("keep")
        with self.assertRaisesRegex(ValueError, "unmarked_nonempty"):
            self.sync()
        self.assertEqual("keep", notes.read_text())
        # An older version had more commands, and each wrote its own files.
        (self.state_root / "product.json").write_text("{}")
        self.sync()

    def test_concurrent_operation_is_rejected(self):
        with locked_state(self.state_root, create=True):
            with self.assertRaisesRegex(ValueError, "busy"):
                with locked_state(self.state_root):
                    self.fail("second lock was accepted")

    def test_two_processes_cannot_both_mark_a_new_folder(self):
        root = self.state_root
        lock = root / "operations.lock"
        listdir, fsync = os.listdir, os.fsync

        def before_the_listing(folder):
            lock.touch(0o600)
            return listdir(folder)

        def after_the_listing(_folder):
            lock.touch(0o600)
            return []

        def during_the_fsync(folder):
            fsync(folder)
            lock.rename(self.root / "first")
            lock.touch(0o600)

        for name, step, error, message in (
            ("listdir", before_the_listing, ValueError, "unmarked_nonempty"),
            ("listdir", after_the_listing, FileExistsError, "exists"),
            ("fsync", during_the_fsync, ValueError, "lock_changed"),
        ):
            root.mkdir(mode=0o700)
            with (
                self.subTest(step=step.__name__),
                patch.object(receipts.os, name, step),
                self.assertRaisesRegex(error, message),
                locked_state(self.state_root, create=True),
            ):
                self.fail("the second process entered the body")
            self.assertEqual([lock], list(root.iterdir()))
            lock.unlink()
            root.rmdir()

    def test_a_new_lock_is_durable_even_if_it_is_refused(self):
        self.state_root.mkdir(mode=0o700)
        with (
            patch.object(
                receipts.private_io.fcntl, "flock", side_effect=BlockingIOError
            ),
            patch.object(receipts.os, "fsync", wraps=os.fsync) as fsync,
            self.assertRaisesRegex(ValueError, "busy"),
            locked_state(self.state_root, create=True),
        ):
            self.fail("a busy lock was accepted")
        fsync.assert_called_once()

    def test_new_lock_fsync_failure_closes_descriptors_and_preserves_intent(
        self,
    ):
        self.state_root.mkdir(mode=0o700)
        original_open = os.open
        opened = []
        failure = OSError(errno.EIO, "synthetic directory fsync failure")

        def open_file(name, *arguments, **options):
            descriptor = original_open(name, *arguments, **options)
            if name == "operations.lock":
                opened.append((descriptor, options["dir_fd"]))
            return descriptor

        try:
            with (
                patch(
                    "depositarai.operations.metadata_sync.receipts.os.open",
                    new=open_file,
                ),
                patch(
                    "depositarai.operations.metadata_sync.receipts.os.fsync",
                    side_effect=failure,
                ) as fsync,
                self.assertRaises(OSError) as raised,
            ):
                with locked_state(self.state_root, create=True):
                    self.fail("failed lock synchronization entered the body")
            self.assertIs(raised.exception, failure)
            self.assertEqual(len(opened), 1)
            lock_fd, root_fd = opened[0]
            fsync.assert_called_once_with(root_fd)
            self.assertEqual(
                {path.name for path in self.state_root.iterdir()},
                {"operations.lock"},
            )
            self.assertEqual(
                (self.state_root / "operations.lock").read_bytes(), b""
            )
            for descriptor in (root_fd, lock_fd):
                with self.subTest(descriptor=descriptor):
                    with self.assertRaises(OSError) as closed:
                        os.fstat(descriptor)
                    self.assertEqual(closed.exception.errno, errno.EBADF)
        finally:
            # The regression must also clean up its own FD on the old code.
            for descriptor, _ in opened:
                try:
                    os.fstat(descriptor)
                except OSError as error:
                    self.assertEqual(error.errno, errno.EBADF)
                else:
                    os.close(descriptor)

    def test_interrupted_lock_sync_closes_its_descriptor(self):
        opened = []
        real_open = os.open

        def remember(name, *args, **kwargs):
            fd = real_open(name, *args, **kwargs)
            if name == "operations.lock":
                opened.append(fd)
            return fd

        self.state_root.mkdir(mode=0o700)
        with (
            patch.object(os, "open", remember),
            patch.object(os, "fsync", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
            locked_state(self.state_root, create=True),
        ):
            self.fail("held an unsynced lock")
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_receipts_of_removed_commands_still_count(self):
        finished = {
            "schema_version": 1,
            "operation": "activate-gateway",
            "source_revision": REVISION,
            "status": "staged",
            "active_changed": True,
        }
        with locked_state(self.state_root, create=True) as store:
            store.write("op-" + "a" * 32 + ".json", finished)
        first = self.sync()
        with locked_state(self.state_root) as store:
            store.write(
                "op-" + "b" * 32 + ".json",
                {**finished, "status": "started", "active_changed": False},
            )
        with self.assertRaisesRegex(ValueError, "recovery_required"):
            self.sync()
        self.assertEqual(first["bundle_id"], self.records()[0]["bundle_id"])

    def test_a_malformed_receipt_cannot_be_overlooked(self):
        with locked_state(self.state_root, create=True) as store:
            name = "op-" + "a" * 32 + ".json"
            good = {"schema_version": 1, "status": "staged"}
            store.write("op-short.json", good)
            with self.assertRaisesRegex(ValueError, "receipt_invalid"):
                receipts.operation_receipts(store)
            (self.state_root / "op-short.json").unlink()
            for invalid in (
                {**good, "schema_version": True},
                {**good, "schema_version": 2},
                {**good, "status": "unknown"},
            ):
                store.write(name, invalid, replace=True)
                with self.assertRaisesRegex(ValueError, "receipt_invalid"):
                    receipts.operation_receipts(store)

    def test_only_a_record_name_can_be_read_or_written(self):
        with locked_state(self.state_root, create=True) as store:
            for name in ("record", "a_b.json", "a" * 96 + ".json"):
                with self.assertRaisesRegex(ValueError, "name_invalid"):
                    store.write(name, {})
                with self.assertRaisesRegex(ValueError, "name_invalid"):
                    store.read(name)
            name = "a" * 95 + ".json"
            store.write(name, {})
            self.assertEqual({}, store.read(name))

    def test_a_broken_record_is_not_overwritten_by_a_retry(self):
        with locked_state(self.state_root, create=True) as store:
            path = self.state_root / "record.json"
            store.write(path.name, {})
            path.write_bytes(b"{")
            with self.assertRaises(ValueError):
                store.write(path.name, {}, replace=True)
            self.assertEqual(b"{", path.read_bytes())

    def test_unfinished_retirement_blocks_a_new_operation(self):
        with (
            locked_state(self.state_root, create=True) as store,
            patch.object(receipts.namespace, "check_directory"),
        ):
            store.write(receipts.CATALOG_RETIREMENT, {})
            with (
                self.assertRaisesRegex(ValueError, "recovery_required"),
                self.operation(store),
            ):
                self.fail("ran during retirement")
            self.assertEqual([], receipts.operation_receipts(store))

    def test_reading_unmarked_state_cannot_create_the_lock(self):
        self.state_root.mkdir(mode=0o700)
        with (
            self.assertRaises(FileNotFoundError),
            locked_state(self.state_root),
        ):
            self.fail("adopted a folder on read")
        self.assertEqual([], list(self.state_root.iterdir()))

    def test_operation_history_validation_and_retention_precede_recovery(self):
        cases = (
            (("started", None), "product_operation_receipt_invalid"),
            (("started", "staged"), "product_operation_retention_limit"),
            (("started",), "product_operation_recovery_required"),
        )
        for index, (statuses, expected) in enumerate(cases):
            root = self.root / f"history-{index}"
            with locked_state(root, create=True) as store:
                for number, status in enumerate(statuses, 1):
                    value = {
                        "schema_version": 1,
                        "operation": "sync",
                        "source_revision": REVISION,
                        "status": status,
                        "active_changed": False,
                    }
                    store.write(
                        "op-" + str(number) * 32 + ".json",
                        [] if status is None else value,
                    )
                with (
                    self.subTest(statuses=statuses),
                    patch.object(receipts, "MAX_OPERATIONS", 2),
                    patch.object(receipts.uuid, "uuid4") as identity,
                    patch.object(store, "write") as write,
                    self.assertRaisesRegex(ValueError, "^" + expected + "$"),
                    self.operation(store),
                ):
                    self.fail("refused history entered the body")
                identity.assert_not_called()
                write.assert_not_called()

    def test_unsafe_ancestor_refuses_an_operation(self):
        parent = self.root / "ancestor"
        (parent / "private").mkdir(parents=True)
        (parent / "private").chmod(0o700)
        with locked_state(parent / "private/state", create=True) as store:
            parent.chmod(0o777)
            with (
                self.assertRaisesRegex(ValueError, "provider_managed"),
                self.operation(store),
            ):
                self.fail("an open ancestor entered the body")
            parent.chmod(0o1777)
            with self.operation(store):
                pass

    def test_interruption_preserves_started_intent_and_releases_the_lock(self):
        failure = KeyboardInterrupt("synthetic interruption")
        with self.assertRaises(KeyboardInterrupt) as raised:
            with locked_state(self.state_root, create=True) as store:
                with self.operation(store):
                    raise failure
        self.assertIs(raised.exception, failure)
        with locked_state(self.state_root) as store:
            records = receipts.operation_receipts(store)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["status"], "started")
            self.assertNotIn("error_type", records[0])
            with (
                self.assertRaisesRegex(ValueError, "recovery_required"),
                self.operation(store),
            ):
                self.fail("interrupted intent was ignored")

    def test_linked_private_records_are_rejected(self):
        self.sync()
        candidate = self.state_root / "candidate.json"
        os.link(candidate, self.root / "hardlink")
        with self.assertRaisesRegex(ValueError, "file_unsafe"):
            self.sync()

    def test_fifo_receipt_is_rejected_without_open_blocking(self):
        with locked_state(self.state_root, create=True) as store:
            os.mkfifo(self.state_root / "fifo.json", mode=0o600)
            with self.assertRaisesRegex(ValueError, "file_unsafe"):
                store.read("fifo.json")

    def test_state_write_fsyncs_file_and_directory(self):
        with locked_state(self.state_root, create=True) as store:
            with patch(
                "depositarai.operations.metadata_sync.receipts.os.fsync",
                wraps=os.fsync,
            ) as fsync:
                store.write("test.json", {"value": 1})
            self.assertGreaterEqual(fsync.call_count, 2)
            self.assertEqual({"value": 1}, store.read("test.json"))
            with self.assertRaises(FileExistsError):
                store.write("test.json", {"value": 2})
            self.assertEqual({"value": 1}, store.read("test.json"))

    def test_receipt_budget_rejects_new_intent_before_running_operation(self):
        with (
            locked_state(self.state_root, create=True) as store,
            patch.object(persistent_usage, "RECEIPT_BYTES", 1),
            self.assertRaisesRegex(
                ValueError, "product_operation_retention_limit"
            ),
            self.operation(store),
        ):
            self.fail("operation ran without room for its receipt")
        self.assertFalse(any(self.state_root.glob("op-*")))

    def test_exactly_enough_room_for_two_receipts_allows_a_new_intent(self):
        with (
            locked_state(self.state_root, create=True) as store,
            patch.object(receipts.namespace, "check_directory"),
            patch.object(
                persistent_usage, "RECEIPT_BYTES", 2 * receipts.MAX_BYTES
            ),
            self.operation(store),
        ):
            self.assertEqual(
                "started", receipts.operation_receipts(store)[0]["status"]
            )

    def test_abandoned_receipt_temporary_counts_against_locked_budget(self):
        with locked_state(self.state_root, create=True) as store:
            pending = store.root / ".record-interrupted"
            pending.write_bytes(b"x" * 256)
            with (
                patch.object(
                    persistent_usage, "RECEIPT_BYTES", 2 * receipts.MAX_BYTES
                ),
                self.assertRaisesRegex(
                    ValueError, "product_operation_retention_limit"
                ),
                self.operation(store),
            ):
                self.fail("operation ran with unbudgeted receipt bytes")
            self.assertFalse(any(self.state_root.glob("op-*")))

    def test_sync_failure_companion_counts_against_locked_receipt_budget(self):
        with locked_state(self.state_root, create=True) as store:
            store.write(
                receipts.sync_failure_name("a" * 32), {"schema_version": 1}
            )
            with (
                patch.object(
                    persistent_usage, "RECEIPT_BYTES", 2 * receipts.MAX_BYTES
                ),
                self.assertRaisesRegex(
                    ValueError, "product_operation_retention_limit"
                ),
                self.operation(store),
            ):
                self.fail("operation ran with an unbudgeted failure record")

    def test_non_object_operation_receipt_is_rejected(self):
        with locked_state(self.state_root, create=True) as store:
            store.write("op-" + "a" * 32 + ".json", [])
        with self.assertRaisesRegex(ValueError, "receipt_invalid"):
            self.sync()

    def test_changed_directory_identity_is_rejected(self):
        with locked_state(self.state_root, create=True) as store:
            old = self.state_root.with_name("old-state")
            self.state_root.rename(old)
            self.state_root.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, "directory_changed"):
                store.write("test.json", {})
            with self.assertRaisesRegex(ValueError, "directory_changed"):
                store.read("test.json")
            with (
                patch.object(receipts.namespace, "check_directory"),
                self.assertRaisesRegex(ValueError, "directory_changed"),
            ):
                receipts.unmanaged_state_names(store)

    def test_source_change_during_sync_leaves_the_candidate_intact(self):
        self.sync()
        previous, _ = self.records()
        with (
            patch.object(
                stage_catalog, "revision", side_effect=[REVISION, "b" * 40]
            ),
            self.assertRaisesRegex(
                ValueError, "^product_invocation_source_changed$"
            ),
        ):
            self.sync()
        current, receipts = self.records()
        self.assertEqual(previous, current)
        self.assertEqual(
            ["failed", "staged"], sorted(item["status"] for item in receipts)
        )

    def test_dirty_source_does_not_invent_a_sealed_revision(self):
        patch.stopall()
        from subprocess import CompletedProcess

        with patch(
            "depositarai.operations.shared.source_identity.subprocess.run",
            side_effect=[
                CompletedProcess([], 0, REVISION + "\n"),
                CompletedProcess(
                    [],
                    0,
                    " M src/depositarai/operations/metadata_sync/"
                    "stage_catalog.py\n",
                ),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "source_dirty"):
                stage_catalog.revision()

    def test_duplicate_json_fields_are_rejected(self):
        self.sync()
        path = self.state_root / "candidate.json"
        path.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaisesRegex(ValueError, "duplicate_key"):
            self.sync()

    def test_private_state_json_uses_utf8_and_preserves_fixed_parse_errors(
        self,
    ):
        with locked_state(self.state_root, create=True) as store:
            value = {"title": "海洋資料"}
            store.write("record.json", value)
            self.assertEqual(value, store.read("record.json"))
            path = self.state_root / "record.json"
            for raw, expected in (
                (b'{"value":1,"value":2}', "product_state_duplicate_key"),
                (b'{"value":NaN}', "product_state_nonfinite"),
                (b'{"value":Infinity}', "product_state_nonfinite"),
                (b'{"value":-Infinity}', "product_state_nonfinite"),
            ):
                path.write_bytes(raw)
                with (
                    self.subTest(raw=raw),
                    self.assertRaisesRegex(ValueError, "^" + expected + "$"),
                ):
                    store.read("record.json")
            for raw in (
                b'{"value":"\xff"}',
                json.dumps(value, ensure_ascii=False).encode("utf-16"),
                json.dumps(value, ensure_ascii=False).encode("utf-32"),
                json.dumps(value, ensure_ascii=False).encode("utf-8-sig"),
            ):
                path.write_bytes(raw)
                with self.subTest(raw=raw[:8]), self.assertRaises(ValueError):
                    store.read("record.json")
            path.write_bytes(b'{"value":0}')
            with (
                patch(
                    "depositarai.operations.metadata_sync.receipts.strict_json",
                    side_effect=RecursionError,
                ),
                self.assertRaises(RecursionError),
            ):
                store.read("record.json")
            path.write_bytes(b'{"value":"over the byte cap"}')
            with patch(
                "depositarai.operations.metadata_sync.receipts.MAX_BYTES", 8
            ):
                with self.assertRaisesRegex(ValueError, "file_size_invalid"):
                    store.read("record.json")

    def test_failed_operation_never_records_exception_message(self):
        with locked_state(self.state_root, create=True) as store:
            failure = Mock()
            with self.assertRaises(ValueError):
                with receipts.operation(
                    store, REVISION, record_failure=failure
                ):
                    raise ValueError("secret-value-do-not-log")
            failure.assert_called_once()
        raw = "".join(
            path.read_text() for path in self.state_root.glob("op-*.json")
        )
        self.assertNotIn("secret-value", raw)
        self.assertEqual("failed", json.loads(raw)["status"])

    def test_a_wrong_option_is_named_before_anything_starts(self):
        existing = str(self.root.resolve())
        for options, message in (
            (["--state-root", "state"], "--state-root: expected an absolute"),
            (["--cache-ttl-seconds", "604801"], "0 to 604800, found 604801"),
            (["--cache-ttl-seconds", "geheim"], "0 to 604800, found text"),
            (["--snapshot", "/none.jsonl"], "--snapshot: can't read"),
            (["--snapshot", "/" + "a" * 300], "File name too long"),
            (["--profile-set", "/none.json"], "--profile-set: can't"),
            (["--baseline-bundle", existing], "belong together"),
            (["--baseline-manifest-sha256", "a" * 64], "belong together"),
        ):
            with (
                self.subTest(options=options),
                patch.object(stage_catalog, "sync_metadata") as sync,
                redirect_stderr(StringIO()) as shown,
                self.assertRaises(SystemExit) as stopped,
            ):
                cli.main(["stage-catalog", "--state-root", "/state", *options])
            self.assertEqual(2, stopped.exception.code)
            self.assertIn(message, shown.getvalue())
            self.assertNotIn("geheim", shown.getvalue())
            sync.assert_not_called()

    def test_a_wrong_profile_is_refused_before_a_request(self):
        fetch = Mock()
        for name in ("b" * 64, hashlib.sha256(b"{}").hexdigest()):
            wrong = self.root.resolve() / ("profile-set-" + name + ".json")
            wrong.write_bytes(b"{}")
            wrong.chmod(0o600)
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(ValueError, "_profile_set_invalid"),
            ):
                stage_catalog.sync_metadata(
                    self.state_root,
                    selection=ProfileSelection(profile_set=wrong),
                    fetch=fetch,
                )
        fetch.assert_not_called()
        self.assertFalse(self.state_root.exists())

    def test_cli_sanitizes_query_protocol_failures_without_traceback_or_body(
        self,
    ):
        from depositarai.catalog.errors import ProtocolError

        with (
            patch.object(
                stage_catalog,
                "sync_metadata",
                side_effect=ProtocolError("private-response-not-for-output"),
            ),
            patch("builtins.print") as output,
        ):
            self.assertEqual(
                1, cli.main(["stage-catalog", "--state-root", "/state"])
            )
        printed = output.call_args.args[0]
        self.assertNotIn("private-response-not-for-output", printed)
        self.assertEqual(
            "product_operation_failed", json.loads(printed)["code"]
        )

    def test_cli_reports_fixed_codes_without_rendering_exceptions(
        self,
    ):
        from depositarai.operations.documents.sets import ProfileSetError
        from depositarai.operations.metadata_sync.errors import (
            ProductLifecycleError,
        )

        for error, code in (
            (
                ProductLifecycleError("product_candidate_invalid"),
                "product_candidate_invalid",
            ),
            (
                ProfileSetError("document_profile_set_invalid"),
                "document_profile_set_invalid",
            ),
        ):
            with self.subTest(error_type=type(error).__name__):
                with (
                    patch.object(
                        stage_catalog, "sync_metadata", side_effect=error
                    ),
                    patch.object(
                        type(error),
                        "__str__",
                        side_effect=AssertionError(
                            "exception text must not be rendered"
                        ),
                    ) as render,
                    patch("builtins.print") as output,
                ):
                    self.assertEqual(
                        1,
                        cli.main(["stage-catalog", "--state-root", "/state"]),
                    )
                render.assert_not_called()
                self.assertEqual(
                    {
                        "schema_version": 1,
                        "status": "failed",
                        "code": "product_operation_failed",
                        "error_type": type(error).__name__,
                        "active_changed": False,
                        "error_code": code,
                    },
                    json.loads(output.call_args.args[0]),
                )
                self.assertIs(cli.sys.stderr, output.call_args.kwargs["file"])

    def test_cli_rejects_spoofed_operator_diagnostics_without_rendering_values(
        self,
    ):
        from depositarai.operations.documents.sets import ProfileSetError
        from depositarai.operations.metadata_sync.errors import (
            ProductLifecycleError,
        )

        class LifecycleSubclassError(ProductLifecycleError):
            pass

        class ProfileSetSubclassError(ProfileSetError):
            pass

        class PrivateDiagnostic:
            def __str__(self):
                raise AssertionError("private diagnostic must not be rendered")

        class DiagnosticString(str):
            def __hash__(self):
                raise AssertionError("nonliteral string must not be inspected")

            def __str__(self):
                raise AssertionError("nonliteral string must not be rendered")

        spoofed_error = type("ProductLifecycleError", (ValueError,), {})
        errors = (
            ValueError("product_candidate_invalid"),
            spoofed_error("product_candidate_invalid"),
            LifecycleSubclassError("product_candidate_invalid"),
            ProfileSetSubclassError("document_profile_set_invalid"),
            ProductLifecycleError(
                "product_candidate_private-response-not-for-output"
            ),
            ProfileSetError(
                "document_profile_private-response-not-for-output"
            ),
            ProductLifecycleError(
                "product_candidate_invalid",
                "private-response-not-for-output",
            ),
            ProfileSetError(),
            ProductLifecycleError(PrivateDiagnostic()),
            ProfileSetError(DiagnosticString("document_profile_set_invalid")),
            ValueError("catalog_vector_inputs_changed"),
        )
        for position, error in enumerate(errors):
            with self.subTest(position=position):
                with (
                    patch.object(
                        stage_catalog, "sync_metadata", side_effect=error
                    ),
                    patch("builtins.print") as output,
                ):
                    self.assertEqual(
                        1,
                        cli.main(["stage-catalog", "--state-root", "/state"]),
                    )
                printed = output.call_args.args[0]
                self.assertNotIn("private-response-not-for-output", printed)
                self.assertEqual(
                    {
                        "schema_version": 1,
                        "status": "failed",
                        "code": "product_operation_failed",
                        "error_type": type(error).__name__,
                        "active_changed": False,
                    },
                    json.loads(printed),
                )
