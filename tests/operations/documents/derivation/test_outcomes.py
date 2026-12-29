"""Check terminal profiles, missing sources and the target denominator."""

import json
from copy import deepcopy

from depositarai.operations.documents import (
    batches,
    derivation,
    enrichment,
)
from tests.support.derivation import DATASET, DerivationFixture


class DerivationTests(DerivationFixture):
    def test_all_terminal_profiles_keep_status_and_partial_disposition(self):
        from argparse import Namespace

        from depositarai.operations import cli
        from depositarai.operations.documents import sets

        bodies = self.terminal_profiles()
        before = self.snapshot(self.origin)
        target_caches = {
            name: self.snapshot(self.target / name)
            for name in ("acquisition", "extractions")
        }
        report = self.derive()
        self.assertEqual(
            (
                report["selected_count"],
                report["profile_count"],
                report["pending_count"],
                report["failed_count"],
            ),
            (4, 4, 0, 1),
        )
        self.assertEqual(report["derived_count"], 4)
        self.assertEqual(report["status"], "partial")
        options = Namespace(
            command="profile-resources", profile_action="derive"
        )
        self.assertEqual(cli._exit_status(options, report), 1)
        self.assertEqual(
            report["verified_body_bytes"], sum(map(len, bodies.values()))
        )
        self.assertEqual(report["fresh_acquisitions"], 0)
        self.assertEqual(report["parser_executions"], 0)
        self.assertEqual(self.snapshot(self.origin), before)
        for name, snapshot in target_caches.items():
            self.assertEqual(self.snapshot(self.target / name), snapshot)
        self.assertEqual(len(list((self.target / "derivations").iterdir())), 4)
        for identifier, status in self.terminal_statuses.items():
            old = self.profile(self.origin, identifier)
            new = self.profile(self.target, identifier)
            self.assertEqual(new["result"], old["result"])
            self.assertEqual(new["result"]["status"], status)
            self.assertEqual(new["source"]["acquired_at"], 100)
            self.assertEqual(
                new["source"]["catalog_manifest_sha256"],
                self.b["manifest_sha256"],
            )
        profile_set = self.target / report["profile_set_file"]
        value, digest = sets.read(profile_set)
        self.assertEqual(digest, report["profile_set_sha256"])
        self.assertEqual(len(value["profiles"]), 4)
        self.assertEqual(value["failures"], [])
        contexts, enriched = enrichment.load_profiles(
            self.b["bundle_path"],
            self.b["manifest_sha256"],
            self.b["snapshot_path"],
            profile_set=profile_set,
        )
        self.assertEqual(
            (enriched["included_count"], enriched["skipped_count"]), (1, 3)
        )
        self.assertEqual(
            {
                row["reason"]
                for row in enriched["resources"]
                if row["status"] == "skipped"
            },
            {"empty_text", "unsupported_format", "parse_error"},
        )
        self.assertEqual(len(contexts[DATASET]), 1)

    def test_target_metadata_is_not_taken_from_origin(self):
        rows = deepcopy(self.rows)
        rows[0]["title"] = "Target water"
        self.b = self.build("d", rows=rows)
        self.target = self.root / "changed-target"
        self.bplan = self.prepare(self.b, self.target)
        derived = self.derive()
        contexts, report = enrichment.load_profiles(
            self.b["bundle_path"],
            self.b["manifest_sha256"],
            self.b["snapshot_path"],
            profile_set=self.target / derived["profile_set_file"],
        )
        self.assertEqual(report["selected_count"], 3)
        self.assertEqual(report["included_count"], 2)
        self.assertEqual(report["skipped_count"], 1)
        self.assertNotIn("Original water", json.dumps(contexts))
        self.assertNotIn("fixtureValue", json.dumps(contexts))

    def test_missing_and_failed_source_rows_stay_in_target_denominator(self):
        missing = self.origin / "outcomes" / (self.ids[0] + ".json")
        missing.unlink()
        failed_path = self.origin / "outcomes" / (self.ids[1] + ".json")
        failed = json.loads(failed_path.read_bytes())
        for field in (
            "profile_sha256",
            "acquisition_cache_hit",
            "extraction_cache_hit",
        ):
            failed.pop(field)
        failed.update(status="failed", code="document_source_http_failed")
        self.write(failed_path, failed)
        report = self.derive()
        self.assertEqual(
            (
                report["selected_count"],
                report["profile_count"],
                report["pending_count"],
            ),
            (3, 1, 2),
        )
        self.assertEqual(
            report["unavailable_counts"],
            {
                "document_derivation_source_missing": 1,
                "document_derivation_source_ineligible": 1,
            },
        )
        self.assertEqual(report["status"], "checkpoint")
        self.assertEqual(
            self.profile(self.target, self.ids[-1])["result"]["status"],
            "empty_text",
        )

    def test_uncertain_source_outcome_refuses_without_helper_probe(self):
        path = self.origin / "outcomes" / (self.ids[0] + ".json")
        value = json.loads(path.read_bytes())
        for field in (
            "profile_sha256",
            "acquisition_cache_hit",
            "extraction_cache_hit",
        ):
            value.pop(field)
        value["status"] = "running"
        self.write(path, value)
        with self.assertRaisesRegex(
            derivation.DerivationError, "source_incomplete"
        ):
            self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_existing_target_failure_is_not_implicitly_retried(self):
        source_path = self.origin / "outcomes" / (self.ids[0] + ".json")
        failed = json.loads(source_path.read_bytes())
        for field in (
            "profile_sha256",
            "acquisition_cache_hit",
            "extraction_cache_hit",
        ):
            failed.pop(field)
        failed.update(
            plan_sha256=self.bplan,
            status="failed",
            code="document_source_timeout",
        )
        path = self.target / "outcomes" / source_path.name
        self.write(path, failed)
        before = path.read_bytes()
        report = self.derive()
        self.assertEqual(report["derived_count"], 2)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(
            batches.status(self.target, self.bplan)["failed_count"], 1
        )

    def test_frozen_fixture_has_duplicate_content_and_valid_empty_text(self):
        self.assertNotEqual(
            self.a["manifest_sha256"], self.b["manifest_sha256"]
        )
        self.assertEqual(len(list((self.origin / "extractions").iterdir())), 2)
        self.assertEqual(
            len(list((self.origin / "acquisition").glob("sha256-*.bin"))), 2
        )
        self.assertEqual(self.original_report["profile_count"], 3)
        self.assertEqual(
            self.profile(self.origin, self.ids[-1])["result"]["status"],
            "empty_text",
        )

    def test_old_profile_rejects_new_builder_manifest(self):
        path = self.origin / self.original_report["profile_set_file"]
        with self.assertRaisesRegex(
            enrichment.EnrichmentError, "provenance_invalid"
        ):
            enrichment.load_profiles(
                self.b["bundle_path"],
                self.b["manifest_sha256"],
                self.b["snapshot_path"],
                profile_set=path,
            )
