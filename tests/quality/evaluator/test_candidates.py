"""Check what the reported pool counts imply for returned cards."""

from tests.quality.fixtures import CSV_ONLY, SearchFixture, turn
from tests.support.dataset_fixtures import (
    condition_document,
)


class SearchQualityTests(SearchFixture):
    def test_candidate_counts_describe_pool_not_just_final_cards(self):
        value = turn({"start": "2024", "end": "2024"})
        search = value["response"]["result"]["search"]
        search["candidate_count"] = 20
        search["condition_counts"].update(match=18, unknown=2)
        search["warnings"] = ["unknown_condition_results_retained"]
        result = self.check(value)
        self.assertEqual(result["issues"], [])
        self.assertEqual(
            result["information_availability"]["returned_count"], 1
        )
        self.assertEqual(
            result["information_availability"]["unknown_condition_fraction"], 0
        )

    def test_candidate_counts_cover_verified_returned_statuses(
        self,
    ):
        for source, counts in (
            (
                condition_document(None, None, formats=CSV_ONLY),
                {"match": 20, "unknown": 0},
            ),
            (
                condition_document("2020", "2025", formats=CSV_ONLY),
                {"match": 0, "unknown": 20},
            ),
        ):
            with self.subTest(counts=counts):
                value = turn({"start": "2024", "end": "2024"}, source=source)
                search = value["response"]["result"]["search"]
                search["candidate_count"] = 20
                search["condition_counts"].update(counts)
                search["warnings"] = []
                result = self.check(value)
                self.assertIn(
                    "candidate_condition_counts_underreported",
                    result["issues"],
                )
                self.assertIn("unknown_warning_missing", result["issues"])

    def test_zero_candidates_can_be_empty_but_positive_candidates_cannot(self):
        value = turn({"start": "2024", "end": "2024"})
        search = value["response"]["result"]["search"]
        search.update(
            cards=[],
            candidate_count=0,
            rerank_status="not_run",
            ranking="opensearch-haystack-rrf",
        )
        search["condition_counts"]["match"] = 0
        self.assertEqual(self.check(value)["issues"], [])
        search["candidate_count"] = 1
        search["condition_counts"]["match"] = 1
        self.assertIn("candidate_count_invalid", self.check(value)["issues"])
