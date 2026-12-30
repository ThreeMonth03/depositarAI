import unittest

from depositarai.api.conversation import catalog_answers, catalog_records
from depositarai.api.conversation.catalog_answers import render_answer
from depositarai.api.conversation.catalog_records import Evidence, Resource
from depositarai.api.conversation.execute.periods import (
    _series_key,
    adjacent_request,
    adjacent_resources,
)
from depositarai.api.conversation.file_versions import filename_version
from depositarai.api.retrieval.schemas import ResourceLink
from depositarai.api.shared.dates import Interval
from depositarai.catalog.resources import resource_url
from depositarai.catalog.search_terms import search_terms
from tests.support.dataset_fixtures import (
    IDS,
    result,
)

from .fixtures.records import selection


class ResourceMatchingTests(unittest.TestCase):
    def test_four_letters_identify_a_monthly_series(self):
        period = Interval(start="2020-01", end="2020-01", role="record_period")
        record = {"title": "Rain 2020-01", "publisher": "Lab"}
        self.assertIsNotNone(_series_key(record, period))
        self.assertIsNone(
            _series_key({**record, "title": "Air 2020-01"}, period)
        )

    def test_where_to_look_uses_the_visitors_spelling(self):
        row = Resource(
            "臺北空氣品質",
            "CSV",
            None,
            False,
            "",
            "",
            "",
            None,
            None,
            None,
            "sample",
        )
        question = "台北空氣品質"
        self.assertIs(catalog_answers._named_resource(question, [row]), row)
        self.assertGreater(
            catalog_records._relevance(row, search_terms(question)), 0
        )

    def test_adjacent_period_uses_the_full_span_of_annual_files(self):
        rows = [
            Resource(
                name=f"rain_{year}.csv",
                format="CSV",
                link=None,
                has_file_url=False,
                description="",
                created="",
                modified="",
                size=None,
                version_date=None,
                version_tag=None,
                family=f"rain{year}csv",
            )
            for year in range(2020, 2029)
        ]
        for start, end in (
            ("2023", "2025"),
            ("2023-01", "2025-12"),
            ("2023-01-01", "2025-12-31"),
        ):
            metadata = {"temporal": {"start": start, "end": end}}
            for query, expected in (
                ("這份的前一期是哪個檔案？", rows[:3]),
                ("這份的下一期是哪個檔案？", rows[-3:]),
                ("previous year", [rows[2]]),
                ("next year", [rows[6]]),
            ):
                with self.subTest(start=start, query=query):
                    direction = adjacent_request(query)
                    assert direction is not None
                    matches = adjacent_resources(
                        query, rows, metadata, [], *direction
                    )
                    self.assertEqual(expected, [row for row, _ in matches])

    def test_a_file_with_two_years_has_no_next_period(self):
        """The dataset is of 2019, but that says nothing about the file."""
        rows = [
            Resource(
                name=name,
                format="CSV",
                link=None,
                has_file_url=False,
                description="",
                created="",
                modified="",
                size=None,
                version_date=None,
                version_tag=None,
                family="rain",
            )
            for name in (
                "rain_2020-01_to_2021-02.csv",
                "rain_2020.csv",
                "rain_2021.csv",
            )
        ]
        metadata = {"temporal": {"start": "2019", "end": "2019"}}
        for query, expected in (
            ("next year after rain_2020-01_to_2021-02.csv", []),
            ("rain_2020-01_to_2021-02.csv 的下一期", []),
            ("next year after rain_2020-01_to_2021-02", []),
            ("next year after rain_2020", ["rain_2021.csv"]),
            ("next year after rain_2020.csv", ["rain_2021.csv"]),
            ("next year", ["rain_2020.csv"]),
        ):
            with self.subTest(query=query):
                direction = adjacent_request(query)
                assert direction is not None
                matches = adjacent_resources(
                    query, rows, metadata, [], *direction
                )
                self.assertEqual(expected, [row.name for row, _ in matches])

    def test_latest_keeps_both_formats_and_their_requested_fields(self):
        doc = result(1, 1.0)
        rows = []
        for number, (name, fmt) in enumerate(
            [("rain_v1", "CSV"), ("rain_v2", "CSV"), ("rain_v2", "PDF")]
        ):
            day, tag, family = filename_version(name)
            link = ResourceLink(
                name=name,
                format=fmt,
                url=resource_url(doc["url"], IDS[number]),
            )
            rows.append(
                Resource(
                    name, fmt, link, True, "", "", "", 123, day, tag, family
                )
            )
        csv, pdf = (2, ["size"]), (3, ["format"])
        for citations in ((csv, pdf), (pdf, csv)):
            with self.subTest(citations=citations):
                answer = render_answer(
                    selection(*citations, order="latest"),
                    Evidence(doc, {}, None, {}, rows, tuple(rows)),
                    "Latest files?",
                    True,
                )
                self.assertEqual("answer", answer.status)
                self.assertCountEqual(
                    ["CSV", "PDF"], [link.format for link in answer.links]
                )
                self.assertNotIn("rain_v1", answer.text)
                self.assertEqual(1, answer.text.count("Size (bytes) — 123"))
                self.assertIn("Catalog format — PDF", answer.text)

        # Tied CSV versions must leave room for the other cited format.
        tied = [*rows, *([rows[1]] * 7)]
        links = render_answer(
            selection(csv, pdf, order="latest"),
            Evidence(doc, {}, None, {}, rows, tuple(tied)),
            "Latest files?",
            True,
        ).links
        self.assertEqual(8, len(links))
        self.assertIn("PDF", [link.format for link in links])

    def test_filename_dates_and_versions_are_distinct(self):
        for name, day, tag in (
            ("monitor_2024-02_archive.csv", "2024-02", None),
            ("監測2024年07月數據_v2.csv", "2024-07", "2"),
            ("20240812-survey-rev4.1.csv", "2024-08-12", "4.1"),
            ("monitor-v20240230.csv", None, None),
            ("monitor_2024-02-40.csv", None, None),
            ("report_2024-08_2024-09.csv", None, None),
            ("sensor-release-5.12.3.pdf", None, "5.12.3"),
        ):
            with self.subTest(name=name):
                self.assertEqual((day, tag), filename_version(name)[:2])

    def test_filename_families_keep_unicode_comparison_key(self):
        self.assertEqual(
            filename_version("Ｓtraße・河口 İ℉_2024-02.csv"),
            ("2024-02", None, "strasse河口ifcsv"),
        )
        self.assertEqual(
            filename_version("STRASSE 河口 IF_2024-03.csv"),
            ("2024-03", None, "strasse河口ifcsv"),
        )
        self.assertEqual(filename_version("！？"), (None, None, ""))
