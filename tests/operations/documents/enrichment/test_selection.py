"""Check explicit profile selections across refreshes and cache hits."""

from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai import private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.documents import enrichment
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.support.profile_import import (
    DATASET,
    ProfileImportFixture,
    another_recipe,
)


class ResourceEnrichmentTests(ProfileImportFixture):
    def test_cache_hit_does_not_inherit_or_lose_an_explicit_profile_selection(
        self,
    ):
        path = self.publish()
        enriched = self.sync(
            settings=SyncPolicy(ttl_seconds=3600),
            selection=ProfileSelection(profile_set=self.single_set(path)),
        )
        plain = self.sync(settings=SyncPolicy(ttl_seconds=3600))
        again = self.sync(
            settings=SyncPolicy(ttl_seconds=3600),
            selection=ProfileSelection(profile_set=self.single_set(path)),
        )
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
        with another_recipe():
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "provenance_invalid"
            ):
                self.sync(
                    settings=SyncPolicy(ttl_seconds=3600),
                    selection=ProfileSelection(
                        profile_set=self.single_set(path)
                    ),
                )
        self.assertEqual(path.read_bytes(), before)

    def test_changed_metadata_requires_a_new_profile_receipt_not_relabeling(
        self,
    ):
        self.rows[0]["title"] = "New catalog source"
        with self.assertRaises(enrichment.EnrichmentError):
            self.sync(
                selection=ProfileSelection(
                    profile_set=self.single_set(self.publish())
                )
            )

    def test_snapshot_replacement_after_import_keeps_staged_candidate(
        self,
    ):
        original = enrichment.load_profiles
        before = (self.cache / "latest.json").read_bytes()

        def mutate(*args: Any, **kwargs: Any):
            result = original(*args, **kwargs)
            snapshot_path = Path(args[2])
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
                self.sync(
                    settings=SyncPolicy(ttl_seconds=3600),
                    selection=ProfileSelection(
                        profile_set=self.single_set(self.publish())
                    ),
                )
        self.assertEqual(before, (self.cache / "latest.json").read_bytes())

    def test_more_than_twenty_profiles_seal_and_omission_returns_metadata_only(
        self,
    ):
        references = self.many_profiles(21)
        path = self.publish_set(references)
        with (
            patch(
                "depositarai.operations.documents.source.fetch",
                side_effect=AssertionError("network"),
            ),
            patch(
                "depositarai.operations.documents.extractor.extract",
                side_effect=AssertionError("parser"),
            ),
        ):
            result = self.sync(
                settings=SyncPolicy(ttl_seconds=3600),
                selection=ProfileSelection(profile_set=path),
            )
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
        plain = self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertEqual(
            self.base["manifest_sha256"], plain["manifest_sha256"]
        )

    def test_late_invalid_profile_does_not_publish_candidate_or_latest(self):
        references = self.many_profiles(21)
        path = self.publish_set(references)
        before = (self.cache / "latest.json").read_bytes()
        last = self.profiles / (references[-1]["profile_sha256"] + ".json")
        last.write_bytes(last.read_bytes() + b" ")
        with self.assertRaisesRegex(
            enrichment.EnrichmentError, "profile_invalid"
        ):
            self.sync(
                settings=SyncPolicy(ttl_seconds=3600),
                selection=ProfileSelection(profile_set=path),
            )
        self.assertEqual(before, (self.cache / "latest.json").read_bytes())
