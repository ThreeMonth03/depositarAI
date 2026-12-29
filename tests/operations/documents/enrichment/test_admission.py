"""Check the identity and provenance of sets and individual profiles."""

from copy import deepcopy
from unittest.mock import patch

from depositarai import private_io
from depositarai.operations.documents import controller, enrichment, sets
from tests.support.profile_import import RESOURCE, ProfileImportFixture


class ResourceEnrichmentTests(ProfileImportFixture):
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
                    self.base["bundle_path"],
                    self.base["manifest_sha256"],
                    self.base["snapshot_path"],
                    profile_set=self.root / "set",
                    deadline=deadline,
                )

    def test_profile_file_has_a_size_limit(self):
        path = self.publish()
        limit = path.stat().st_size
        with patch.object(controller, "MAX_RECORD_BYTES", limit):
            self.assertEqual(path.stem, enrichment._read_profile(path)[0])
        with (
            patch.object(controller, "MAX_RECORD_BYTES", limit - 1),
            self.assertRaisesRegex(
                enrichment.EnrichmentError, "profile_invalid"
            ),
        ):
            enrichment._read_profile(path)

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
            self.load_set(self.single_set(path))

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
                self.load_set(self.single_set(path))
            self.assertIs(caught.exception.__cause__, error)
            self.assertEqual(("fixture-result",), error.args)

    def test_set_authenticates_member_before_consumption(self):
        path = self.publish()
        selected = self.single_set(path)
        path.write_bytes(path.read_bytes() + b" ")
        with self.reads_and_checks() as events:
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "profile_invalid"
            ):
                self.load_set(selected)
        self.assertEqual(["read"], events)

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
                    self.load_set(self.single_set(self.publish(profile)))

    def test_digest_modes_and_symlinks_are_rejected(self):
        path = self.publish()
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(enrichment.EnrichmentError):
            self.load_set(self.single_set(path))
        path = self.publish()
        path.chmod(0o644)
        with self.assertRaises(enrichment.EnrichmentError):
            self.load_set(self.single_set(path))
        path.chmod(0o600)
        link = self.profiles / ("f" * 64 + ".json")
        link.symlink_to(path)
        with self.assertRaises(enrichment.EnrichmentError):
            self.load_set(self.single_set(link))

    def test_profile_requires_the_declared_parser_and_policy(self):
        for section, values in (
            ("policy", {"encoding": "unknown"}),
            ("policy", {"unexpected": True}),
            ("policy", {"header_policy": []}),
            ("extractor", {"source_sha256": 1}),
            ("source", {"acquired_at": True}),
        ):
            with self.subTest(section=section, values=values):
                profile = deepcopy(self.profile)
                profile[section].update(values)
                with self.assertRaisesRegex(
                    enrichment.EnrichmentError, "provenance_invalid"
                ):
                    enrichment._profile_fields(
                        profile, self.base["manifest_sha256"]
                    )

    def test_field_names_alone_are_not_a_provenance_record(self):
        for key in ("source", "extractor"):
            profile = {**self.profile, key: list(self.profile[key])}
            with self.assertRaisesRegex(
                enrichment.EnrichmentError, "provenance_invalid"
            ):
                enrichment._profile_fields(
                    profile, self.base["manifest_sha256"]
                )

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
                self.base["bundle_path"],
                self.base["manifest_sha256"],
                path,
                profile_set=self.single_set(self.publish()),
            )

    def test_duplicate_selection_is_rejected_before_member_reads(self):
        references = self.many_profiles(1)
        with self.assertRaises(sets.ProfileSetError):
            self.publish_set(references * 2)
