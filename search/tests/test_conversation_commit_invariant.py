"""Exercise condition writeback and effective retrieval across both locales."""

from unittest.mock import patch

import pytest

from search.api.conversation import engine
from search.api.conversation.commit import PreparedTurn
from search.api.conversation.planner_models import TurnPlan
from tests.support.dataset_fixtures import (
    PLAN,
    ConversationHTTPFixture,
    browse_bundle,
    formats,
    include,
)

pytestmark = pytest.mark.image


@pytest.fixture
def http(request):
    # ConversationHTTPFixture shares its lifecycle with unittest tests.
    from unittest import TestCase

    lifecycle = TestCase()
    fixture = ConversationHTTPFixture(lifecycle)
    request.addfinalizer(lifecycle.doCleanups)
    bundle = browse_bundle()
    for module in (engine, engine.periods, engine.catalog_answers):
        lifecycle.enterContext(
            patch.object(module, "sealed_bundle", return_value=bundle)
        )
    lifecycle.enterContext(
        patch("search.api.retrieval.index.sealed_bundle", return_value=bundle)
    )
    return fixture


@pytest.mark.parametrize(
    "query", ["再聚焦市區基站", "Focus on urban stations"]
)
def test_ungrounded_proposal_keeps_committed_filters(http, query):
    prior = {
        "topic": "air quality",
        "time": {"start": "2018", "end": "2022"},
        "formats": formats(["CSV", "JSON"], mode="all"),
        "extensions": formats(["tsv"], exclude=["gz"]),
    }
    candidate = TurnPlan.model_validate(
        {
            **PLAN,
            "action": "refine",
            "topic": "air quality urban stations",
            "time_op": "set",
            "time": {"start": "2019", "end": None},
            "formats": include("CSV"),
            "extensions": "clear",
        }
    )
    with patch.object(
        engine.ConversationEngine,
        "_prepare_turn",
        return_value=PreparedTurn(candidate),
    ):
        reply = http.turn(query=query, state=prior).json()
    assert reply["status"] == "ok"
    assert "urban stations" in reply["retrieval_text"]["query"]
    assert reply["state"]["time"] == prior["time"]
    applied = reply["search"]["applied_conditions"]
    assert (applied["time"]["start"], applied["time"]["end"]) == (
        "2018-01-01",
        "2022-12-31",
    )
    for field in ("formats", "extensions"):
        assert reply["state"][field] == applied[field] == prior[field]
    notice = reply["notices"][0]
    assert all(word in notice for word in ("2019", "2022", "JSON", "gz"))


@pytest.mark.parametrize(
    ("query", "missed"),
    [
        ("清除涵蓋期間，排除副檔名 .pdf", ".pdf"),
        ("Clear the coverage, and exclude extension .pdf", ".pdf"),
    ],
)
def test_notice_names_only_conflicting_suffix_operation(http, query, missed):
    prior = {
        "topic": "canal flow",
        "time": {"start": "2016", "end": "2020"},
        "extensions": formats(["pdf"]),
    }
    candidate = TurnPlan.model_validate(
        {**PLAN, "action": "refine", "topic": None, "time_op": "clear"}
    )
    with patch.object(
        engine.ConversationEngine,
        "_prepare_turn",
        return_value=PreparedTurn(candidate),
    ):
        reply = http.turn(query=query, state=prior).json()
    assert reply["status"] == "ok"
    assert reply["state"]["time"] is None
    assert reply["state"]["extensions"] == prior["extensions"]
    assert (
        reply["search"]["applied_conditions"]["extensions"]
        == prior["extensions"]
    )
    (notice,) = reply["notices"]
    assert missed in notice and ("排除" in notice or "exclude" in notice)
    assert "涵蓋期間" not in notice


