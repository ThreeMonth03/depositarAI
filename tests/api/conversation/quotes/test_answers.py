"""Check quoted text, the files read and the cases without an answer."""

import asyncio
import unicodedata
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.wire.turn_replies import (
    MAX_CITATIONS,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import ShownRecord
from depositarai.reranker.contract import rank_scores
from tests.api.conversation.fixtures.quotes import (
    BATS,
    NOTHING,
    PONDS,
    PONDS_PDF,
    QUESTION,
    entry,
    pick,
)
from tests.support.dataset_fixtures import in_memory


def test_no_answer_counts_all_files_but_limits_the_links(
    ask: Callable[..., TurnResponse], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    rows = [
        entry("dataset-1", i, f"{i}.csv", "CSV", ["station"])
        for i in range(1, MAX_CITATIONS + 2)
    ]
    texts = [(row["context"], row["index_text"]) for row in rows]
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: {PONDS: texts})
    record = ShownRecord(
        rank=1, dataset_id=PONDS, title="埤塘調查", file_count=len(rows)
    )
    monkeypatch.setattr(
        file_quotes.catalog_records, "shown_records", lambda *_: [record]
    )
    reply = ask(QUESTION, NOTHING)
    assert reply.reason == "file_contents_unavailable"
    assert reply.catalog_record_id == PONDS
    assert f"查過的檔案：{len(rows)} 個" in reply.message
    assert len(reply.catalog_sources) == MAX_CITATIONS
    assert reply.quotes is None


def test_an_answer_quotes_the_file_word_for_word(
    ask: Callable[..., TurnResponse],
):
    reply = ask(QUESTION, pick("溫度計"))
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
    assert reply.message == (
        "《埤塘調查》的檔案中有這些相關段落。網站只讀取每個檔案的開頭。"
    )
    (quote,) = reply.quotes
    assert "水溫以手持式溫度計在水面下二十公分量測。" in quote.text
    assert quote.text in unicodedata.normalize("NFKC", PONDS_PDF)
    assert quote.file.name == "埤塘報告.pdf"
    assert reply.catalog_sources == []
    assert reply.catalog_record_id == PONDS


def test_a_text_without_the_answer_is_not_quoted(
    ask: Callable[..., TurnResponse],
):
    reply = ask(QUESTION, NOTHING)
    assert (reply.status, reply.quotes) == ("rejected", None)
    assert reply.message == (
        "《埤塘調查》的檔案中，已讀取的部分沒有答案。"
        "網站只讀取每個檔案的開頭，也無法查詢或計算數值，請開啟檔案確認。"
        "\n查過的檔案：2 個（共 2 個）。"
    )
    assert [file.format for file in reply.catalog_sources] == ["CSV", "PDF"]
    reply = ask("Does the first dataset mention otters?", NOTHING)
    assert "parts of the files that were read don’t have the" in reply.message
    assert "it can’t look up or calculate values" in reply.message


@pytest.mark.parametrize(
    ("choice", "status"),
    [(pick("水溫"), "ok"), (NOTHING, "rejected")],
    ids=["found", "missing"],
)
def test_an_answer_reads_the_files_once(
    choice,
    status,
    ask: Callable[..., TurnResponse],
    monkeypatch: pytest.MonkeyPatch,
):
    read = file_quotes.file_texts
    # A second read would fail.
    once = iter([read])
    monkeypatch.setattr(
        file_quotes, "file_texts", lambda *args: next(once)(*args)
    )
    assert ask(QUESTION, choice).status == status
    assert next(once, None) is None


def test_a_question_about_no_dataset_reads_all_of_them(
    ask: Callable[..., TurnResponse],
):
    query = "哪些資料集裡有提到水溫？"
    reply = ask(query, pick("水溫"), record=None)
    assert reply.message.startswith("這些資料集的檔案中有")
    assert [quote.dataset_title for quote in reply.quotes] == [
        "埤塘調查",
        "蝙蝠調查",
    ]
    assert reply.catalog_record_id is None

    # 哪幾個 asks which ones, not how many.
    reply = ask("這些裡面哪幾個有量水溫？", pick("水溫"), record=None)
    assert len(reply.quotes) == 2

    reply = ask(query, pick("超音波"), record=None)
    assert reply.message.startswith("《蝙蝠調查》")
    assert reply.catalog_record_id == BATS

    reply = ask(query, NOTHING, record=None)
    assert reply.message.startswith(
        "這些資料集的檔案中，已讀取的部分沒有答案。"
    )
    assert reply.catalog_sources == []
    assert "《埤塘調查》" in reply.message
    assert "查過的檔案：2 個（共 2 個）。" in reply.message
    assert "《蝙蝠調查》" in reply.message
    assert "查過的檔案：1 個（共 1 個）。" in reply.message
    assert "步道調查" not in reply.message


def test_only_distinct_files_sent_to_the_model_count(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
):
    def rank(payload: dict[str, Any]):
        return rank_scores(
            [float("埤塘報告" in text) for text in payload["passages"]]
        )

    monkeypatch.setattr(file_quotes, "MAX_PASSAGES", 2)
    reply, offered = ask_with(
        rank,
        question="Does the first dataset mention otters?",
        choice=NOTHING,
        datasets=[PONDS],
    )
    assert len(offered) == 2
    assert "Files we looked in: 1 of 2." in reply.message
    assert len(reply.catalog_sources) == 1

    monkeypatch.setattr(file_quotes, "MAX_PASSAGES", 1)
    reply = ask(QUESTION, NOTHING, status="partial")
    assert reply.message.endswith("查過的檔案：1 個（共 2 個）。")
    assert "搜尋了" not in ask(QUESTION, pick("溫度計")).message


@pytest.mark.parametrize("choice", [pick("水溫"), NOTHING])
def test_a_withdrawn_dataset_is_not_named(
    ask: Callable[..., TurnResponse],
    monkeypatch: pytest.MonkeyPatch,
    choice: Callable[[dict[str, Any]], dict[str, Any]],
):
    def withdraw_after_the_call(payload: dict[str, Any]):
        monkeypatch.setattr(
            "depositarai.api.conversation.catalog_records.withdrawals",
            lambda _: SimpleNamespace(ids={PONDS}),
        )
        return choice(payload)

    reply = ask(
        "哪些資料集裡有提到水溫？", withdraw_after_the_call, record=None
    )
    assert reply.message.removeprefix("在").startswith("《蝙蝠調查》")
    files = reply.catalog_sources or [quote.file for quote in reply.quotes]
    assert [file.name for file in files] == ["蝙蝠報告.pdf"]
