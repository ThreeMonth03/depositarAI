"""Check how questions and translations select columns in a file."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.shared.config import Settings
from depositarai.reranker.contract import rank_scores
from tests.api.conversation.fixtures.quotes import (
    NOTHING,
    PONDS,
    entry,
    offered_passages,
    pick,
    ranked_for_two_languages,
    shown,
)
from tests.support.dataset_fixtures import in_memory


def first_table(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    *names: str,
):
    """Which of two tables stands first for a question, by its name."""
    tables = {"other": ["站名", "日期"], "asked": list(names)}
    files = [
        entry("dataset-1", number, f"{name}.csv", "CSV", columns)
        for number, (name, columns) in enumerate(tables.items(), 1)
    ]
    texts = [(file["context"], file["index_text"]) for file in files]
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: {PONDS: texts})
    return shown(settings, question, PONDS)[0].file.name


@pytest.mark.parametrize(
    ("question", "names"),
    [
        ("Is there a water temperature?", ["site", "waterTempC"]),
        ("Is there a watertempc?", ["site", "waterTempC"]),
        # The first name stood without a space after our own words. The
        # card leaves out a single letter, so nothing else finds this one.
        ("Is there an x?", ["x", "site"]),
        ("Is there PM 2.5?", ["site", "PM2.5"]),
    ],
)
def test_a_question_finds_a_column_by_its_words(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    names: list[str],
):
    first = first_table(settings, monkeypatch, question, *names)
    assert first == "asked.csv"


def test_a_translated_question_finds_a_column_by_its_words(settings, reports):
    for number in range(100):
        reports(f"Station {number} was cleaned.")
    row = entry("dataset-1", 2, "ponds.csv", "CSV", ["waterTempC"])
    file_quotes.file_texts()[PONDS].append((row["context"], "waterTempC"))
    ranked = ranked_for_two_languages(settings, "水溫", "water temperature")
    # Both languages take turns.
    assert ranked[1] == "waterTempC"


def test_the_reranker_reads_the_asked_columns_first(settings, monkeypatch):
    names = [f"測站{n}" for n in range(30)]
    columns = [*names, "水溫", "日期", "水深"]
    row = entry("dataset-1", 1, "survey.csv", "CSV", columns)
    files = {PONDS: [(row["context"], row["index_text"])]}
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    [passage] = offered_passages(settings, "有水深和水溫嗎？", PONDS)
    assert passage.for_reranker == "、".join(["水溫", "水深", *names, "日期"])
    # The page keeps the order of the file.
    assert passage.quote.text == "、".join(columns)


def test_the_reranker_gets_a_translated_column_first(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.setattr(file_quotes, "MAX_PASSAGES", 1)
    monkeypatch.setattr(file_quotes, "kept_forms", lambda *_: ("water depth",))
    rows = [
        entry("dataset-1", i, f"{i}.csv", "CSV", ["station", "date", "depth"])
        for i in (1, 2)
    ]
    texts = [(row["context"], row["index_text"]) for row in rows]
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: {PONDS: texts})
    given = []

    def rank(payload: dict[str, Any]):
        given.extend(payload["passages"])
        return rank_scores([1.0, 0.0])

    reply, offered = ask_with(
        rank,
        question="第一個資料集有水深嗎？",
        choice=pick("depth"),
        datasets=(PONDS,),
    )
    assert [text.split("\n")[1] for text in given] == [
        "depth、station、date"
    ] * 2
    # The page keeps the order of the file.
    assert offered == ["station、date、depth"]


@pytest.mark.parametrize(
    ("year", "expected"),
    [(None, "2019"), ("2022", "2022")],
    ids=["first-file", "kept-year"],
)
def test_the_kept_year_breaks_a_tie_between_column_passages(
    year,
    expected,
    ask: Callable[..., TurnResponse],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    files = [
        entry(
            "dataset-1", i, f"levels {year}.csv", "CSV", ["station", "depth"]
        )
        for i, year in enumerate((2019, 2022), 1)
    ]
    texts = [(file["context"], file["index_text"]) for file in files]
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: {PONDS: texts})
    monkeypatch.setattr(file_quotes, "MAX_PASSAGES", 1)
    question = "Which columns does the first dataset have?"
    ask.year = year
    reply = ask(question, pick("station"))
    [quote] = reply.quotes
    assert quote.file.name == f"levels {expected}.csv"


@pytest.mark.parametrize(
    ("question", "message"),
    [
        (
            "Which columns does dataset 1 have?",
            "《埤塘調查》\nThese passages from its files may answer your "
            "question. This site reads only the beginning of each file.",
        ),
        (
            "第一筆資料集有哪些欄位？",
            "《埤塘調查》的檔案中有這些相關段落。網站只讀取每個檔案的開頭。",
        ),
    ],
)
def test_column_questions_quote_the_first_dataset(
    ask: Callable[..., TurnResponse], question: str, message: str
):
    reply = ask(question, pick("測站"))
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
    assert reply.catalog_record_id == PONDS
    assert [quote.text for quote in reply.quotes] == ["測站、水深"]
    assert reply.message == message


@pytest.mark.parametrize(
    ("total", "shown"),
    [(32, False), (200, True)],
    ids=["complete", "partial"],
)
@pytest.mark.parametrize(
    "choice", [pick("水溫"), NOTHING], ids=["found", "missing"]
)
def test_an_answer_says_that_it_lacks_column_names(
    total,
    shown,
    choice,
    ask: Callable[..., TurnResponse],
    monkeypatch: pytest.MonkeyPatch,
):
    names = [f"欄位{n}" for n in range(29)] + ["氣溫", "水溫", "水深"]
    item = entry("dataset-1", 1, "埤塘.csv", "CSV", names)
    files = {PONDS: [(item["context"], item["index_text"])]}
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    item["context"]["csv_layout"] = {"column_count": total}
    reply = ask("第一筆有哪些欄位？", choice)
    text = "\n「埤塘.csv」共有 200 欄，網站只取得其中 32 欄的欄名。"
    assert reply.message.endswith(text) == shown
    reply = ask("Does the first dataset record salinity?", choice)
    text = "\n“埤塘.csv” has 200 columns. This site has the names of 32."
    assert reply.message.endswith(text) == shown