@pytest.mark.parametrize(
    "query",
    [
        "請列出目錄中可下載的資料集，涵蓋2022年，格式為 CSV",
        "What downloadable entries are in the catalogue with coverage in 2022 "
        "and CSV format?",
    ],
)
def test_first_turn_uses_conditions_without_catalogue_scaffolding(http, query):
    http.backend.plan = {**PLAN, "topic": "catalog downloads"}
    reply = http.turn(query=query).json()
    assert reply["status"] == "ok"
    assert reply["state"]["topic"] == ""
    assert reply["search"]["ranking"] == "catalog-selection"
    assert reply["state"]["formats"] == formats(["CSV"])
    assert reply["search"]["applied_conditions"]["formats"] == formats(["CSV"])
    assert reply["state"]["time"] == {"start": "2022", "end": "2022"}


@pytest.mark.parametrize(
    "query",
    [
        "Find kelp beds between 2018 and 2009 in CSV format.",
        "查堤防設施，2018 到 2009，格式為 CSV",
    ],
    ids=("en", "zh-TW"),
)
def test_first_turn_with_reversed_bare_years_keeps_valid_format(http, query):
    http.backend.plan = {
        "error": "planner_reversed_time",
        "time": {"start": "2009", "end": "2018"},
    }
    response = http.turn(query=query)
    assert response.status_code == 200
    reply = response.json()
    assert reply["status"] == "ok"
    assert reply["state"]["time"] == {"start": "2009", "end": "2018"}
    conditions = reply["search"]["applied_conditions"]
    assert conditions["time"]["start"] == "2009-01-01"
    assert conditions["time"]["end"] == "2018-12-31"
    assert conditions["formats"] == formats(["CSV"])
    (notice,) = reply["notice_details"]["notices"]
    assert notice["code"] == "range_corrected"
    assert [call[0] for call in http.backend.calls[:2]] == [
        "scope",
        "conversation_plan",
    ]


@pytest.mark.parametrize(
    "query",
    [
        "查地下水監測，2023年9月至2017年的資料不用納入",
        "Find groundwater monitoring, from September 2023 to 2017 "
        "should not be covered",
    ],
)
def test_postposed_exclusion_is_bound_before_range_correction(http, query):
    http.backend.plan = {**PLAN, "topic": "groundwater monitoring"}
    reply = http.turn(query=query).json()
    assert reply["status"] == "ok"
    assert reply["state"]["time"] is None
    assert "time" not in (reply["search"]["applied_conditions"] or {})
    notice = " ".join(reply["notices"])
    assert "2017" in notice and "2023" in notice and "排除" in notice
    assert "已改為" not in notice


def test_first_turn_recovers_format_in_dataset_description(http):
    http.backend.plan = {
        **PLAN,
        "topic": "rainfall monitoring",
        "formats": "clear",
    }
    reply = http.turn(
        query="List CSV datasets about rainfall monitoring."
    ).json()
    assert reply["state"]["topic"] == "rainfall monitoring"
    assert reply["state"]["formats"] == formats(["CSV"])
    assert reply["search"]["applied_conditions"]["formats"] == formats(["CSV"])


@pytest.mark.parametrize(
    ("query", "focus"),
    [
        ("Within this search, focus on storm drains.", "storm drains"),
        ("改聚焦雨水下水道。", "雨水下水道"),
    ],
)
def test_stated_focus_survives_empty_refinement_proposal(http, query, focus):
    http.backend.plan = {
        **PLAN,
        "topic": None,
        "action": "refine",
        "formats": "keep",
    }
    prior = {"topic": "drainage inventory", "formats": formats(["CSV"])}
    reply = http.turn(query=query, state=prior).json()
    assert reply["status"] == "ok"
    assert focus in reply["state"]["topic"]
    assert focus in reply["retrieval_text"]["query"]
    assert reply["search"]["applied_conditions"]["formats"] == prior["formats"]


def test_followup_exclusion_connector_keeps_the_old_suffixes(http):
    prior = {"topic": "soil moisture", "extensions": formats(exclude=["zip"])}
    reply = http.turn(query="Also exclude .tar.", state=prior).json()
    assert reply["status"] == "ok"
    assert reply["state"]["topic"] == prior["topic"]
    assert reply["state"]["extensions"] == formats(exclude=["zip", "tar"])
    assert (
        reply["search"]["applied_conditions"]["extensions"]
        == (reply["state"]["extensions"])
    )
    assert not reply["notices"]
