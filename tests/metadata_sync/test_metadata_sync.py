"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError

from depositarai.catalog import export, geometry
from depositarai.catalog.build import builder
from depositarai.catalog.build import snapshot as snapshots
from depositarai.catalog.build.policy import BundleError
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.operations import refresh_policy
from depositarai.operations.catalog import chunks
from depositarai.operations.metadata_sync import source, storage
from depositarai.operations.metadata_sync import sync as syncer
from tests.metadata_sync.fixtures import keyset_page


def dataset(number=1, **changes):
    return {
        "id": f"00000000-0000-4000-8000-{number:012d}",
        "name": f"dataset-{number}",
        "title": f"Dataset {number}",
        "private": False,
        "state": "active",
        "type": "dataset",
        "notes": "Public dataset metadata",
        "resources": [],
        **changes,
    }


class CatalogSyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-sync-test-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)
        self.calls = []
        self.rows = [dataset(), dataset(2)]

    def fetch(self, after_id, rows, deadline):
        self.calls.append((after_id, rows, deadline))
        return keyset_page(self.rows, after_id, rows)

    def sync(self, **options):
        return syncer.sync(self.cache, fetch=self.fetch, **options)

    def pointer(self):
        return self.cache / "latest.json"

    def baseline(self, report):
        return Path(report["bundle_path"]), report["manifest_sha256"]

    def test_a_refused_record_stands_in_the_receipt_and_not_in_the_catalog(
        self,
    ):
        self.rows.append(dataset(3, language="eng"))
        report = self.sync()
        self.assertEqual(2, report["document_count"])
        run = self.cache / "runs" / report["run_id"] / "result.json"
        for check in json.loads(run.read_text())["source_count_checks"]:
            self.assertEqual(
                {
                    "refused_records": 1,
                    "refused_record_ids": [self.rows[2]["id"]],
                    "refused_reasons": {"language must be an array": 1},
                },
                {k: v for k, v in check.items() if k.startswith("refused")},
            )

    def test_first_sync_has_two_scans_and_a_sealed_cache_without_baseline(
        self,
    ):
        report = self.sync()
        self.assertEqual(4, len(self.calls))
        self.assertEqual(
            ("ready", 2, 2),
            (
                report["status"],
                report["schema_version"],
                report["document_count"],
            ),
        )
        self.assertEqual("initial_snapshot", report["diff"]["status"])
        self.assertFalse(report["unchanged"])
        self.assertFalse(report["cache_hit"])
        self.assertFalse(report["promotion_allowed"])
        self.assertFalse(report["live_index_modified"])
        self.assertFalse(report["models_called"])
        snapshot = Path(report["snapshot_path"])
        self.assertEqual(0o400, snapshot.stat().st_mode & 0o777)
        self.assertEqual(1, snapshot.stat().st_nlink)
        self.assertEqual(
            report["snapshot_sha256"],
            hashlib.sha256(snapshot.read_bytes()).hexdigest(),
        )
        manifest = json.loads(
            (Path(report["bundle_path"]) / "bundle-manifest.json").read_text()
        )
        self.assertEqual(
            report["snapshot_sha256"],
            manifest["artifacts"]["source.jsonl.gz"]["sha256"],
        )
        self.assertEqual(
            report, json.loads(Path(report["receipt_path"]).read_text())
        )
        self.assertEqual(0o600, self.pointer().stat().st_mode & 0o777)

    def test_retired_files_leave_both_the_search_and_the_download(self):
        old = {"id": "old", "format": "PDF", "state": "active"}
        self.rows = [dataset(resources=[old])]
        first = self.sync()
        old["state"] = "deleted"
        self.rows[0].update(
            title="River samples",
            license_id="cc-by",
            resources=[old, {"id": "new", "format": "CSV"}],
        )
        report = self.sync(baseline=self.baseline(first))
        path, digest = self.baseline(report)
        bundle = CatalogBundle.load(path, expected_manifest_sha256=digest)
        [row] = bundle.documents
        output = self.root / "catalog.sqlite"
        export.export(export.read_records(path / "source.jsonl.gz"), output)
        with closing(sqlite3.connect(output)) as db:
            formats = [
                fmt for (fmt,) in db.execute("SELECT format FROM files")
            ]
        self.assertEqual(["CSV"], formats)
        self.assertEqual(formats, list(row["resource_formats"]))
        self.assertEqual(1, row["resource_count"])
        self.assertTrue(self.sync(ttl_seconds=3600)["cache_hit"])

    def test_default_always_fetches_and_deduplicates_immutable_objects(self):
        first, second = self.sync(), self.sync()
        self.assertEqual(8, len(self.calls))
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(first["snapshot_path"], second["snapshot_path"])
        self.assertEqual(first["bundle_path"], second["bundle_path"])
        self.assertFalse(second["cache_hit"])
        self.assertFalse(second["bundle_created"])
        self.assertEqual(2, len(list((self.cache / "runs").iterdir())))
        self.assertEqual(1, len(list((self.cache / "snapshots").iterdir())))

    def test_snapshot_retains_other_records_after_a_record_exceeds_its_limit(
        self,
    ):
        first, last = dataset(), dataset(3)
        self.rows = [
            first,
            dataset(2, notes="水" * (source.policy.MAX_LINE_BYTES // 3)),
            last,
        ]
        started = perf_counter()
        try:
            report = self.sync(retry_source=False)
        finally:
            elapsed = perf_counter() - started
            print(f"Snapshot refresh: {elapsed * 1000:.2f} ms")
        self.assertEqual(2, report["document_count"])
        self.assertEqual(
            [first, last], snapshots.load_source(report["snapshot_path"])
        )
        receipt = json.loads(Path(report["receipt_path"]).read_bytes())
        self.assertEqual(2, len(receipt["source_count_checks"]))
        for check in receipt["source_count_checks"]:
            self.assertEqual(3, check["scanned_count"])
            self.assertEqual(1, check["oversized_records"])
            self.assertEqual(
                [self.rows[1]["id"]], check["oversized_record_ids"]
            )
            self.assertEqual((0, 0), (check["min_delta"], check["max_delta"]))

    def test_receipt_counts_geometry_fallbacks_and_caps_dataset_sample(self):
        shape = {"type": "Point", "coordinates": [121.28, 24.55]}
        self.rows = [dataset(number, spatial=shape) for number in range(1, 23)]
        self.rows.append(dataset(23, spatial="invalid"))
        with patch.object(
            geometry, "GEOMETRY_WORK_BUDGET", geometry.VALIDITY_WORK_WEIGHT
        ):
            report = self.sync(retry_source=False)
        receipt = json.loads(Path(report["receipt_path"]).read_bytes())
        self.assertEqual(23, receipt["document_count"])
        self.assertEqual(
            {
                "fallbacks": 22,
                "fallback_dataset_ids": [row["id"] for row in self.rows[:20]],
            },
            receipt["geometry_budget"],
        )

    def test_download_deadline_leaves_time_for_the_local_build(self):
        now = 1000.0
        build_bundle = builder.build_bundle

        def fetch(after_id, rows, deadline):
            nonlocal now
            self.assertEqual(2080.0, deadline)
            now += 269.75  # Four pages consume 1079 seconds across two scans.
            return self.fetch(after_id, rows, deadline)

        def build(*args, **kwargs):
            nonlocal now
            now += 95
            return build_bundle(*args, **kwargs)

        with (
            patch.object(syncer.time, "monotonic", side_effect=lambda: now),
            patch.object(builder, "build_bundle", side_effect=build),
        ):
            report = syncer.sync(self.cache, fetch=fetch)
        self.assertEqual(1174.0, report["elapsed_seconds"])
        self.assertEqual(4, len(self.calls))
        self.assertTrue(self.pointer().is_file())

    def test_unchanged_requires_complete_bundle_identity(self):
        first = self.sync()
        same = self.sync(baseline=self.baseline(first))
        self.assertTrue(same["unchanged"])
        self.rows[0] = dataset(unindexed_source_field="Changed upstream")
        changed = self.sync(baseline=self.baseline(first))
        self.assertEqual("no_search_change", changed["diff"]["status"])
        self.assertFalse(changed["unchanged"])
        self.assertNotEqual(first["bundle_id"], changed["bundle_id"])

    def test_explicit_ttl_revalidates_snapshot_and_bundle(self):
        first = self.sync()
        with patch.object(
            CatalogBundle, "load", wraps=CatalogBundle.load
        ) as loader:
            second = self.sync(ttl_seconds=3600)
        self.assertTrue(second["cache_hit"])
        self.assertEqual(4, len(self.calls))
        self.assertGreaterEqual(loader.call_count, 1)
        self.assertEqual(first["fetched_at"], second["fetched_at"])
        self.assertEqual(first["bundle_id"], second["bundle_id"])

    def test_ttl_hits_when_the_bundle_records_embedding_identity(self):
        embedding = chunks.embedding_identity({})
        target = storage.CatalogTarget(
            self.cache, embedding_identity=embedding
        )
        first = syncer.sync(target, fetch=self.fetch)
        bundle, manifest = self.baseline(first)
        self.assertEqual(
            embedding,
            CatalogBundle.load(
                bundle, expected_manifest_sha256=manifest
            ).embedding_identity,
        )
        self.assertNotEqual(
            Path(first["snapshot_path"]).read_bytes(),
            (bundle / "source.jsonl.gz").read_bytes(),
        )
        second = syncer.sync(target, fetch=self.fetch, ttl_seconds=3600)
        self.assertTrue(second["cache_hit"])
        self.assertEqual(first["bundle_id"], second["bundle_id"])
        self.assertEqual(4, len(self.calls))

    def test_cached_source_rejects_different_or_invalid_records(self):
        report = self.sync()
        bundle, manifest = self.baseline(report)
        catalog = CatalogBundle.load(bundle, expected_manifest_sha256=manifest)
        snapshot = Path(report["snapshot_path"]).read_bytes()
        records = gzip.decompress(snapshot)
        for name, raw in (
            ("changed", gzip.compress(records.replace(b"Public", b"Edited"))),
            ("too large", gzip.compress(records + b"{}\n")),
            ("truncated", snapshot[:-8]),
        ):
            with self.subTest(name=name):
                pointer = {
                    "manifest_sha256": manifest,
                    "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
                }
                self.assertFalse(
                    storage.cached_source_matches(
                        bundle, catalog, raw, pointer
                    )
                )

    def test_force_and_expired_ttl_download_again(self):
        first = self.sync()
        self.sync(ttl_seconds=3600, force=True)
        self.assertEqual(8, len(self.calls))
        with patch.object(
            syncer.time, "time", return_value=first["fetched_at"] + 7200
        ):
            self.assertFalse(self.sync(ttl_seconds=3600)["cache_hit"])
        self.assertEqual(12, len(self.calls))

    def test_offline_jsonl_is_validated_without_network_or_ttl(self):
        snapshot = self.root / "snapshot.jsonl"
        snapshot.write_bytes(
            b"".join(
                source.canonical(row) + b"\n" for row in reversed(self.rows)
            )
        )
        with patch.object(source, "fetch_page", side_effect=AssertionError):
            report = syncer.sync(
                self.cache, snapshot=snapshot, ttl_seconds=3600
            )
        self.assertEqual("offline_not_checked", report["source_consistency"])
        self.assertFalse(report["cache_hit"])
        self.assertEqual(2, report["document_count"])

    def test_failed_download_keeps_previous_pointer_and_failure_record(
        self,
    ):
        self.sync()
        previous = self.pointer().read_bytes()
        with self.assertRaises(OSError):
            syncer.sync(
                self.cache,
                fetch=lambda *args: (_ for _ in ()).throw(
                    OSError("remote-sensitive-text")
                ),
            )
        self.assertEqual(previous, self.pointer().read_bytes())
        failure = next((self.cache / "runs").glob("*/failure.json"))
        self.assertNotIn("remote-sensitive-text", failure.read_text())
        self.assertEqual(
            "quarantined", json.loads(failure.read_text())["status"]
        )

    def test_unstable_download_never_changes_latest(self):
        self.sync()
        previous = self.pointer().read_bytes()
        count = 0

        def unstable(after_id, rows, _deadline):
            nonlocal count
            count += 1
            return keyset_page([dataset(title=str(count))], after_id, rows)

        with self.assertRaises(source.MetadataSourceError):
            syncer.sync(self.cache, fetch=unstable)
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_missing_terminal_page_is_retried_without_publishing(self):
        self.sync()
        previous = self.pointer().read_bytes()
        fetches = []

        def fetch(after_id, _rows, _deadline):
            fetches.append(after_id)
            return {
                "count": 2 if after_id is None else 1,
                "results": self.rows[:1] if after_id is None else [],
            }

        with (
            patch.object(syncer.time, "sleep") as sleep,
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            syncer.sync(self.cache, fetch=fetch, retry_source=True)
        self.assertEqual("source_page_missing", caught.exception.code)
        self.assertEqual([None, self.rows[0]["id"]] * 3, fetches)
        self.assertEqual(2, sleep.call_count)
        self.assertEqual(previous, self.pointer().read_bytes())
        failure = next((self.cache / "runs").glob("*/failure.json"))
        receipt = json.loads(failure.read_bytes())
        self.assertEqual("source_page_missing", receipt["failure_code"])
        self.assertNotIn("source_count_checks", receipt)

    def test_second_scan_timeout_keeps_first_scan_count_check(self):
        self.sync()
        previous = self.pointer().read_bytes()
        scans = 0

        def fetch(after_id, rows, deadline):
            nonlocal scans
            if after_id is None:
                scans += 1
                if scans == 2:
                    raise TimeoutError("synthetic read timeout")
            return self.fetch(after_id, rows, deadline)

        with (
            patch.object(syncer.time, "monotonic", return_value=1000.0),
            patch.object(syncer.random, "uniform", return_value=0.75),
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            syncer.sync(
                self.cache,
                fetch=fetch,
                retry_source=True,
                outer_deadline=1000.5,
            )
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(previous, self.pointer().read_bytes())
        failure = next((self.cache / "runs").glob("*/failure.json"))
        receipt = json.loads(failure.read_bytes())
        self.assertEqual(
            [
                {
                    "scanned_count": 2,
                    "min_delta": 0,
                    "max_delta": 0,
                    "tolerance": 5,
                }
            ],
            receipt["source_count_checks"],
        )

    def test_a_receipt_forgets_a_record_that_is_no_longer_public(self):
        refused = [dataset(number, language="eng") for number in (3, 4)]
        private = dataset(4, private=True)
        # It can happen in the second scan, or in the first of a new attempt.
        downloads = (
            [[*self.rows, *refused], [*self.rows, private]],
            [[*self.rows, *refused], self.rows, [*self.rows, private]],
        )
        for number, scans in enumerate(downloads, 1):
            remaining = iter(scans)
            rows = []

            def fetch(after_id, count, deadline):
                if after_id is None:
                    rows[:] = next(remaining)
                return keyset_page(rows, after_id, count)

            with (
                self.subTest(scans=len(scans)),
                patch.object(syncer.time, "sleep"),
                self.assertRaises(source.MetadataSourceError),
            ):
                syncer.sync(self.cache, fetch=fetch, retry_source=True)
            receipts = list((self.cache / "runs").glob("*/failure.json"))
            self.assertEqual(number, len(receipts))
            text = max(receipts, key=lambda path: path.stat().st_mtime_ns)
            check = json.loads(text.read_bytes())["source_count_checks"][0]
            self.assertEqual(2, check["refused_records"])
            self.assertEqual([refused[0]["id"]], check["refused_record_ids"])

    def test_alternating_counts_are_written_to_the_result_receipt(self):
        def fetch(after_id, rows, deadline):
            page = self.fetch(after_id, rows, deadline)
            if page["results"]:
                page["count"] += len(self.calls) % 2
            return page

        report = syncer.sync(self.cache, fetch=fetch, retry_source=True)
        checks = [
            {
                "scanned_count": 2,
                "min_delta": 0,
                "max_delta": 1,
                "tolerance": 5,
            }
        ] * 2
        self.assertEqual(0, report["retry_count"])
        self.assertEqual(
            checks,
            json.loads(Path(report["receipt_path"]).read_bytes())[
                "source_count_checks"
            ],
        )

    def test_excessive_count_difference_quarantines_without_publication(self):
        self.sync()
        previous = self.pointer().read_bytes()

        def fetch(after_id, rows, deadline):
            page = self.fetch(after_id, rows, deadline)
            if after_id is None:
                page["count"] += 6
            return page

        with (
            patch.object(syncer.time, "sleep") as sleep,
            self.assertRaises(source.MetadataSourceError) as caught,
        ):
            syncer.sync(self.cache, fetch=fetch, retry_source=True)
        self.assertEqual("source_count_changed", caught.exception.code)
        self.assertEqual(2, sleep.call_count)
        failure = next((self.cache / "runs").glob("*/failure.json"))
        receipt = json.loads(failure.read_bytes())
        self.assertEqual("source_count_changed", receipt["failure_code"])
        self.assertEqual(2, receipt["retry_count"])
        self.assertEqual(
            [
                {
                    "scanned_count": 2,
                    "min_delta": 0,
                    "max_delta": 6,
                    "tolerance": 5,
                }
            ]
            * 2,
            receipt["source_count_checks"],
        )
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_spaced_retries_wait_for_two_matching_scans(self):
        now = 1000.0
        changed = [dataset(1, metadata_modified="2026-12-16"), self.rows[1]]
        scans = iter(
            [
                self.rows,
                self.rows[:1],
                self.rows,
                changed,
                self.rows,
                self.rows,
            ]
        )
        records = []

        def fetch(after_id, rows, deadline):
            nonlocal now, records
            self.assertFalse(self.pointer().exists())
            self.assertEqual(2500.0, deadline)
            if after_id is None:
                records = next(scans)
            now += 81.25
            return keyset_page(records, after_id, rows)

        def wait(seconds):
            nonlocal now
            now += seconds

        with (
            patch.object(syncer.time, "monotonic", side_effect=lambda: now),
            patch.object(syncer.time, "sleep", side_effect=wait) as sleep,
            patch.object(
                syncer.random, "uniform", side_effect=lambda low, high: high
            ) as jitter,
        ):
            report = syncer.sync(
                self.cache,
                fetch=fetch,
                retry_source=True,
                outer_deadline=2500.0,
            )

        self.assertEqual(
            [(120, 150), (240, 270)],
            [call.args for call in jitter.call_args_list],
        )
        self.assertEqual(
            [(150,), (270,)], [call.args for call in sleep.call_args_list]
        )
        self.assertEqual(1395.0, report["elapsed_seconds"])
        self.assertEqual(
            ["source_count_changed", "source_content_changed"],
            [retry["error_code"] for retry in report["retry_reasons"]],
        )
        self.assertEqual(
            self.rows, snapshots.load_source(report["snapshot_path"])
        )
        self.assertTrue(self.pointer().is_file())

    def test_three_timeouts_leave_the_last_good_catalog_in_place(self):
        self.sync()
        previous = self.pointer().read_bytes()
        attempts = []

        def unavailable(*_args):
            attempts.append(None)
            raise TimeoutError

        with (
            patch.object(syncer.time, "sleep"),
            self.assertRaises(syncer.MetadataDownloadError) as caught,
        ):
            syncer.sync(self.cache, fetch=unavailable, retry_source=True)
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(3, len(attempts))
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_consistency_retry_requires_time_for_a_full_pair(self):
        now = 1000.0
        scans = iter([self.rows, self.rows[:1]])
        records = []

        def fetch(after_id, rows, deadline):
            nonlocal now, records
            self.assertEqual(1500.0, deadline)
            if after_id is None:
                records = next(scans)
            now += 81.25
            return keyset_page(records, after_id, rows)

        with (
            patch.object(syncer.time, "monotonic", side_effect=lambda: now),
            patch.object(syncer.time, "sleep") as sleep,
            patch.object(syncer.random, "uniform", return_value=120),
            self.assertRaises(syncer.MetadataDownloadError) as caught,
        ):
            syncer.sync(
                self.cache,
                fetch=fetch,
                retry_source=True,
                outer_deadline=1500.0,
            )

        self.assertEqual("source_count_changed", caught.exception.code)
        self.assertFalse(self.pointer().exists())
        sleep.assert_not_called()

    def test_insert_or_delete_before_the_cursor_restarts_both_scans(self):
        initial = [dataset(i) for i in range(2, 503)]
        for changed in ([dataset(), *initial], initial[1:]):
            with self.subTest(dataset_count=len(changed)):
                calls = []

                def fetch(after_id, rows, _deadline):
                    records = changed if calls else initial
                    calls.append(after_id)
                    return keyset_page(records, after_id, rows)

                with patch.object(syncer.time, "sleep") as sleep:
                    report = syncer.sync(
                        self.cache, fetch=fetch, retry_source=True
                    )
                self.assertEqual(initial[499]["id"], calls[1])
                self.assertEqual(4, calls.count(None))
                self.assertEqual(1, report["retry_count"])
                sleep.assert_called_once()
                rows = snapshots.load_source(report["snapshot_path"])
                self.assertEqual(
                    [item["id"] for item in changed],
                    [item["id"] for item in rows],
                )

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
            self.sync(ttl_seconds=3600)
        self.assertEqual(4, len(self.calls))
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_ttl_refuses_changed_bundle_manifest(self):
        report = self.sync()
        manifest = Path(report["bundle_path"]) / "bundle-manifest.json"
        manifest.chmod(0o600)
        manifest.write_bytes(b"{}\n")
        manifest.chmod(0o400)
        with self.assertRaises(CatalogError):
            self.sync(ttl_seconds=3600)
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
                self.sync(ttl_seconds=3600)
        self.assertEqual(4, len(self.calls))
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_bad_baseline_fails_before_download(self):
        report = self.sync()
        for baseline in (
            (Path(report["bundle_path"]), "0" * 64),
            ("relative", "0" * 64),
            "bad",
        ):
            with self.subTest(baseline=baseline):
                with self.assertRaises((ValueError, CatalogError)):
                    self.sync(baseline=baseline)
        self.assertEqual(4, len(self.calls))

    def test_marker_requires_fixed_endpoint_and_exact_integer_schema(self):
        self.sync()
        marker = self.cache / "cache.json"
        original = json.loads(marker.read_text())
        for values in (
            {**original, "endpoint": "http://127.0.0.1"},
            {**original, "schema_version": True},
            {**original, "site": {"filter": "organization:parks"}},
        ):
            marker.write_bytes(source.canonical(values))
            with self.assertRaises(storage.SyncError):
                self.sync()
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
            reused = [self.sync(ttl_seconds=3600)["run_id"] for _ in range(4)]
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
        receipt_times = syncer._receipt_times

        def check_then_replace(*arguments):
            receipt_times(*arguments)
            lock = self.cache / ".sync.lock"
            lock.unlink()
            lock.touch(0o600)

        with (
            patch.object(syncer, "_receipt_times", check_then_replace),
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
            source.canonical({**previous, "bundle_id": "../outside"})
        )
        with self.assertRaises(storage.SyncError):
            self.sync(ttl_seconds=3600)
        self.pointer().write_bytes(source.canonical(previous))
        failed = self.cache / "runs" / previous["run_id"] / "failure.json"
        failed.write_bytes(source.canonical({"status": "quarantined"}))
        failed.chmod(0o600)
        with self.assertRaises(storage.SyncError):
            self.sync(ttl_seconds=3600)
        self.assertEqual(4, len(self.calls))

    def test_future_clock_and_wrong_snapshot_bundle_pairing_fail_closed(self):
        report = self.sync()
        with patch.object(
            syncer.time, "time", return_value=report["fetched_at"] - 60
        ):
            with self.assertRaises(storage.SyncError):
                self.sync(ttl_seconds=3600)
        pointer = json.loads(self.pointer().read_text())
        self.pointer().write_bytes(
            source.canonical({**pointer, "snapshot_sha256": "0" * 64})
        )
        with self.assertRaises(storage.SyncError):
            self.sync(ttl_seconds=3600)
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
            {"ttl_seconds": True},
            {"ttl_seconds": -1},
            {"ttl_seconds": float("nan")},
            {"ttl_seconds": 10**10},
            {"force": "yes"},
        ):
            with (
                self.subTest(options=options),
                self.assertRaises(storage.SyncError),
            ):
                self.sync(**options)
        snapshot = self.root / "private.jsonl"
        snapshot.write_bytes(source.canonical(dataset(private=True)) + b"\n")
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
        (self.cache / "cache.json").write_bytes(source.canonical({}))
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
            second = self.sync(ttl_seconds=60)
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
            self.sync(ttl_seconds=3600)
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_bad_baseline_precedes_pristine_cache_mutation(self):
        with self.assertRaisesRegex(storage.SyncError, "^baseline must be"):
            self.sync(baseline="invalid")
        self.assertEqual([], list(self.cache.iterdir()))
        self.assertEqual([], self.calls)

    def test_profile_baseline_combination_refuses_before_cache_mutation(self):
        for options in (
            {"profile_baseline_bundle": self.root / "captured"},
            {"profile_baseline_bundle": 1, "profile_set": self.root / "set"},
        ):
            with self.subTest(options=options):
                with self.assertRaises(storage.SyncError):
                    self.sync(**options)
                self.assertEqual([], list(self.cache.iterdir()))
                self.assertEqual([], self.calls)

    def test_twenty_files_reach_profile_validation_before_download(self):
        files = [self.root / str(n) for n in range(21)]
        with self.assertRaisesRegex(storage.SyncError, "profile_files"):
            self.sync(profile_files=files)
        with self.assertRaisesRegex(
            ValueError, "^document_enrichment_profile_invalid$"
        ):
            self.sync(profile_files=files[:20])
        self.assertEqual([], self.calls)
        self.assertEqual([], list(self.cache.iterdir()))

    def test_profile_baseline_comparison_keeps_types_and_remaining_fields(
        self,
    ):
        self.rows = [dataset()]
        baseline = self.sync()
        manifest = json.loads(
            (
                Path(baseline["bundle_path"]) / "bundle-manifest.json"
            ).read_bytes()
        )
        records_digest = "d" * 64
        content = syncer._profile_baseline_content(manifest, records_digest)
        recipe = deepcopy(manifest)
        recipe["bundle_id"] = "a" * 64
        recipe["builder"]["source_sha256"] = "b" * 64
        self.assertEqual(
            content, syncer._profile_baseline_content(recipe, records_digest)
        )
        for value in (1.0, True):
            with self.subTest(dataset_count=value, type=type(value)):
                changed = deepcopy(manifest)
                changed["dataset_count"] = value
                self.assertNotEqual(
                    content,
                    syncer._profile_baseline_content(changed, records_digest),
                )
        changed = deepcopy(manifest)
        changed["normalization_counters"]["normalized_fields"] = 0
        self.assertNotEqual(
            content, syncer._profile_baseline_content(changed, records_digest)
        )

    def test_publication_faults_keep_result_latest_and_quarantine_order(self):
        original = storage.write_record
        for target, after in (
            ("result.json", False),
            ("latest.json", False),
            ("latest.json", True),
        ):
            with self.subTest(target=target, after=after):
                cache = self.root / (target + str(after))
                cache.mkdir(mode=0o700)
                first = syncer.sync(cache, fetch=self.fetch)
                pointer = cache / "latest.json"
                previous = pointer.read_bytes()
                written = []

                def publish(parent, name, value, **options):
                    written.append(name)
                    if name == target and not after:
                        raise OSError("synthetic publication fault")
                    original(parent, name, value, **options)
                    if name == target:
                        raise OSError("synthetic publication fault")

                with (
                    patch.object(storage, "write_record", side_effect=publish),
                    self.assertRaisesRegex(OSError, "synthetic publication"),
                ):
                    syncer.sync(cache, fetch=self.fetch)
                expected = ["started.json", "result.json"]
                if target == "latest.json":
                    expected.append("latest.json")
                self.assertEqual(expected + ["failure.json"], written)
                self.assertEqual(not after, pointer.read_bytes() == previous)
                failures = list((cache / "runs").glob("*/failure.json"))
                self.assertEqual(1, len(failures))
                self.assertEqual(
                    "OSError",
                    json.loads(failures[0].read_text())["error_type"],
                )
                self.assertTrue(Path(first["receipt_path"]).is_file())

    def test_failure_record_error_preserves_original_exception_context(self):
        original = storage.write_record
        written = []

        def publish(parent, name, value, **options):
            written.append(name)
            if name == "failure.json":
                raise OSError("synthetic quarantine fault")
            original(parent, name, value, **options)

        def fail_fetch(*_args):
            raise RuntimeError("synthetic source fault")

        with (
            patch.object(storage, "write_record", side_effect=publish),
            self.assertRaisesRegex(OSError, "synthetic quarantine") as caught,
        ):
            syncer.sync(self.cache, fetch=fail_fetch)
        self.assertIs(type(caught.exception.__context__), RuntimeError)
        self.assertEqual(
            ["cache.json", "started.json", "failure.json"], written
        )
        self.assertFalse(self.pointer().exists())

    def test_online_observation_precedes_build_and_survives_two_ttl_hits(self):
        clock = [1000]
        build = builder.build_bundle

        def fetch(*args):
            clock[0] += 1
            return self.fetch(*args)

        def build_later(*args, **kwargs):
            clock[0] += 5
            return build(*args, **kwargs)

        with (
            patch.object(source.time, "time", side_effect=lambda: clock[0]),
            patch.object(builder, "build_bundle", side_effect=build_later),
        ):
            first = syncer.sync(self.cache, fetch=fetch)
        observation = first["source_observation"]
        self.assertEqual(
            {
                "schema_version": 1,
                "kind": "complete_online",
                "clock": "operator_utc",
                "started_at": 1000,
                "completed_at": 1004,
                "source_endpoint": source.ENDPOINT,
                "snapshot_sha256": first["snapshot_sha256"],
                "evidence_run_id": first["run_id"],
            },
            observation,
        )
        self.assertEqual(1009, first["fetched_at"])
        self.assertEqual(1009, first["decision_at"])
        self.assertIsNone(first["cache_used_at"])
        original = Path(first["receipt_path"]).read_bytes()
        for instant in (1010, 1020):
            with patch.object(source.time, "time", return_value=instant):
                reused = self.sync(ttl_seconds=60)
            self.assertTrue(reused["cache_hit"])
            self.assertNotEqual(first["run_id"], reused["run_id"])
            self.assertEqual(observation, reused["source_observation"])
            self.assertEqual(instant, reused["decision_at"])
            self.assertEqual(instant, reused["cache_used_at"])
            self.assertEqual(1009, reused["fetched_at"])
        self.assertEqual(original, Path(first["receipt_path"]).read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_offline_observation_stays_unknown_when_reused(self):
        snapshot = self.root / "offline.jsonl"
        snapshot.write_bytes(
            b"".join(source.canonical(r) + b"\n" for r in self.rows)
        )
        with patch.object(source.time, "time", return_value=1000):
            first = syncer.sync(self.cache, snapshot=snapshot)
        original = Path(first["receipt_path"]).read_bytes()
        with patch.object(source.time, "time", return_value=1010):
            reused = self.sync(ttl_seconds=60)
        observation = reused["source_observation"]
        self.assertEqual("unknown_offline", observation["kind"])
        self.assertIsNone(observation["started_at"])
        self.assertIsNone(observation["completed_at"])
        self.assertEqual(first["source_observation"], observation)
        self.assertEqual(1010, reused["cache_used_at"])
        self.assertEqual([], self.calls)
        self.assertEqual(original, Path(first["receipt_path"]).read_bytes())

    def test_old_immutable_receipt_has_unknown_observation_without_today_fill(
        self,
    ):
        with patch.object(source.time, "time", return_value=1000):
            self.sync()
            first = self.sync(ttl_seconds=60)
        self.assertTrue(first["cache_hit"])
        receipt_path = Path(first["receipt_path"])
        old = json.loads(receipt_path.read_bytes())
        old["schema_version"] = 1
        for key in ("source_observation", "decision_at", "cache_used_at"):
            del old[key]
        receipt_path.write_bytes(source.canonical(old) + b"\n")
        pointer = json.loads(self.pointer().read_bytes())
        pointer["schema_version"] = 1
        del pointer["source_observation"]
        self.pointer().write_bytes(source.canonical(pointer) + b"\n")
        immutable = receipt_path.read_bytes()
        for instant in (1010, 1020):
            with patch.object(source.time, "time", return_value=instant):
                reused = self.sync(ttl_seconds=60)
            observation = reused["source_observation"]
            self.assertEqual("unknown_legacy", observation["kind"])
            self.assertEqual(first["run_id"], observation["evidence_run_id"])
            self.assertIsNone(observation["started_at"])
            self.assertIsNone(observation["completed_at"])
            self.assertEqual(1000, reused["fetched_at"])
            self.assertEqual(2, reused["schema_version"])
            self.assertEqual(immutable, receipt_path.read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_observation_origin_identity_is_revalidated_on_cache_hit(self):
        first = self.sync()
        self.sync(ttl_seconds=60)
        origin_path = Path(first["receipt_path"])
        original = origin_path.read_bytes()
        previous = self.pointer().read_bytes()
        for key, value in (
            ("run_id", "a" * 32),
            ("source_endpoint", "https://example.test/secret"),
            ("status", "quarantined"),
            ("schema_version", 1),
            ("source_consistency", "offline_not_checked"),
            ("snapshot_sha256", "a" * 64),
            ("decision_at", first["fetched_at"] + 3600),
            ("cache_hit", True),
            ("cache_used_at", first["fetched_at"]),
        ):
            with self.subTest(field=key):
                changed = json.loads(original)
                changed[key] = value
                origin_path.write_bytes(source.canonical(changed) + b"\n")
                with self.assertRaises(syncer.ObservationError):
                    self.sync(ttl_seconds=60)
                self.assertEqual(previous, self.pointer().read_bytes())
                origin_path.write_bytes(original)
        self.assertEqual(4, len(self.calls))

    def test_v2_cannot_lose_observation_or_disagree_with_original(self):
        first = self.sync()
        self.sync(ttl_seconds=60)
        original_pointer = self.pointer().read_bytes()
        origin_path = Path(first["receipt_path"])
        original_receipt = origin_path.read_bytes()
        pointer = json.loads(original_pointer)
        del pointer["source_observation"]
        self.pointer().write_bytes(source.canonical(pointer) + b"\n")
        tampered = self.pointer().read_bytes()
        with self.assertRaises(storage.SyncError):
            self.sync(ttl_seconds=60)
        self.assertEqual(tampered, self.pointer().read_bytes())
        self.pointer().write_bytes(original_pointer)
        receipt = json.loads(original_receipt)
        receipt["source_observation"]["started_at"] -= 1
        origin_path.write_bytes(source.canonical(receipt) + b"\n")
        with self.assertRaises(syncer.ObservationError):
            self.sync(ttl_seconds=60)
        self.assertEqual(original_pointer, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_origin_observation_is_validated_before_numeric_equality(self):
        with patch.object(source.time, "time", return_value=1):
            first = self.sync()
            self.sync(ttl_seconds=60)
        previous = self.pointer().read_bytes()
        origin_path = Path(first["receipt_path"])
        original = origin_path.read_bytes()
        for field, value in (
            ("schema_version", True),
            ("started_at", True),
            ("completed_at", 1.0),
        ):
            with self.subTest(field=field):
                changed = json.loads(original)
                changed["source_observation"][field] = value
                origin_path.write_bytes(source.canonical(changed) + b"\n")
                with (
                    patch.object(source.time, "time", return_value=2),
                    self.assertRaises(syncer.ObservationError),
                ):
                    self.sync(ttl_seconds=60)
                self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_linked_origin_cache_fields_cannot_claim_a_new_observation(self):
        snapshot = self.root / "original.jsonl"
        snapshot.write_bytes(
            b"".join(source.canonical(row) + b"\n" for row in self.rows)
        )
        for kind in ("online", "offline"):
            with self.subTest(kind=kind):
                cache = self.root / kind
                cache.mkdir(mode=0o700)
                options = (
                    {"fetch": self.fetch}
                    if kind == "online"
                    else {"snapshot": snapshot}
                )
                with patch.object(source.time, "time", return_value=1000):
                    first = syncer.sync(cache, **options)
                with patch.object(source.time, "time", return_value=1010):
                    syncer.sync(cache, fetch=self.fetch, ttl_seconds=60)
                previous = (cache / "latest.json").read_bytes()
                origin_path = Path(first["receipt_path"])
                origin = json.loads(origin_path.read_bytes())
                origin.update(
                    cache_hit=True, cache_used_at=origin["fetched_at"]
                )
                origin_path.write_bytes(source.canonical(origin) + b"\n")
                with (
                    patch.object(source.time, "time", return_value=1020),
                    self.assertRaisesRegex(
                        syncer.ObservationError, "lineage mismatch"
                    ),
                ):
                    syncer.sync(cache, fetch=self.fetch, ttl_seconds=60)
                self.assertEqual(
                    previous, (cache / "latest.json").read_bytes()
                )
                failure = next((cache / "runs").glob("*/failure.json"))
                self.assertEqual(
                    "evidence_invalid",
                    json.loads(failure.read_bytes())["failure_code"],
                )

    def test_current_cache_fields_cannot_hide_reuse_or_omit_nullable_time(
        self,
    ):
        with patch.object(source.time, "time", return_value=1000):
            self.sync()
        with patch.object(source.time, "time", return_value=1010):
            current = self.sync(ttl_seconds=60)
        previous = self.pointer().read_bytes()
        receipt_path = Path(current["receipt_path"])
        original = receipt_path.read_bytes()
        for missing in (False, True):
            with self.subTest(missing_time=missing):
                changed = json.loads(original)
                if missing:
                    del changed["cache_used_at"]
                else:
                    changed.update(cache_hit=False, cache_used_at=None)
                receipt_path.write_bytes(source.canonical(changed) + b"\n")
                with (
                    patch.object(source.time, "time", return_value=1020),
                    self.assertRaises(syncer.ObservationError),
                ):
                    self.sync(ttl_seconds=60)
                self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_clock_failures_preserve_latest_and_have_closed_codes(self):
        self.sync()
        previous = self.pointer().read_bytes()
        for times, code in (
            ([float("nan")], "clock_invalid"),
            ([True], "clock_invalid"),
            ([-1], "clock_invalid"),
            ([1002, 1000], "clock_reversed"),
            ([1000, 1002, 1001], "clock_future"),
            ([1000, 1002, 1003, 1002], "clock_future"),
        ):
            with self.subTest(code=code, times=times):
                before = set((self.cache / "runs").glob("*/failure.json"))
                with (
                    patch.object(source.time, "time", side_effect=times),
                    self.assertRaises(ValueError),
                ):
                    self.sync()
                failures = (
                    set((self.cache / "runs").glob("*/failure.json")) - before
                )
                self.assertEqual(1, len(failures))
                failure = json.loads(failures.pop().read_bytes())
                self.assertEqual(code, failure["failure_code"])
                self.assertEqual(previous, self.pointer().read_bytes())

    def test_future_and_invalid_retained_observation_cannot_be_reused(self):
        first = self.sync()
        pointer = json.loads(self.pointer().read_bytes())
        for field, value in (
            ("started_at", first["fetched_at"] + 1),
            ("completed_at", first["fetched_at"] + 1),
            ("kind", []),
            ("schema_version", True),
        ):
            with self.subTest(field=field):
                changed = deepcopy(pointer)
                changed["source_observation"][field] = value
                self.pointer().write_bytes(source.canonical(changed) + b"\n")
                previous = self.pointer().read_bytes()
                with self.assertRaises(storage.SyncError):
                    self.sync(ttl_seconds=60)
                self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_nonempty_page_cannot_report_fewer_matches_than_results(self):
        self.sync()
        previous = self.pointer().read_bytes()
        pages = iter(
            [{"count": 0, "results": [dataset()]}, {"count": 0, "results": []}]
            * 2
        )
        try:
            with self.assertRaises(source.MetadataSourceError) as caught:
                syncer.sync(self.cache, fetch=lambda *_: next(pages))
            self.assertEqual("source_incomplete", caught.exception.code)
        finally:
            self.assertEqual(previous, self.pointer().read_bytes())

    def test_source_failures_have_closed_codes_and_never_replace_latest(self):
        self.sync()
        previous = self.pointer().read_bytes()
        page = {"count": 1, "results": [dataset()]}
        empty = {"count": 0, "results": []}
        complete = [page, empty]
        for pages, code in (
            ([TimeoutError("secret-url")], "timeout"),
            ([page, TimeoutError("secret-body")], "timeout"),
            ([URLError(TimeoutError("secret-timeout"))], "timeout"),
            ([OSError("secret-url")], "io_failure"),
            ([empty], "source_incomplete"),
            ([page, {"count": -1, "results": []}], "source_incomplete"),
            ([page, page], "source_id_order"),
            (
                [{"count": 1, "results": [dataset(private=True)]}],
                "source_record_invalid",
            ),
            (
                [*complete, {"count": 2, "results": self.rows}, empty],
                "source_count_changed",
            ),
            (
                [
                    *complete,
                    {"count": 1, "results": [dataset(title="changed")]},
                    empty,
                ],
                "source_content_changed",
            ),
            (
                [
                    *complete,
                    {"count": 1, "results": [dataset(unindexed="new")]},
                    empty,
                ],
                "source_content_changed",
            ),
        ):
            with self.subTest(code=code):
                before = set((self.cache / "runs").glob("*/failure.json"))
                pages = iter(pages)

                def fetch(*_args):
                    result = next(pages)
                    if isinstance(result, Exception):
                        raise result
                    return result

                with self.assertRaises(
                    ValueError if code.startswith("source_") else OSError
                ):
                    syncer.sync(self.cache, fetch=fetch)
                failures = (
                    set((self.cache / "runs").glob("*/failure.json")) - before
                )
                failure = failures.pop().read_bytes()
                self.assertEqual(code, json.loads(failure)["failure_code"])
                self.assertNotIn(b"secret-", failure)
                self.assertEqual(previous, self.pointer().read_bytes())

    def test_unknown_exception_names_and_messages_are_not_receipt_fields(self):
        self.sync()
        previous = self.pointer().read_bytes()
        secret_type = type("PRIVATE_CLASS_SENTINEL", (RuntimeError,), {})

        def fetch(*_args):
            raise secret_type("https://example.test/PRIVATE_URL_SENTINEL")

        with self.assertRaises(secret_type):
            syncer.sync(self.cache, fetch=fetch)
        failure = next(
            (self.cache / "runs").glob("*/failure.json")
        ).read_bytes()
        self.assertNotIn(b"PRIVATE_", failure)
        self.assertEqual("Exception", json.loads(failure)["error_type"])
        self.assertEqual(
            "unexpected_failure", json.loads(failure)["failure_code"]
        )
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_new_and_changed_datasets_are_classified_by_id(self):
        first = self.sync()
        # A rename keeps the UUID, so it is a change, not a removal plus an
        # addition.
        self.rows = [
            dataset(name="renamed-dataset", title="Renamed"),
            dataset(2),
            dataset(3),
        ]
        report = self.sync(baseline=self.baseline(first))
        diff = report["diff"]
        self.assertEqual("review_required", diff["status"])
        self.assertEqual([dataset(3)["id"]], diff["added"])
        self.assertEqual([], diff["missing"])
        self.assertEqual(
            [dataset()["id"]], [row["dataset_id"] for row in diff["changed"]]
        )
        self.assertIn("title", diff["changed"][0]["fields"])
        self.assertEqual(1, diff["unchanged_count"])
        self.assertFalse(report["promotion_allowed"])

    def test_review_flags_exactly_a_tenth_missing_but_only_more_than_double(
        self,
    ):
        self.rows = [dataset(n) for n in range(1, 11)]
        baseline = self.baseline(self.sync())
        self.rows.pop()
        diff = self.sync(baseline=baseline)["diff"]
        self.assertIn(
            "at_least_ten_percent_of_baseline_missing", diff["review_reasons"]
        )

        self.rows = [dataset(n) for n in range(1, 21)]
        for size, expected in ((20, "changed"), (21, "paused")):
            with self.subTest(size=size):
                diff = self.sync(baseline=baseline)["diff"]
                status, _, _ = refresh_policy.review(diff, 20, 200)
                self.assertEqual(expected, status)
            self.rows.append(dataset(size + 1))

    def test_presentation_changes_are_reviewed_once_per_dataset(self):
        file = {
            "id": "00000000-0000-4000-8000-000000000009",
            "name": "samples.csv",
            "format": "CSV",
            "url": "https://example.org/samples.csv",
            "size": 100,
        }
        row = self.rows[0]
        row["resources"] = [file]
        first = self.baseline(self.sync())
        approvals = set()
        for changes in (
            {"size": 120},
            {"size": 121},
            {"created": "2026-01-01"},
            {"last_modified": "2026-02-01"},
            {"id": "00000000-0000-4000-8000-000000000010"},
            {"url": "https://example.org/archive.csv"},
            {"file_name": "samples_2025.csv"},
            {"edition": "2"},
            {"original_url": "https://example.org/old.csv"},
            {"ckan_url": "https://example.org/data.csv"},
            {"cache_url": "https://example.org/cached.csv"},
            {"size": 120, "created": "2026-01-01"},
        ):
            with self.subTest(changes=changes):
                row["resources"] = [{**file, **changes}]
                diff = self.sync(baseline=first)["diff"]
                status, _, counts = refresh_policy.review(diff, 0, 1)
                self.assertEqual((status, counts["changed"]), ("changed", 1))
                [entry] = diff["changed"]
                self.assertEqual(entry["dataset_id"], row["id"])
                self.assertNotIn(entry["after_state"], approvals)
                approvals.add(entry["after_state"])

    def test_display_and_public_keys_use_only_accepted_values(self):
        row = self.rows[0]
        row["resources"] = [{"name": "samples.csv", "size": 100}]
        first = self.baseline(self.sync())
        for field, value in (
            ("version", "2"),
            ("doi", "10.1234/samples"),
            ("ark", "ark:/12345/samples"),
        ):
            with self.subTest(field=field):
                row[field] = value
                diff = self.sync(baseline=first)["diff"]
                self.assertEqual(len(diff["changed"]), 1)
                del row[field]

        row["doi"] = "invalid"
        row["resources"][0].update(
            size="100.0", file_name="x" * 513, internal_note="new"
        )
        diff = self.sync(baseline=first)["diff"]
        self.assertEqual(diff["status"], "no_search_change")
        self.assertEqual(diff["unchanged_count"], 2)

    def test_filter_changes_without_document_changes_require_review(self):
        dated = {
            "id": "00000000-0000-4000-8000-000000000009",
            "name": "release-20241001.csv",
            "format": "CSV",
        }
        self.rows[0]["resources"] = [dated]
        file = {"id": "file", "format": "PDF", "url": "https://example.org/a"}
        self.rows[1]["resources"] = [file]
        first = self.sync()
        self.rows[0]["isopen"] = True
        file["url"] += ".pdf"
        diff = self.sync(baseline=self.baseline(first))["diff"]

        self.assertEqual("review_required", diff["status"])
        licence, evidence = diff["changed"]
        self.assertEqual(["licence"], licence["fields"])
        self.assertEqual(
            ["presentation", "resource_evidence"], evidence["fields"]
        )
        for change in (licence, evidence):
            self.assertEqual(change["before_sha256"], change["after_sha256"])

    def test_only_search_changes_count_toward_the_limit(self):
        def catalog(count):
            documents = [
                {"dataset_id": str(n), "depositar_document_sha256": "a" * 64}
                for n in range(201)
            ]
            return SimpleNamespace(
                documents=documents,
                presentation={},
                condition_metadata={
                    str(n): {"licence": ("open",) if n < count else ()}
                    for n in range(201)
                },
                bundle_id=str(count),
                recipe_version=1,
                embedding_identity=None,
            )

        before = catalog(0)
        for count, status in ((200, "changed"), (201, "paused")):
            diff = syncer.compare(before, catalog(count))
            result = refresh_policy.review(diff, 20, 200)
            self.assertEqual(status, result[0])
            self.assertEqual(count, result[2]["changed"])
        self.assertEqual("refresh_changed_limit", result[1])

        # An approval covers the same search data in a different key order.
        candidate = catalog(1)
        row = candidate.condition_metadata["0"]
        row["temporal"] = {"start": "2020", "end": "2022"}
        first = syncer.compare(before, candidate)["changed"][0]
        row["temporal"] = {"end": "2022", "start": "2020"}
        second = syncer.compare(before, candidate)["changed"][0]
        self.assertEqual(first["after_state"], second["after_state"])

    def test_resource_remarks_only_language_change_requires_review(self):
        row = self.rows[0]
        row.update(title="流量", notes="", resources=[{"name": "CSV"}])
        first = self.sync()
        row["resources"][0]["remarks"] = "河川測站逐月水位及流量觀測紀錄"
        diff = self.sync(baseline=self.baseline(first))["diff"]
        self.assertEqual("review_required", diff["status"])
        [changed] = diff["changed"]
        self.assertEqual(["inferred_language"], changed["fields"])
        self.assertEqual(changed["before_sha256"], changed["after_sha256"])

    def test_missing_metadata_remains_review_not_confirmed_withdrawal(self):
        first = self.sync()
        self.rows.pop()
        report = self.sync(baseline=self.baseline(first))
        self.assertEqual("review_required", report["diff"]["status"])
        self.assertEqual([dataset(2)["id"]], report["diff"]["missing"])
        self.assertFalse(report["promotion_allowed"])
        self.assertEqual(
            "complete_online", report["source_observation"]["kind"]
        )


if __name__ == "__main__":
    unittest.main()
