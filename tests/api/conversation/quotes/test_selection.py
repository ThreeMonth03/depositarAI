"""Check how files and datasets share the places offered to the model."""

import dataclasses
from collections.abc import Callable
from typing import Any

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import ShownRecord
from depositarai.api.shared.config import Settings
from depositarai.reranker.contract import rank_scores
from tests.api.conversation.fixtures.quotes import (
    BATS,
    NOTHING,
    PONDS,
    QUESTION,
    TRAILS,
    WELLS,
    entry,
    fails,
    operations,
    pick,
    shown,
)


def test_three_pdfs_leave_room_for_the_passage_at_rank_82(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
):
    question = "Which files mention water temperature?"
    method = "A thermistor was suspended twenty centimetres below the surface."
    surveys = []
    for pdf in range(1, 4):
        text = " ".join(
            f"Water temperature survey, station {pdf}-{i:02d} and nearby "
            "sites visited by the team. This page lists the dates of visits "
            "and names the staff who attended the survey at this location."
            for i in range(1, 28)
        )
        row = entry("dataset-1", pdf, f"survey{pdf}.pdf", "PDF", text)
        surveys.append((row["context"], text))
    row = entry("dataset-2", 4, "method.pdf", "PDF", method)
    files = {PONDS: surveys, BATS: [(row["context"], method)]}
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)

    def rank(payload: dict[str, Any]):
        return rank_scores(
            [float(method in text) for text in payload["passages"]]
        )

    reply, _ = ask_with(
        rank,
        question=question,
        choice=pick(method),
        datasets=[PONDS, BATS],
        record=None,
    )
    ranked = [
        text
        for op, payload, _ in ask.backend.calls
        if op == "rerank"
        for text in payload["passages"]
    ]
    assert len(ranked) == 80
    assert "station 1-27" in ranked[-2]
    assert ranked[-1].endswith(method)
    assert [(q.dataset_id, q.text) for q in reply.quotes] == [(BATS, method)]


@pytest.mark.parametrize("rerank", [False, True])
def test_only_unranked_passages_reserve_a_place_per_file(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    rerank: bool,
):
    question = "哪些檔案有提到水井？"
    ask.settings = dataclasses.replace(ask.settings, rerank_enabled=rerank)

    def rank(payload: dict[str, Any]):
        return rank_scores(
            [
                2 if "水井報告" in text else float("溫度計" in text)
                for text in payload["passages"]
            ]
        )

    _, offered = ask_with(
        rank,
        question=question,
        choice=NOTHING,
        datasets=[WELLS, PONDS],
        record=None,
    )
    wells = [quote.text for quote in shown(ask.settings, question, WELLS)]
    if rerank:
        assert offered == wells
    else:
        ponds = [q.text for q in shown(ask.settings, question, PONDS)]
        assert ponds[0] == "測站、水深"
        assert offered == wells[:10] + ponds[:2]


def test_a_long_file_leaves_a_place_for_the_other_files(
    settings: Settings, reports
):
    reports("Water temperature. " * 1200)
    texts = ["Water at dawn.", "Samples at dawn."]
    for number, text in enumerate(texts, 2):
        row = entry("dataset-1", number, "samples.pdf", "PDF", text)
        file_quotes.file_texts()[PONDS].append((row["context"], text))
    records = [ShownRecord(rank=1, dataset_id=PONDS, title="調查")]
    found = file_quotes._read(settings, records)
    assert len(found) > file_quotes.MAX_RANKED
    ranked = file_quotes._rank(found, "Water temperature?", set(), ())
    assert len(ranked) == file_quotes.MAX_RANKED
    # The reranker can also find an answer in other words.
    assert [passage.quote.text for passage in ranked[-2:]] == texts
    chosen = file_quotes._select(
        ranked, file_quotes.MAX_PASSAGES, by_words=True
    )
    assert chosen == [*ranked[:11], ranked[-2]]


@pytest.mark.parametrize("rerank", [False, True])
def test_without_a_ranking_files_about_something_else_take_no_place(
    ask: Callable[..., TurnResponse],
    ask_with: Callable[..., tuple[TurnResponse, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    rerank: bool,
):
    ask.settings = dataclasses.replace(ask.settings, rerank_enabled=rerank)
    datasets = [PONDS, BATS, TRAILS, WELLS]
    texts = ["Water depth was measured. " * 200]
    texts += ["Inland survey report."] * 11
    files: dict[str, list[tuple[Any, str]]] = {key: [] for key in datasets}
    for place, text in enumerate(texts):
        number, dataset = divmod(place, 4)
        row = entry(f"dataset-{dataset}", number, "a.pdf", "PDF", text)
        files[datasets[dataset]].append((row["context"], text))
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    _, offered = ask_with(
        fails(ValueError),
        question="Which files mention water depth?",
        choice=NOTHING,
        datasets=datasets,
        record=None,
    )
    assert ("rerank" in operations(ask.backend)) == rerank
    # One place stays for each dataset.
    assert sum("Water depth" in text for text in offered) == 9
    assert len(offered) == file_quotes.MAX_PASSAGES


def test_number_2_keeps_the_single_dataset_order(
    ask: Callable[..., TurnResponse],
):
    question = "How did they take samples in number 2?"
    ask(question, NOTHING, datasets=[PONDS, WELLS])
    offered = ask.backend.calls[-1][1]["passages"]
    assert [row["text"] for row in offered] == [
        q.text for q in shown(ask.settings, question, WELLS)[:12]
    ]


def test_the_best_passages_come_from_the_whole_text(settings: Settings):
    offered = shown(settings, QUESTION, PONDS)
    assert len(offered) <= file_quotes.MAX_PASSAGES
    assert any("溫度計" in quote.text for quote in offered)
    assert all(len(quote.text) <= 240 for quote in offered)
    # Personal numbers stay out, as in the catalog file for downloads.
    assert not any("2345-6789" in quote.text for quote in offered)
    # Without a shared word, each file gives its beginning.
    offered = shown(settings, "Otters?", PONDS, BATS)
    assert {quote.file.name for quote in offered} == {
        "埤塘.csv",
        "埤塘報告.pdf",
        "蝙蝠報告.pdf",
    }
