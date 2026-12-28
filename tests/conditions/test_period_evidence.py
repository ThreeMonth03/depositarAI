"""Periods inferred from titles and years in filenames."""

import unittest

from depositarai.conditions.predicates import condition_fields
from tests.support.dataset_fixtures import classify, condition_document


class FileYearTests(unittest.TestCase):
    """A file-name year outside the coverage withholds a mismatch only for
    a query that includes that year."""

    def state(self, start, end, years, query, until=...):
        meta = condition_fields(
            condition_document(start, end, file_years=years)
        )
        until = query if until is ... else until
        return classify(meta, {"time": {"start": query, "end": until}})

    def test_out_of_coverage_years_are_projected(self):
        for start, end, years, expected in (
            ("2023-03-20", "2023-03-26", [2023, 2024, 2025], [2024, 2025]),
            ("2007", None, [2005, 2007, 2008, 2023], [2005]),
            (None, "2010", [2009, 2015], [2015]),
            ("2020", "2025", [2020, 2023, 2025], []),
            (None, None, [2024], []),
            ("invalid", "2020", [2030], []),
            ("2025", "2020", [2030], []),
        ):
            meta = condition_fields(
                condition_document(start, end, file_years=years)
            )
            with self.subTest(start=start, end=end, years=years):
                self.assertEqual(meta["file_years_outside_coverage"], expected)

    def test_a_year_in_the_query_turns_outside_into_unknown(self):
        for start, end, years, query, until in (
            ("2023-03-20", "2023-03-26", [2023, 2024, 2025], "2024", "2024"),
            ("2016", "2023", [2016, 2024], "2024-06", "2024-06"),
            ("2007", None, [2005, 2008], "2000", "2006"),
            (None, "2010", [2015], "2015", "2015"),
            # Open-ended queries reach every earlier or later year.
            ("2023", "2024", [2010], None, "2018"),
            ("2023", "2024", [2026], "2026", None),
        ):
            with self.subTest(start=start, end=end, query=(query, until)):
                self.assertEqual(
                    self.state(start, end, [], query, until), "outside"
                )
                self.assertEqual(
                    self.state(start, end, years, query, until), "unknown"
                )

    def test_years_outside_the_query_keep_the_mismatch(self):
        for start, end, years, query, until in (
            ("2023-03-20", "2023-03-26", [2023, 2024, 2025], "2015", "2015"),
            # A publication year never reaches a query for other years.
            ("1950", "1980", [2024], "1990", "1990"),
            ("2023", "2024", [2025], None, "2018"),
            ("2023", "2024", [2010], "2026", None),
            ("2007", None, [2005], "2000", "2004"),
            # A year inside the coverage contradicts nothing.
            ("2023-03-20", "2023-03-26", [2023], "2023-01", "2023-01"),
            ("2020", "2025", [2020, 2023, 2025], "2019", "2019"),
        ):
            with self.subTest(start=start, end=end, query=(query, until)):
                self.assertEqual(
                    self.state(start, end, years, query, until), "outside"
                )

    def test_years_never_create_a_match(self):
        for start, end, years, query, expected in (
            ("2023", "2024", [2025], "2023", "match"),
            ("2023", "2024", [2025], "2023-06", "unknown"),
            ("2023", None, [2025], "2025", "unknown"),
            (None, None, [2025], "2025", "unknown"),
            ("2025", "2020", [2025], "2025", "unknown"),
        ):
            with self.subTest(start=start, end=end, query=query):
                self.assertEqual(
                    self.state(start, end, years, query), expected
                )

    def test_older_captures_have_no_years_and_values_are_checked(self):
        document = condition_document("2023", "2024")
        del document["file_years"]
        self.assertEqual(
            condition_fields(document)["file_years_outside_coverage"], []
        )
        for value in ("2025", ["2025"], [True], [2025.0], None):
            document["file_years"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                condition_fields(document)


class TitlePeriodTests(unittest.TestCase):
    """A period the title names decides time only without declared dates."""

    def state(self, query, until=..., **document):
        meta = condition_fields(condition_document(**document))
        until = query if until is ... else until
        return classify(meta, {"time": {"start": query, "end": until}})

    def test_absent_coverage_takes_the_title_period(self):
        for title, query, until, expected in (
            (("2025-05", "2025-05"), "2023", "2023", "outside"),
            (("2025-05", "2025-05"), "2024-01-01", "2024-01-01", "unknown"),
            (
                ("2024-02-29", "2024-02-29"),
                "2027-12-31",
                "2027-12-31",
                "unknown",
            ),
            (("2024-02-29", "2024-02-29"), "2028", "2028", "outside"),
            (("2019", "2020"), "2023", "2023", "unknown"),
            (("2019", "2020"), "2024", "2024", "outside"),
            (("2019", "2020"), None, "2017", "outside"),
            (("2025-05", "2025-05"), "2025", "2025", "match"),
            (("2025-05", "2025-05"), "2025-05-10", "2025-05-10", "unknown"),
            (("2019", "2020"), "2020", "2020", "match"),
            (("2019", "2020"), "2020-06", "2020-06", "unknown"),
            (("2019", "2020"), "2021", None, "unknown"),
            (("2019", "2020"), None, "2018", "unknown"),
            (("2021-01-14", "2021-01-14"), "2021-02", "2021-02", "unknown"),
            (("2021-01-14", "2021-01-14"), "2021-01", "2021-01", "match"),
        ):
            with self.subTest(title=title, query=(query, until)):
                self.assertEqual(self.state(query, until), "unknown")
                self.assertEqual(
                    self.state(query, until, title=title), expected
                )
        meta = condition_fields(condition_document(title=("2019", "2020")))
        self.assertEqual(
            (meta["time_status"], meta["time_source"]), ("complete", "title")
        )

    def test_declared_dates_ignore_the_title(self):
        # One declared date, an unreadable one or a reversed range keeps
        # the metadata's own state.
        for start, end in (
            ("2023", "2024"),
            ("2023", None),
            (None, "2010"),
            ("invalid", None),
            ("2025", "2020"),
        ):
            plain = condition_fields(condition_document(start, end))
            titled = condition_fields(
                condition_document(start, end, title=("2025-05", "2025-05"))
            )
            with self.subTest(start=start, end=end):
                self.assertEqual(titled, plain)
                self.assertEqual(titled["time_source"], "metadata")

    def test_file_years_withhold_even_a_distant_title_mismatch(self):
        title = ("2024", "2024")
        for years, query, expected in (
            ((), "2023", "unknown"),
            ((2023,), "2023", "unknown"),
            ((2022,), "2022", "unknown"),
            ((2023,), "2022", "outside"),
            ((2023,), "2024", "match"),
            ((2024,), "2023", "unknown"),
        ):
            with self.subTest(years=years, query=query):
                self.assertEqual(
                    self.state(query, title=title, file_years=years), expected
                )

    def test_older_captures_have_no_title_and_values_are_checked(self):
        document = condition_document()
        del document["title_coverage"]
        self.assertEqual(condition_fields(document)["time_status"], "absent")
        for value in (
            ("2019", "2020"),
            {"start": "2019"},
            {"start": "2019", "end": None},
            {"start": "2021", "end": "2020"},
            {"start": "2019", "end": "2020", "source": "title"},
            {"start": 2019, "end": 2020},
        ):
            document["title_coverage"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                condition_fields(document)
