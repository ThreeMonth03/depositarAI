"""Check the order, coverage and limits of profile set reads."""

import json
from unittest.mock import patch

from depositarai import private_io
from depositarai.operations.documents import enrichment
from tests.support.profile_import import (
    ProfileImportFixture,
)


class ResourceEnrichmentTests(ProfileImportFixture):
    def test_set_order_matches_sorted_context_inventory(
        self,
    ):
        references = self.many_profiles(3, dataset_groups=1)
        selected = self.publish_set(list(reversed(references)))
        contexts, report = self.load_set(selected)
        expected = [row["resource_id"] for row in references]
        entries = next(iter(contexts.values()))
        self.assertEqual(
            expected, [row["context"]["resource_id"] for row in entries]
        )
        self.assertEqual(
            expected,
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

    def test_snapshot_order_does_not_change_the_sealed_source(self):
        selected = self.publish_set(self.many_profiles(3, dataset_groups=3))
        load = enrichment.snapshot.load_source

        def reverse(path):
            return reversed(list(load(path)))

        with patch.object(enrichment.snapshot, "load_source", reverse):
            _, report = self.load_set(selected)
        self.assertEqual(3, report["included_count"])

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
            self.load_set([path])

    def test_each_profile_is_consumed_before_reading_the_next_one(self):
        references = self.many_profiles(21)
        path = self.publish_set(references)
        with self.reads_and_checks() as events:
            _, report = self.load_set(path)
        self.assertEqual(21, report["included_count"])
        self.assertEqual(["read", "consume"] * 21, events)

    def test_a_late_source_check_stops_before_reading_the_snapshot(self):
        selected = self.publish_set(self.many_profiles(1))
        with (
            patch.object(enrichment.time, "monotonic", side_effect=[0, 1]),
            patch.object(enrichment.snapshot, "load_source") as read,
            self.assertRaisesRegex(
                enrichment.EnrichmentError, "deadline_exceeded"
            ),
        ):
            self.load_set(selected, deadline=1)
        read.assert_not_called()

    def test_a_late_last_profile_cannot_return_a_report(self):
        selected = self.publish_set(self.many_profiles(1))
        with (
            patch.object(
                enrichment.time, "monotonic", side_effect=[0, 0, 0, 1]
            ),
            self.assertRaisesRegex(
                enrichment.EnrichmentError, "deadline_exceeded"
            ),
        ):
            self.load_set(selected, deadline=1)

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
