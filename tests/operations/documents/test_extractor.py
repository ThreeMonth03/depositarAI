"""Check the report contract of the nightly reader."""

import copy
import hashlib
import unittest
from unittest.mock import call, patch

from depositarai.catalog.build import normalize
from depositarai.operations.documents import extractor
from tests.support.extraction import csv_result


def report(raw=b"station,pH\nA,7.2\n"):
    return csv_result(
        input_sha256=hashlib.sha256(raw).hexdigest(),
        columns=["station", "pH"],
        text="station: A pH: 7.2",
    )


class ReportContractTests(unittest.TestCase):
    def assert_report_invalid(self, value):
        with self.assertRaisesRegex(
            extractor.ExtractorError, "^document_extractor_report_invalid$"
        ):
            extractor.validate_report(value)

    def test_password_required_only_describes_a_pdf_parse_error(self):
        value = report()
        value.update(
            status="parse_error",
            detected_mime="application/pdf",
            columns=[],
            text="",
            rows_observed=None,
            password_required=True,
        )
        self.assertEqual(value, extractor.validate_report(value))
        for changes in (
            {"password_required": 1},
            {"detected_mime": "text/csv"},
            {"status": "unsupported_format"},
        ):
            with self.assertRaises(extractor.ExtractorError):
                extractor.validate_report({**value, **changes})
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(value, expected_format="CSV")

    def test_empty_last_header_keeps_its_position(self):
        value = report(b"site,depth,\nA,1,\nB,2,\n")
        value.update(
            columns=["site", "depth", ""],
            rows_observed=2,
            csv_read={
                "encoding": "utf-8",
                "separator": ",",
                "header_line": 1,
                "column_count": 3,
                "certain": False,
                "input_sha256": value["input_sha256"],
            },
        )
        checked = extractor.validate_report(value)
        self.assertEqual(checked["columns"], ["site", "depth", ""])
        self.assertEqual(checked["csv_read"], value["csv_read"])
        content = normalize.resource_profile_content(
            "CSV",
            name="water.csv",
            columns=checked["columns"],
            text=checked["text"],
            counters={},
        )
        self.assertEqual(content["columns"], ["site", "depth"])
        self.assertEqual(content["positions"], [1, 2])
        self.assertEqual(content["index_text"], "site depth")

    def test_csv_read_is_bound_to_the_header_and_input(self):
        value = report()
        facts = {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 2,
            "column_count": 2,
            "certain": False,
            "input_sha256": value["input_sha256"],
        }
        value["csv_read"] = facts
        checked = extractor.validate_report(value)
        self.assertEqual(facts, checked["csv_read"])
        self.assertIsNot(facts, checked["csv_read"])
        for bad in (
            {"input_sha256": "a" * 64},
            {"column_count": 1},
            {"column_count": 3},
            {"header_line": True},
            {"header_line": 0},
            {"encoding": "utf-8;print(1)"},
            {"separator": "|"},
            {"certain": 1},
            {"certain": True},
            {"encoding": "cp950", "certain": True},
            {"sample": "private"},
        ):
            with (
                self.subTest(bad=bad),
                self.assertRaises(extractor.ExtractorError),
            ):
                extractor.validate_report(
                    {**value, "csv_read": {**facts, **bad}}
                )

        value["rows_observed"] = 2
        value["csv_read"] = {**facts, "certain": True}
        extractor.validate_report(value)
        for names in (["site", " "], ["site", "site"]):
            with self.assertRaises(extractor.ExtractorError):
                extractor.validate_report({**value, "columns": names})

    def test_limit_boundaries_remain_usable_without_normalization(self):
        for changes in (
            {"text": "x" * 65536},
            {"columns": ["x" * 512]},
            {"columns": [""] * 256},
            {"columns": ["x" * 512] * 16},
            {"rows_observed": 0},
            {"rows_observed": 10000},
            {"rows_observed": None},
        ):
            with self.subTest(changes=repr(changes)[:80]):
                value = {**report(), **changes}
                self.assertEqual(value, extractor.validate_report(value))
        for changes in (
            {"columns": [""] * 257},
            {"columns": ["x" * 512] * 16 + ["x"]},
        ):
            with self.subTest(changes=repr(changes)[:80]):
                value = {**report(), **changes}
                self.assert_report_invalid(value)

    def test_report_types_reject_subclasses_as_well_as_bool_integers(self):
        class String(str):
            pass

        class Integer(int):
            pass

        class List(list):
            pass

        class Dict(dict):
            pass

        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(Dict(report()))
        for field, changed in (
            ("schema_version", Integer(1)),
            ("status", String("ok")),
            ("detected_mime", String("text/csv")),
            ("input_sha256", String("a" * 64)),
            ("columns", List(["station"])),
            ("columns", [String("station")]),
            ("text", String("station")),
            ("rows_observed", Integer(1)),
            ("rows_observed", True),
        ):
            with self.subTest(field=field, type=type(changed).__name__):
                value = {**report(), field: changed}
                self.assert_report_invalid(value)

    def test_return_copies_containers_and_preserves_input_bytes_and_order(
        self,
    ):
        value = dict(reversed(list(report().items())))
        value.update(text=" \n\u6e2c\u7ad9 ", columns=[" station "])
        before = copy.deepcopy(value)
        result = extractor.validate_report(value)
        self.assertEqual(before, result)
        self.assertEqual(list(value), list(result))
        self.assertIsNot(value, result)
        self.assertIsNot(value["columns"], result["columns"])
        result["text"] = "changed"
        result["columns"].append("changed")
        self.assertEqual(before, value)

    def test_earlier_invalid_fields_prevent_later_string_validation(self):
        for changes, settings, expected in (
            ({"detected_mime": "\ud800"}, {"expected_format": []}, []),
            ({"schema_version": True, "detected_mime": "\ud800"}, {}, []),
            (
                {"input_sha256": "bad", "columns": ["\ud800"]},
                {},
                [call("text/csv", 128)],
            ),
            (
                {"columns": ["\ud800"], "text": "\ud800"},
                {},
                [call("text/csv", 128), call("\ud800", 512)],
            ),
        ):
            value = {**report(), **changes}
            with (
                self.subTest(changes=changes, settings=settings),
                patch.object(
                    extractor, "_string", wraps=extractor._string
                ) as validate_string,
                self.assertRaisesRegex(
                    extractor.ExtractorError,
                    "^document_extractor_report_invalid$",
                ),
            ):
                extractor.validate_report(value, **settings)
            self.assertEqual(expected, validate_string.call_args_list)

    def test_invalid_unicode_has_a_fixed_error_and_suppressed_context(self):
        for field, changed in (
            ("detected_mime", "\ud800"),
            ("columns", ["\ud800"]),
            ("text", "\ud800"),
        ):
            value = {**report(), field: changed}
            with self.subTest(field=field):
                with self.assertRaises(extractor.ExtractorError) as failure:
                    extractor.validate_report(value)
                error = failure.exception
                self.assertEqual(
                    "document_extractor_report_invalid", str(error)
                )
                self.assertIsNone(error.__cause__)
                self.assertIsInstance(error.__context__, UnicodeEncodeError)
                self.assertTrue(error.__suppress_context__)

    def test_empty_and_error_reports_keep_their_existing_format_exemptions(
        self,
    ):
        for changes, settings in (
            ({"detected_mime": "text/plain"}, {"expected_format": "CSV"}),
            (
                {
                    "status": "empty_text",
                    "columns": [],
                    "text": " \n",
                    "text_truncated": True,
                    "rows_observed": None,
                },
                {"expected_format": "CSV", "header_policy": "absent"},
            ),
            (
                {
                    "status": "parse_error",
                    "detected_mime": "",
                    "columns": [],
                    "text": "",
                    "rows_observed": None,
                },
                {"expected_format": "PDF"},
            ),
        ):
            value = {**report(), **changes}
            with self.subTest(changes=changes, settings=settings):
                self.assertEqual(
                    value, extractor.validate_report(value, **settings)
                )

    def test_report_must_match_declared_format_and_header_policy(self):
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(
                {**report(), "columns": [""]}, header_policy="absent"
            )
        value = report()
        self.assertEqual(
            value,
            extractor.validate_report(
                value, expected_format="CSV", header_policy="first_record"
            ),
        )
        for context in (
            {"expected_format": "PDF"},
            {"header_policy": "absent"},
            {"expected_format": []},
            {"header_policy": []},
        ):
            with self.subTest(context=context):
                with self.assertRaises(extractor.ExtractorError):
                    extractor.validate_report(value, **context)
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(
                {**value, "rows_observed": 0}, header_policy="absent"
            )

    def test_success_and_empty_pdf_have_distinct_semantics(self):
        value = report()
        self.assertEqual(value, extractor.validate_report(value))
        value.update(
            status="empty_text",
            detected_mime="application/pdf",
            columns=[],
            text="\n ",
            rows_observed=None,
            may_require_ocr=True,
        )
        self.assertEqual(value, extractor.validate_report(value))

        for bad in (
            {
                "columns": [""],
                "detected_mime": "text/csv",
                "may_require_ocr": False,
            },
            {"page_count": 0, "pages_with_text": 0, "may_require_ocr": False},
            {"text": "Station measurements"},
        ):
            with self.assertRaises(extractor.ExtractorError):
                extractor.validate_report({**value, **bad})
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(value, expected_format="CSV")

    def test_only_a_truncated_pdf_with_text_can_report_a_time_cut(self):
        value = report()
        value.update(
            detected_mime="application/pdf",
            columns=[],
            rows_observed=None,
            text_truncated=True,
            time_cut=True,
        )
        self.assertEqual(value, extractor.validate_report(value))
        for changes in (
            {"time_cut": 1},
            {"text_truncated": False},
            {"detected_mime": "text/csv"},
            {"status": "empty_text", "text": "", "may_require_ocr": True},
        ):
            with self.assertRaises(extractor.ExtractorError):
                extractor.validate_report({**value, **changes})

    def test_a_text_cover_can_still_need_ocr(self):
        value = report()
        value.update(
            detected_mime="application/pdf",
            columns=[],
            text="Cover only",
            rows_observed=None,
            page_count=2,
            pages_with_text=1,
            may_require_ocr=True,
        )
        self.assertEqual(value, extractor.validate_report(value))
        full = {**value, "pages_with_text": 2, "may_require_ocr": False}
        self.assertEqual(full, extractor.validate_report(full))
        for changes in (
            {"rows_observed": 1},
            {"columns": ["site"]},
            {"pages_with_text": 0},
            {"page_count": True},
            {"page_count": -1},
            {"page_count": 2**31},
            {"pages_with_text": 3},
            {"text_truncated": True},
            {"may_require_ocr": False},
            {"pages_with_text": 2},
            {"detected_mime": "text/csv"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(extractor.ExtractorError):
                    extractor.validate_report({**value, **changes})

    def test_malformed_values_are_rejected(self):
        mutations = {
            "schema_version": [True, 2, "1"],
            "status": [[], "success", "unknown"],
            "detected_mime": [True, "text/html", "text/csv\nAuthorization:x"],
            "input_sha256": [None, "A" * 64, "bad"],
            "columns": ["station", [None], ["a\x00b"], ["a" * 513]],
            "text": [True, "a" * 65537, "\ud800", "a\x00b"],
            "text_truncated": [0, "false"],
            "rows_observed": [True, -1, 10001, "1"],
            "rows_complete": [True, 0, None],
            "may_require_ocr": [1, True],
        }
        for field, values in mutations.items():
            for changed in values:
                with self.subTest(field=field, changed=repr(changed)[:50]):
                    value = report()
                    value[field] = changed
                    with self.assertRaises(extractor.ExtractorError):
                        extractor.validate_report(value)
        for field in ("extra", "missing"):
            value = report()
            if field == "extra":
                value["raw_exception"] = "private"
            else:
                del value["status"]
            with self.assertRaises(extractor.ExtractorError):
                extractor.validate_report(value)

    def test_aggregate_columns_and_false_success_are_rejected(self):
        value = report()
        value["columns"] = ["a" * 512] * 17
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(value)
        value = report()
        value.update(text="", columns=[])
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(value)
        value = report()
        value.update(
            status="parse_error", text="", columns=[], rows_observed=None
        )
        self.assertEqual(value, extractor.validate_report(value))
        for bad in (
            {"text_truncated": True},
            {"may_require_ocr": True},
            {"page_count": 0, "pages_with_text": 0},
        ):
            with self.assertRaises(extractor.ExtractorError):
                extractor.validate_report({**value, **bad})
        value["text"] = "untrusted diagnostic"
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(value)

    def test_unsupported_archive_uses_a_parameter_free_mime(self):
        value = report()
        value.update(
            status="unsupported_format",
            detected_mime="application/x-rar-compressed",
            text="",
            columns=[],
            rows_observed=None,
        )
        self.assertEqual(
            value, extractor.validate_report(value, expected_format="CSV")
        )
        value["detected_mime"] += "; version=4"
        with self.assertRaises(extractor.ExtractorError):
            extractor.validate_report(value, expected_format="CSV")
