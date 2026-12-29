"""Check the words and evidence read from the publisher's record."""

import json
import unittest

import pytest

from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview import record_text
from depositarai.api.conversation.overview.evidence import dataset_input
from tests.support.dataset_fixtures import IDS
from tests.support.overview_fixtures import (
    conditions,
    document,
    draft,
    shown,
    tables,
)


def test_a_requested_place_is_not_a_word_of_the_publisher():
    record = dataset_input(
        1,
        document(IDS[0], title="水質", notes=""),
        conditions(None, None),
        place="county:65000100",
    )
    assert "淡水" in record_text.absent_words("淡水", record)
    [item] = shown(
        draft(1, "記錄淡水區水質"), datasets=[record], request="淡水區"
    )
    assert "記錄淡水區" not in item["text"]


def test_the_checked_sentence_can_use_the_column_shown_to_the_writer():
    names = [f"欄位{n}" for n in range(16)] + ["鹽度 Kappa"]
    record = tables(names)
    request = "鹽度 Kappa"
    sent = json.loads(overview.model_input(request, [record]))
    assert names[-1] in sent["datasets"][0]["resources"][0]["columns"]
    words = "收錄鹽度 Kappa"
    [item] = shown(draft(1, words), datasets=[record], request=request)
    assert words in item["text"]
    assert item["field"] == "column"


def test_the_writer_does_not_change_the_checks_or_absent_words():
    names = [f"欄位{n}" for n in range(20)] + ["鹽度"]
    record = tables(names)
    before = list(record_text._fields(record))
    absent = record_text.absent_words("鹽度與濁度", record)
    [sent] = json.loads(overview.model_input("鹽度與濁度", [record]))[
        "datasets"
    ]
    assert sent["resources"][0]["columns"] == [*names[:15], "鹽度"]
    assert list(record_text._fields(record)) == before
    assert record["resources"][0].more_columns == names[16:]
    assert sent["not_in_record"] == absent
    assert "鹽度" not in "".join(sent["not_in_record"])
    assert "濁度" in "".join(sent["not_in_record"])


@pytest.mark.parametrize(("size", "question"), [(16, "salt"), (21, "rain")])
def test_the_writer_keeps_the_same_bytes_without_a_selection(size, question):
    record = tables([f"field{i}" for i in range(size - 1)] + ["salt"])
    original = {
        key: value
        for key, value in record.items()
        if key not in {"coverage", "file_years"}
    }
    if absent := record_text.absent_words(question, record):
        original["not_in_record"] = absent
    expected = {"request": question, "datasets": [original]}
    assert overview.model_input(question, [record]) == json.dumps(
        expected, ensure_ascii=False
    )


class RecordTextTests(unittest.TestCase):
    def test_the_other_spelling_of_a_place_is_not_reported_as_absent(self):
        for title in ("臺南河川", "台南河川"):
            for request in ("臺南水質", "台南水質"):
                with self.subTest(title=title, request=request):
                    self.assertEqual(
                        [request[1:]],
                        record_text.absent_words(request, {"title": title}),
                    )
