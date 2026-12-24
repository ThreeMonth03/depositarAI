"""Check the reports of the reader, which nobody trusts."""

import copy
import hashlib
import unittest
from unittest.mock import call, patch

from depositarai.operations.documents import extractor


def report(raw=b"station,pH\nA,7.2\n"):
    return {
        "schema_version": 1,
        "status": "ok",
        "detected_mime": "text/csv",
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "columns": ["station", "pH"],
        "text": "station: A pH: 7.2",
        "text_truncated": False,
        "rows_observed": 1,
        "rows_complete": False,
        "may_require_ocr": False,
    }


class ReportContractTests(unittest.TestCase):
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
                value = report()
                value.update(changes)
                self.assertEqual(value, extractor.validate_report(value))
        for changes in (
            {"columns": [""] * 257},
            {"columns": ["x" * 512] * 16 + ["x"]},
        ):
            with self.subTest(changes=repr(changes)[:80]):
                value = report()
                value.update(changes)
                with self.assertRaisesRegex(
                    extractor.ExtractorError,
                    "^document_extractor_report_invalid$",
                ):
                    extractor.validate_report(value)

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
                value = report()
                value[field] = changed
                with self.assertRaisesRegex(
                    extractor.ExtractorError,
                    "^document_extractor_report_invalid$",
                ):
                    extractor.validate_report(value)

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
            value = report()
            value.update(changes)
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
            value = report()
            value[field] = changed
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
            value = report()
            value.update(changes)
            with self.subTest(changes=changes, settings=settings):
                self.assertEqual(
                    value, extractor.validate_report(value, **settings)
                )

    def test_a_report_must_match_the_declared_format_and_header_policy(self):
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

    def test_malformed_values_never_become_usable_profile_records(self):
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
