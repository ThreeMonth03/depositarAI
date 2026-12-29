"""Check PDF and CSV extraction with the pinned parser."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from depositarai.operations.documents import extractor
from depositarai.serialization import strict_json
from tests.support.extractor import FakeDocker

from .fixtures import (
    TITLE,
    _document,
    _stream,
    compile_parser,
    csv_fixture,
    image,
    packed,
    pdf_fixture,
    text_pdf,
)


class ExtractorRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "DEPOSITAR_TEST_EXTRACTOR_IMAGE" in os.environ:
            cls.image = image()
            cls.parser = None
        else:
            cls.image = {
                "image_id": "sha256:" + "0" * 64,
                "source_sha256": "0" * 64,
                "base_image": extractor.BASE_IMAGE,
            }
            temporary = tempfile.TemporaryDirectory(
                prefix="extractor-classes-"
            )
            cls.addClassCleanup(temporary.cleanup)
            cls.parser = compile_parser(Path(temporary.name))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extractor-fixture-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.commands = []
        self.docker = FakeDocker(self.image)

    def record_run(self, argv, **kwargs):
        command = argv
        if self.parser is not None:
            if argv[5] != "run":
                return self.docker(argv, **kwargs)
            mount = argv[argv.index("--mount") + 1]
            snapshot = mount.split("src=", 1)[1].split(",dst=", 1)[0]
            command = [*self.parser, argv[-4], snapshot, *argv[-2:]]
        result = extractor._run(
            command, max_bytes=extractor.MAX_REPORT_BYTES, **kwargs
        )
        self.commands.append((list(argv), dict(kwargs), result))
        return result

    def extract_report(
        self, raw, format, encoding="utf-8", header_policy="first_record"
    ):
        path = self.directory / ("resource." + format.lower())
        path.write_bytes(raw)
        path.chmod(0o600)
        start = len(self.commands)
        try:
            report = extractor.extract(
                path,
                format,
                encoding,
                header_policy,
                image=self.image,
                runner=self.record_run,
            )
        except extractor.ExtractorError as error:
            # The product keeps the parser's own words to itself.
            for _, _, result in self.commands[start:]:
                # 124 is the time limit.
                error.add_note(f"The parser ended with {result.returncode}.")
                error.add_note(result.stderr.decode(errors="replace"))
            raise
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
                self.assertEqual(1, report["page_count"])
                self.assertEqual(1, report["pages_with_text"])

    def test_a_picture_after_a_text_cover_keeps_the_excerpt(self):
        raw = _document(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
                b"/Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
                b"/Resources << /XObject << /Im 7 0 R >> >> "
                b"/Contents 8 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                _stream(b"BT /F1 12 Tf 10 50 Td (Cover only) Tj ET"),
                b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
                b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >>"
                b"\nstream\n\x00\nendstream",
                _stream(b"q 100 0 0 100 0 0 cm /Im Do Q"),
            )
        )
        report = self.extract_report(raw, "PDF")
        self.assertEqual("ok", report["status"])
        self.assertIn("Cover only", report["text"])
        self.assertEqual(2, report["page_count"])
        self.assertEqual(1, report["pages_with_text"])
        self.assertTrue(report["may_require_ocr"])

    def test_whitespace_alone_does_not_count_as_text(self):
        report = self.extract_report(pdf_fixture(" \u00a0\u3000"), "PDF")
        self.assertEqual("empty_text", report["status"])
        self.assertEqual(1, report["page_count"])
        self.assertEqual(0, report["pages_with_text"])
        self.assertTrue(report["may_require_ocr"])

    def test_a_cut_off_pdf_has_no_page_counts(self):
        report = self.extract_report(pdf_fixture("A" * 70000), "PDF")
        self.assertEqual("ok", report["status"])
        self.assertTrue(report["text_truncated"])
        self.assertNotIn("time_cut", report)
        self.assertNotIn("page_count", report)
        self.assertNotIn("pages_with_text", report)
        self.assertFalse(report["may_require_ocr"])

    def test_blank_text_at_the_limit_is_not_a_timeout(self):
        report = self.extract_report(pdf_fixture("\x00" * 70000), "PDF")
        self.assertEqual("empty_text", report["status"])
        self.assertFalse(report["text_truncated"])
        self.assertTrue(report["may_require_ocr"])

    def test_the_beginning_of_a_pdf_with_too_much_text_is_kept(self):
        line = b"1 0 0 1 0 -9 cm BT /F1 9 Tf (%s) Tj ET\n" % (b"word " * 200)
        for copies in ((70, 400_000), (400_000,)):
            with self.subTest(pages=len(copies)):
                first, *others = copies
                raw = text_pdf(
                    packed(line, first, first=TITLE),
                    *(packed(line, count) for count in others),
                )
                report = self.extract_report(raw, "PDF")
                self.assertEqual("ok", report["status"])
                self.assertTrue(report["text"].startswith("Opening words"))
                self.assertEqual(extractor.MAX_TEXT_CHARS, len(report["text"]))
                self.assertTrue(report["text_truncated"])
                self.assertNotIn("page_count", report)

    def test_text_that_is_printed_twice_takes_no_room(self):
        shadow = b"BT /F1 9 Tf 5 50 Td (shadow) Tj ET\n"
        raw = text_pdf(packed(shadow, 30_000, last=TITLE))
        report = self.extract_report(raw, "PDF")
        self.assertIn("shadow", report["text"])
        self.assertIn("Opening words", report["text"])
        self.assertFalse(report["text_truncated"])

    def test_nul_only_pdf_is_empty_with_an_ocr_hint(self):
        report = self.extract_report(pdf_fixture("\x00\x00\x00"), "PDF")
        self.assertEqual("empty_text", report["status"])
        self.assertEqual("", report["text"].strip())
        self.assertEqual([], report["columns"])
        self.assertTrue(report["may_require_ocr"])
        self.assertEqual(1, report["page_count"])
        self.assertEqual(0, report["pages_with_text"])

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
        self.assertFalse(ambiguous["csv_read"]["certain"])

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

    def test_csv_table_starts(self):
        # Raw text, physical header line, separator and expected confidence.
        # An ambiguous first row can be shown, but cannot give a recipe.
        cases = (
            ("站,溫度\n甲,1\n乙,2", 1, ",", True),
            ("\n\n站,溫度\n甲,1\n乙,2", 3, ",", True),
            ("\n站;溫度\n甲;1\n乙;2", 2, ";", True),
            ("站\t溫度\n甲\t1\n乙\t2", 1, "\t", True),
            ("調查\n站,水深\n甲,1\n乙,2", 2, ",", True),
            ("調查\n單位\n站;深度\n甲;1\n乙;2", 3, ";", True),
            ("調查,,\n站,區,深度\n甲,南,1\n乙,北,2", 2, ",", True),
            ("報表,北區\n站;水深\n甲;1\n乙;2", 2, ";", False),
            ("調查,初稿\n站,區,深度\n甲,南,1\n乙,北,2", 2, ",", False),
            ("調查,初稿\n站,,深度\n甲,南,1\n乙,北,2", 2, ",", False),
            ("報表,北區\n站;;水深\n甲;南;1\n乙;北;2", 2, ";", False),
            ("調查\n站,%\n甲,1\n乙,2", 2, ",", False),
            ("調查,初稿\n站,2020,值\n甲,1,2\n乙,2,3", 2, ",", False),
            ("調查,初稿\n站,區,深度\n甲,南,1\n乙,北,2\n註", 2, ",", False),
            ("站,水深\n甲,1\n乙,2\n來源", 1, ",", False),
            ("站;水深\n甲;1\n乙;2\n註;僅供參考;初稿", 1, ";", False),
            ("調查\n站,日期\n甲,112/2/28\n乙,113/2/29", 2, ",", True),
            ('調查\n站,值\n甲,"1,200"\n乙,"2,300"', 2, ",", True),
            ('"調查,甲\n初稿"\n站;值\n甲;1\n乙;2', 3, ";", True),
            ("sep=;\n報表,北\n站;值\n甲;1\n乙;2", 3, ";", True),
            ("站,水深\n地點,公尺\n甲,1\n乙,2", 1, ",", False),
            ("站,雨量\n,毫米\n甲,1\n乙,2", 1, ",", False),
            ("縣市,人口,人口\n縣市,男,女\n甲,1,2\n乙,3,4", 1, ",", False),
            ("調查,初稿\n站,深度\n甲,1\n乙,2", 1, ",", False),
            ("站,區\n甲,南\n乙,北", 1, ",", False),
            ("調查\n站,區\n甲,南\n乙,北", 0, None, False),
            ("甲,1\n乙,2\n丙,3", 1, ",", False),
            ("1,2\n3,4\n5,6", 1, ",", False),
            ("站,值;分數\n甲,1;2\n乙,3;4", 1, ",", False),
            ("站,值\n甲,1\n乙,2\n註;甲;乙\n備;丙;丁", 1, ",", False),
            ("站,值\n甲,1\n乙,2\n丙,3\n\n區,數\n丁,4", 1, ",", False),
            # A wider reading below the names mustn't take their place.
            ("站,鉛,鎘\n甲,ND,ND,\n乙,1,2,\n丙,3,4,", 1, ",", False),
            ("name,score\n1,Amy,-\n2,Bob,3\n3,Cid,4", 1, ",", False),
            ("報表,北區\n站;%;值\n甲;1;2\n乙;2;3", 1, ",", False),
        )
        for raw, line, separator, certain in cases:
            with self.subTest(raw=raw):
                report = self.extract_report(raw.encode(), "CSV")
                self.assertEqual("ok", report["status"])
                if not line:
                    self.assertEqual([], report["columns"])
                    self.assertNotIn("csv_read", report)
                    continue
                expected = raw.splitlines()[line - 1].split(separator)
                self.assertEqual(expected, report["columns"])
                layout = report["csv_read"]
                self.assertEqual(line, layout["header_line"])
                self.assertEqual(separator, layout["separator"])
                self.assertEqual(certain, layout["certain"])

    def test_csv_wide_tables_keep_the_last_names(self):
        for width in (33, 256):
            with self.subTest(width=width):
                names = [f"field{i}" for i in range(width)]
                row = ",".join(["1"] * width)
                raw = ",".join(names) + f"\n{row}\n{row}\n"
                result = self.extract_report(raw.encode(), "CSV")
                self.assertEqual(names, result["columns"])
                self.assertEqual(width, result["csv_read"]["column_count"])

    def test_csv_wider_table_wins_even_after_a_comma_in_the_title(self):
        for raw, separator, line in (
            ("報表,臺北\n區;人口;戶數\n南;2;3\n北;4;5\n", ";", 2),
            ("區\t人口\t戶數,合計\n南\t2\t3,4\n北\t4\t5,6\n", "\t", 1),
            ("表,甲\n單位,人\n區,人口,戶數\n南,2,3\n北,4,5\n", ",", 3),
        ):
            with self.subTest(raw=raw):
                report = self.extract_report(raw.encode(), "CSV")
                self.assertEqual(
                    raw.splitlines()[line - 1].split(separator),
                    report["columns"],
                )
                layout = report["csv_read"]
                self.assertEqual(separator, layout["separator"])
                self.assertEqual(line, layout["header_line"])
                self.assertFalse(layout["certain"])

    def test_csv_read_counts_physical_lines_and_original_columns(self):
        table = (
            'sep=;\r\n"Survey, 2024\r\nDraft"\r\n'
            "site;;code\r\nA;1;001\r\nB;2;002\r\n"
        )
        raw = table.encode("utf-8-sig")
        report = self.extract_report(raw, "CSV")
        self.assertEqual(
            {
                "input_sha256": hashlib.sha256(raw).hexdigest(),
                "encoding": "utf-8-sig",
                "separator": ";",
                "header_line": 4,
                "column_count": 3,
                "certain": False,
            },
            report["csv_read"],
        )
        for encoding in ("utf-8", "utf-16", "utf-16-be", "utf-16-le"):
            with self.subTest(encoding=encoding):
                raw = "site,code\nA,001\nB,002\n".encode(encoding)
                report = self.extract_report(raw, "CSV")
                self.assertEqual(encoding, report["csv_read"]["encoding"])
                self.assertTrue(report["csv_read"]["certain"])

    def test_csv_space_only_names_are_uncertain(self):
        for name in ("\u00a0", "\u2007", "\u202f", "\u0085", "\t\u00a0"):
            with self.subTest(name=name):
                raw = f"site,{name},depth\nA,0,1\nB,1,2\n".encode()
                report = self.extract_report(raw, "CSV")
                self.assertEqual(["site", name, "depth"], report["columns"])
                self.assertFalse(report["csv_read"]["certain"])

    def test_csv_without_utf16_mark_keeps_original_digest(self):
        for encoding in ("utf-16-le", "utf-16-be"):
            for names in ("site,temp", "測站,水溫"):
                with self.subTest(encoding=encoding, names=names):
                    raw = f"{names}\nA,23\nB,24\n".encode(encoding)
                    report = self.extract_report(raw, "CSV")
                    self.assertEqual(names.split(","), report["columns"])
                    self.assertEqual(2, report["rows_observed"])

    def test_csv_titles_are_skipped_only_for_a_confirmed_table(self):
        for titles, separator, encoding in (
            ("River survey\nMarch 2024\nDraft\n", ",", "utf-8"),
            ('"Survey, 2024\nPreliminary"\n', ";", "utf-16"),
            ("水質調查\n", "\t", "cp950"),
        ):
            with self.subTest(titles=titles):
                raw = (
                    titles
                    + f"測站{separator}水溫\nA{separator}1\nB{separator}2\n"
                ).encode(encoding)
                report = self.extract_report(raw, "CSV", encoding)
                self.assertEqual(["測站", "水溫"], report["columns"])
                self.assertEqual(2, report["rows_observed"])
                absent = self.extract_report(raw, "CSV", encoding, "absent")
                self.assertEqual([], absent["columns"])
                self.assertIn(
                    titles.splitlines()[0].strip('"'), absent["text"]
                )

    def test_csv_padded_title_rows(self):
        for titles, sep, line in (
            ("雨量統計表,,\n", ",", 2),
            ('"雨量統計表";;\n初稿;;\n', ";", 3),
            ("雨量統計表,,\n,,\n", ",", 3),
        ):
            with self.subTest(titles=titles):
                raw = titles + sep.join(["日期", "測站", "雨量"]) + "\n"
                raw += sep.join(["1", "甲", "2"]) + "\n"
                raw += sep.join(["2", "乙", "3"]) + "\n"
                report = self.extract_report(raw.encode(), "CSV")
                self.assertEqual(["日期", "測站", "雨量"], report["columns"])
                self.assertEqual(line, report["csv_read"]["header_line"])
                self.assertTrue(report["csv_read"]["certain"])

    def test_csv_recipe_requires_strict_sample(self):
        for raw in (
            "site,score\nA,1\n\nB,2\n",
            '"site" ,score\nA,1\nB,2\n',
            'site,score\n"A"\t,1\nB,2\n',
            "site,score\nA,1\nB,2\n\n",
            "site,score\nA,1\nB,2\n\nC,3\n",
        ):
            with self.subTest(raw=raw):
                report = self.extract_report(raw.encode(), "CSV")
                self.assertEqual(["site", "score"], report["columns"])
                self.assertFalse(report["csv_read"]["certain"])
        valid = 'site,score\r\n"A\n\nB",1\r\n"C""D",2\r\n'
        report = self.extract_report(valid.encode(), "CSV")
        self.assertTrue(report["csv_read"]["certain"])

    def test_csv_late_footer_changes_certainty_only(self):
        for notes, separator, rows, footer in (
            ("Survey\n", ",", 5, "Source"),
            ("Survey\n", ",", 6, "Source,Lab,2025"),
            ("Survey\nDraft\n", ";", 4, "Source"),
            ("Survey\nDraft\n", ";", 5, "A;unknown;extra"),
            ("Survey\nDraft\nApril\n", "\t", 2, "Source"),
            ("Survey\nDraft\nApril\n", ",", 3, "Source,Lab,2025"),
            ("Survey\nDraft\nApril\n", ",", 4, "Source"),
            ('"Survey\nDraft"\n', ",", 5, "Source"),
            ("水質調查\n", ",", 5, "資料來源"),
            ("Survey\n", ",", 5, '"Source, Lab"'),
        ):
            with self.subTest(notes=notes, rows=rows, footer=footer):
                table = notes + f"site{separator}depth\n"
                table += f"A{separator}1\n" * rows
                raw = (table + footer + "\n").encode()
                report = self.extract_report(raw, "CSV")
                self.assertEqual(["site", "depth"], report["columns"])
                self.assertFalse(report["csv_read"]["certain"])

    def test_csv_early_footer_preserves_names_without_a_recipe(self):
        raw = '"測量\n初稿"\n站名,潮位\n甲,2\n乙,3\n資料來源\n'
        report = self.extract_report(raw.encode(), "CSV")
        self.assertEqual(["站名", "潮位"], report["columns"])
        self.assertEqual(3, report["csv_read"]["header_line"])
        self.assertFalse(report["csv_read"]["certain"])

    def test_csv_local_values_support_a_title_skip_without_conversion(self):
        for values in (
            ("112/02/28", "113/02/29"),
            ("民國112年1月5日", "民國113年2月1日"),
            ("-1,234.50", "2,345,678"),
            ("3", "NA", "4"),
        ):
            with self.subTest(values=values):
                data = "".join(f'A,"{x}"\n' for x in values)
                raw = ("調查\n站,值\n" + data).encode()
                report = self.extract_report(raw, "CSV")
                self.assertEqual(["站", "值"], report["columns"])
                self.assertEqual(2, report["csv_read"]["header_line"])
                for value in values:
                    self.assertIn(value, report["text"])

    def test_csv_ambiguous_first_rows_never_give_a_certain_layout(self):
        for raw in (
            "調查,初稿\n站名,水位\n東,2\n西,3\n",
            "站號,氣溫\nstation,temp\nA,22\nB,21\n",
            "大甲,2\n大里,3\n西屯,4\n",
            "甲,112/1/1\n乙,112/1/2\n丙,112/1/3\n",
            "1\n站,值\nA,1\nB,2\n",
        ):
            with self.subTest(raw=raw):
                report = self.extract_report(raw.encode(), "CSV")
                self.assertFalse(report.get("csv_read", {}).get("certain"))
                if raw.startswith("1\n"):
                    self.assertEqual([], report["columns"])

    def test_csv_first_row_can_have_numbers_or_no_data(self):
        for raw, expected in (
            (b"site,2020,2021\nA,1,2\nB,3,4", ["site", "2020", "2021"]),
            (b"No.,name,%", ["No.", "name", "%"]),
            (b"name,0-4,5-9\nA,1,2\nB,3", ["name", "0-4", "5-9"]),
            (b"Survey,\nsite,depth,\nA,1\nB,2,", ["site", "depth", ""]),
            (
                b"Survey\nsite,date\nA,2024-01-01\nB,2024-02-29",
                ["site", "date"],
            ),
            (b'"Temperature\n(C)"\n1\n2\n', ["Temperature\n(C)"]),
            (b'site,"Depth,\nin m"\nA,1\n', ["site", "Depth,\nin m"]),
        ):
            with self.subTest(raw=raw):
                report = self.extract_report(raw, "CSV")
                self.assertEqual("ok", report["status"])
                self.assertEqual(expected, report["columns"])

    def test_csv_unsafe_names_leave_the_records_as_data(self):
        for raw in (
            b"Survey\nsite,date\nA,112/02/29\nB,113/02/29\n",
            b'Survey\nsite,value\nA,"12,34"\nB,"1,23,456"\n',
            b"Survey\nsite,value\nA,NA\nB,1\n",
            b"Survey\nAlice,Home\nCarol,Work\nBob,23",
            b"Survey\nsite,depth\nA,1\nB,2\nC,missing",
            b"Survey\nsite,depth\nA,1\n",
            b"Survey\nsite,depth\nA,1\nB\n",
            b"Survey\nEast,Oak\nWest,Pine\nNorth,Fir\n",
            b"Survey\n1,2\n3,4\n5,6\n",
            b'"Title\nsite,temp\nA,1\nB,2"\n',
        ):
            with self.subTest(raw=raw):
                report = self.extract_report(raw, "CSV")
                self.assertEqual("ok", report["status"])
                self.assertEqual([], report["columns"])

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

    def test_a_csv_line_with_too_many_separators_is_refused(self):
        table = b"station,value\nA,7\n"
        for count, status in ((1_000_000, "ok"), (1_000_001, "parse_error")):
            with self.subTest(count=count):
                report = self.extract_report(table + b"," * count, "CSV")
                self.assertEqual(status, report["status"])

    def test_a_long_quoted_cell_stays_one_cell(self):
        if self.parser:
            # As millions of cells, the long one needs more memory than this.
            self.parser = [
                word.replace("-Xmx1400m", "-Xmx150m") for word in self.parser
            ]
        for separator in (b",", b";"):
            with self.subTest(separator=separator):
                raw = b'id,shape\n1,"%s"\n2,x\n'.replace(b",", separator)
                report = self.extract_report(raw % (b",;" * 3_000_000), "CSV")
                self.assertEqual("ok", report["status"])
                self.assertEqual(["id", "shape"], report["columns"])
                self.assertEqual(2, report["rows_observed"])

    def test_only_bad_bytes_inside_the_table_limit_matter(self):
        table = b"station,note\nA,7\n"
        for encoding, last in (("utf-8", "水"), ("cp950", "一")):
            with self.subTest(encoding=encoding):
                head = table.ljust(2**24 - 1, b"x")
                raw = head + last.encode(encoding) + b"\xff"
                report = self.extract_report(raw, "CSV", encoding)
                self.assertEqual(["station", "note"], report["columns"])
                self.assertTrue(report["text_truncated"])
                bad = self.extract_report(head + b"\xff", "CSV", encoding)
                self.assertEqual("parse_error", bad["status"])

    def test_a_large_table_keeps_every_complete_row(self):
        for separator, end in ((",", "\n"), (",", "\r"), (";", "\r\n")):
            with self.subTest(separator=separator, end=end):
                rows = (
                    ("site", "note"),
                    ("A", '1" pipe'),
                    ("B", '"a ""b"", c; d\n"'),
                    # In the other kind of table, this quote opens a cell.
                    ("C", f'x{";" if separator == "," else ","}"y'),
                    ("D", 'la"st'),
                    # This row is longer than the part that is used.
                    ("E", "x" * 2**24),
                )
                raw = end.join(separator.join(row) for row in rows).encode()
                report = self.extract_report(raw, "CSV")
                self.assertEqual(["site", "note"], report["columns"])
                self.assertEqual(4, report["rows_observed"])
                self.assertIn('site: B note: a "b", c; d', report["text"])
                self.assertTrue(report["text"].endswith('site: D note: la"st'))
                self.assertTrue(report["text_truncated"])

    def test_a_large_table_ends_after_a_complete_row(self):
        table = b"station,note\nA,7\n"
        for size, status in ((2**22, "parse_error"), (2**24, "ok")):
            with self.subTest(size=size):
                # The quotes of the second row never end.
                raw = table + b'B,"' + b"x\n" * (size // 2)
                report = self.extract_report(raw, "CSV")
                self.assertEqual(status, report["status"])
        self.assertEqual("station note\nstation: A note: 7", report["text"])
        self.assertEqual(1, report["rows_observed"])
        self.assertTrue(report["text_truncated"])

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
