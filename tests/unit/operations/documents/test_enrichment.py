"""Grounded resource context and explicit selection across metadata cache
hits."""

from copy import deepcopy
from dataclasses import replace
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from search.catalog.bundle import CatalogBundle, RESOURCE_CONTEXT_NAME
from search.catalog import metadata
from search.catalog.build import identity, normalize
from search.catalog.errors import BundleError
from search.operations import lifecycle, local_status, state
from search.operations.deployment.gateway import activation
from search.operations.documents import (
    controller,
    enrichment,
    extractor,
    sets,
    source,
)
from search.operations.metadata import sync as metadata_sync
from search.operations.shared import private_io
from search.planning import index_filters
from tests.unit.deployment.test_composition import product
from tests.unit.operations.metadata.fixtures import keyset_page


DATASET = "00000000-0000-4000-8000-000000000001"
RESOURCE = "11111111-1111-4111-8111-111111111111"
OTHER_DATASET = "00000000-0000-4000-8000-000000000002"
OTHER_RESOURCE = "22222222-2222-4222-8222-222222222222"


class ResourceEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = replace(product(), state_root=self.root / "product")
        with state.locked_state(self.config, create=True):
            pass
        self.cache = self.config.state_root / "cache"
        self.cache.mkdir(mode=0o700)
        self.profiles = self.root / "profiles"
        self.profiles.mkdir(mode=0o700)
        self.rows = [
            {
                "id": DATASET,
                "name": "water",
                "title": "Water observations",
                "private": False,
                "state": "active",
                "type": "dataset",
                "resources": [
                    {
                        "id": RESOURCE,
                        "name": "Water samples",
                        "format": "CSV",
                        "url": "https://data.depositar.io/water.csv",
                        "size": 26,
                        "last_modified": "2026-01-01T00:00:00",
                    }
                ],
            }
        ]
        self.fetches = 0
        self.base = self.sync()
        self.profile = self.make_profile()

    def fetch(self, after_id, size, _deadline):
        self.fetches += 1
        return keyset_page(self.rows, after_id, size)

    def sync(self, **options):
        return metadata_sync.sync(self.cache, fetch=self.fetch, **options)

    def make_profile(self, row=None):
        row = self.rows[0] if row is None else row
        resource = row["resources"][0]
        content = hashlib.sha256(b"uniqueColumn42\nsecretValue\n").hexdigest()
        return {
            "schema_version": 1,
            "source": {
                "catalog_manifest_sha256": self.base["manifest_sha256"],
                "dataset_id": row["id"],
                "resource_id": resource["id"],
                "url_sha256": hashlib.sha256(
                    resource["url"].encode()
                ).hexdigest(),
                "content_sha256": content,
                "bytes": 26,
                "acquired_at": 100,
                "complete": True,
            },
            "extractor": {
                "image_id": "sha256:" + "a" * 64,
                "source_sha256": "b" * 64,
            },
            "policy": {"encoding": "utf-8", "header_policy": "first_record"},
            "result": {
                "schema_version": 1,
                "status": "ok",
                "detected_mime": "text/csv",
                "input_sha256": content,
                "columns": ["uniqueColumn42"],
                "text": "uniqueColumn42\nsecretValue",
                "text_truncated": False,
                "rows_observed": 1,
                "rows_complete": False,
                "may_require_ocr": False,
            },
        }

    def publish(self, profile=None):
        raw = private_io.canonical(profile or self.profile)
        path = self.profiles / (hashlib.sha256(raw).hexdigest() + ".json")
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    def load(self, paths):
        return enrichment.load_profiles(
            paths,
            self.base["bundle_path"],
            self.base["manifest_sha256"],
            self.base["snapshot_path"],
        )

    def carry(self, baseline):
        return self.sync(
            baseline=(baseline["bundle_path"], baseline["manifest_sha256"]),
            carry_profiles=True,
        )

    def bind_active(self, origin):
        bundle_id = origin["bundle_id"]
        revision = "a" * 40
        prepared = {
            "schema_version": 1,
            "revision": revision,
            "project": "depositar-ai-gateway",
            "release_project": (
                f"depositar-ai-release-{bundle_id[:12]}-{revision[:12]}"
            ),
            "source_manifest_sha256": "b" * 64,
            "status": "gateway_prepared",
        }
        identity = {
            **prepared,
            "bundle_id": bundle_id,
            "manifest_sha256": origin["manifest_sha256"],
            "prepared_sha256": controller.digest(prepared),
            "native_compose_sha256": "c" * 64,
            "bootstrap_sha256": "d" * 64,
            "route_sha256": "e" * 64,
            "private_release_proof_sha256": "f" * 64,
            "probe_run_id": "a" * 32,
            "active_changed": False,
        }
        complete = activation._completion(identity, {}, {})
        pointer = activation._pointer(identity, complete)
        with state.locked_state(self.config) as store:
            lifecycle._publish_candidate(store, revision, origin)
            store.write("active.json", pointer)
        for name, filename, record in (
            ("gateway", "prepared.json", prepared),
            ("gateway/activation", "complete.json", complete),
        ):
            directory = self.config.state_root / name
            directory.mkdir(mode=0o700)
            path = directory / filename
            path.write_bytes(private_io.canonical(record))
            path.chmod(0o600)
        return pointer

    def stage_active(self, snapshot):
        with (
            patch.object(lifecycle, "revision", return_value="b" * 40),
            patch.object(lifecycle, "_stage_synced_locked", return_value={}),
            patch.object(metadata_sync._Download, "acquire") as download,
            patch.object(source, "acquire") as acquire,
            patch.object(extractor, "extract") as extract,
        ):
            result = lifecycle.stage_catalog(
                self.config,
                snapshot=snapshot,
                carry_active_profiles=True,
            )
        download.assert_not_called()
        acquire.assert_not_called()
        extract.assert_not_called()
        return result

    def add_other_dataset(self):
        other = deepcopy(self.rows[0])
        other.update(id=OTHER_DATASET, name="other", language=["eng"])
        other["resources"][0].update(
            id=OTHER_RESOURCE, url="https://data.depositar.io/other.csv"
        )
        self.rows.append(other)
        return other

    def all_sealed_profiles(self, report):
        path = Path(report["bundle_path"])
        with gzip.open(path / RESOURCE_CONTEXT_NAME, "rt") as artifact:
            return {
                (row["dataset_id"], entry["context"]["resource_id"]): entry
                for row in map(json.loads, artifact)
                for entry in row["resources"]
            }

    def bind_v7_profiles(self):
        self.rows[0]["title"] = "臺灣河川水質觀測資料"
        other = self.add_other_dataset()
        with (
            patch.object(
                metadata, "_add_inferred_conditions", return_value=None
            ),
            patch.object(identity, "source_digest", return_value="a" * 64),
        ):
            self.base = self.sync()
            profile = self.make_profile(other)
            profile["extractor"].update(
                image_id="sha256:" + "c" * 64,
                source_sha256=(
                    "6f053634cd38d18354400359767a114c7e6673cab908748c0dbfbb8e2c00cb6c"
                ),
            )
            origin = self.sync(
                profile_files=[
                    self.publish(self.make_profile()),
                    self.publish(profile),
                ]
            )
        self.bind_active(origin)
        return origin

    def test_manual_stage_carries_v7_profiles_into_v8_from_active(self):
        origin = self.bind_v7_profiles()
        previous = self.sync()
        with state.locked_state(self.config) as store:
            lifecycle._publish_candidate(store, "b" * 40, previous)
            active = store.read("active.json")
        result = self.stage_active(origin["snapshot_path"])
        with state.locked_state(self.config) as store:
            target = store.read("candidate.json")
            self.assertEqual(active, store.read("active.json"))
        before = self.all_sealed_profiles(origin)
        self.assertEqual(
            {(DATASET, RESOURCE), (OTHER_DATASET, OTHER_RESOURCE)}, set(before)
        )
        self.assertEqual(before, self.all_sealed_profiles(target))
        self.assert_v8_projection(origin, target)
        self.assert_profile_receipt(origin, target, result)

    def assert_v8_projection(self, origin, target):
        legacy, current = (
            CatalogBundle.load(
                Path(report["bundle_path"]),
                expected_manifest_sha256=report["manifest_sha256"],
            )
            for report in (origin, target)
        )
        self.assertIsNone(
            legacy.condition_metadata[DATASET]["inferred_language"]
        )
        projected = {
            key: index_filters.metadata(value, current.bundle_id)
            for key, value in current.condition_metadata.items()
        }
        self.assertEqual("time-format-v8", projected[DATASET]["schema"])
        self.assertEqual("zho", projected[DATASET]["inferred_language"])
        self.assertEqual(["eng"], projected[OTHER_DATASET]["language"])
        self.assertIsNone(
            current.condition_metadata[OTHER_DATASET]["inferred_language"]
        )

    def assert_profile_receipt(self, origin, target, result):
        report = json.loads(Path(target["receipt_path"]).read_bytes())
        evidence = report["resource_profiles"]
        path = Path(origin["bundle_path"])
        self.assertEqual(evidence, result["resource_profiles"])
        for key, expected in {
            "origin_manifest_sha256": origin["manifest_sha256"],
            "target_manifest_sha256": target["manifest_sha256"],
            "source_snapshot_artifact_sha256": hashlib.sha256(
                (path / "source.jsonl.gz").read_bytes()
            ).hexdigest(),
            "origin_resource_context_sha256": hashlib.sha256(
                (path / RESOURCE_CONTEXT_NAME).read_bytes()
            ).hexdigest(),
            "baseline_count": 2,
            "carried_count": 2,
            "discarded_count": 0,
        }.items():
            self.assertEqual(expected, evidence[key], key)

    def assert_manual_stage_rejects(self, snapshot, error, code=None):
        guarded = ("candidate.json", "index-candidate.json", "active.json")
        before = {}
        for name in guarded:
            path = self.config.state_root / name
            if name == "index-candidate.json" and not path.exists():
                path.write_bytes(b"{}")
                path.chmod(0o600)
            before[name] = path.read_bytes() if path.exists() else None
        with (
            self.assertRaisesRegex(error, code)
            if code
            else self.assertRaises(error)
        ):
            self.stage_active(snapshot)
        for name, expected in before.items():
            path = self.config.state_root / name
            self.assertEqual(
                expected, path.read_bytes() if path.exists() else None, name
            )

    def test_manual_stage_rejects_changed_resource_snapshot(self):
        self.bind_v7_profiles()
        snapshot = self.root / "changed.jsonl"
        for field, value in (
            ("hash", "different"),
            ("url", "https://data.depositar.io/new-water.csv"),
            ("format", "PDF"),
            ("size", 27),
            ("id", OTHER_DATASET),
            ("last_modified", "2026-02-01T00:00:00"),
            ("metadata_modified", "2026-02-02T00:00:00"),
            ("owner", OTHER_DATASET),
        ):
            with self.subTest(field=field):
                rows = deepcopy(self.rows)
                if field == "owner":
                    rows[1]["resources"].extend(rows[0]["resources"])
                    rows[0]["resources"] = []
                else:
                    rows[0]["resources"][0][field] = value
                snapshot.write_bytes(
                    b"".join(private_io.canonical(row) for row in rows)
                )
                self.assert_manual_stage_rejects(
                    snapshot,
                    enrichment.EnrichmentError,
                    "document_enrichment_source_mismatch",
                )

    def test_manual_stage_rejects_unverifiable_identity_on_same_snapshot(self):
        del self.rows[0]["resources"][0]["size"]
        self.base = self.sync()
        origin = self.sync(profile_files=[self.publish(self.make_profile())])
        self.bind_active(origin)
        self.assert_manual_stage_rejects(
            origin["snapshot_path"],
            enrichment.EnrichmentError,
            "document_enrichment_coverage_mismatch",
        )

    def test_manual_stage_rejects_equal_counts_with_different_profile_keys(
        self,
    ):
        other = self.add_other_dataset()
        self.base = self.sync()
        origin = self.sync(profile_files=[self.publish(self.make_profile())])
        alternative = self.sync(
            profile_files=[self.publish(self.make_profile(other))]
        )
        self.bind_active(origin)
        alternate_path = Path(alternative["bundle_path"])
        alternate_bundle = CatalogBundle.load(
            alternate_path,
            expected_manifest_sha256=alternative["manifest_sha256"],
        )
        carry_forward = enrichment.carry_forward

        def swap_profile(_path, _bundle, built, candidate):
            return carry_forward(
                alternate_path, alternate_bundle, built, candidate
            )

        with patch.object(
            enrichment, "carry_forward", side_effect=swap_profile
        ):
            self.assert_manual_stage_rejects(
                origin["snapshot_path"],
                enrichment.EnrichmentError,
                "document_enrichment_coverage_mismatch",
            )

    def test_manual_stage_rejects_corrupt_active_artifact_or_manifest(self):
        origin = self.sync(profile_files=[self.publish()])
        self.bind_active(origin)
        for name in (RESOURCE_CONTEXT_NAME, "bundle-manifest.json"):
            with self.subTest(name=name):
                path = Path(origin["bundle_path"]) / name
                raw = path.read_bytes()
                path.chmod(0o600)
                path.write_bytes(raw + b"corrupt")
                path.chmod(0o400)
                self.assert_manual_stage_rejects(
                    origin["snapshot_path"], BundleError
                )
                path.chmod(0o600)
                path.write_bytes(raw)
                path.chmod(0o400)

    def test_manual_stage_rejects_changed_or_absent_active_binding(self):
        origin = self.sync(profile_files=[self.publish()])
        error = "product_active_profile_origin_unverified"
        self.assert_manual_stage_rejects(
            origin["snapshot_path"], lifecycle.ProductLifecycleError, error
        )
        pointer = self.bind_active(origin)
        journal = self.config.state_root / "gateway-switch"
        journal.mkdir(mode=0o700)
        self.assert_manual_stage_rejects(
            origin["snapshot_path"], lifecycle.ProductLifecycleError, error
        )
        journal.rmdir()
        switched = {**pointer, "manifest_sha256": "1" * 64}
        with patch.object(
            local_status,
            "recorded_activation",
            side_effect=[pointer, switched],
        ):
            self.assert_manual_stage_rejects(
                origin["snapshot_path"], lifecycle.ProductLifecycleError, error
            )

    def test_unchanged_resource_keeps_sealed_profile_and_document_digest(self):
        # Explicit admission normalizes twice, leaving a literal HTML entity
        # in the sealed column that another pass would decode.
        self.profile["result"]["columns"] = ["A &amp;amp;amp;amp;amp; B"]
        baseline = self.sync(profile_files=[self.publish()])
        original, original_entry = self.sealed_profile(baseline)
        self.assertEqual(["A &amp; B"], original_entry["context"]["columns"])
        self.assertEqual("A &amp; B", original_entry["index_text"])

        carried = self.carry(baseline)
        document, entry = self.sealed_profile(carried)
        self.assertEqual(original_entry, entry)
        self.assertEqual(
            original["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )
        self.assertEqual("no_search_change", carried["diff"]["status"])
        self.assert_carry_counts(carried, 1, 0, 0)

        # The landing URL belongs to the candidate even when extraction
        # provenance belongs to an earlier snapshot.
        self.rows[0]["name"] = "water-renamed"
        self.rows[0]["resources"][0]["name"] = "Water &amp; samples"
        renamed = self.carry(carried)
        self.assert_carry_counts(renamed, 1, 0, 0)
        _, entry = self.sealed_profile(renamed)
        expected = deepcopy(original_entry)
        expected["context"].update(
            url=f"https://data.depositar.io/dataset/water-renamed/resource/"
            f"{RESOURCE}",
            name="Water & samples",
        )
        self.assertEqual(expected, entry)

    def test_renamed_resource_combines_profile_and_name_truncation(self):
        resource = self.rows[0]["resources"][0]
        bounded_name = "水" * 160
        for original_truncated, suffix, expected_truncated in (
            (False, "", False),
            (False, "樣", True),
            (True, "", True),
            (True, "樣", True),
        ):
            with self.subTest(
                original_truncated=original_truncated, suffix=suffix
            ):
                resource["name"] = "Water samples"
                self.profile["result"]["text_truncated"] = original_truncated
                baseline = self.sync(profile_files=[self.publish()])
                _, original = self.sealed_profile(baseline)
                self.assertIs(original["truncated"], original_truncated)

                resource["name"] = bounded_name + suffix
                _, entry = self.sealed_profile(self.carry(baseline))
                name = entry["context"]["name"]
                self.assertEqual(160, len(name))
                self.assertNotIn("樣", name)
                self.assertIs(entry["truncated"], expected_truncated)

    def test_unchanged_pdf_keeps_sealed_excerpt_and_index_text(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        self.base = self.sync()
        profile = self.make_profile()
        profile["result"].update(
            detected_mime="application/pdf",
            columns=[],
            text="A &amp;amp;amp;amp;amp; B",
            rows_observed=None,
        )
        baseline = self.sync(profile_files=[self.publish(profile)])
        original, original_entry = self.sealed_profile(baseline)
        self.assertEqual("A &amp; B", original_entry["context"]["excerpt"])
        self.assertEqual("A &amp; B", original_entry["index_text"])

        document, entry = self.sealed_profile(self.carry(baseline))
        self.assertEqual(original_entry, entry)
        self.assertEqual(
            original["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )

    def sealed_profile(self, report):
        path = Path(report["bundle_path"])
        bundle = CatalogBundle.load(
            path, expected_manifest_sha256=report["manifest_sha256"]
        )
        with gzip.open(path / RESOURCE_CONTEXT_NAME, "rt") as artifact:
            entry = json.loads(artifact.readline())["resources"][0]
        return bundle.documents[0], entry

    def assert_carry_counts(self, report, carried, missing, discarded):
        counts = report["resource_profiles"]
        self.assertEqual(
            (carried, missing, discarded),
            tuple(
                counts[key]
                for key in (
                    "carried_count",
                    "missing_count",
                    "discarded_count",
                )
            ),
        )

    def test_changed_or_incomplete_resource_leaves_profile_out(self):
        baseline = self.sync(profile_files=[self.publish()])
        resource = self.rows[0]["resources"][0].copy()
        for field, value in (
            ("url", "https://data.depositar.io/new-water.csv"),
            ("size", 27),
            ("size", None),
            ("last_modified", ""),
            ("last_modified", "2026-02-01T00:00:00"),
            ("format", "PDF"),
            ("hash", "different"),
            ("id", "22222222-2222-4222-8222-222222222222"),
        ):
            with self.subTest(field=field, value=value):
                self.rows[0]["resources"] = [{**resource, field: value}]
                carried = self.carry(baseline)
                self.assert_carry_counts(carried, 0, 1, 1)
                self.assertIn(
                    "resource_context", carried["diff"]["changed"][0]["fields"]
                )

    def test_profile_without_size_on_both_snapshots_is_not_carried(self):
        self.rows[0]["resources"][0].pop("size")
        self.base = self.sync()
        baseline = self.sync(profile_files=[self.publish(self.make_profile())])
        self.assert_carry_counts(self.carry(baseline), 0, 1, 1)

    def test_carry_requires_two_valid_equal_file_modification_times(self):
        valid = "2026-01-01T00:00:00.125Z"
        invalid_offset = "2026-01-01T00:00:00+00:99"
        resource = self.rows[0]["resources"][0]
        for before, after, expected in (
            (valid, valid, (1, 0, 0)),
            (valid, "2026-01-01T00:00:00.125+00:00", (0, 1, 1)),
            (valid, "unknown", (0, 1, 1)),
            ("unknown", valid, (0, 1, 1)),
            ("unknown", "unknown", (0, 1, 1)),
            ("2026-02-30T12:00:00", "2026-02-30T12:00:00", (0, 1, 1)),
            (invalid_offset, invalid_offset, (0, 1, 1)),
            ("2026-01-01", "2026-01-01", (0, 1, 1)),
            (None, None, (0, 1, 1)),
        ):
            with self.subTest(before=before, after=after):
                resource["last_modified"] = before
                self.base = self.sync()
                baseline = self.sync(
                    profile_files=[self.publish(self.make_profile())]
                )
                resource["last_modified"] = after
                self.assert_carry_counts(self.carry(baseline), *expected)

    def tamper_sealed_profile(self, baseline):
        artifact = Path(baseline["bundle_path"]) / RESOURCE_CONTEXT_NAME
        with gzip.open(artifact, "rb") as stream:
            data = stream.read()
        self.assertIn(b"uniqueColumn42", data)
        artifact.chmod(0o600)
        artifact.write_bytes(
            gzip.compress(data.replace(b"uniqueColumn42", b"tamperedText42"))
        )
        artifact.chmod(0o400)

    def test_tampered_sealed_profile_is_rejected_before_fetch(self):
        baseline = self.sync(profile_files=[self.publish()])
        self.tamper_sealed_profile(baseline)
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        with self.assertRaises(BundleError):
            self.carry(baseline)
        self.assertEqual(fetches, self.fetches)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_profile_bytes_are_rechecked_after_the_source_scan(self):
        baseline = self.sync(profile_files=[self.publish()])
        previous = (self.cache / "latest.json").read_bytes()
        fetches = self.fetches
        original_fetch = self.fetch

        def fetch(*args):
            if self.fetches == fetches:
                self.tamper_sealed_profile(baseline)
            return original_fetch(*args)

        with (
            patch.object(self, "fetch", side_effect=fetch),
            self.assertRaisesRegex(
                controller.ProfileError, "document_catalog_changed"
            ),
        ):
            self.carry(baseline)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_invalid_deadline_precedes_selection_and_profile_reads(self):
        for deadline in (False, True, float("nan"), float("inf"), "0", []):
            with (
                self.subTest(deadline=deadline),
                patch.object(
                    enrichment,
                    "_references",
                    side_effect=AssertionError("selection before admission"),
                ),
                self.assertRaisesRegex(
                    enrichment.EnrichmentError,
                    "^document_enrichment_selection_invalid$",
                ),
            ):
                enrichment.load_profiles(
                    [],
                    self.base["bundle_path"],
                    self.base["manifest_sha256"],
                    self.base["snapshot_path"],
                    deadline=deadline,
                )

    def test_set_source_mismatch_precedes_snapshot_and_member_reads(self):
        references = self.many_profiles(1)
        path = self.publish_set(references, source_sha256="f" * 64)
        with (
            patch.object(
                enrichment.snapshot,
                "load_source",
                side_effect=AssertionError("snapshot before source proof"),
            ),
            patch.object(
                enrichment,
                "_read_profile",
                side_effect=AssertionError("member before source proof"),
            ),
            self.assertRaisesRegex(
                enrichment.EnrichmentError,
                "^document_enrichment_source_mismatch$",
            ),
        ):
            self.load_set(path)

    def test_failure_only_set_still_checks_dataset_alignment(self):
        references = self.many_profiles(1)
        failure = {
            "dataset_id": "f" * 8 + "-1111-4111-8111-111111111111",
            "resource_id": references[0]["resource_id"],
            "code": "document_source_failed",
        }
        path = self.publish_set([], [failure])
        with (
            patch.object(
                enrichment,
                "_read_profile",
                side_effect=AssertionError("failure needs no profile read"),
            ),
            self.assertRaisesRegex(
                enrichment.EnrichmentError,
                "^document_enrichment_source_mismatch$",
            ),
        ):
            self.load_set(path)

    def test_content_digest_mismatch_precedes_absent_header_skip(self):
        profile = deepcopy(self.profile)
        profile["policy"]["header_policy"] = "absent"
        profile["result"]["columns"] = []
        profile["source"]["content_sha256"] = "c" * 64
        path = self.publish(profile)
        with (
            patch.object(
                enrichment.normalize,
                "resource_profile_content",
                side_effect=AssertionError("projection before content proof"),
            ),
            self.assertRaisesRegex(
                enrichment.EnrichmentError,
                "^document_enrichment_content_mismatch$",
            ),
        ):
            self.load([path])

    def test_result_contract_errors_preserve_the_original_cause(self):
        path = self.publish()
        for error in (
            ValueError("fixture-result"),
            TypeError("fixture-result"),
        ):
            with (
                self.subTest(kind=type(error).__name__),
                patch.object(
                    enrichment.extractor,
                    "validate_report",
                    side_effect=error,
                ),
                self.assertRaisesRegex(
                    enrichment.EnrichmentError,
                    "^document_enrichment_result_invalid$",
                ) as caught,
            ):
                self.load([path])
            self.assertIs(caught.exception.__cause__, error)
            self.assertEqual(("fixture-result",), error.args)

    def test_explicit_files_are_authenticated_twice_before_consumption(self):
        path = self.publish()
        events = []
        original_read = enrichment._read_profile
        original_validate = enrichment.extractor.validate_report

        def read(profile_path):
            events.append("read")
            return original_read(profile_path)

        def consume(*args, **kwargs):
            events.append("consume")
            return original_validate(*args, **kwargs)

        with (
            patch.object(enrichment, "_read_profile", side_effect=read),
            patch.object(
                enrichment.extractor, "validate_report", side_effect=consume
            ),
        ):
            _, report = self.load([path])
        self.assertEqual(["read", "read", "consume"], events)
        self.assertEqual(1, report["included_count"])

    def test_report_selection_order_differs_from_sorted_context_inventory(
        self,
    ):
        references = self.many_profiles(3, dataset_groups=1)
        paths = [
            self.profiles / (row["profile_sha256"] + ".json")
            for row in reversed(references)
        ]
        contexts, report = self.load(paths)
        expected = [row["resource_id"] for row in references]
        entries = next(iter(contexts.values()))
        self.assertEqual(
            expected, [row["context"]["resource_id"] for row in entries]
        )
        self.assertEqual(
            list(reversed(expected)),
            [row["resource_id"] for row in report["resources"]],
        )
        self.assertEqual(
            (3, 3, 0, 0),
            tuple(
                report[key]
                for key in (
                    "selected_count",
                    "included_count",
                    "skipped_count",
                    "failed_count",
                )
            ),
        )

    def test_import_binds_provenance_and_uses_headers_without_row_values(self):
        path = self.publish()
        with (
            patch(
                "search.operations.documents.source.fetch",
                side_effect=AssertionError("network"),
            ),
            patch(
                "search.operations.documents.extractor.extract",
                side_effect=AssertionError("parser"),
            ),
        ):
            contexts, report = self.load([path])
        entry = contexts[DATASET][0]
        self.assertEqual("uniqueColumn42", entry["index_text"])
        self.assertNotIn("secretValue", json.dumps(contexts))
        self.assertEqual(["uniqueColumn42"], entry["context"]["columns"])
        self.assertEqual(
            "https://data.depositar.io/dataset/water/resource/" + RESOURCE,
            entry["context"]["url"],
        )
        self.assertEqual(path.stem, entry["profile_sha256"])
        self.assertEqual(1, report["included_count"])

    def test_cache_hit_does_not_inherit_or_lose_an_explicit_profile_selection(
        self,
    ):
        path = self.publish()
        enriched = self.sync(ttl_seconds=3600, profile_files=[path])
        plain = self.sync(ttl_seconds=3600)
        again = self.sync(ttl_seconds=3600, profile_files=[path])
        self.assertEqual(4, self.fetches)
        self.assertTrue(
            all(item["cache_hit"] for item in (enriched, plain, again))
        )
        self.assertEqual(self.base["bundle_id"], plain["bundle_id"])
        self.assertNotEqual(enriched["bundle_id"], plain["bundle_id"])
        self.assertEqual(enriched["manifest_sha256"], again["manifest_sha256"])
        bundle = CatalogBundle.load(
            Path(again["bundle_path"]),
            expected_manifest_sha256=again["manifest_sha256"],
        )
        self.assertEqual(
            "uniqueColumn42",
            next(
                row for row in bundle.documents if row["dataset_id"] == DATASET
            )["resource_context"][0]["columns"][0],
        )

    def test_new_builder_manifest_still_rejects_old_profile_on_cache_hit(self):
        path = self.publish()
        before = path.read_bytes()
        with patch.object(identity, "source_digest", return_value="c" * 64):
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "provenance_invalid"
            ):
                self.sync(ttl_seconds=3600, profile_files=[path])
        self.assertEqual(path.read_bytes(), before)

    def test_profile_source_and_result_mismatches_fail_closed(self):
        for key, value in (
            ("catalog_manifest_sha256", "c" * 64),
            ("dataset_id", RESOURCE),
            ("url_sha256", "c" * 64),
            ("content_sha256", "c" * 64),
            ("complete", 1),
            ("bytes", True),
            ("acquired_at", True),
        ):
            with self.subTest(key=key):
                profile = deepcopy(self.profile)
                profile["source"][key] = value
                with self.assertRaises(ValueError):
                    self.load([self.publish(profile)])

    def test_digest_modes_and_symlinks_are_rejected(self):
        path = self.publish()
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(enrichment.EnrichmentError):
            self.load([path])
        path = self.publish()
        path.chmod(0o644)
        with self.assertRaises(enrichment.EnrichmentError):
            self.load([path])
        path.chmod(0o600)
        link = self.profiles / ("f" * 64 + ".json")
        link.symlink_to(path)
        with self.assertRaises(enrichment.EnrichmentError):
            self.load([link])

    def test_changed_metadata_requires_a_new_profile_receipt_not_relabeling(
        self,
    ):
        self.rows[0]["title"] = "New catalog source"
        with self.assertRaises(enrichment.EnrichmentError):
            self.sync(profile_files=[self.publish()])

    def test_absent_header_empty_or_unusable_text_is_explicitly_skipped(self):
        for policy, columns, text in (
            ("absent", [], "secretValue"),
            ("first_record", ["<script>hidden()</script>"], "x"),
        ):
            with self.subTest(policy=policy, columns=columns):
                profile = deepcopy(self.profile)
                profile["policy"]["header_policy"] = policy
                profile["result"].update(columns=columns, text=text)
                contexts, report = self.load([self.publish(profile)])
                self.assertEqual({}, contexts)
                self.assertEqual(1, report["skipped_count"])

    def test_profile_cannot_be_applied_to_an_independent_snapshot(self):
        changed = deepcopy(self.rows)
        changed[0]["name"] = "different-catalog"
        changed[0]["resources"][0]["url"] = (
            "https://data.depositar.io/different.csv"
        )
        path = self.root / "different.jsonl"
        path.write_bytes(
            b"".join(private_io.canonical(row) for row in changed)
        )
        path.chmod(0o600)
        with self.assertRaisesRegex(
            enrichment.EnrichmentError, "source_mismatch"
        ):
            enrichment.load_profiles(
                [self.publish()],
                self.base["bundle_path"],
                self.base["manifest_sha256"],
                path,
            )

    def test_snapshot_replacement_after_import_keeps_staged_candidate(
        self,
    ):
        original = enrichment.load_profiles
        before = (self.cache / "latest.json").read_bytes()

        def mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            snapshot_path = Path(args[3])
            changed = deepcopy(self.rows)
            changed[0]["resources"][0]["url"] = (
                "https://data.depositar.io/different.csv"
            )
            import gzip

            snapshot_path.chmod(0o600)
            snapshot_path.write_bytes(
                gzip.compress(
                    b"".join(private_io.canonical(row) for row in changed)
                )
            )
            snapshot_path.chmod(0o400)
            return result

        with patch.object(enrichment, "load_profiles", side_effect=mutate):
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "source_mismatch"
            ):
                self.sync(ttl_seconds=3600, profile_files=[self.publish()])
        self.assertEqual(before, (self.cache / "latest.json").read_bytes())

    def test_duplicate_selection_and_catalog_mismatch_are_rejected(self):
        path = self.publish()
        for paths in ([path, path], [path] * 21):
            with self.assertRaises(enrichment.EnrichmentError):
                self.load(paths)

    def test_column_budget_redaction_and_truncation_are_bound_to_the_index(
        self,
    ):
        self.profile["result"].update(
            columns=["abc@example.test"] + ["x" * 128] * 31 + ["last"],
            text="rows",
        )
        contexts, _ = self.load([self.publish()])
        entry = contexts[DATASET][0]
        self.assertNotIn("@", json.dumps(entry["context"]))
        self.assertLessEqual(sum(map(len, entry["context"]["columns"])), 2048)
        self.assertTrue(entry["truncated"])
        self.assertEqual(
            " ".join(entry["context"]["columns"]), entry["index_text"]
        )

    def test_empty_pdf_is_skipped_without_inferring_a_time_range(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        self.base = self.sync()
        self.profile = self.make_profile()
        self.profile["result"].update(
            status="empty_text",
            detected_mime="application/pdf",
            columns=[],
            text="",
            rows_observed=None,
            may_require_ocr=True,
        )
        contexts, report = self.load([self.publish()])
        self.assertEqual({}, contexts)
        self.assertEqual("empty_text", report["resources"][0]["reason"])

    def test_pdf_excerpt_is_bounded_and_grounded_in_normalized_index_text(
        self,
    ):
        self.rows[0]["resources"][0]["format"] = "PDF"
        self.base = self.sync()
        self.profile = self.make_profile()
        self.profile["result"].update(
            detected_mime="application/pdf",
            columns=[],
            text="<p>Water pdfToken42</p> " + "description " * 800,
            rows_observed=None,
        )
        contexts, report = self.load([self.publish()])
        entry = contexts[DATASET][0]
        self.assertEqual([], entry["context"]["columns"])
        self.assertEqual(
            entry["index_text"][:320], entry["context"]["excerpt"]
        )
        self.assertNotIn("<p>", entry["index_text"])
        self.assertEqual(1, report["included_count"])

    def pdf_profile_with_line_breaks(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        self.base = self.sync()
        profile = self.make_profile()
        profile["result"].update(
            detected_mime="application/pdf",
            columns=[],
            text="서울 大氣 데이터 "
            + "水 " * 308
            + "澎 \t\n湖\u3000縣 ，資料 PDF 2023 年",
            rows_observed=None,
        )
        return self.publish(profile)

    def test_catalog_build_repairs_pdf_text_from_an_existing_profile_set(self):
        profile = self.pdf_profile_with_line_breaks()
        selected = self.publish_set(
            [
                {
                    "dataset_id": DATASET,
                    "resource_id": RESOURCE,
                    "profile_sha256": profile.stem,
                }
            ]
        )
        before = (profile.read_bytes(), selected.read_bytes())
        with (
            patch.object(
                enrichment.source,
                "acquire",
                side_effect=AssertionError("resource acquisition"),
            ),
            patch.object(
                enrichment.source, "fetch", side_effect=AssertionError("fetch")
            ),
            patch.object(
                enrichment.extractor,
                "extract",
                side_effect=AssertionError("resource extraction"),
            ),
        ):
            result = self.sync(profile_set=selected)

        document, entry = self.sealed_profile(result)
        text = "서울 大氣 데이터 " + "水" * 308 + "澎湖縣,資料 PDF 2023 年"
        self.assertEqual(text, entry["index_text"])
        self.assertEqual(text[:320], entry["context"]["excerpt"])
        self.assertEqual(
            text[:320], document["resource_context"][0]["excerpt"]
        )
        self.assertIn(text, document["content"])
        self.assertNotRegex(
            document["content"], r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]"
        )
        self.assertEqual(profile.stem, entry["profile_sha256"])
        self.assertEqual(before, (profile.read_bytes(), selected.read_bytes()))

    def test_carry_forward_repairs_a_legacy_sealed_pdf_profile(self):
        profile = self.pdf_profile_with_line_breaks()
        with (
            patch.object(metadata, "join_cjk_file_text", side_effect=str),
            patch.object(normalize, "join_cjk_file_text", side_effect=str),
        ):
            legacy = self.sync(profile_files=[profile])
        old_document, old_entry = self.sealed_profile(legacy)
        self.assertIn("澎 湖 縣", old_entry["index_text"])

        rebuilt = self.carry(legacy)
        document, entry = self.sealed_profile(rebuilt)
        text = "서울 大氣 데이터 " + "水" * 308 + "澎湖縣 ,資料 PDF 2023 年"
        self.assertEqual(text, entry["index_text"])
        self.assertEqual(text[:320], entry["context"]["excerpt"])
        self.assertEqual(profile.stem, entry["profile_sha256"])
        self.assertIn(text, document["content"])
        self.assertNotEqual(
            old_document["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )
        self.assertEqual(
            (document, entry), self.sealed_profile(self.carry(rebuilt))
        )

    def many_profiles(self, count, *, dataset_groups=None):
        template = deepcopy(self.rows[0])
        groups = {}
        for index in range(count):
            group = index if dataset_groups is None else index % dataset_groups
            dataset_id = "00000000-0000-4000-8000-%012x" % group
            if dataset_id not in groups:
                groups[dataset_id] = {
                    **deepcopy(template),
                    "id": dataset_id,
                    "name": "water-%d" % group,
                    "resources": [],
                }
            groups[dataset_id]["resources"].append(
                {
                    "id": "10000000-0000-4000-8000-%012x" % index,
                    "name": "Resource %d" % index,
                    "format": "CSV",
                    "url": "https://data.depositar.io/resource-%d.csv" % index,
                }
            )
        self.rows = list(groups.values())
        self.base = self.sync(force=True)
        references = []
        for dataset in self.rows:
            for resource in dataset["resources"]:
                profile = self.make_profile()
                profile["source"].update(
                    dataset_id=dataset["id"],
                    resource_id=resource["id"],
                    url_sha256=hashlib.sha256(
                        resource["url"].encode()
                    ).hexdigest(),
                )
                path = self.publish(profile)
                references.append(
                    {
                        "dataset_id": dataset["id"],
                        "resource_id": resource["id"],
                        "profile_sha256": path.stem,
                    }
                )
        return sorted(
            references, key=lambda row: (row["dataset_id"], row["resource_id"])
        )

    def publish_set(self, references, failures=(), *, source_sha256=None):
        manifest = json.loads(
            (
                Path(self.base["bundle_path"]) / "bundle-manifest.json"
            ).read_bytes()
        )
        descriptor = private_io.open_directory(self.root)
        try:
            result = sets.publish(
                descriptor,
                self.base["manifest_sha256"],
                source_sha256
                or manifest["artifacts"]["source.jsonl.gz"]["sha256"],
                references,
                list(failures),
            )
        finally:
            os.close(descriptor)
        return self.root / result["profile_set_file"]

    def load_set(self, path, **kwargs):
        return enrichment.load_profiles(
            [],
            self.base["bundle_path"],
            self.base["manifest_sha256"],
            self.base["snapshot_path"],
            profile_set=path,
            **kwargs,
        )

    def test_more_than_twenty_profiles_seal_and_omission_returns_metadata_only(
        self,
    ):
        references = self.many_profiles(21)
        path = self.publish_set(references)
        with (
            patch(
                "search.operations.documents.source.fetch",
                side_effect=AssertionError("network"),
            ),
            patch(
                "search.operations.documents.extractor.extract",
                side_effect=AssertionError("parser"),
            ),
        ):
            result = self.sync(ttl_seconds=3600, profile_set=path)
        report = result["resource_profiles"]
        self.assertEqual(21, report["included_count"])
        self.assertEqual(0, report["failed_count"])
        self.assertEqual(
            path.stem.removeprefix("profile-set-"),
            report["profile_set_sha256"],
        )
        bundle = CatalogBundle.load(
            Path(result["bundle_path"]),
            expected_manifest_sha256=result["manifest_sha256"],
        )
        self.assertEqual(
            21, sum(len(row["resource_context"]) for row in bundle.documents)
        )
        self.assertEqual(
            references[0]["resource_id"],
            bundle.documents[0]["resource_context"][0]["resource_id"],
        )
        self.assertEqual(
            references[-1]["resource_id"],
            bundle.documents[-1]["resource_context"][0]["resource_id"],
        )
        plain = self.sync(ttl_seconds=3600)
        self.assertEqual(
            self.base["manifest_sha256"], plain["manifest_sha256"]
        )

    def test_failure_only_and_mixed_coverage_remain_visible(self):
        references = self.many_profiles(3)
        failure = {
            key: references[-1][key] for key in ("dataset_id", "resource_id")
        }
        failure["code"] = "document_source_failed"
        contexts, report = self.load_set(self.publish_set([], [failure]))
        self.assertEqual({}, contexts)
        self.assertEqual(
            (1, 0, 0, 1),
            tuple(
                report[key]
                for key in (
                    "selected_count",
                    "included_count",
                    "skipped_count",
                    "failed_count",
                )
            ),
        )
        self.assertEqual([failure], report["failures"])
        skipped_path = self.profiles / (
            references[1]["profile_sha256"] + ".json"
        )
        skipped = json.loads(skipped_path.read_bytes())
        skipped["policy"]["header_policy"] = "absent"
        skipped["result"]["columns"] = []
        references[1]["profile_sha256"] = self.publish(skipped).stem
        _, report = self.load_set(self.publish_set(references[:2], [failure]))
        self.assertEqual(
            (3, 1, 1, 1),
            tuple(
                report[key]
                for key in (
                    "selected_count",
                    "included_count",
                    "skipped_count",
                    "failed_count",
                )
            ),
        )

    def test_set_source_hash_and_global_per_dataset_limit_are_enforced(self):
        references = self.many_profiles(21)
        with self.assertRaisesRegex(
            enrichment.EnrichmentError, "source_mismatch"
        ):
            self.load_set(self.publish_set(references, source_sha256="f" * 64))
        references = self.many_profiles(24, dataset_groups=7)
        with self.assertRaisesRegex(
            enrichment.EnrichmentError, "selection_invalid"
        ):
            self.load_set(self.publish_set(references))

    def test_late_invalid_profile_does_not_publish_candidate_or_latest(self):
        references = self.many_profiles(21)
        path = self.publish_set(references)
        before = (self.cache / "latest.json").read_bytes()
        last = self.profiles / (references[-1]["profile_sha256"] + ".json")
        last.write_bytes(last.read_bytes() + b" ")
        with self.assertRaisesRegex(
            enrichment.EnrichmentError, "profile_invalid"
        ):
            self.sync(ttl_seconds=3600, profile_set=path)
        self.assertEqual(before, (self.cache / "latest.json").read_bytes())

    def test_deadline_and_output_budgets_stop_before_further_profile_reads(
        self,
    ):
        references = self.many_profiles(3)
        path = self.publish_set(references)
        with patch.object(
            enrichment,
            "_read_profile",
            side_effect=AssertionError("profile IO"),
        ):
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "deadline_exceeded"
            ):
                self.load_set(path, deadline=0)
        original = enrichment._read_profile
        for budget in ("MAX_CONTEXT_BYTES", "MAX_REPORT_BYTES"):
            with (
                patch.object(enrichment, budget, 1),
                patch.object(
                    enrichment, "_read_profile", wraps=original
                ) as reader,
            ):
                with self.assertRaisesRegex(
                    enrichment.EnrichmentError, "limit_exceeded"
                ):
                    self.load_set(path)
                self.assertEqual(0, reader.call_count)
        with self.assertRaisesRegex(
            enrichment.EnrichmentError, "selection_invalid"
        ):
            enrichment.load_profiles(
                [self.publish()],
                self.base["bundle_path"],
                self.base["manifest_sha256"],
                self.base["snapshot_path"],
                profile_set=path,
            )

    def test_each_profile_is_consumed_before_reading_the_next_one(self):
        references = self.many_profiles(21)
        path = self.publish_set(references)
        events = []
        original_read = enrichment._read_profile
        original_validate = enrichment.extractor.validate_report

        def read(profile_path):
            events.append("read")
            return original_read(profile_path)

        def consume(*args, **kwargs):
            events.append("consume")
            return original_validate(*args, **kwargs)

        with (
            patch.object(enrichment, "_read_profile", side_effect=read),
            patch.object(
                enrichment.extractor, "validate_report", side_effect=consume
            ),
        ):
            _, report = self.load_set(path)
        self.assertEqual(21, report["included_count"])
        self.assertEqual(["read", "consume"] * 21, events)

    def test_midstream_budgets_and_deadline_stop_before_later_files(self):
        references = self.many_profiles(3)
        path = self.publish_set(references)
        contexts, report = self.load_set(path)
        original = enrichment._read_profile
        first = references[0]["dataset_id"]
        baseline_bytes = sum(
            len(
                private_io.canonical(
                    {
                        "schema_version": 1,
                        "dataset_id": dataset_id,
                        "resources": [],
                    }
                )
            )
            for dataset_id in contexts
        )
        context_limit = (
            baseline_bytes + len(private_io.canonical(contexts[first][0])) - 2
        )
        report_limit = (
            len(private_io.canonical([]))
            + 1024
            + len(private_io.canonical(report["resources"][0]))
        )
        for budget, limit, reads in (
            ("MAX_CONTEXT_BYTES", context_limit, 1),
            ("MAX_REPORT_BYTES", report_limit, 2),
        ):
            with (
                patch.object(enrichment, budget, limit),
                patch.object(
                    enrichment, "_read_profile", wraps=original
                ) as reader,
            ):
                with self.assertRaisesRegex(
                    enrichment.EnrichmentError, "limit_exceeded"
                ):
                    self.load_set(path)
                self.assertEqual(reads, reader.call_count)
        with (
            patch.object(
                enrichment.time, "monotonic", side_effect=[0, 0, 0, 2]
            ),
            patch.object(
                enrichment, "_read_profile", wraps=original
            ) as reader,
        ):
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "deadline_exceeded"
            ):
                self.load_set(path, deadline=1)
            self.assertEqual(1, reader.call_count)

    def test_captured_baseline_preserves_profiles_and_mixed_outcomes(self):
        references = self.many_profiles(5)
        for reference, status in zip(
            references[1:4],
            ("empty_text", "parse_error", "unsupported_format"),
        ):
            profile = json.loads(
                (
                    self.profiles / (reference["profile_sha256"] + ".json")
                ).read_bytes()
            )
            profile["result"].update(
                status=status, columns=[], text="", rows_observed=None
            )
            reference["profile_sha256"] = self.publish(profile).stem
        failure = {
            key: references[-1][key] for key in ("dataset_id", "resource_id")
        }
        failure["code"] = "document_source_http_failed"
        selected = self.publish_set(references[:4], [failure])
        captured = Path(self.base["bundle_path"])
        before = {
            path: path.read_bytes()
            for path in [selected, *self.profiles.iterdir()]
        }
        with (
            patch.object(identity, "source_digest", return_value="c" * 64),
            patch.object(
                enrichment.source, "fetch", side_effect=AssertionError("fetch")
            ),
            patch.object(
                enrichment.extractor,
                "extract",
                side_effect=AssertionError("parser"),
            ),
            patch.object(
                enrichment.extractor,
                "build_image",
                side_effect=AssertionError("helper"),
            ),
        ):
            result = self.sync(
                force=True,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
        report = result["resource_profiles"]
        self.assertEqual(
            (5, 1, 3, 1),
            tuple(
                report[key]
                for key in (
                    "selected_count",
                    "included_count",
                    "skipped_count",
                    "failed_count",
                )
            ),
        )
        self.assertEqual([failure], report["failures"])
        self.assertEqual(
            {"empty_text", "parse_error", "unsupported_format"},
            {row["reason"] for row in report["resources"] if "reason" in row},
        )
        self.assertEqual(
            self.base["manifest_sha256"],
            report["profile_baseline_manifest_sha256"],
        )
        self.assertNotEqual(
            report["metadata_baseline_manifest_sha256"],
            report["profile_baseline_manifest_sha256"],
        )
        output = Path(result["bundle_path"])
        manifest = json.loads((output / "bundle-manifest.json").read_bytes())
        self.assertEqual("c" * 64, manifest["builder"]["source_sha256"])
        with gzip.open(output / "resource-context.v1.jsonl.gz", "rt") as data:
            entries = [
                entry
                for line in data
                for entry in json.loads(line)["resources"]
            ]
        self.assertEqual(1, len(entries))
        entry = entries[0]
        self.assertEqual(
            self.base["manifest_sha256"], entry["source_manifest_sha256"]
        )
        self.assertEqual(
            references[0]["profile_sha256"], entry["profile_sha256"]
        )
        self.assertEqual("sha256:" + "a" * 64, entry["extractor_image_id"])
        self.assertEqual("b" * 64, entry["extractor_source_sha256"])
        self.assertEqual(100, entry["acquired_at"])
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_warm_captured_baseline_is_never_inherited_by_default(self):
        selected = self.publish_set(self.many_profiles(1))
        captured = Path(self.base["bundle_path"])
        fetches = self.fetches
        with patch.object(identity, "source_digest", return_value="c" * 64):
            explicit = self.sync(
                ttl_seconds=3600,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
            previous = (self.cache / "latest.json").read_bytes()
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "provenance_invalid"
            ):
                self.sync(ttl_seconds=3600, profile_set=selected)
            self.assertEqual(
                previous, (self.cache / "latest.json").read_bytes()
            )
            plain = self.sync(ttl_seconds=3600)
            again = self.sync(
                ttl_seconds=3600,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
        self.assertTrue(
            all(row["cache_hit"] for row in (explicit, plain, again))
        )
        self.assertEqual(fetches, self.fetches)
        self.assertEqual(0, plain["resource_profiles"]["selected_count"])
        self.assertNotIn(
            "profile_baseline_manifest_sha256", plain["resource_profiles"]
        )
        self.assertEqual(explicit["manifest_sha256"], again["manifest_sha256"])
        self.assertNotEqual(plain["manifest_sha256"], again["manifest_sha256"])

    def test_warm_captured_baseline_rechecks_pin_and_data_equivalence(self):
        selected = self.publish_set(self.many_profiles(1))
        captured = Path(self.base["bundle_path"])
        with patch.object(identity, "source_digest", return_value="c" * 64):
            explicit = self.sync(
                ttl_seconds=3600,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
            previous = (self.cache / "latest.json").read_bytes()
            with self.assertRaises(BundleError):
                self.sync(
                    ttl_seconds=3600,
                    profile_set=selected,
                    profile_baseline_bundle=Path(explicit["bundle_path"]),
                )
            self.assertEqual(
                previous, (self.cache / "latest.json").read_bytes()
            )
            self.rows[0]["title"] = "Changed captured metadata"
            self.sync(force=True)
            previous = (self.cache / "latest.json").read_bytes()
            fetches = self.fetches
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "source_mismatch"
            ):
                self.sync(
                    ttl_seconds=3600,
                    profile_set=selected,
                    profile_baseline_bundle=captured,
                )
        self.assertEqual(fetches, self.fetches)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_warm_captured_baseline_rechecks_actual_artifact_bytes(self):
        selected = self.publish_set(self.many_profiles(1))
        captured = Path(self.base["bundle_path"])
        with patch.object(identity, "source_digest", return_value="c" * 64):
            self.sync(
                ttl_seconds=3600,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
            artifact = captured / "corpus.v2.jsonl.gz"
            artifact.chmod(0o600)
            artifact.write_bytes(b"corrupt")
            artifact.chmod(0o400)
            previous = (self.cache / "latest.json").read_bytes()
            fetches = self.fetches
            with self.assertRaises(BundleError):
                self.sync(
                    ttl_seconds=3600,
                    profile_set=selected,
                    profile_baseline_bundle=captured,
                )
        self.assertEqual(fetches, self.fetches)
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_late_captured_directory_replacement_cannot_publish(self):
        selected = self.publish_set(self.many_profiles(1))
        captured = Path(self.base["bundle_path"])
        previous = (self.cache / "latest.json").read_bytes()
        original = enrichment.load_profiles

        def replace_after_import(*args, **kwargs):
            result = original(*args, **kwargs)
            saved = captured.with_name(captured.name + "-saved")
            captured.rename(saved)
            shutil.copytree(saved, captured)
            return result

        with (
            patch.object(identity, "source_digest", return_value="c" * 64),
            patch.object(
                enrichment, "load_profiles", side_effect=replace_after_import
            ),
            self.assertRaisesRegex(ValueError, "directory_changed"),
        ):
            self.sync(
                ttl_seconds=3600,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_captured_baseline_keeps_late_corrupt_profile_guard(self):
        references = self.many_profiles(2)
        selected = self.publish_set(references)
        captured = Path(self.base["bundle_path"])
        last = self.profiles / (references[-1]["profile_sha256"] + ".json")
        last.write_bytes(last.read_bytes() + b" ")
        previous = (self.cache / "latest.json").read_bytes()
        with (
            patch.object(identity, "source_digest", return_value="c" * 64),
            self.assertRaisesRegex(
                enrichment.EnrichmentError, "profile_invalid"
            ),
        ):
            self.sync(
                ttl_seconds=3600,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_captured_baseline_keeps_snapshot_replacement_guard(self):
        selected = self.publish_set(self.many_profiles(2))
        captured = Path(self.base["bundle_path"])
        previous = (self.cache / "latest.json").read_bytes()
        original = enrichment.load_profiles

        def change_snapshot(*args, **kwargs):
            result = original(*args, **kwargs)
            snapshot = Path(args[3])
            changed = deepcopy(self.rows)
            changed[0]["resources"][0]["url"] = (
                "https://example.test/changed.csv"
            )
            snapshot.chmod(0o600)
            snapshot.write_bytes(
                gzip.compress(
                    b"".join(private_io.canonical(row) for row in changed)
                )
            )
            snapshot.chmod(0o400)
            return result

        with (
            patch.object(identity, "source_digest", return_value="c" * 64),
            patch.object(
                enrichment, "load_profiles", side_effect=change_snapshot
            ),
            self.assertRaisesRegex(
                enrichment.EnrichmentError, "source_mismatch"
            ),
        ):
            self.sync(
                ttl_seconds=3600,
                profile_set=selected,
                profile_baseline_bundle=captured,
            )
        self.assertEqual(previous, (self.cache / "latest.json").read_bytes())

    def test_control_joined_text_passes_the_strict_public_contract(self):
        for file_format in ("PDF", "CSV"):
            with self.subTest(file_format=file_format):
                self.rows[0]["resources"][0]["format"] = file_format
                self.base = self.sync(force=True)
                self.profile = self.make_profile()
                self.profile["result"].update(
                    detected_mime="application/pdf"
                    if file_format == "PDF"
                    else "text/csv",
                    columns=[] if file_format == "PDF" else ["e\u200b\u0301"],
                    text="A" * 320 + "e\u200b\u0301",
                    rows_observed=None if file_format == "PDF" else 1,
                )
                validator = enrichment.resources.validate_enrichment_resources
                with patch.object(
                    enrichment.resources,
                    "validate_enrichment_resources",
                    wraps=validator,
                ) as checked:
                    contexts, report = self.load([self.publish()])
                self.assertEqual(checked.call_count, 2)
                self.assertEqual(checked.call_args.args[0], contexts[DATASET])
                entry = contexts[DATASET][0]
                expected = "A" * 320 + "é" if file_format == "PDF" else "é"
                self.assertEqual(entry["index_text"], expected)
                self.assertEqual(
                    entry["context"]["excerpt"],
                    "A" * 320 if file_format == "PDF" else "",
                )
                self.assertEqual(validator([entry]), [entry])
                self.assertEqual(report["included_count"], 1)
                self.assertFalse(entry["truncated"])
