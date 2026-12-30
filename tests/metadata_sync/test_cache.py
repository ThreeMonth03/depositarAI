"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

import fcntl
import gzip
import json
import os
from pathlib import Path
from unittest.mock import patch

from depositarai.catalog.build import builder
from depositarai.catalog.build import storage as build_storage
from depositarai.catalog.build.policy import BundleError
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.operations.metadata_sync import (
    cache,
    evidence,
    storage,
)
from depositarai.operations.metadata_sync import sync as syncer
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.serialization import compact_json
from depositarai.site import SITE
from tests.metadata_sync.sync_fixture import SyncFixture, dataset


class CacheTests(SyncFixture):
    def test_an_unmarked_folder_with_other_files_is_never_adopted(self):
        (self.cache / "other").touch()
        with self.assertRaisesRegex(storage.SyncError, "not empty"):
            self.sync()
        self.assertFalse((self.cache / "cache.json").exists())
        self.assertEqual([], self.calls)

    def test_a_failed_marker_read_does_not_start_a_new_cache(self):
        with (
            patch.object(storage, "read_record", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            self.sync()
        self.assertFalse((self.cache / "cache.json").exists())

    def test_a_dedicated_cache_cannot_be_the_checkout(self):
        with (
            patch.object(
                cache.paths, "repository_root", return_value=self.cache
            ),
            self.assertRaisesRegex(storage.SyncError, "dedicated"),
            cache.locked_cache(self.cache),
        ):
            self.fail("opened the checkout")
        self.assertEqual([], list(self.cache.iterdir()))

    def test_replaced_root_or_run_blocks_publication(self):
        for name in ("root", "run"):
            folder = self.root / name
            folder.mkdir(mode=0o700)
            with cache.open_run(folder) as run:
                target = (
                    folder
                    if name == "root"
                    else (folder / "runs" / run.run_id)
                )
                target.rename(target.with_name("saved"))
                target.mkdir(mode=0o700)
                with self.assertRaisesRegex(storage.SyncError, "changed"):
                    cache.verify_directories(run)
            with self.assertRaises(OSError):
                os.fstat(run.run_fd)

    def test_retention_leaves_unrelated_folders_and_dangling_links_alone(self):
        self.sync()
        runs = self.cache / "runs"
        unrelated = runs / "notes"
        unrelated.mkdir()
        broken = runs / ("0" * 32)
        broken.symlink_to("missing")
        os.utime(broken, (0, 0), follow_symlinks=False)
        with (
            patch.object(storage, "KEPT_RUNS", 1),
            self.assertLogs(storage.__name__, "WARNING") as logs,
        ):
            self.sync()
        self.assertIn("run=" + broken.name, logs.output[0])
        self.assertTrue(unrelated.is_dir())

    def test_interruption_after_snapshot_publication_allows_retry(self):
        rename = build_storage.rename_noreplace

        def interrupt(source_fd, source, dest_fd, dest):
            rename(source_fd, source, dest_fd, dest)
            if source == "snapshot.jsonl.gz":
                raise KeyboardInterrupt

        with (
            patch.object(build_storage, "rename_noreplace", interrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.sync()
        (retained,) = (self.cache / "snapshots").iterdir()
        self.assertEqual(1, retained.stat().st_nlink)
        self.assertEqual("ready", self.sync()["status"])

    def test_rebuild_refuses_snapshot_replacement(self):
        build = builder.build_bundle
        different = gzip.compress(
            b"".join(
                compact_json(row) + b"\n"
                for row in [dataset(title="Different"), dataset(2)]
            )
        )

        def replace(path, *args, **options):
            if ttl:
                path.unlink()
            else:
                result = build(path, *args, **options)
                path.unlink()
            path.write_bytes(different)
            path.chmod(0o400)
            return build(path, *args, **options) if ttl else result

        for ttl in (False, True):
            with self.subTest(ttl=ttl):
                if ttl:
                    self.sync()
                previous = self.pointer().read_bytes() if ttl else None
                with (
                    patch.object(builder, "build_bundle", replace),
                    self.assertRaises(storage.SyncError),
                ):
                    self.sync(settings=SyncPolicy(ttl_seconds=3600))
                if previous is None:
                    self.assertFalse(self.pointer().exists())
                else:
                    self.assertEqual(previous, self.pointer().read_bytes())
                self.assertEqual(
                    int(ttl), len(list(self.cache.glob("runs/*/result.json")))
                )

    def test_ttl_refuses_agreeing_counts_that_disagree_with_bundle(self):
        first = self.sync()
        for path in (self.pointer(), Path(first["receipt_path"])):
            value = json.loads(path.read_bytes())
            value["document_count"] = 1
            path.write_bytes(compact_json(value))
        previous = self.pointer().read_bytes()
        with self.assertRaisesRegex(storage.SyncError, "identities disagree"):
            self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertEqual(4, len(self.calls))
        self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(1, len(list(self.cache.glob("runs/*/result.json"))))

    def test_directory_replacement_during_download_cannot_publish(self):
        self.sync()
        previous = self.pointer().read_bytes()
        saved = self.cache / "snapshots-saved"
        replaced = False

        def replacing(after_id, rows, deadline):
            nonlocal replaced
            if not replaced:
                (self.cache / "snapshots").rename(saved)
                (self.cache / "snapshots").mkdir(mode=0o700)
                replaced = True
            return self.fetch(after_id, rows, deadline)

        with self.assertRaisesRegex(storage.SyncError, "directory changed"):
            syncer.sync(self.cache, fetch=replacing)
        self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual([], list((self.cache / "snapshots").iterdir()))
        self.assertTrue(saved.exists())

    def test_ttl_refuses_changed_raw_snapshot(self):
        report = self.sync()
        snapshot = Path(report["snapshot_path"])
        snapshot.chmod(0o600)
        snapshot.write_bytes(b"corrupt")
        snapshot.chmod(0o400)
        previous = self.pointer().read_bytes()
        with self.assertRaises(storage.SyncError):
            self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertEqual(4, len(self.calls))
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_ttl_refuses_changed_bundle_manifest(self):
        report = self.sync()
        manifest = Path(report["bundle_path"]) / "bundle-manifest.json"
        manifest.chmod(0o600)
        manifest.write_bytes(b"{}\n")
        manifest.chmod(0o400)
        with self.assertRaises(CatalogError):
            self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertEqual(4, len(self.calls))

    def test_ttl_rechecks_manifest_hash_after_catalog_validation(self):
        self.sync()
        original = CatalogBundle.load

        def change_after_load(path, **options):
            loaded = original(path, **options)
            manifest = Path(path) / "bundle-manifest.json"
            manifest.chmod(0o600)
            manifest.write_bytes(b"{}\n")
            manifest.chmod(0o400)
            return loaded

        previous = self.pointer().read_bytes()
        with patch.object(
            CatalogBundle, "load", side_effect=change_after_load
        ):
            with self.assertRaisesRegex(storage.SyncError, "manifest changed"):
                self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertEqual(4, len(self.calls))
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_marker_requires_fixed_endpoint_and_exact_integer_schema(self):
        self.sync()
        marker = self.cache / "cache.json"
        original = json.loads(marker.read_text())
        renamed = {
            **SITE.settings(),
            "name": {"zh": "圖書館", "en": "Library"},
        }
        for values in (
            {**original, "endpoint": "http://127.0.0.1"},
            {**original, "schema_version": True},
            {**original, "site": None},
            {**original, "site": json.dumps(renamed)},
            {**original, "site": {"filter": "organization:parks"}},
            {**original, "site": {**renamed, "fields": {"title": "notes"}}},
            {**original, "site": {**renamed, "name": {"en": "Library"}}},
            {**original, "site": {**renamed, "title": "Search"}},
            {**original, "site": renamed, "extra": 1},
        ):
            marker.write_bytes(compact_json(values))
            with self.assertRaises(storage.SyncError):
                self.sync()
        self.assertEqual(4, len(self.calls))

    def test_a_name_change_updates_the_marker_only_after_admission(self):
        self.sync()
        marker = self.cache / "cache.json"
        old = {
            **SITE.settings(),
            "name": {"zh": "圖書館", "en": "Library"},
        }
        marker.write_bytes(compact_json({**storage.MARKER, "site": old}))
        before = marker.read_bytes()
        runs = self.cache / "runs"
        runs.chmod(0o755)
        with self.assertRaises(storage.SyncError):
            self.sync()
        self.assertEqual(before, marker.read_bytes())
        runs.chmod(0o700)
        with (
            patch.object(cache, "catalog_source", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
            cache.locked_cache(self.cache),
        ):
            self.fail("admitted the cache without checking its source")
        self.assertEqual(before, marker.read_bytes())
        with cache.locked_cache(self.cache):
            self.assertEqual(storage.MARKER, json.loads(marker.read_bytes()))
        self.assertEqual(4, len(self.calls))

    def test_existing_managed_directories_cannot_be_symlinks_or_public(self):
        self.sync()
        for name in ("snapshots", "bundles", "runs"):
            folder = self.cache / name
            folder.chmod(0o755)
            with (
                self.subTest(folder=name),
                self.assertRaises(storage.SyncError),
            ):
                self.sync()
            folder.chmod(0o700)
            saved = self.cache / (name + "-saved")
            folder.rename(saved)
            folder.symlink_to(saved, target_is_directory=True)
            with self.subTest(symlink=name), self.assertRaises(OSError):
                self.sync()
            folder.unlink()
            saved.rename(folder)
        self.assertEqual(4, len(self.calls))

    def test_the_cache_lock_refuses_a_second_sync(self):
        self.sync()
        with (self.cache / ".sync.lock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(storage.SyncError):
                self.sync()
        self.assertEqual(4, len(self.calls))

    def test_only_the_latest_runs_and_the_receipt_in_use_stay(self):
        folder = self.cache / "runs"
        with patch.object(storage, "KEPT_RUNS", 3):
            downloaded = self.sync()["run_id"]
            with self.assertRaises(storage.SyncError):
                self.sync(snapshot=self.root / "missing.jsonl")
            reused = [
                self.sync(settings=SyncPolicy(ttl_seconds=3600))["run_id"]
                for _ in range(4)
            ]
        self.assertEqual(
            {downloaded, *reused[-3:]}, {run.name for run in folder.iterdir()}
        )
        self.assertEqual(4, len(self.calls))

    def test_a_failed_deletion_does_not_stop_the_sync(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.sync()
        broken = self.cache / "runs" / ("0" * 32)
        broken.symlink_to(outside)
        os.utime(broken, (0, 0), follow_symlinks=False)
        with (
            patch.object(storage, "KEPT_RUNS", 1),
            self.assertLogs(storage.__name__, "WARNING") as logs,
        ):
            self.assertEqual("ready", self.sync()["status"])
        self.assertIn("run=" + broken.name, logs.output[0])
        self.assertTrue(outside.is_dir())

    def test_no_run_goes_while_the_pointer_cannot_be_read(self):
        for content in ("{", "[]", "{}"):
            old = self.cache / "runs" / self.sync()["run_id"]
            self.pointer().write_text(content)
            with (
                self.subTest(content=content),
                patch.object(storage, "KEPT_RUNS", 1),
                self.assertLogs(storage.__name__, "WARNING"),
            ):
                self.assertEqual("ready", self.sync()["status"])
                self.assertTrue(old.exists())

    def test_a_damaged_pointer_keeps_the_original_download_receipt(self):
        first = self.sync()
        self.sync(settings=SyncPolicy(ttl_seconds=3600))
        pointer = json.loads(self.pointer().read_bytes())
        del pointer["source_observation"]["evidence_run_id"]
        self.pointer().write_bytes(compact_json(pointer))
        with patch.object(storage, "KEPT_RUNS", 1):
            self.sync()
        self.assertTrue(Path(first["receipt_path"]).is_file())

    def test_an_interrupted_deletion_does_not_stop_the_next_sync(self):
        old = self.cache / "runs" / self.sync()["run_id"]
        self.sync()

        def interrupt(name, *, dir_fd):
            os.unlink(name + "/result.json", dir_fd=dir_fd)
            raise KeyboardInterrupt

        with patch.object(storage, "KEPT_RUNS", 1):
            with (
                patch.object(storage.shutil, "rmtree", interrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                self.sync()
            self.assertTrue(old.exists())
            self.assertEqual("ready", self.sync()["status"])
        self.assertFalse(old.exists())

    def test_a_replaced_lock_publishes_nothing(self):
        self.sync()
        pointer = self.pointer().read_bytes()
        receipt_times = evidence.receipt_times

        def check_then_replace(*arguments):
            receipt_times(*arguments)
            lock = self.cache / ".sync.lock"
            lock.unlink()
            lock.touch(0o600)

        with (
            patch.object(evidence, "receipt_times", check_then_replace),
            self.assertRaisesRegex(storage.SyncError, "lock changed"),
        ):
            self.sync()
        self.assertEqual(pointer, self.pointer().read_bytes())
        results = (self.cache / "runs").glob("*/result.json")
        self.assertEqual(1, len(list(results)))

    def test_pointer_cannot_escape_cache_or_reference_a_quarantined_run(self):
        self.sync()
        previous = json.loads(self.pointer().read_text())
        self.pointer().write_bytes(
            compact_json({**previous, "bundle_id": "../outside"})
        )
        with self.assertRaises(storage.SyncError):
            self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.pointer().write_bytes(compact_json(previous))
        failed = self.cache / "runs" / previous["run_id"] / "failure.json"
        failed.write_bytes(compact_json({"status": "quarantined"}))
        failed.chmod(0o600)
        with self.assertRaises(storage.SyncError):
            self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertEqual(4, len(self.calls))

    def test_future_clock_and_wrong_snapshot_bundle_pairing_fail_closed(self):
        report = self.sync()
        with patch.object(
            syncer.time, "time", return_value=report["fetched_at"] - 60
        ):
            with self.assertRaises(storage.SyncError):
                self.sync(settings=SyncPolicy(ttl_seconds=3600))
        pointer = json.loads(self.pointer().read_text())
        self.pointer().write_bytes(
            compact_json({**pointer, "snapshot_sha256": "0" * 64})
        )
        with self.assertRaises(storage.SyncError):
            self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertEqual(4, len(self.calls))

    def test_atomic_records_flush_parent_and_never_overwrite_receipts(
        self,
    ):
        report = self.sync()
        folder = self.cache / "runs" / report["run_id"]
        parent_fd = os.open(str(folder.parent), os.O_RDONLY)
        try:
            fd = storage.private_directory(parent_fd, folder.name)
        finally:
            os.close(parent_fd)
        try:
            with patch.object(os, "fsync", wraps=os.fsync) as flushed:
                storage.write_record(fd, "extra.json", {"safe": True})
                self.assertEqual(2, flushed.call_count)
            with self.assertRaises(FileExistsError):
                storage.write_record(fd, "extra.json", {"safe": False})
            self.assertEqual(
                {"safe": True}, json.loads((folder / "extra.json").read_text())
            )
        finally:
            os.close(fd)

    def test_unsafe_inputs_and_nonpublic_snapshots_never_publish(self):
        for options in (
            {"settings": SyncPolicy(ttl_seconds=True)},
            {"settings": SyncPolicy(ttl_seconds=-1)},
            {"settings": SyncPolicy(ttl_seconds=float("nan"))},
            {"settings": SyncPolicy(ttl_seconds=10**10)},
            {"settings": SyncPolicy(force="yes")},
        ):
            with (
                self.subTest(options=options),
                self.assertRaises(storage.SyncError),
            ):
                self.sync(**options)
        snapshot = self.root / "private.jsonl"
        snapshot.write_bytes(compact_json(dataset(private=True)) + b"\n")
        with self.assertRaises(BundleError):
            syncer.sync(self.cache, snapshot=snapshot)
        self.assertFalse(self.pointer().exists())
        self.assertEqual([], self.calls)

    def test_partial_layout_failure_closes_owned_fds_and_retains_evidence(
        self,
    ):
        opened, closed = [], []
        admission_failed = False
        original_directory = storage.private_directory
        original_open, original_close = os.open, os.close

        def open_file(name, *args, **options):
            descriptor = original_open(name, *args, **options)
            if name == ".sync.lock":
                opened.append(descriptor)
            return descriptor

        def open_child(parent, name, **options):
            nonlocal admission_failed
            if name == "bundles":
                admission_failed = True
                raise OSError("synthetic child admission failure")
            descriptor = original_directory(parent, name, **options)
            opened.append(descriptor)
            return descriptor

        def close(descriptor):
            if admission_failed:
                closed.append(descriptor)
            original_close(descriptor)

        with (
            patch.object(storage, "private_directory", side_effect=open_child),
            patch.object(os, "open", side_effect=open_file),
            patch.object(os, "close", side_effect=close),
            self.assertRaisesRegex(OSError, "synthetic child admission"),
        ):
            self.sync()
        self.assertEqual(opened[::-1], closed[:2])
        self.assertEqual(3, len(closed))
        for descriptor in closed:
            with self.assertRaises(OSError):
                os.fstat(descriptor)
        self.assertTrue((self.cache / "snapshots").is_dir())
        self.assertFalse((self.cache / "cache.json").exists())
        self.assertEqual([], self.calls)

    def test_an_invalid_marker_stops_before_old_runs_go(self):
        self.sync()
        self.sync()
        (self.cache / "cache.json").write_bytes(compact_json({}))
        with (
            patch.object(storage, "KEPT_RUNS", 1),
            self.assertRaisesRegex(
                storage.SyncError, "^invalid public metadata cache marker$"
            ),
        ):
            self.sync()
        self.assertEqual(2, len(list((self.cache / "runs").iterdir())))
        self.assertEqual(8, len(self.calls))

    def test_exact_ttl_boundary_rebuilds_one_baseline_without_fetching(self):
        first = self.sync()
        with (
            patch.object(
                syncer.time, "time", return_value=first["fetched_at"] + 60
            ),
            patch.object(
                builder,
                "build_bundle",
                wraps=builder.build_bundle,
            ) as build,
        ):
            second = self.sync(settings=SyncPolicy(ttl_seconds=60))
        self.assertTrue(second["cache_hit"])
        self.assertEqual(first["fetched_at"], second["fetched_at"])
        self.assertEqual(4, len(self.calls))
        self.assertEqual(1, build.call_count)
        self.assertEqual(Path(first["snapshot_path"]), build.call_args.args[0])
        self.assertEqual({}, build.call_args.kwargs)

    def test_declared_latest_with_missing_result_is_not_a_refresh_miss(self):
        first = self.sync()
        previous = self.pointer().read_bytes()
        Path(first["receipt_path"]).unlink()
        with self.assertRaisesRegex(
            storage.SyncError, "^latest metadata cache is incomplete$"
        ) as caught:
            self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))
