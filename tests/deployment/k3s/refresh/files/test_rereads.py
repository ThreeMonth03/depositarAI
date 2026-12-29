"""Which files a better reader reads once more, and what they keep."""

import gzip
import hashlib
import json
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from depositarai.operations.documents import (
    file_turns,
    pending_extraction,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from tests.support.private_files import private_text

from . import stand_in_reader
from .stand_in_reader import (
    ROBOTS,
    TOO_SLOW_FOR_VERSION_4,
    PendingExtractionFixture,
    entries,
    file_entry,
    names,
    report_of,
)


class RereadTests(PendingExtractionFixture):
    document_count, least = 12, pending_extraction.LEAST

    def test_a_successful_retry_starts_the_count_of_lost_catalogs(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        self.answer = Mock(side_effect=TimeoutError)
        self.night(15)
        self.answer = lambda raw: report_of(raw, "Rainfall")
        self.night(16)
        entry = self.tried()[pdf["id"]]
        self.assertEqual(
            ("read", 2, 1),
            (entry["status"], entry["attempts"], entry["tries"]),
        )

    def test_tentative_csv_gets_one_bounded_reread_and_a_better_line(self):
        table = file_entry(1, format="CSV")
        self.add_files(table)
        self.contents[table["url"]] = b"site,level\nsite,level\nA,1\nB,2\n"
        facts = {
            "encoding": "utf-8",
            "separator": ",",
            "column_count": 2,
            "header_line": 1,
            "certain": False,
            "input_sha256": hashlib.sha256(
                self.contents[table["url"]]
            ).hexdigest(),
        }
        self.answer = lambda raw: report_of(
            raw, columns=["site", "level"], csv_read=facts, rows_observed=2
        )
        with patch.object(file_turns, "READER_VERSION", 2):
            self.night()
        self.cfg["files"] = {"reread_per_night": 0}
        self.night(16)
        self.assertEqual([], self.requests)
        self.cfg["files"] = {"reread_per_night": 1}
        facts["header_line"] = 2
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["reread"])
        path = Path(self.state()["active"]["bundle_path"])
        with gzip.open(path / "resource-context.v1.jsonl.gz") as lines:
            layout = next(
                item["context"]["csv_layout"]
                for line in lines
                for item in json.loads(line)["resources"]
                if item["context"]["resource_id"] == table["id"]
            )
        self.assertEqual(2, layout["header_line"])
        self.night(18)
        self.assertEqual([], self.requests)

    def test_new_files_come_first_and_old_files_get_only_one_more_read(self):
        first, second = (file_entry(n, format="CSV") for n in (2, 3))
        self.add_files(first, second)
        self.answer = lambda raw: report_of(raw, columns=["Title"])
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        new = file_entry(1, format="CSV")
        self.rows[-1]["resources"].append(new)
        self.contents[new["url"]] = b"Title\nA\n"
        self.cfg["files"] = {"per_night": 2, "reread_per_night": 1}
        self.answer = lambda raw: report_of(
            raw,
            columns=["site", "temp"]
            if raw == self.contents[second["url"]]
            else ["Title"],
        )
        result, _ = self.night(16)
        self.assertEqual(
            [ROBOTS, new["url"], second["url"]],
            [url for url, _ in self.requests],
        )
        self.assertEqual(1, result["files"]["reread"])
        self.assertEqual("site temp", self.texts()[second["id"]])
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["reread"])
        self.assertEqual(
            [ROBOTS, first["url"]], [url for url, _ in self.requests]
        )
        self.night(18)
        self.assertEqual([], self.requests)

    def test_a_new_image_with_the_same_reader_version_rereads_nothing(self):
        self.add_files(file_entry(1, format="CSV"))
        # A later version of the reader would read this file again.
        self.answer = lambda raw: report_of(raw, columns=["Title"])
        self.night()
        texts = self.texts()
        self.assertEqual(1, len(texts))
        new_image = "example/resource-extractor@sha256:" + "f" * 64
        self.assertNotEqual(new_image, stand_in_reader.IMAGE)
        with patch.object(stand_in_reader, "IMAGE", new_image):
            result, _ = self.night(16)
        self.assertEqual("unchanged", result["status"])
        self.assertEqual([], self.requests)
        self.assertEqual(texts, self.texts())

    def test_a_picture_after_a_cover_keeps_the_text_and_its_page_count(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        self.answer = lambda raw: report_of(
            raw,
            "Cover only",
            page_count=2,
            pages_with_text=1,
            may_require_ocr=True,
        )
        result, _ = self.night()
        self.assertEqual(1, result["files"]["partial"])
        self.assertEqual("Cover only", self.texts()[pdf["id"]])
        self.assertEqual(2, self.tried()[pdf["id"]]["page_count"])
        self.assertTrue(self.tried()[pdf["id"]]["may_require_ocr"])
        self.night(16)
        self.assertEqual([], self.requests)

    def test_only_a_time_cut_marks_a_long_pdf_for_a_later_reader(self):
        first, second = file_entry(1), file_entry(2)
        self.add_files(first, second)

        def answer(raw):
            cut = raw == self.contents[first["url"]]
            fields = {"time_cut": True} if cut else {}
            return report_of(raw, "A" * 200, text_truncated=True, **fields)

        self.answer = answer
        result, _ = self.night()
        self.assertEqual(1, result["files"]["time_cut"])
        tried = self.tried()
        self.assertTrue(tried[first["id"]]["time_cut"])
        self.assertNotIn("time_cut", tried[second["id"]])
        self.night(16)
        self.assertEqual([], self.requests)
        with patch.dict(file_turns.NEWEST, PDF=6):
            self.night(17)
        self.assertEqual([ROBOTS, first["url"]], [u for u, _ in self.requests])

    def test_time_cut_counts_only_the_pdf_text_that_reaches_the_catalog(self):
        self.add_files(file_entry(1))
        self.answer = lambda raw: report_of(raw, "A" * 111)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        old = self.texts()
        self.answer = lambda raw: report_of(
            raw, "B" * 50, text_truncated=True, time_cut=True
        )
        result, _ = self.night(16)
        self.assertEqual(old, self.texts())
        files = result["files"]
        self.assertEqual(1, files["kept"])
        self.assertEqual(0, files["read"])
        self.assertEqual(0, files["time_cut"])

    def test_rereads_keep_shorter_text_and_lost_columns(self):
        pdf, csv = file_entry(1), file_entry(2, format="CSV")
        self.add_files(pdf, csv)
        self.answer = lambda raw: (
            report_of(raw, "0123456789")
            if pdf["id"].encode() in raw
            else report_of(raw, columns=["A B C", "D"])
        )
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        old = self.texts()
        self.answer = lambda raw: (
            report_of(raw, "012345678")
            if pdf["id"].encode() in raw
            else report_of(raw, columns=["A much longer name"])
        )
        result, _ = self.night(16)
        self.assertEqual(old, self.texts())
        self.assertEqual(2, result["files"]["kept"])
        self.night(17)
        self.assertEqual([], self.requests)

    def test_an_empty_file_has_no_text_until_its_contents_return(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        known, contents = self.texts(), self.contents[pdf["url"]]
        self.assertIn(pdf["id"], known)

        broken = MetadataSourceError("cut", code="source_connection_failed")
        for day, content, cause, texts in (
            (16, broken, {"connection": 1}, known),
            (17, b"", {"size": 1}, {}),
            (18, b"", None, {}),
            (24, contents, None, known),
        ):
            with self.subTest(day):
                self.contents[pdf["url"]] = content
                result, _ = self.night(day)
                self.assertEqual(cause, result["files"].get("causes"))
                self.assertEqual(texts, self.texts())

    def test_no_length_and_no_contents_keep_the_text(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        known = self.texts()
        self.assertIn(pdf["id"], known)
        self.contents[pdf["url"]] = MetadataSourceError(
            "", code="source_length_missing"
        )
        result, _ = self.night(16)
        self.assertEqual({"size": 1}, result["files"]["causes"])
        self.assertEqual(known, self.texts())

    def test_replaced_files_lose_the_old_text_even_if_reading_fails(self):
        shorter, empty, protected, broken = files = [
            file_entry(n) for n in range(4)
        ]
        self.add_files(shorter, empty, protected)
        self.add_files(broken)
        self.cfg["files"] = {"reread_per_night": 4}
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        self.assertEqual(4, len(self.texts()))
        for file in files:
            self.contents[file["url"]] += b" corrected"

        def answer(raw):
            if raw == self.contents[shorter["url"]]:
                return report_of(raw, "水溫")
            if raw == self.contents[empty["url"]]:
                return report_of(
                    raw, status="empty_text", may_require_ocr=True
                )
            if raw == self.contents[protected["url"]]:
                return report_of(
                    raw, status="parse_error", password_required=True
                )
            raise TimeoutError

        self.answer = answer
        result, _ = self.night(16)
        self.assertEqual(0, result["files"]["kept"])
        self.assertEqual({shorter["id"]: "水溫"}, self.texts())
        tried = self.tried()
        self.assertEqual("empty", tried[empty["id"]]["status"])
        self.assertEqual("protected", tried[protected["id"]]["reason"])
        self.assertEqual("reader-timeout", tried[broken["id"]]["reason"])
        for file in files[1:]:
            self.assertNotIn("profile_sha256", tried[file["id"]])
        self.night(17)
        self.assertEqual({shorter["id"]: "水溫"}, self.texts())
        self.assertEqual(
            [ROBOTS, broken["url"]], [u for u, _ in self.requests]
        )

    def test_unchanged_reread_leaves_room_for_a_new_file(self):
        self.add_files(file_entry(1))
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        result, _ = self.night(16)
        self.assertEqual("unchanged", result["status"])
        self.assertEqual(1, result["files"]["kept"])
        new = file_entry(2)
        self.rows[-1]["resources"].append(new)
        self.contents[new["url"]] = b"content"
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual(2, len(self.texts()))

    def test_csv_without_known_columns_is_not_empty(self):
        table = file_entry(1, format="CSV")
        self.add_files(table)
        self.answer = lambda raw: report_of(
            raw, "Survey Alice Home", detected_mime="text/csv", rows_observed=3
        )
        result, _ = self.night()
        self.assertEqual(0, result["files"]["empty"])
        self.assertEqual(1, result["files"]["unknown_columns"])
        self.night(16)
        self.assertEqual([], self.requests)

    def test_a_bad_reread_keeps_the_old_text(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        old = self.texts()
        self.answer = lambda raw: report_of(
            raw, status="empty_text", may_require_ocr=True
        )
        result, _ = self.night(16)
        self.assertEqual(1, result["files"]["reread"])
        self.assertEqual(old, self.texts())
        self.night(17)
        self.assertEqual([], self.requests)

    def test_a_failed_reread_keeps_its_tries_with_a_reader_for_csv(self):
        # Version 5 changed nothing for a PDF that version 4 couldn't read.
        pdf = file_entry(1)
        self.add_files(pdf)
        self.answer = lambda raw: report_of(raw, "Cover")
        with patch.object(file_turns, "READER_VERSION", 3):
            self.night(1)

        def answer(raw):
            raise TimeoutError

        self.answer = answer
        with patch.object(file_turns, "READER_VERSION", 4):
            self.night(2)
            self.night(3)
        self.assertEqual(2, self.tried()[pdf["id"]]["tries"])
        self.night(10)
        self.assertEqual(3, self.tried()[pdf["id"]]["tries"])
        self.night(20)
        self.assertEqual([], self.requests)

    def test_scan_from_reader_one_gets_one_more_read(self):
        self.add_files(file_entry(1))
        self.answer = lambda raw: report_of(
            raw, status="empty_text", may_require_ocr=True
        )
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        self.cfg["files"] = {"reread_per_night": 0}
        self.night(16)
        self.assertEqual([], self.requests)
        self.cfg["files"] = {}
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["reread"])
        self.night(18)
        self.assertEqual([], self.requests)

    def test_pdf_parse_error_from_reader_four_gets_one_more_try(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        failed_read = TOO_SLOW_FOR_VERSION_4[pdf["id"]] | {
            "attempts": 1,
            "status": "unreadable",
            "reason": "parse_error",
        }
        private_text(
            self.root / pending_extraction.MEMORY,
            json.dumps({"tried": {pdf["id"]: failed_read}}),
        )
        self.answer = Mock(side_effect=TimeoutError)
        result, _ = self.night()
        self.assertEqual(1, result["files"]["reread"])
        entry = self.tried()[pdf["id"]]
        self.assertEqual((3, 2), (entry["tries"], entry["attempts"]))
        self.night(24)
        self.assertEqual([], self.requests)

    def test_a_file_that_was_too_slow_for_version_4_gets_one_more_try(self):
        first, second = file_entry(1), file_entry(2)
        self.add_files(first)
        self.add_files(second)
        private_text(
            self.root / pending_extraction.MEMORY,
            json.dumps({"tried": TOO_SLOW_FOR_VERSION_4}),
        )

        def stopped(raw):
            raise TimeoutError

        self.answer = stopped
        self.cfg["files"] = {"reread_per_night": 0}
        self.night()
        self.assertEqual([], self.requests)
        self.cfg["files"] = {"reread_per_night": 1}
        asked = []
        for day in range(16, 28):
            self.night(day)
            asked += [(day, url) for url, _ in self.requests[1:]]
        self.assertEqual([(16, second["url"]), (17, first["url"])], asked)
        # A text that an earlier version found doesn't take this try away.
        old = TOO_SLOW_FOR_VERSION_4[first["id"]]
        text = {"context": {"format": "PDF"}, "index_text": "A" * 200}
        today = date(2026, 12, 15)
        self.assertIs(
            True,
            file_turns._is_reread(text, old, "PDF", old["fingerprint"], today),
        )
        for file in (first, second):
            entry = self.tried()[file["id"]]
            self.assertEqual("reader-timeout", entry["reason"])
            self.assertEqual((3, 4), (entry["tries"], entry["attempts"]))


def test_only_suspicious_column_names_need_another_read():
    today = date(2026, 12, 15)
    files = entries(
        [file_entry(n, format="CSV") for n in range(1, 4)],
        [file_entry(5), file_entry(6)],
        [file_entry(4, format="CSV")],
    )
    texts = {
        "dataset-0": [
            {
                "context": {
                    "resource_id": file_entry(n)["id"],
                    "format": "CSV",
                    "columns": columns,
                },
            }
            for n, columns in enumerate(
                (["site", "temp"], ["s i t e", "t e m p"], ["site", "temp"]),
                1,
            )
        ],
        "dataset-1": [
            {
                "context": {
                    "resource_id": file_entry(n)["id"],
                    "format": "PDF",
                },
                "index_text": "A" * 180,
            }
            for n in (5, 6)
        ],
    }
    tried = {}
    for n, signals in ((1, {"guessed": True}), (5, {"page_count": 2})):
        resource = file_entry(n, format="CSV" if n == 1 else "PDF")
        tried[resource["id"]] = {
            "fingerprint": file_turns.fingerprint(resource),
            "reader_version": 1,
            **signals,
        }
    due = file_turns.waiting(files, texts, tried, today)
    assert names(due) == ["File 4", "File 5", "File 2", "File 1"]


@pytest.mark.parametrize(
    ("version", "file_format", "certain", "again"),
    [
        (3, "CSV", True, True),
        (4, "CSV", True, None),
        (4, "CSV", False, True),
        (5, "CSV", False, None),
        (3, "PDF", None, True),
        (4, "PDF", None, None),
    ],
)
def test_reader_five_revisits_uncertain_csv_layouts(
    version, file_format, certain, again
):
    """Version 5 changed only the CSV files that no version was sure of."""
    assert file_turns.READER_VERSION == 5
    file = file_entry(1, format=file_format)
    tried = {
        "fingerprint": file_turns.fingerprint(file),
        "reader_version": version,
        "page_count": 1,
    }
    context = {"resource_id": file["id"], "format": file_format}
    if file_format == "CSV":
        context |= {
            "columns": ["site", "score"],
            "csv_layout": {"certain": certain},
        }
    text = {
        "context": context,
        "index_text": "A" * 60,
        "profile_sha256": "a" * 64,
    }
    texts = {"dataset-0": [text]}
    due = file_turns.waiting(
        entries([file]), texts, {file["id"]: tried}, date(2026, 12, 15)
    )
    assert [priority[0] for priority, _, _ in due] == (
        [again] if again else []
    )


@pytest.mark.parametrize("reason", ["protected", "unsupported_format"])
def test_an_unreadable_pdf_waits_for_a_reader_of_pdfs(reason):
    for file_format, count in (("CSV", 1), ("PDF", 0)):
        file = file_entry(1, format=file_format)
        attempt = {
            "fingerprint": file_turns.fingerprint(file),
            "reader_version": 4,
            "status": "unreadable",
            "reason": reason,
            "tries": file_turns.NO_MORE_TRIES,
        }
        due = file_turns.waiting(
            entries([file]), {}, {file["id"]: attempt}, date(2026, 12, 15)
        )
        assert len(due) == count


def test_unknown_columns_from_reader_two_get_one_retry():
    table = file_entry(1, format="CSV")
    files = entries([table])
    attempt = {
        "fingerprint": file_turns.fingerprint(table),
        "reader_version": 2,
        "status": "unknown_columns",
        "tries": file_turns.NO_MORE_TRIES,
    }
    tried = {table["id"]: attempt}
    today = date(2026, 12, 15)
    due = file_turns.waiting(files, {}, tried, today)
    assert names(due) == ["File 1"]
    assert due[0][0][0] is True
    attempt["reader_version"] = file_turns.READER_VERSION
    assert not file_turns.waiting(files, {}, tried, today)


def test_csv_layout_evidence_precedes_text_length_for_the_same_bytes():
    def reading(names, line, certain):
        return {
            "content_sha256": "a" * 64,
            "index_text": " ".join(names),
            "context": {
                "format": "CSV",
                "columns": names,
                "csv_layout": {
                    "header_line": line,
                    "certain": certain,
                    "separator": ",",
                    "column_count": len(names),
                },
            },
        }

    old = reading(["Annual survey", "Preliminary", "Report"], 1, False)
    fixed = reading(["site", "level"], 2, True)
    keep = pending_extraction._keep_previous
    assert not keep(old, fixed)
    assert keep(fixed, old)
    assert not keep(old, reading(["site", "level"], 2, False))
    assert not keep(fixed, reading(["site", "level"], 2, False))
    assert keep(old, reading(["site", "level"], 1, False))
    assert keep(old, None)
    # The names can be the same in another line, or without any layout.
    assert not keep(reading(["site", "level"], 4, True), fixed)
    unplaced = reading(["site", "level"], 1, False)
    del unplaced["context"]["csv_layout"]
    assert not keep(unplaced, fixed)
    assert keep(fixed, unplaced)
    assert keep(fixed, fixed)
