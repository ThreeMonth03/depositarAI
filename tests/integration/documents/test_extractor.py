"""Exercise the pinned Java parsers with synthetic files and test the image."""

import csv
import hashlib
import http.client
import io
import os
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import zlib
from pathlib import Path

import yaml

from depositarai.operations import dockerfile
from depositarai.operations.documents import extractor
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json
from tests.operations.documents.test_extractor import FakeDocker

ROOT = repository_root()
SOURCE = ROOT / "deploy/docker/extractor"
JARS = Path("/opt/depositarai-extractor/lib")  # In the CI image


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


def packed(part, copies, first=b"", last=b""):
    """Return a small stream that unpacks to very many copies of a part."""
    packer = zlib.compressobj()
    data = packer.compress(first)
    data += b"".join(packer.compress(part) for _ in range(copies))
    data += packer.compress(last) + packer.flush()
    return (
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data)
        + data
        + b"\nendstream"
    )


def text_pdf(*pages):
    """Return a PDF with these streams as pages and a font for them."""
    kids = b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, page in enumerate(pages):
        objects += (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
            b"/Resources << /Font << /F1 3 0 R >> >> "
            b"/Contents %d 0 R >>" % (5 + 2 * i),
            page,
        )
    return _document(objects)


TITLE = b"BT /F1 9 Tf 5 90 Td (Opening words) Tj ET\n"


def scan_of(size):
    """Return a PDF of exactly this size with a title and one picture."""

    def document(length):
        return _document(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
                b"/Resources << /Font << /F1 4 0 R >> "
                b"/XObject << /Im 5 0 R >> >> /Contents 6 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
                b"/ColorSpace /DeviceGray /BitsPerComponent 8 "
                b"/Filter /DCTDecode /Length %d >>\nstream\n"
                % length
                + bytes(length)
                + b"\nendstream",
                _stream(b"BT /F1 9 Tf (Title) Tj ET q /Im Do Q"),
            )
        )

    length = size - 2000
    return document(length + size - len(document(length)))


def csv_fixture(columns, values, encoding="utf-8"):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    writer.writerow(values)
    text = stream.getvalue()
    if encoding == "utf-16":
        return b"\xff\xfe" + text.encode("utf-16-le")
    return text.encode(encoding)


def identity(image_id):
    return {
        "image_id": image_id,
        "source_sha256": extractor.source_identity(ROOT),
        "base_image": extractor.BASE_IMAGE,
    }


def image():
    # CI passes the ID of the image that the same job scans.
    image_id = os.environ.get("DEPOSITAR_TEST_EXTRACTOR_IMAGE")
    return (
        extractor.build_image(ROOT) if image_id is None else identity(image_id)
    )


def compile_parser(directory, source=SOURCE):
    javac = shutil.which("javac")
    if not javac:
        reason = "The extractor tests need javac from the CI image."
        if os.getenv("CI") or os.getenv("CI_ENV"):
            raise AssertionError(reason)
        raise unittest.SkipTest(reason)

    instructions = list(
        dockerfile.instructions((SOURCE / "Dockerfile").read_text())
    )
    (compile_step,) = (
        row
        for row in instructions
        if row.command == "RUN" and "javac " in row.arguments
    )
    arguments = shlex.split(compile_step.arguments)
    release = arguments[arguments.index("--release") + 1]
    version = subprocess.check_output([javac, "-version"], text=True)
    if version.split()[1].split(".")[0] != release:
        raise AssertionError(f"The extractor needs JDK {release}.")
    classes = directory / "classes"
    classes.mkdir()
    subprocess.run(
        [
            javac,
            *(
                word.replace("/lib-jars/", f"{JARS}/")
                .replace("/classes", str(classes))
                .replace("/source/", f"{source}/")
                for word in arguments[arguments.index("javac") + 1 :]
            ),
        ],
        check=True,
    )
    return parser_command(instructions, javac, classes)


def parser_command(instructions, javac, classes):
    (entrypoint,) = (
        strict_json(row.arguments.encode())
        for row in instructions
        if row.command == "ENTRYPOINT"
    )
    java = str(Path(javac).with_name("java"))
    return [
        word.replace("=/tmp", f"={classes.parent}")
        .replace("/opt/java/openjdk/bin/java", java)
        .replace(f"{JARS.parent}/classes", str(classes))
        .replace(f"{JARS.parent}/log4j2.xml", f"{SOURCE}/log4j2.xml")
        for word in entrypoint
    ]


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


