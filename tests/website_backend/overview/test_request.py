"""Check the topic, place and filters used to offer a summary."""

import asyncio
from pathlib import Path

from depositarai.api.retrieval.schemas import Conditions
from depositarai.api.shared.config import Settings
from depositarai.website_backend.overview import (
    overview_query,
    overview_request,
)
from depositarai.website_backend.sessions import Session
from depositarai.website_backend.turn import _commit_results
from tests.support.dataset_fixtures import IDS
from tests.website_backend.search_replies import full_search_reply

from .fixtures import ScoredFixture


def test_a_notice_alone_sends_the_words_that_ranked_the_cards():
    result = full_search_reply()
    assert overview_query(result, "CSV") == "climate"


def test_a_summary_groups_publisher_spellings_before_filling_its_limit():
    search = full_search_reply().search
    assert search is not None
    first = search.cards[0]
    names = ["Bay", "Ｂａｙ", "BAY", "Lake", "Hill"]
    search.cards = [
        first.model_copy(
            update={
                "dataset_id": IDS[i],
                "organization_id": None,
                "organization_title": name,
            }
        )
        for i, name in enumerate(names)
    ]
    search.relevant_count = 4
    request = overview_request(search, "water", "water")
    assert request.dataset_ids == [IDS[0], IDS[1], IDS[3]]
    assert request.confirmed_sources == [1, 2, 3]


def test_a_follow_up_sends_the_applied_area_with_the_topic():
    search = full_search_reply().search
    assert search is not None
    search.applied_conditions = Conditions(place="near:65000100")
    request = overview_request(search, "水質", "淡水區附近").model_dump()
    assert request["query"] == "水質"
    assert request["submitted_query"] == "淡水區附近"
    assert overview_request(search, "水質", "水質").submitted_query is None
    assert request["place"] == "near:65000100"


def test_no_overview_of_a_list_missing_a_requested_filter():
    from depositarai.api.conversation.engine import ConversationEngine
    from depositarai.api.conversation.wire.types import TurnRequest

    settings = Settings(
        "b" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
    )
    engine = ConversationEngine(settings, ScoredFixture())
    query = "只限宜蘭縣的氣候資料"
    result = asyncio.run(engine.turn(TurnRequest(query="找氣候資料"), "test"))
    search = result.search
    assert search is not None and search.relevant_count
    search.warnings.append("condition_filter_unavailable")
    result.state = result.state.with_place("county:10002")
    search.parsed_conditions.place = "county:10002"
    session = Session(expires=0)
    _commit_results(session, result, query)
    assert session.overview is None
