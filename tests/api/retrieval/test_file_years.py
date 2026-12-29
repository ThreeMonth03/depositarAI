from depositarai.api.retrieval.card_fields import MIN_FILENAME_YEAR
from depositarai.api.retrieval.file_years import file_matches_period
from depositarai.api.retrieval.results import catalog_card
from depositarai.catalog.coverage import FIRST_FILE_YEAR
from depositarai.conditions.predicates import date_bounds
from tests.api.retrieval.fixtures.presentation import CardPresentationFixture
from tests.support.dataset_fixtures import (
    condition_document,
    result,
)


class FileYearTests(CardPresentationFixture):
    def test_upload_year_uses_the_download_name(self):
        segment = "Tide%25202021%252Ecsv"
        self.metadata["resources"] = [
            {
                "name": "",
                "description": "",
                "upload_segment": segment,
                "url": "https://example.test/" + segment,
            }
        ]
        self.assertEqual([2021], self.presentation()["filename_years"])

    def test_file_name_ranges_cover_2018(self):
        low, high, _ = date_bounds("2018")
        for name in ("2015~2020.csv", "2015至2020.csv"):
            with self.subTest(name=name):
                self.assertTrue(
                    file_matches_period(
                        {"name": name}, "2025-06-01", (low, high)
                    )
                )

    def test_a_range_covers_its_interior_but_separate_years_do_not(self):
        low, high, _ = date_bounds("2022-05")
        for name, fits in (
            ("levels_2019-2023.csv", True),
            ("levels_2019_2023.csv", False),
            ("民國110至112年度水位", True),
            ("民國110年度水位", False),
            ("levels_２０２２.csv", True),
            ("levels_2022.csv", True),
            ("levels_2022a.csv", False),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    fits,
                    file_matches_period(
                        {"name": name}, "2025-06-01", (low, high)
                    ),
                )

    def test_the_card_keeps_both_limits_of_the_file_years(self):
        self.assertEqual(FIRST_FILE_YEAR, MIN_FILENAME_YEAR)
        self.document["metadata_modified"] = "2098-01-01"
        self.metadata["resources"] = [
            {"name": "1950.csv", "description": ""},
            {"name": "2099.csv", "description": ""},
        ]
        self.assertEqual([1950, 2099], self.presentation()["filename_years"])
        for year in (1950, 2099):
            meta = condition_document("2000", "2001", file_years=[year])
            card = catalog_card(
                result(1, 1), meta, 1, interval=date_bounds(str(year))[:2]
            )
            self.assertEqual([year], card["presentation"]["filename_years"])

    def test_an_older_record_can_lack_the_file_years_field(self):
        meta = condition_document("2000", "2001")
        del meta["file_years"]
        card = catalog_card(result(1, 1), meta, 1)
        self.assertNotIn("presentation", card)
