"""The catalog after a refresh has the text of new files."""

import hashlib

import pytest

from depositarai.catalog.resources import canonical_dataset_url
from depositarai.operations.documents import (
    extractor,
    file_turns,
    pending_extraction,
)

from .stand_in_reader import (
    ROBOTS,
    PendingExtractionFixture,
    file_entry,
    report_of,
)


class GoodNightTests(PendingExtractionFixture):
    def test_csv_layout_survives_the_next_catalog_without_file_values(self):
        table = file_entry(1, format="CSV")
        self.add_files(table)
        names = [f"field{i}" for i in range(40)]
        raw = ",".join(names) + "\n" + ("001," * 39 + "hidden\n") * 2
        self.contents[table["url"]] = raw.encode()
        facts = {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 1,
            "column_count": 40,
            "certain": True,
            "input_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        }
        self.answer = lambda data: report_of(
            data, "hidden", names, csv_read=facts, rows_observed=2
        )
        self.night()
        self.assertFalse(self.tried()[table["id"]]["guessed"])
        self.add_files(file_entry(2))
        self.answer = self.read_file
        self.night(16)
        self.assertEqual(["PDF/utf-8"], self.reads)
        entry = self.saved()[table["id"]]
        self.assertEqual(facts["input_sha256"], entry["content_sha256"])
        context = entry["context"]
        self.assertEqual(names[:29] + names[-3:], context["columns"])
        self.assertEqual(
            [*range(1, 30), 38, 39, 40], context["csv_layout"]["positions"]
        )
        self.assertEqual(40, context["csv_layout"]["column_count"])
        self.assertTrue(context["csv_layout"]["certain"])
        self.assertNotIn("hidden", str(entry))
        self.assertNotIn("input_sha256", str(context))

    def test_a_new_file_is_in_the_catalog_after_the_next_refresh(self):
        pdf, table = file_entry(1), file_entry(2, format="CSV")
        self.add_files(pdf, table)
        self.contents[pdf["url"]] += b"\0"
        self.contents[table["url"]] = "測站,水溫\nA,21\n".encode("cp950")
        self.answer = lambda raw: (
            report_of(raw, "這份檔案談<b>水溫</b>。\x07 Mail: a@example.org")
            if raw.startswith(b"content")
            else report_of(raw, "A 21", ["測站", "水溫"])
        )

        result, errors = self.night()

        self.assertEqual("refreshed", result["status"])
        texts = self.texts()
        self.assertEqual("測站 水溫", texts[table["id"]])
        self.assertIn("這份檔案談水溫。", texts[pdf["id"]])
        for stranger in ("<b>", "\x07", "a@example.org"):
            self.assertNotIn(stranger, texts[pdf["id"]])
        self.assertTrue(
            any("這份檔案談水溫" in text for text in self.embedding_inputs)
        )
        self.assertEqual(
            {
                "read": 2,
                "reread": 0,
                "kept": 0,
                "partial": 0,
                "time_cut": 0,
                "empty": 0,
                "unknown_columns": 0,
                "unreadable": 0,
                "failed": 0,
                "waiting": 0,
                "seconds": 30,
            },
            result["files"],
        )
        self.assertNotIn("next_step", result)
        self.assertEqual("", errors)
        # The file that changed last comes first.
        self.assertEqual(["CSV/cp950", "PDF/utf-8"], self.reads)
        self.assertEqual([1, 0], self.reader_scales)
        self.assertEqual(
            {"read"}, {entry["status"] for entry in self.tried().values()}
        )

        result, _ = self.night(16)
        self.assertEqual("unchanged", result["status"], result)
        self.assertEqual([], self.requests)
        self.assertEqual(texts, self.texts())
        # The catalog of the site has both now.
        for entry in self.tried().values():
            self.assertEqual(
                file_turns.READER_VERSION, entry["reader_version"]
            )
        tried = self.tried()
        self.assertEqual("cp950", tried[table["id"]]["encoding"])
        self.assertTrue(tried[table["id"]]["guessed"])
        self.assertFalse(tried[pdf["id"]]["guessed"])

    def test_the_source_gets_its_pause_and_one_request_at_a_time(self):
        self.add_files(file_entry(1), file_entry(2))
        self.robots = b"User-agent: *\nCrawl-delay: 25\n"
        started = self.tick
        self.night()
        urls, times = zip(*self.requests)
        self.assertEqual(ROBOTS, urls[0])
        self.assertEqual([10, 25, 25], self.pauses(started, times))

    def test_a_utf16_bom_makes_the_encoding_certain(self):
        table = file_entry(1, format="CSV")
        self.add_files(table)
        self.contents[table["url"]] = "site,level\nA,1".encode("utf-16")
        self.answer = lambda raw: report_of(raw, columns=["site", "level"])
        self.night()
        entry = self.tried()[table["id"]]
        self.assertEqual("utf-16", entry["encoding"])
        self.assertFalse(entry["guessed"])

    def pauses(self, started, times):
        return [
            after - before for before, after in zip((started, *times), times)
        ]


@pytest.mark.parametrize(
    ("content", "encoding"),
    [
        ("測站,水溫".encode(), "utf-8"),
        ("測站,水溫".encode("utf-8-sig"), "utf-8"),
        ("測站,水溫".encode("utf-8-sig") + b"\xff", "utf-8"),
        ("測站,水溫".encode("utf-16"), "utf-16"),
        ("測站,水溫".encode("cp950"), "cp950"),
    ],
)
def test_encodings_of_csv_files(content, encoding):
    assert pending_extraction._encoding(content, "CSV") == encoding
    assert pending_extraction._encoding(content, "PDF") == "utf-8"


def entry_of(answer, file_format):
    return pending_extraction._entry(
        answer,
        "a" * 64,
        answer["input_sha256"],
        file_entry(1, format=file_format),
        canonical_dataset_url("water"),
        "b" * 64,
        {},
    )


def test_an_empty_truncated_csv_is_not_a_pdf_timeout():
    answer = report_of(
        b"",
        status="empty_text",
        detected_mime="text/csv",
        rows_observed=0,
        text_truncated=True,
    )
    assert entry_of(answer, "CSV") == ("empty", None)


@pytest.mark.parametrize(
    ("columns", "file_format"), [(["site"], "PDF"), ([], "CSV")]
)
def test_a_report_counts_only_for_its_own_format(columns, file_format):
    with pytest.raises(extractor.ExtractorError):
        entry_of(report_of(b"", "text", columns), file_format)


@pytest.mark.parametrize(
    ("text", "by_reader", "cut"),
    [
        ("text", False, False),
        ("text", True, True),
        # The catalog keeps less of a text than the reader sends.
        ("text " * 10_000, False, True),
    ],
)
def test_a_text_is_marked_as_cut_whoever_cuts_it(text, by_reader, cut):
    answer = report_of(b"", text, text_truncated=by_reader)
    assert entry_of(answer, "PDF")[1]["truncated"] is cut


def test_column_names_lose_contacts_and_keep_to_the_limit():
    # 32 names are not too many, but these are too long together.
    names = ["abc@example.test", *["x" * 128] * 30, "last"]
    entry = entry_of(report_of(b"", "rows", names), "CSV")[1]
    assert "@" not in str(entry)
    columns = entry["context"]["columns"]
    assert len("".join(columns)) <= 2048
    assert entry["index_text"] == " ".join(columns)
    assert entry["truncated"]


def test_a_letter_at_the_end_of_the_excerpt_keeps_its_accent():
    # The sign between the letter and its accent has no width.
    raw = "A" * 319 + "e\u200b\u0301"
    entry = entry_of(report_of(b"", raw), "PDF")[1]
    text = "A" * 319 + "é"
    assert (entry["index_text"], entry["context"]["excerpt"]) == (text, text)
    assert not entry["truncated"]


def test_only_the_beginning_decides_the_encoding():
    limit = 2**24
    head = b"x" * (limit - 1)
    for rest in (b"x\xff", "水".encode() + b"\xff"):
        assert pending_extraction._encoding(head + rest, "CSV") == "utf-8"
    assert pending_extraction._encoding(head + b"\xff", "CSV") == "cp950"
