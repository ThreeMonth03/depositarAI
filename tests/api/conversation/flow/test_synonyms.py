"""Check when a site may add words to a search."""

import asyncio
from dataclasses import replace
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation.commit import PlannedSearch
from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.admission import FairQueue
from tests.fixtures.site_flow.judge import Refuse
from tests.support.dataset_fixtures import in_memory
from tests.support.site_flow import route, site_engine

from .fixtures import rows


class Synonyms(MessagePiece[PlannedSearch]):
    Input = PlannedSearch
    Output: ClassVar = {"expanded": PlannedSearch}

    async def run(self, turn, value):
        return "expanded", replace(value, added_words="氣象")


@pytest.fixture
def with_synonyms(tmp_path, monkeypatch):
    monkeypatch.delenv("SEARCH_API_SCOPE_USE", raising=False)
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = rows()
    steps = {row["id"]: row for row in plan[1:]}
    steps["apply"]["next"]["committed"] = "synonyms"
    steps["edit"]["next"]["edited"] = "synonyms"
    plan.insert(
        plan.index(steps["search"]),
        {
            "id": "synonyms",
            "class": f"{__name__}.Synonyms",
            "next": {"expanded": "search"},
        },
    )
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    return site_engine(tmp_path, monkeypatch=monkeypatch)


def test_a_local_refusal_skips_synonyms_and_all_backend_calls(
    with_synonyms, monkeypatch
):
    site = with_synonyms
    judge = site.extensions.steps["judge"].piece
    monkeypatch.setattr(judge, "run", Refuse().run)
    result = route(site, "氣候")
    result.check(("plan", "refused"), forbidden=["synonyms", "search"])
    assert result.reply.status == "rejected"
    assert not site.backend.calls
    assert not site.backend.opinion_calls
    site.backend.retrieve.assert_not_called()


def test_a_model_refusal_stops_at_the_judge(with_synonyms):
    site = with_synonyms
    site.backend.scope = {"decision": "unsafe"}
    result = route(site, "氣候")
    result.check(("judge", "refused"), forbidden=["synonyms", "search"])
    assert [op for op, *_ in site.backend.calls] == ["scope"]
    assert [op for op, *_ in site.backend.opinion_calls] == [
        "conversation_second_opinion"
    ]


def test_a_count_skips_synonyms(with_synonyms):
    site = with_synonyms
    site.backend.plan = {"kind": "count"}
    result = route(site, "How many datasets?")
    result.check(
        ("plan", "count"),
        ("count", "list_matches"),
        ("search", "reply"),
        forbidden=["synonyms"],
    )
    assert result.reply.reason == "catalog_count"


def test_a_full_queue_skips_synonyms(with_synonyms):
    site = with_synonyms
    site.slots = FairQueue(waiting=0)
    site.slots.used = site.slots.capacity
    result = route(site, "氣候")
    result.check(
        ("judge", "judged"), ("plain", "reply"), forbidden=["plan", "synonyms"]
    )
    assert result.reply.status == "degraded"


def test_added_words_do_not_change_the_topic_or_plan(with_synonyms):
    engine = with_synonyms
    backend = engine.backend
    backend.english = {"topic_en": ["climate", "weather", "Climate!"]}
    request = TurnRequest(query="氣候")
    result = route(engine, "氣候")
    result.check(("apply", "committed"), ("synonyms", "expanded"))
    reply = result.reply
    assert reply.state.topic == "氣候"
    assert reply.plan.apply(request.state) == reply.state
    assert reply.retrieval_text.query == "氣候"
    assert reply.ranking_query == "氣候 氣象"
    words = reply.model_dump()["search_words"]
    assert words["your_words"] == "氣候"
    assert words["translation"] == "climate"
    assert words["also_looked_for"] == ["氣象", "weather"]
    assert reply.retrieval_text.search_words == "氣象"
    for edit in ({"op": "restore", "state": reply.state}, {"op": "repeat"}):
        backend.calls.clear()
        request_edit = ConditionEditRequest.model_validate(
            {
                "state": {"topic": "水質"}
                if edit["op"] == "restore"
                else reply.state,
                "edit": edit,
                "retrieval_text": reply.retrieval_text,
                "top_k": 20,
            }
        )
        repeated = asyncio.run(engine.turn(request_edit, "test"))
        assert repeated.retrieval_text.query == "氣候"
        assert repeated.ranking_query == "氣候 氣象"
        assert repeated.model_dump()["search_words"] == words
        assert repeated.state == reply.state
        assert [
            p["query"] for op, p, _ in backend.calls if op == "retrieve"
        ] == ["氣候 氣象"]
    assert (
        next(payload for op, payload, _ in backend.calls if op == "retrieve")[
            "query"
        ]
        == "氣候 氣象"
    )


def test_the_step_that_adds_too_many_words_fails():
    plan = executed_plan(SearchState(), SearchState(topic="氣候"), "refine")
    planned = PlannedSearch(plan, SearchState())
    # One space stands between the topic and the words.
    replace(planned, added_words="a" * 509)
    with pytest.raises(ValueError, match="512"):
        replace(planned, added_words="a" * 510)
