"""Check how translations are chosen, cached and used in passage ranking."""

import dataclasses
from time import time
from types import SimpleNamespace
from typing import Any

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.shared.admission import Busy, ScoreCacheSessionKey
from depositarai.api.shared.backend_contract import BackendBusy, BackendTimeout
from depositarai.reranker.contract import rank_scores
from tests.api.conversation.fixtures.quotes import (
    FILLER,
    NOTHING,
    PONDS,
    SAMPLING,
    SAMPLING_CHOICE,
    operations,
    pick,
    ranked_for_two_languages,
    shown,
)


def test_the_question_is_translated_once_for_the_session(ask, reports):
    reports(FILLER * 100 + "水溫以溫度計測量。")
    question = "How was water temperature measured?"
    ask.engine = ConversationEngine(ask.settings, ask.backend)
    ask.session = ScoreCacheSessionKey("a", int(time() * 1000) + 60_000)
    ask.backend.translation = {"topic_zh": "水溫"}
    for expected in ([{"topic": question}], []):
        reply = ask(question, pick("溫度計"))
        (quote,) = reply.quotes
        assert quote.text.endswith("水溫以溫度計測量。")
        assert [
            body
            for op, body, _ in ask.backend.calls
            if op == "conversation_translate"
        ] == expected


@pytest.mark.parametrize(
    "text", [FILLER, FILLER * 60, "Survey notes. " * 2000]
)
def test_few_or_same_language_passages_need_no_translation(
    ask, reports, text: str
):
    reports(text)
    ask(SAMPLING, NOTHING)
    assert file_quotes.OPERATION in operations(ask.backend)
    assert "conversation_translate" not in operations(ask.backend)


def test_failed_translation_keeps_the_original_order(ask, reports):
    reports(FILLER * 100 + "水溫以溫度計測量。")
    ask.backend.translation = {"topic_zh": "水溫"}
    ask.backend.fail = "conversation_translate"
    ask(SAMPLING, NOTHING)
    assert "conversation_translate" in operations(ask.backend)
    offered = ask.backend.calls[-1][1]["passages"]
    assert [row["text"] for row in offered] == [
        q.text for q in shown(ask.settings, SAMPLING, PONDS)
    ]


@pytest.fixture
def short_of_time(monkeypatch: pytest.MonkeyPatch):
    """Leave the files of a dataset only ``seconds`` on a clock of our own."""
    clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now)
    for module in ("context", "engine", "file_quotes", "execute.search"):
        monkeypatch.setattr(
            f"depositarai.api.conversation.{module}.time", clock
        )
    monkeypatch.setattr("depositarai.api.retrieval.rerank.time", clock)

    def leave(seconds: int):
        monkeypatch.setattr(file_quotes, "TIMEOUT_S", seconds)
        return clock

    return leave


@pytest.mark.parametrize(
    ("seconds", "ranking_budget", "translates"),
    [(18, 8, 0), (20, 8, 1), (20, 60, 1)],
)
def test_a_late_translation_leaves_time_for_the_choice(
    ask,
    reports,
    short_of_time,
    monkeypatch,
    seconds,
    ranking_budget,
    translates,
):
    device = "cpu" if ranking_budget == 60 else "cuda:0"
    reading = 2 if device == "cpu" else 0
    monkeypatch.setattr(file_quotes, "DEVICE", device)
    monkeypatch.setattr(file_quotes, "REQUEST_DEADLINE_S", ranking_budget)
    monkeypatch.setattr(
        "depositarai.api.retrieval.rerank.REQUEST_DEADLINE_S", ranking_budget
    )
    reports(FILLER * 100 + "水溫以溫度計測量。")
    clock = short_of_time(seconds)
    read = file_quotes._read

    def read_files(*args):
        clock.now += reading
        return read(*args)

    monkeypatch.setattr(file_quotes, "_read", read_files)
    ask.settings = dataclasses.replace(ask.settings, rerank_enabled=True)
    call = ask.backend.call

    async def late(operation: str, payload: dict[str, Any], timeout: float):
        if operation == "rerank":
            ask.backend.calls.append((operation, payload, timeout))
            raise BackendBusy("PRIVATE")
        if operation != "conversation_translate":
            return await call(operation, payload, timeout)
        ask.backend.calls.append((operation, payload, timeout))
        clock.now += timeout
        raise BackendTimeout("PRIVATE")

    monkeypatch.setattr(ask.backend, "call", late)
    ask(SAMPLING, SAMPLING_CHOICE, datasets=[PONDS])
    offered = [p["text"] for p in ask.backend.calls[-1][1]["passages"]]
    assert offered == [q.text for q in shown(ask.settings, SAMPLING, PONDS)]
    limits = {op: limit for op, _, limit in ask.backend.calls}
    assert limits.get("conversation_translate", 0) == 3 * translates
    remaining = seconds - reading - 8 - 3 * translates
    assert limits["rerank"] == min(ranking_budget, remaining)
    assert limits[file_quotes.OPERATION] >= file_quotes.CHOICE_RESERVE_S


