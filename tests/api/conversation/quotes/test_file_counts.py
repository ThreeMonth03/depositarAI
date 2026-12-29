"""Check when a question counts files and when it needs passages."""

from collections.abc import Callable

import pytest

from depositarai.api.conversation import cues, file_quotes
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from tests.api.conversation.fixtures.quotes import (
    BATS,
    NOTHING,
    PONDS,
    operations,
    pick,
)


@pytest.mark.parametrize(
    ("question", "rank", "answer"),
    [
        ("How many files does the first one have?", 1, "2 files"),
        ("第一筆有幾個檔案？", 1, "有 2 個檔案。"),
        ("How many CSV files are in number 2?", 2, "1 file. CSV files: none."),
        ("這筆有多少個 PDF？", 1, "有 2 個檔案，其中 1 個是 PDF。"),
        ("How many CSV files does it have?", 1, "2 files. CSV files: 1."),
        ("第二筆有幾個 CSV 檔案？", 2, "有 1 個檔案，沒有 CSV。"),
    ],
)
def test_file_counts_come_from_the_card(
    ask: Callable[..., TurnResponse], question: str, rank: int, answer: str
):
    reply = ask(question, pick("水溫"), record=rank)
    assert reply.reason == "catalog_metadata"
    assert reply.catalog_record_id == (PONDS, BATS)[rank - 1]
    assert answer in reply.message
    assert reply.quotes is None
    assert operations(ask.backend) == ["scope", "conversation_plan"]


def test_file_count_uses_the_card_notice_when_no_files_are_provided(
    ask: Callable[..., TurnResponse],
):
    reply = ask("How many files does it have?", NOTHING, record=3)
    assert "No files provided." in reply.message
    assert operations(ask.backend) == ["scope", "conversation_plan"]


def test_file_count_without_a_card_asks_which_one(
    ask: Callable[..., TurnResponse],
):
    reply = ask("How many files does it have?", pick("水溫"), record=None)
    assert reply.reason == "catalog_reference"
    assert reply.status == "clarification_required"
    assert operations(ask.backend) == ["scope", "conversation_plan"]


@pytest.mark.parametrize(
    ("question", "counted"),
    [
        ("How many files are there in the second dataset?", ""),
        ("How many CSV files in total?", "CSV"),
        ("第二筆資料集總共有多少檔案", ""),
        ("第一筆有幾 個檔案？", ""),
        ("How many?", None),
        ("有幾個？", None),
        ("How many files in the first dataset have a licence?", None),
        ("How many files in the first dataset with temperatures?", None),
        ("How many files are in CSV format?", None),
        ("How many files mention the water temperature?", None),
        ("How many files in this dataset are from 2020?", None),
        ("How many files does it have about ponds?", None),
        ("第一筆有幾個檔案提到水溫？", None),
        ("第一筆有幾個檔案和幾個格式？", None),
        ("這個檔案有幾個欄位？", None),
    ],
)
def test_only_the_number_of_files_is_a_file_count(
    question: str, counted: str | None
):
    assert cues.file_count_format(question) == counted


@pytest.mark.parametrize("unit", ["rows", "columns", "pages", "years"])
def test_counts_inside_a_file_still_go_to_passages(
    ask: Callable[..., TurnResponse], unit: str
):
    question = f"How many {unit} does the first file have?"
    reply = ask(question, pick(status="needs_rows"))
    assert reply.reason == "file_contents_unavailable"
    assert operations(ask.backend)[-2:] == [
        "conversation_catalog_answer",
        file_quotes.OPERATION,
    ]
