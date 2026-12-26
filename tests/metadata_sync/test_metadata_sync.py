"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from depositarai.catalog import export, geometry
from depositarai.catalog.build import builder, policy
from depositarai.catalog.build import snapshot as snapshots
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.operations.catalog import chunks
from depositarai.operations.metadata_sync import (
    ckan,
    storage,
)
from depositarai.operations.metadata_sync import sync as syncer
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.serialization import compact_json
from tests.metadata_sync.sync_fixture import SyncFixture, dataset


class MetadataSyncTests(SyncFixture):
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

    def test_publisher_counts_in_ready_receipt_use_distinct_organizations(
        self,
    ):
        first = {"id": "one", "title": "Ocean Data Center (ODC)"}
        second = {"id": "two", "title": "Open Data Center (ODC)"}
        self.rows = [
            dataset(1, organization=first),
            dataset(2, organization=first),
            dataset(3, organization=second),
        ]
        report = self.sync()
        receipt = json.loads(Path(report["receipt_path"]).read_text())
        self.assertEqual(
            {"with_second_spelling": 2, "collisions": 1},
            receipt["publisher_spellings"],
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
        self.assertTrue(
            self.sync(settings=SyncPolicy(ttl_seconds=3600))["cache_hit"]
        )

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
            dataset(2, notes="水" * (policy.MAX_LINE_BYTES // 3)),
            last,
        ]
        started = perf_counter()
        try:
            report = self.sync(settings=SyncPolicy(retry_source=False))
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
            report = self.sync(settings=SyncPolicy(retry_source=False))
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
            second = self.sync(settings=SyncPolicy(ttl_seconds=3600))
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
        second = syncer.sync(
            target, fetch=self.fetch, settings=SyncPolicy(ttl_seconds=3600)
        )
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
        self.sync(settings=SyncPolicy(ttl_seconds=3600, force=True))
        self.assertEqual(8, len(self.calls))
        with patch.object(
            syncer.time, "time", return_value=first["fetched_at"] + 7200
        ):
            self.assertFalse(
                self.sync(settings=SyncPolicy(ttl_seconds=3600))["cache_hit"]
            )
        self.assertEqual(12, len(self.calls))

    def test_offline_jsonl_is_validated_without_network_or_ttl(self):
        snapshot = self.root / "snapshot.jsonl"
        snapshot.write_bytes(
            b"".join(compact_json(row) + b"\n" for row in reversed(self.rows))
        )
        with patch.object(ckan, "fetch_page", side_effect=AssertionError):
            report = syncer.sync(
                self.cache,
                snapshot=snapshot,
                settings=SyncPolicy(ttl_seconds=3600),
            )
        self.assertEqual("offline_not_checked", report["source_consistency"])
        self.assertFalse(report["cache_hit"])
        self.assertEqual(2, report["document_count"])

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

    def test_bad_baseline_precedes_pristine_cache_mutation(self):
        with self.assertRaisesRegex(storage.SyncError, "^baseline must be"):
            self.sync(baseline="invalid")
        self.assertEqual([], list(self.cache.iterdir()))
        self.assertEqual([], self.calls)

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
