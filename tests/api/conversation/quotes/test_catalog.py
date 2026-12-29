"""Check which questions the catalog answers alone or with quotes."""

import asyncio
import dataclasses
from collections.abc import Callable, Sequence
from typing import Any

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.context import TURN_DEADLINE_S
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.shared.backend_contract import BackendTimeout
from tests.api.conversation.fixtures.quotes import (
    BATS,
    NOTHING,
    QUESTION,
    TRAILS,
    WELLS,
    operations,
    pick,
)


@pytest.mark.parametrize(
    ("query", "lead"),
    [
        (QUESTION, "《埤塘調查》的檔案裡有這些相關段落。"),
        (
            "How was the water of the first dataset measured?",
            "《埤塘調查》\nThese passages from its files may answer",
        ),
    ],
)
def test_quotes_stand_below_an_answer_of_the_catalog(
    ask: Callable[..., TurnResponse], query: str, lead: str
):
    catalog = {"status": "answer", "cited": ("name", "description")}
    alone = ask(query, NOTHING, **catalog)
    assert (alone.status, alone.quotes) == ("ok", None)
    (file,) = alone.catalog_sources
    assert f"[1] {file.name}" in alone.message

    reply = ask(query, pick("溫度計"), **catalog)
    # Without quotes, nothing says that the files have none.
    assert reply.message.startswith(f"{alone.message}\n{lead}")
    assert reply.catalog_sources == [file]
    (quote,) = reply.quotes
    assert "手持式溫度計" in quote.text


@pytest.mark.parametrize(
    ("query", "cited"),
    [
        ("第一筆的檔案有多大？", ("size",)),
        ("When was the first dataset’s file changed?", ("name", "modified")),
        ("第一筆的授權是什麼？", ("name",)),
    ],
)
def test_a_field_of_the_catalog_needs_no_file(
    ask: Callable[..., TurnResponse],
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    cited: Sequence[str],
):
    call = ask.backend.call

    async def slow_catalog(operation: str, *arguments: Any):
        if operation == "conversation_catalog_answer":
            await asyncio.sleep(0.3)
        return await call(operation, *arguments)

    # The text is long enough for the reranker. But a search may need it, so
    # it must not start before the catalog has answered.
    monkeypatch.setattr(ask.backend, "call", slow_catalog)
    ask.settings = dataclasses.replace(ask.settings, rerank_enabled=True)
    reply = ask(
        query, pick("井水"), status="answer", cited=cited, datasets=[WELLS]
    )
    assert (reply.status, reply.quotes) == ("ok", None)
    assert not {"rerank", file_quotes.OPERATION} & {*operations(ask.backend)}


@pytest.mark.parametrize(
    ("query", "kind"),
    [
        ("2024 年的檔案裡有寫到水溫嗎？", "refine"),
        ("有資料裡有寫到水溫的嗎？", "new_search"),
    ],
    ids=["period", "other-datasets"],
)
def test_a_question_about_the_files_changes_no_search(
    query,
    kind,
    ask: Callable[..., TurnResponse],
):
    """The planner can take it for a refinement."""
    followup = "再看看檔案裡有沒有寫到水溫"
    reply = ask(followup, pick("水溫"), kind="refine", record=None)
    assert [quote.dataset_title for quote in reply.quotes] == [
        "埤塘調查",
        "蝙蝠調查",
    ]
    assert reply.search is None
    reply = ask(
        f"{followup}，第二筆的", pick("水溫"), kind="refine", record=None
    )
    assert reply.catalog_record_id == BATS

    # A period is a condition, and other datasets need a search.
    reply = ask(query, pick("水溫"), kind=kind, record=None)
    assert file_quotes.OPERATION not in operations(ask.backend)
    if kind == "refine":
        assert "retrieve" in operations(ask.backend)
    else:
        assert reply.reason == "missing_topic"


@pytest.mark.parametrize(
    "query",
    [
        "第一筆的平均水溫是多少？",
        "第一筆哪一站的水溫比較高？",
        "What was the average temperature in the first dataset?",
        "算出第一筆的水溫總和",
        "Which is warmer, 埤塘 or 蝙蝠洞?",
        "請列出這份 CSV 檔案第 20 列到第 35 列",
    ],
)
def test_values_and_comparisons_keep_the_present_answer(
    ask: Callable[..., TurnResponse], query: str
):
    reply = ask(query, pick("水溫"))
    assert reply.message == MESSAGES["file_contents_unavailable"]
    assert reply.quotes is None
    assert file_quotes.OPERATION not in operations(ask.backend)


