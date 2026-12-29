"""Check the words and missing phrases shown with search results."""

import asyncio
from types import SimpleNamespace

import pytest

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.stages import capture_stages
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import (
    ConversationFixture,
    browse_bundle,
    in_memory,
    report,
)


def test_search_words_with_a_preferred_place(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    state = SearchState(topic="水質", place="prefer:10009")
    request = ConditionEditRequest.model_validate(
        {
            "state": state,
            "edit": {"op": "repeat"},
            "retrieval_text": {
                "query": state.topic,
                "query_en": ["water-quality", "WQ", "W.Q."],
            },
        }
    )
    engine = ConversationEngine(SETTINGS, backend)
    with capture_stages(True) as trace:
        reply = asyncio.run(engine.turn(request, "test"))
    assert trace.planning["Commit"]["outcomes"]["place"] == ["rank_only"]
    (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
    assert payload["query"] == "雲林 水質"
    assert payload["alternates"] == [
        "Yunlin water quality",
        "Yunlin WQ",
        "Yunlin W Q",
    ]
    words = reply.model_dump()["search_words"]
    assert words["preferred_place"] == ["雲林", "Yunlin"]
    assert words["your_words"] == "水質"
    assert words["translation"] == "water quality"
    assert words["also_looked_for"] == ["WQ", "W Q"]


def test_a_repeat_keeps_the_sites_extra_words_once(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    request = ConditionEditRequest.model_validate(
        {
            "state": {"topic": "水質"},
            "edit": {"op": "repeat"},
            "retrieval_text": {
                "query": "水質",
                "query_en": ["water quality"],
                "search_words": "鹽度",
            },
        }
    )
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.state.topic == "水質"
    assert reply.ranking_query == "水質 鹽度"
    assert reply.search_words.also_looked_for == ["鹽度"]


def test_a_place_choice_that_changes_the_topic_drops_old_words(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    request = ConditionEditRequest(
        state={
            "topic": "嘉義 水質",
            "place_choices": {
                "嘉義": {
                    "topic": "水質",
                    "areas": ["prefer:10010", "prefer:10020"],
                }
            },
        },
        edit={
            "op": "add",
            "value": {
                "group": "place_choice",
                "name": "嘉義",
                "code": "10010",
            },
        },
        retrieval_text={"query": "嘉義 水質", "search_words": "鹽度"},
    )
    engine = ConversationEngine(SETTINGS, ConversationFixture())
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.state.topic == "水質"
    assert reply.retrieval_text.search_words is None
    assert "鹽度" not in reply.ranking_query


@pytest.mark.parametrize(
    ("topic", "failed"),
    [("NASA", False), ("iNaturalist", False), ("NASA", True)],
)
def test_search_words_distinguish_no_other_form_from_failure(
    monkeypatch, topic, failed, caplog
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    backend.plan = {"kind": "new_search", "topic": topic}
    backend.translation = {"topic_zh": topic}
    if failed:
        backend.fail = "conversation_translate"
    backend.retrieval = report(topic, count=0)
    engine = ConversationEngine(SETTINGS, backend)
    reply = asyncio.run(engine.turn(TurnRequest(query=topic), "test"))
    assert reply.status == "ok"
    assert not reply.search.cards
    words = reply.model_dump()["search_words"]
    assert words["translation"] is None
    assert words["translation_unavailable"] is failed
    assert ("translation_unavailable" in reply.warning_codes) is failed
    assert ("conversation_translation_failed" in caplog.text) is failed
    assert "conversation_translate" in reply.timing_ms


def test_search_words_show_all_of_a_long_topic(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    topic = " ".join(["ox"] * 66)
    backend.plan = {"kind": "new_search", "topic": topic}
    engine = ConversationEngine(SETTINGS, backend)
    reply = asyncio.run(engine.turn(TurnRequest(query=topic), "test"))
    words = reply.model_dump()["search_words"]
    assert words["your_words"] == topic
    assert reply.status == "ok"
    assert not words["translation_unavailable"]


@pytest.mark.parametrize(
    ("phrase", "title", "notes", "withdrawn", "missing"),
    [
        ('"river study"', "Study of river", "", False, True),
        ('"river study"', "river", "study", False, True),
        ('"river study"', "rivers study", "", False, True),
        ('"river study"', "river studies", "", False, True),
        ('"river study"', "River study 2024", "", False, False),
        ('"river study"', "River\nstudy", "", False, False),
        ('"river study"', "", "A RIVER STUDY.", False, False),
        ('"river study"', "river study", "", True, True),
        ("「水質」", "河川水質監測", "", False, False),
        ("「水質」", "水文", "", False, True),
        ("「臺北」", "", "台北", False, False),
        ("「台風」", "颱風", "", False, True),
    ],
)
def test_quoted_phrase_in_the_catalog(
    monkeypatch, phrase, title, notes, withdrawn, missing
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    bundle = browse_bundle()
    doc = bundle.documents[0]
    doc.update(title=title, notes=notes)
    monkeypatch.setattr(
        "depositarai.api.shared.catalog.sealed_bundle", lambda _: bundle
    )
    if withdrawn:
        monkeypatch.setattr(
            "depositarai.api.shared.catalog.withdrawals",
            lambda _: SimpleNamespace(ids={doc["dataset_id"]}),
        )
    backend = ConversationFixture()
    backend.plan = {"kind": "new_search", "topic": phrase[1:-1]}
    engine = ConversationEngine(SETTINGS, backend)
    reply = asyncio.run(engine.turn(TurnRequest(query=phrase), "test"))
    words = reply.model_dump()["search_words"]
    assert words["missing_phrases"] == ([phrase[1:-1]] if missing else [])


def test_only_quoted_search_words_need_a_phrase_notice(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    bundle = browse_bundle()
    bundle.documents[-1].update(title="River study")
    monkeypatch.setattr(
        "depositarai.api.shared.catalog.sealed_bundle", lambda _: bundle
    )
    backend = ConversationFixture()
    backend.plan = {
        "kind": "new_search",
        "topic": "river study and water levels",
    }
    engine = ConversationEngine(SETTINGS, backend)
    query = 'Find "river study" and "water levels", "CSV" only'
    reply = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
    assert reply.status == "ok"
    assert reply.model_dump()["search_words"]["missing_phrases"] == [
        "water levels"
    ]
