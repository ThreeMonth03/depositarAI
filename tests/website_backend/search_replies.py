"""A search reply with every field, and the request that asks for it again."""

from types import SimpleNamespace

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.retrieval.results import _card
from tests.support import dataset_fixtures
from tests.support.web_support import SEARCH_PLAN, plain_search


def full_search_reply():
    card = _card(dataset_fixtures.result(1, 1.0), 1)
    identifier = "11111111-1111-4111-8111-111111111111"
    context = {
        **dataset_fixtures.csv_context(
            card["url"], identifier, "water.csv", ["station", "date"]
        ),
        "csv_layout": {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 1,
            "column_count": 2,
            "positions": [1, 2],
            "certain": True,
        },
        "matching_columns": [0],
        "one_row": "One row per station.",
    }
    card["resource_context"] = [context]
    card.update(
        condition_status="match",
        condition_parts={"formats": "match", "time": "match"},
        file_access="available",
        time_relation="covers",
        place_relation="town",
        format_match={"name": "water", "reason": "read", "format": "CSV"},
        coverage_counties=["10002"],
        coverage_source="files",
        notes=[{"condition": "file_access", "value": "available"}],
        language=["eng"],
        inferred_language="eng",
        snippet_truncated=True,
        citation={"author": "Example", "version": "2", "doi": "10.1234/test"},
        matched_resources=[
            {
                "name": context["name"],
                "url": context["url"],
                "format": "CSV",
            }
        ],
        presentation={
            "file_descriptions": [
                {"name": "water.csv", "text": "Water levels"},
                {"name": "depth.csv", "text": "Depth readings"},
            ],
            "file_names": ["water.csv"],
            "filename_years": [2020],
            "missing_links": ["missing.csv"],
            "duplicate_key": "a" * 64,
            "process_step": "Measured daily",
        },
    )
    group = {
        "formats": {"include": ["CSV"]},
        "time": {"start": "2022", "end": "2022"},
    }
    return TurnResponse.model_validate(
        {
            "status": "ok",
            "message": "Example",
            "state": {"topic": "氣候", **group},
            "revision": "b" * 40,
            "plan": SEARCH_PLAN,
            "comparison_visible_count": 1,
            "retrieval_text": {"query": "氣候", "search_words": "rain"},
            "ranking_query": "climate",
            "log_without_question": True,
            "notices": ["Example notice"],
            "followup_notice": "Example follow-up",
            "search": {
                **plain_search().model_dump(),
                "cards": [card],
                "parsed_conditions": group,
                "applied_conditions": group,
                "filter_scope": "index_prefilter",
                "facets": {"language": [{"value": "eng", "count": 1}]},
                "filter_suggestions": [
                    {"group": "formats_include", "count": 6}
                ],
                "more_relevant": True,
                "candidate_count": 1,
            },
        }
    )


def recovery_request():
    """Ask what became of a turn, as the page does after a lost reply."""
    return SimpleNamespace(
        headers={
            "authorization": "Bearer " + "a" * 43,
            "X-Search-Turn": "0:" + "b" * 32,
        },
        scope={"state": {"owner": None}},
    )