@pytest.mark.parametrize(
    "query",
    [
        "第一筆的水溫是在水下多少公分量的？",
        "How many centimetres deep was the first dataset measured?",
    ],
)
def test_a_number_that_a_sentence_states_is_quoted(
    ask: Callable[..., TurnResponse], query: str
):
    (quote,) = ask(query, pick("二十公分")).quotes
    assert "水面下二十公分" in quote.text
    # The model tells such a number from one that needs the rows.
    reply = ask(query, pick(status="needs_rows"))
    assert reply.message == MESSAGES["file_contents_unavailable"]
    assert reply.quotes is None


@pytest.mark.parametrize(
    "choice",
    [
        pick(status="needs_rows"),
        pick("nowhere"),
        lambda _: {"status": "found", "passages": [99]},
        lambda _: {"status": "found", "passages": [1], "text": "Hi"},
    ],
)
def test_an_unusable_choice_keeps_the_present_answer(
    ask: Callable[..., TurnResponse],
    choice: Callable[[dict[str, Any]], dict[str, Any]],
):
    reply = ask(QUESTION, choice)
    assert reply.message == MESSAGES["file_contents_unavailable"]
    assert reply.quotes is None


@pytest.mark.parametrize(
    ("query", "evidence", "nothing"),
    [
        (
            QUESTION,
            "目錄資料不足以確認所問細節",
            "\n檔案裡我們讀過的部分也找不到答案。"
            "\n查過的檔案：2 個（共 2 個）。",
        ),
        (
            "Does the first dataset mention otters?",
            "The catalog has limited evidence",
            "\nWe found no answer in the parts of its files that we have read "
            "either.\nFiles we looked in: 2 of 2.",
        ),
    ],
)
@pytest.mark.parametrize("failure", ["timeout", "needs-rows"])
def test_the_page_says_that_the_files_have_no_answer_either(
    failure,
    ask: Callable[..., TurnResponse],
    query: str,
    evidence: str,
    nothing: str,
):
    reply = ask(query, NOTHING, status="insufficient")
    assert (reply.status, reply.quotes) == ("ok", None)
    assert evidence in reply.message
    assert reply.message.endswith(nothing)
    assert reply.catalog_sources

    def broken(_: dict[str, Any]):
        raise BackendTimeout("PRIVATE")

    # Nobody has read the files, so the page can't say it.
    choice = broken if failure == "timeout" else pick(status="needs_rows")
    failed = ask(query, choice, status="insufficient")
    assert failed.message == reply.message.removesuffix(nothing)
    # This dataset has no text of its files.
    reply = ask(query, NOTHING, status="insufficient", datasets=[TRAILS])
    assert nothing not in reply.message


def test_the_catalog_answers_what_it_can(ask: Callable[..., TurnResponse]):
    # Without a file in the question, the site still asks which one.
    reply = ask(
        "Which file of the first dataset has images?",
        pick("水溫"),
        status="ambiguous_file",
    )
    assert reply.status == "clarification_required"
    assert reply.reason == "catalog_reference"
    assert ask.backend.calls[-1][0] == "conversation_catalog_answer"


def test_a_slow_model_leaves_time_for_the_present_answer(
    ask: Callable[..., TurnResponse], monkeypatch: pytest.MonkeyPatch
):
    call = ask.backend.call
    started = asyncio.Event()

    async def slow(operation: str, *arguments: Any):
        if operation == file_quotes.OPERATION:
            started.set()
            await asyncio.sleep(3)
        return await call(operation, *arguments)

    monkeypatch.setattr(ask.backend, "call", slow)
    monkeypatch.setattr(file_quotes, "REPLY_RESERVE_S", TURN_DEADLINE_S - 0.5)
    reply = ask(QUESTION, pick("水溫"))
    assert started.is_set()
    assert reply.message == MESSAGES["file_contents_unavailable"]