def test_a_kept_translation_needs_no_time(ask, reports, short_of_time):
    reports(FILLER * 100 + "水溫以溫度計測量。")
    ask.engine = ConversationEngine(ask.settings, ask.backend)
    ask.session = ScoreCacheSessionKey("a", int(time() * 1000) + 60_000)
    ask.backend.translation = {"topic_zh": "水溫"}
    for seconds, translates in ((20, True), (18, False)):
        short_of_time(seconds)
        reply = ask("How was water temperature measured?", pick("溫度計"))
        called = "conversation_translate" in operations(ask.backend)
        assert called == translates
        (quote,) = reply.quotes
        assert quote.text.endswith("水溫以溫度計測量。")


def test_both_languages_get_half_of_the_places(settings, reports):
    for _ in range(100):
        reports("The survey describes how the fish were counted.")
        reports("本報告說明魚類的計數方法。")
    ranked = ranked_for_two_languages(
        settings, "How were fish counted?", "魚類"
    )
    assert (
        ranked[:4]
        == [
            "The survey describes how the fish were counted.",
            "本報告說明魚類的計數方法。",
        ]
        * 2
    )
    assert sum(text.startswith("本") for text in ranked) == 40


def test_a_translated_title_gives_no_passage_a_place(settings, reports):
    for number in range(100):
        reports(f"Station {number} of the pond was cleaned.")
        reports("感謝當地居民協助。")
    question = "Which pond was cleaned?"
    plain = ranked_for_two_languages(settings, question)
    assert ranked_for_two_languages(settings, question, "埤塘") == plain
    assert not any(text.startswith("感") for text in plain)


def test_a_busy_translation_keeps_the_original_order(
    ask, reports, monkeypatch: pytest.MonkeyPatch, caplog
):
    async def busy(*_):
        raise Busy

    reports(FILLER * 100 + "水溫以溫度計測量。")
    monkeypatch.setattr(file_quotes, "topic_forms", busy)
    ask(SAMPLING, NOTHING)
    offered = ask.backend.calls[-1][1]["passages"]
    assert [row["text"] for row in offered] == [
        q.text for q in shown(ask.settings, SAMPLING, PONDS)
    ]
    assert '"kind":"Busy","stage":"translate"' in caplog.text


def test_both_languages_reach_the_reranker(ask, ask_with, reports):
    reports("Temperature survey. " * 4000)
    reports("水溫以溫度計測量。")
    ask.backend.translation = {"topic_zh": "水溫"}
    question = "How was temperature measured?"
    reply, _ = ask_with(
        lambda p: rank_scores([float("溫度計" in t) for t in p["passages"]]),
        question=question,
        choice=pick("溫度計"),
        datasets=[PONDS],
    )
    ranked = [
        text
        for op, body, _ in ask.backend.calls
        if op == "rerank"
        for text in body["passages"]
    ]
    assert len(ranked) == 80
    assert sum("Temperature" in t for t in ranked) == 79
    assert [q.text for q in reply.quotes] == ["水溫以溫度計測量。"]
