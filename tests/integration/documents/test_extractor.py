"""Exercise the pinned Java parsers with synthetic files in Docker."""

import csv
import hashlib
import http.client
import io
import os
import socket
import subprocess
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import yaml

from depositarai.operations.documents import extractor
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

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


def image():
    # CI passes the ID of the image that the same job scans.
    image_id = os.environ.get("DEPOSITAR_TEST_EXTRACTOR_IMAGE")
    if image_id is None:
        return extractor.build_image(ROOT)
    return {
        "image_id": image_id,
        "source_sha256": extractor.source_identity(ROOT),
        "base_image": extractor.BASE_IMAGE,
    }


class ExtractorRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = image()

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
        self.assertNotIn("page_count", report)
        self.assertNotIn("pages_with_text", report)
        self.assertFalse(report["may_require_ocr"])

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
    packer = zlib.compressobj()
    page = b"0 " * 2**19
    packed = b"".join(packer.compress(page) for _ in range(3000))
    packed += packer.flush()
    header = f"<< /Length {len(packed)} /Filter /FlateDecode >>\nstream\n"
    return _document(
        (
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 9 9] "
            b"/Resources << >> /Contents 4 0 R >>",
            header.encode("ascii") + packed + b"\nendstream",
        )
    )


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
