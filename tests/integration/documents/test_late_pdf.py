"""Read PDF files that take longer than the reader has."""

import re
import subprocess

from depositarai.operations.documents import extractor
from depositarai.serialization import strict_json
from tests.integration.documents.fixtures import (
    SOURCE,
    TITLE,
    compile_parser,
    packed,
    pdf_fixture,
    text_pdf,
)


def read(directory, raw, milliseconds):
    """Return the report of a parser that has only so much time."""
    source, count = re.subn(
        r"(LAST_TEXT_MS =) [\d_]+;",
        rf"\1 {milliseconds};",
        (SOURCE / "Main.java").read_text(),
    )
    assert count == 1
    (directory / "Main.java").write_text(source)
    (directory / "Service.java").write_bytes(
        (SOURCE / "Service.java").read_bytes()
    )
    file = directory / "resource.pdf"
    file.write_bytes(raw)
    command = compile_parser(directory, directory)
    answer = subprocess.run(
        [*command, "PDF", file, "utf-8", "absent"],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert answer.returncode == 0, answer.stderr.decode()
    return extractor.validate_report(
        strict_json(answer.stdout),
        expected_format="PDF",
        header_policy="absent",
    )


def test_no_text_is_read_after_a_pdf_took_all_the_time_to_load(tmp_path):
    report = read(tmp_path, pdf_fixture("Too late"), 0)
    assert report["status"] == "empty_text"
    assert report["text_truncated"]
    assert "page_count" not in report


def test_a_page_that_never_ends_keeps_its_first_words(tmp_path):
    # Each part of the drawing is a megabyte, and it has no text.
    drawing = b"0 0 m 9 9 l S\n" * (2**20 // 14)
    raw = text_pdf(packed(drawing, 1000, first=TITLE))
    report = read(tmp_path, raw, 8000)
    assert report["status"] == "ok"
    assert report["text"].strip() == "Opening words"
    assert report["text_truncated"]
    assert report["time_cut"]