def docker(*arguments):
    return subprocess.run(
        ["docker", *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()


def endless_pdf():
    """Return a small PDF whose only page unpacks to three gigabytes."""
    return text_pdf(packed(b"0 " * 2**19, 3000))


# This parser leaves a process behind. A CSV file ends normally, and a PDF file
# only at the time limit.
LEFT_PROCESS = """package org.depositarai.extractor;
class Main { public static void main(String[] words) throws Exception {
    new ProcessBuilder("sleep", "600").start();
    if (words[0].equals("PDF")) Thread.sleep(600_000); } }
"""
COMPILE_AND_START = (
    'printf %s "$1" > /tmp/Main.java && shift && '
    'javac -d /tmp/classes /tmp/Main.java && exec "$@"'
)


def ask(port, method, path, body=None):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        client.request(method, path, body)
        response = client.getresponse()
        return response.status, response.read()
    except (OSError, http.client.HTTPException):
        return None, b""
    finally:
        client.close()


def start_service(add_cleanup, parser=None):
    """Run the image with the command, user and limits of the chart.

    :param parser: The source of another parser that replaces Main.
    """
    chart = ROOT / "deploy/k3s/chart/workloads.yaml"
    workload = yaml.safe_load(chart.read_text())["resource-extractor"]
    command = workload["command"]
    if parser:
        classes = command.index("-cp") + 1
        command[classes] = "/tmp/classes:" + command[classes]
        shell = ("/bin/bash", "-c", COMPILE_AND_START, "bash")
        command = [*shell, parser, *command]
    program, *arguments = command
    container = docker(
        *("run", "--detach", "--read-only", "--cap-drop=ALL"),
        "--security-opt=no-new-privileges",
        f"--user={workload['uid']}:{workload['uid']}",
        f"--cpus={workload['cpu']}",
        f"--memory={workload['memory'].removesuffix('i').lower()}",
        f"--tmpfs=/tmp:size={workload['tmp'].removesuffix('i').lower()}",
        f"--publish=127.0.0.1::{workload['port']}",
        f"--entrypoint={program}",
        image()["image_id"],
        *arguments,
    )
    add_cleanup(docker, "rm", "--force", container)
    address = docker("port", container, str(workload["port"]))
    port = int(address.rpartition(":")[2])
    deadline = time.monotonic() + 30
    while ask(port, "GET", workload["http"])[0] != 200:
        if time.monotonic() > deadline:
            raise AssertionError(docker("logs", container))
        time.sleep(0.2)
    return container, port


class LeftProcessTests(unittest.TestCase):
    def test_the_container_ends_if_a_file_leaves_a_process_behind(self):
        for path in ("/read/CSV/utf-8/absent", ServiceTests.PDF):
            with self.subTest(path):
                container, port = start_service(self.addCleanup, LEFT_PROCESS)
                self.assertEqual((None, b""), ask(port, "POST", path, b"x"))
                self.assertEqual("1", docker("wait", container))


class ServiceTests(unittest.TestCase):
    PDF = "/read/PDF/utf-8/absent"

    @classmethod
    def setUpClass(cls):
        cls.container, cls.port = start_service(cls.addClassCleanup)

    def ask(self, method, path, body=None):
        return ask(self.port, method, path, body)

    def read(self, raw, path=PDF):
        status, body = self.ask("POST", path, raw)
        self.assertEqual(200, status)
        report = extractor.validate_report(strict_json(body))
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(), report["input_sha256"]
        )
        return report

    def test_files_are_read_with_their_policy(self):
        report = self.read(pdf_fixture("ALPHA BETA"))
        self.assertEqual("ok", report["status"])
        self.assertIn("ALPHA BETA", report["text"])
        raw = csv_fixture(["測站", "數值"], ["臺灣", "7"], "cp950")
        report = self.read(raw, "/read/CSV/cp950/first_record")
        self.assertEqual(["測站", "數值"], report["columns"])
        report = self.read(raw, "/read/CSV/cp950/absent")
        self.assertEqual([], report["columns"])

    def test_a_harmful_file_does_not_stop_the_next_one(self):
        status, body = self.ask("POST", self.PDF, endless_pdf())
        answer = strict_json(body)
        if status == 200:
            report = extractor.validate_report(answer)
            self.assertEqual("parse_error", report["status"])
        else:
            # The parser broke, or it took too long.
            self.assertIn(status, {500, 504})
            self.assertEqual({}, answer)
        self.assertEqual("ok", self.read(pdf_fixture("A"))["status"])
        left = docker("exec", self.container, "ls", "/tmp")
        self.assertNotIn("current-file", left)

    def test_other_requests_are_refused(self):
        for method, path, body, status in (
            ("GET", self.PDF, None, 400),
            ("POST", self.PDF, b"", 400),
            ("POST", "/read/PDF/latin-1/absent", b"x", 400),
            ("POST", "/read/ZIP/utf-8/absent", b"x", 400),
            ("GET", "/etc/passwd", None, 404),
        ):
            with self.subTest(method=method, path=path):
                self.assertEqual(status, self.ask(method, path, body)[0])

    def test_the_largest_files_are_read(self):
        size = extractor.MAX_INPUT_BYTES
        table = b"station,value\n" + b"A,1.50\n" * (size // 7 - 2)
        for raw, path, text in (
            (scan_of(size), self.PDF, "Title"),
            (table.ljust(size, b"7"), "/read/CSV/utf-8/absent", "A 1.50"),
        ):
            with self.subTest(path):
                self.assertEqual(size, len(raw))
                report = self.read(raw, path)
                self.assertEqual("ok", report["status"])
                self.assertIn(text, report["text"])

    def test_too_large_and_unfinished_files_are_refused(self):
        for length, body, status in (
            (extractor.MAX_INPUT_BYTES + 1, b"", 413),
            (2, b"x", 400),
        ):
            with self.subTest(length=length):
                client = http.client.HTTPConnection(
                    "127.0.0.1", self.port, timeout=60
                )
                self.addCleanup(client.close)
                client.putrequest("POST", self.PDF)
                client.putheader("Content-Length", str(length))
                client.endheaders(body)
                client.sock.shutdown(socket.SHUT_WR)
                self.assertEqual(status, client.getresponse().status)
