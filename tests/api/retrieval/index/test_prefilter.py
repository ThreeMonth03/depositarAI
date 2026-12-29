"""Check that both branches filter before taking the nearest hits."""

from unittest.mock import Mock, patch

from depositarai.api.retrieval import index
from tests.api.retrieval.fixtures.index import RecallCase
from tests.support.dataset_fixtures import (
    CONDITIONS,
    condition_document,
    formats,
)
from tests.support.sealed_catalog_fixture import indexed_documents


class WithdrawnRecallTests(RecallCase):
    def test_both_branches_keep_a_title_but_still_check_format(self):
        self.build_index(6)
        rows = self.bundle.condition_metadata
        rows[self.ids[0]] = condition_document(title=("2019", "2022"))
        rows[self.ids[1]] = condition_document("2019", "2020")
        rows[self.ids[2]] = condition_document(
            title=("2026", "2026"), formats=["PDF"]
        )
        rows[self.ids[3]] = condition_document(
            "2019", "2020", title=("2025", "2025")
        )
        rows[self.ids[4]] = condition_document(title=("2019", "2021"))
        rows[self.ids[5]] = condition_document(
            title=("2027", "2027"), file_years=[2025]
        )
        self.indexed = list(indexed_documents(self.bundle))
        client = self.client(())
        with patch.object(index, "sealed_bundle", return_value=self.bundle):
            client.title_periods = index._title_periods(Mock())
        for branch in ("lexical", "vector"):
            with self.subTest(branch=branch):
                self.assertEqual(
                    self.recall(client, branch, CONDITIONS),
                    [self.ids[0], self.ids[2], self.ids[5]],
                )
                both = {**CONDITIONS, "formats": formats(["CSV"])}
                self.assertEqual(
                    self.recall(client, branch, both),
                    [self.ids[0], self.ids[5]],
                )

    def test_filters_run_before_the_hundred_nearest_neighbours(self):
        self.build_index(101)
        year = CONDITIONS
        both = {**year, "formats": formats(["CSV"])}
        for conditions, unknown, withdrawn in (
            (year, False, False),
            (year, True, False),
            (year, False, True),
            (both, False, False),
        ):
            # With two conditions, each earlier dataset meets only one.
            pdf = "2025" if conditions == both else "2020"
            for i in range(0, 100, 2):
                self.give_metadata(i, "2020", "CSV")
                self.give_metadata(i + 1, pdf, "PDF")
            excluded = ()
            if withdrawn:
                excluded = self.ids[:1]
                self.give_metadata(0, "2025", "CSV")
            self.give_metadata(100, None if unknown else "2025", "CSV")
            for branch in ("lexical", "vector"):
                with self.subTest(conditions=conditions, branch=branch):
                    self.assertEqual(
                        self.ids[-1:],
                        self.recall(self.client(excluded), branch, conditions),
                    )
