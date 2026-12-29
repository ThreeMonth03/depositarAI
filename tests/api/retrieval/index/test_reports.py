"""Check report identity, order and provenance at the worker boundary."""

from tests.api.retrieval.fixtures.index import IndexCase
from tests.api.retrieval.fixtures.search import validated_report
from tests.support.dataset_fixtures import CONDITIONS, report


class IndexBoundaryTests(IndexCase):
    def test_report_binds_query_manifest_conditions_and_backend(self):
        value = report("氣候", conditions=CONDITIONS)
        self.assertEqual(
            len(
                validated_report(
                    "氣候", value, conditions=CONDITIONS, maximum=20
                ).rows
            ),
            5,
        )
        for field, replacement in (
            ("conditions", {}),
            ("manifest_sha256", "a" * 64),
            ("ranking", "fess-rrf"),
            ("query_sha256", "0" * 64),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validated_report(
                    "氣候",
                    {**value, field: replacement},
                    conditions=CONDITIONS,
                    maximum=20,
                )

    def test_report_count_duplicates_and_provenance_rejected(self):
        value = report("氣候", conditions=CONDITIONS)
        with self.assertRaises(ValueError):
            validated_report("氣候", value, conditions=CONDITIONS, maximum=1)
        for rows in (
            [value["results"][0]] * 2,
            [
                {**row, "searchers": ["default"]}
                for row in report("氣候")["results"]
            ],
            list(reversed(value["results"])),
        ):
            with self.assertRaises(ValueError):
                validated_report(
                    "氣候",
                    {**value, "results": rows},
                    conditions=CONDITIONS,
                    maximum=20,
                )
