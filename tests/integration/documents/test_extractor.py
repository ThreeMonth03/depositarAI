"""Exercise the pinned Java parsers with synthetic files in Docker."""

import csv
import hashlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from search.operations.documents import extractor
from search.operations.shared.paths import repository_root
from search.serialization import strict_json

# CI runs this module with unittest, in a job without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.integration, pytest.mark.dedicated]

ROOT = repository_root()


def _stream(payload):
    return (
        f"<< /Length {len(payload)} >>\nstream\n".encode("ascii")
        + payload
        + b"\nendstream"
    )


def _document(objects):
    document = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, payload in enumerate(objects, 1):
        offsets.append(len(document))
        document.extend(f"{number} 0 obj\n".encode("ascii"))
        document.extend(payload)
        document.extend(b"\nendobj\n")
    xref = len(document)
    document.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    document.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        document.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    document.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(document)


def pdf_fixture(text):
    """Return deterministic bytes whose printable glyph 0x42 maps to NUL.

    Other Unicode characters use distinct printable glyph codes and UTF-16BE
    ToUnicode values. At most 93 distinct non-NUL characters are supported.
    This encodes a syntactic mapping; PDFBox/Fess may still transform output.
    """
    if type(text) is not str or not text:
        raise ValueError("fixture text must be a non-empty exact str")
    characters = tuple(dict.fromkeys(text.replace("\x00", "")))
    available = [code for code in range(0x21, 0x7F) if code != 0x42]
    if len(characters) > len(available):
        raise ValueError("fixture supports 93 distinct non-NUL characters")
    glyphs = dict(zip(characters, available))
    glyphs["\x00"] = 0x42
    mappings = "\n".join(
        f"<{code:02X}> <{character.encode('utf-16-be').hex().upper()}>"
        for character, code in glyphs.items()
    )
    cmap = (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\nbegincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) "
        "/Supplement 0 >> def\n"
        "/CMapName /FixtureUnicode def\n/CMapType 2 def\n"
        "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        f"{len(glyphs)} beginbfchar\n{mappings}\nendbfchar\n"
        "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
    ).encode("ascii")
    encoded = bytes(glyphs[character] for character in text).hex().upper()
    content = f"BT\n/F1 12 Tf\n20 70 Td\n<{encoded}> Tj\nET".encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 100] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding /WinAnsiEncoding /ToUnicode 6 0 R >>",
        _stream(content),
        _stream(cmap),
    )
    return _document(objects)


def csv_fixture(columns, values, encoding="utf-8"):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    writer.writerow(values)
    text = stream.getvalue()
    if encoding == "utf-16":
        return b"\xff\xfe" + text.encode("utf-16-le")
    return text.encode(encoding)


class ExtractorRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # CI passes the ID of the image that the same job scans.
        image_id = os.environ.get("DEPOSITAR_TEST_EXTRACTOR_IMAGE")
        if image_id is None:
            cls.image = extractor.build_image(ROOT)
        else:
            cls.image = {
                "image_id": image_id,
                "source_sha256": extractor.source_identity(ROOT),
                "base_image": extractor.BASE_IMAGE,
            }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extractor-fixture-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.commands = []
        self.native_run = extractor._run

    def record_run(self, argv, **kwargs):
        result = self.native_run(argv, **kwargs)
        self.commands.append((list(argv), dict(kwargs), result))
        return result

    def extract_report(
        self, raw, format, encoding="utf-8", header_policy="first_record"
    ):
        path = self.directory / ("resource." + format.lower())
        path.write_bytes(raw)
        path.chmod(0o600)
        start = len(self.commands)
        with patch.object(extractor, "_run", side_effect=self.record_run):
            report = extractor.extract(
                path, format, encoding, header_policy, image=self.image
            )
        runs = [
            result
            for argv, _, result in self.commands[start:]
            if argv[5:6] == ["run"]
        ]
        self.assertEqual(1, len(runs))
        self.assertEqual(0, runs[0].returncode)
        self.assertEqual(report, strict_json(runs[0].stdout))
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(), report["input_sha256"]
        )
        self.assertEqual(raw, path.read_bytes())
        return report

    def test_pdf_internal_and_repeated_nul_preserve_word_boundaries(self):
        for text, expected in (("A\x00B", "A B"), ("A\x00\x00B", "A  B")):
            with self.subTest(text=text):
                report = self.extract_report(pdf_fixture(text), "PDF")
                self.assertEqual("ok", report["status"])
                self.assertIn(expected, report["text"])
                self.assertNotIn("\x00", report["text"])
                self.assertFalse(report["may_require_ocr"])

    def test_nul_only_pdf_is_empty_with_an_ocr_hint(self):
        report = self.extract_report(pdf_fixture("\x00\x00\x00"), "PDF")
        self.assertEqual("empty_text", report["status"])
        self.assertEqual("", report["text"].strip())
        self.assertEqual([], report["columns"])
        self.assertTrue(report["may_require_ocr"])

    def test_csv_display_labels_and_text_replace_only_nul(self):
        raw = csv_fixture(
            ["sta\x00tion", "value"], ["A\x00\x00B", "7.2"], "utf-16"
        )
        report = self.extract_report(raw, "CSV", "utf-16")
        self.assertEqual("ok", report["status"])
        self.assertEqual(["sta tion", "value"], report["columns"])
        self.assertIn("A  B", report["text"])
        self.assertNotIn("\x00", report["text"])

    def test_non_nul_controls_keep_useful_pdf_and_utf8_csv_text(self):
        report = self.extract_report(pdf_fixture("ALPHA BETA"), "PDF")
        self.assertEqual("ok", report["status"])
        self.assertIn("ALPHA BETA", report["text"])
        raw = csv_fixture(["station", "value"], ["測站😀 e\u0301", "7.2"])
        report = self.extract_report(raw, "CSV")
        self.assertEqual(["station", "value"], report["columns"])
        self.assertIn("測站", report["text"])
        self.assertIn("😀", report["text"])
        self.assertIn("e\u0301", report["text"])

    def test_csv_column_limits_apply_before_display_normalization(self):
        for size, status in ((512, "ok"), (513, "parse_error")):
            with self.subTest(size=size):
                name = (
                    "A" * (size // 2) + "\x00" + "B" * (size - size // 2 - 1)
                )
                raw = csv_fixture([name], ["value"], "utf-16")
                report = self.extract_report(raw, "CSV", "utf-16")
                self.assertEqual(status, report["status"])
                expected = [name.replace("\x00", " ")] if size == 512 else []
                self.assertEqual(expected, report["columns"])

    def test_text_truncation_keeps_surrogates_and_existing_limit(self):
        value = "A" * 65_520 + "\x00" + "😀" * 16 + "B" * 128
        raw = csv_fixture(["column"], [value], "utf-16")
        report = self.extract_report(raw, "CSV", "utf-16")
        self.assertEqual("ok", report["status"])
        self.assertTrue(report["text_truncated"])
        self.assertLessEqual(
            len(report["text"].encode("utf-16-le")) // 2,
            extractor.MAX_TEXT_CHARS,
        )
        self.assertNotIn("\x00", report["text"])

    def test_csv_delimiter_and_quoted_multiline_records(self):
        ambiguous = self.extract_report(
            b"name;score,site\nA;7,East\nB;1,West\n", "CSV"
        )
        self.assertEqual(["name;score", "site"], ambiguous["columns"])
        self.assertEqual(2, ambiguous["rows_observed"])

        raw = b'name;score;site\r\n"A, B";7;"East\nRoom ""2"""\r\n'
        headed = self.extract_report(raw, "CSV")
        self.assertEqual(["name", "score", "site"], headed["columns"])
        self.assertEqual(1, headed["rows_observed"])
        self.assertEqual(
            'name score site\nname: A, B score: 7 site: East\nRoom "2"',
            headed["text"],
        )
        absent = self.extract_report(raw, "CSV", header_policy="absent")
        self.assertEqual([], absent["columns"])
        self.assertEqual(2, absent["rows_observed"])
        self.assertEqual(
            'name score site\nA, B 7 East\nRoom "2"', absent["text"]
        )

    def test_csv_cp950_and_malformed_bytes(self):
        raw = csv_fixture(["測站", "數值"], ["臺灣", "7"], "cp950")
        good = self.extract_report(raw, "CSV", "cp950")
        self.assertEqual(["測站", "數值"], good["columns"])
        self.assertEqual("測站 數值\n測站: 臺灣 數值: 7", good["text"])
        for raw, encoding in ((b"\xc3(", "utf-8"), (b"\xa4", "cp950")):
            with self.subTest(encoding=encoding):
                bad = self.extract_report(
                    b"station,pH\nA," + raw + b"\n", "CSV", encoding
                )
                self.assertEqual("text/csv", bad["detected_mime"])
                self.assertEqual("parse_error", bad["status"])
                self.assertEqual("", bad["text"])

    def test_csv_row_limit_sets_truncation_at_the_boundary(self):
        for count, truncated in ((9999, False), (10000, True), (10001, True)):
            with self.subTest(count=count):
                result = self.extract_report(b"a\n" + b"x\n" * count, "CSV")
                self.assertEqual(min(count, 10000), result["rows_observed"])
                self.assertIs(truncated, result["text_truncated"])
                self.assertFalse(result["rows_complete"])

    def test_csv_text_limit_counts_utf16_and_does_not_split_surrogates(self):
        maximum = extractor.MAX_TEXT_CHARS
        prefix = "column\n"
        at_limit = "A" * (maximum - len(prefix))
        for value, expected, truncated in (
            (at_limit, prefix + at_limit, False),
            (at_limit + "B", prefix + at_limit, True),
            (at_limit[:-1] + "😀", prefix + at_limit[:-1], True),
        ):
            with self.subTest(truncated=truncated, final_character=value[-1]):
                raw = csv_fixture(["column"], [value])
                result = self.extract_report(
                    raw, "CSV", header_policy="absent"
                )
                self.assertEqual(expected, result["text"])
                self.assertIs(truncated, result["text_truncated"])
