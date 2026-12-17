"""Exercise condition writeback and effective retrieval across both locales."""

from unittest.mock import patch

import pytest

from search.api.conversation import engine
from search.api.conversation.commit import PreparedTurn
from search.api.conversation.contract import TurnPlan
from search.tests.fixtures import (
    PLAN,
    ConversationHTTPFixture,
    browse_bundle,
    formats,
    include,
)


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
        "Find pollen records 2018 to 2009 in CSV format.",
        "查花粉監測，2018 到 2009，格式為 CSV",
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
    assert reply["state"]["time"] is None
    conditions = reply["search"]["applied_conditions"]
    assert conditions["time"] is None
    assert conditions["formats"] == formats(["CSV"])
    (notice,) = reply["notice_details"]["notices"]
    assert notice["code"] == "conditions_omitted"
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


def operation(target, verb, quote, operand, occurrence=1):
    return dict(
        target=target,
        verb=verb,
        quote=quote,
        operand=operand,
        occurrence=occurrence,
    )


def typed_turn(http, query, operations, prior=None):
    http.backend.plan = {
        "action": "refine" if prior else "new_search",
        "operations": operations,
    }
    response = http.turn(query=query, **({"state": prior} if prior else {}))
    assert response.status_code == 200, response.text
    return response.json()


def test_typed_edits_keep_untouched_lists_and_bound(http):
    prior = {
        "topic": "tunnel inspection",
        "time": {"start": "1997-06", "end": "2011"},
        "formats": formats(["CSV", "XML"], mode="all", exclude=["ZIP"]),
        "extensions": formats(["dat"], exclude=["bz2", "tmp"]),
    }
    date = "Set coverage end to 2012-10"
    suffix = "withdraw suffix exclusion .tmp"
    reply = typed_turn(
        http,
        f"{date}; {suffix}",
        [
            operation("time_end", "set", date, "2012-10"),
            operation("extensions_exclude", "withdraw", suffix, ".tmp"),
        ],
        prior,
    )
    assert reply["status"] == "ok"
    assert reply["state"]["topic"] == prior["topic"]
    applied = reply["search"]["applied_conditions"]
    assert applied["time"]["start"] == "1997-06-01"
    assert applied["time"]["end"] == "2012-10-31"
    assert reply["state"]["formats"] == applied["formats"] == prior["formats"]
    assert applied["extensions"] == formats(["dat"], exclude=["bz2"])
    assert not reply["notices"]


@pytest.mark.parametrize(
    "mutation", ["wrong-side", "quote", "dropped", "mode"]
)
def test_typed_invalid_siblings_are_visible_and_unapplied(http, mutation):
    prior = {
        "topic": "tunnel inspection",
        "formats": formats(["CSV", "XML"], mode="all", exclude=["ZIP"]),
        "extensions": formats(["dat"], exclude=["bz2", "tmp"]),
    }
    date = "Set coverage end to 2012-10"
    suffix = "withdraw suffix exclusion .tmp"
    omitted = ".tmp"
    changed = operation("extensions_exclude", "withdraw", suffix, ".tmp")
    if mutation == "wrong-side":
        changed.update(target="extensions_include", verb="remove")
    elif mutation == "quote":
        changed.update(occurrence=2)
    elif mutation == "mode":
        suffix = "Set suffix mode to any"
        changed = operation("extensions_mode", "set_mode", suffix, "all")
        omitted = "any"
    operations = [operation("time_end", "set", date, "2012-10")]
    if mutation != "dropped":
        operations.append(changed)
    reply = typed_turn(http, f"{date}; {suffix}", operations, prior)
    assert reply["status"] == "ok"
    assert reply["state"]["time"] == {"start": None, "end": "2012-10"}
    assert reply["state"]["formats"] == prior["formats"]
    assert reply["state"]["extensions"] == prior["extensions"]
    assert omitted in reply["notices"][0]


def test_typed_fallback_cannot_replace_the_checked_browse(http):
    date = "coverage 1992–1994"
    declared = "require shapefile format"
    reply = typed_turn(
        http,
        f"{date}; {declared}",
        [
            operation("time", "set", date, "1992–1994"),
            operation("formats_include", "replace", declared, "shapefile"),
        ],
    )
    assert reply["status"] == "ok"
    assert reply["state"]["topic"] == ""
    assert reply["search"]["ranking"] == "catalog-selection"
    assert reply["state"]["formats"] == formats(["SHP"])
    assert reply["search"]["applied_conditions"]["formats"] == formats(["SHP"])
    assert not reply["notices"]


def test_typed_targeted_bounds_validate_the_final_pair(http):
    prior = {
        "topic": "tunnel inspection",
        "time": {"start": "1991", "end": "1995"},
    }
    first, last = "Start coverage in 2001", "end coverage in 2008"
    reply = typed_turn(
        http,
        f"{first}; {last}",
        [
            operation("time_start", "set", first, "2001"),
            operation("time_end", "set", last, "2008"),
        ],
        prior,
    )
    assert reply["state"]["time"] == {"start": "2001", "end": "2008"}
    assert not reply["notices"]


def test_typed_topic_fills_search_started_with_only_filters(http):
    prior = {"topic": "", "browse": True, "formats": formats(["PDF"])}
    query = "Narrow to canal bridges"
    reply = typed_turn(
        http,
        query,
        [
            operation("topic", "refine", query, "canal bridges"),
        ],
        prior,
    )
    assert reply["state"]["topic"] == "canal bridges"
    assert reply["search"]["applied_conditions"]["formats"] == prior["formats"]
    assert not reply["notices"]


def test_typed_switch_copies_only_the_named_bound(http):
    prior = {
        "topic": "canal bridges",
        "time": {"start": "2002-03", "end": "2017"},
        "formats": formats(["CSV", "XML"], mode="all"),
    }
    subject, keep = "Look for escalator inspections", "keep the coverage end"
    reply = typed_turn(
        http,
        f"{subject}; {keep}",
        [
            operation("topic", "new", subject, "escalator inspections"),
            operation("time_end", "keep", keep, "coverage end"),
        ],
        prior,
    )
    assert reply["state"]["topic"] == "escalator inspections"
    assert reply["state"]["time"] == {"start": None, "end": "2017"}
    assert reply["state"]["formats"] is None
    assert not reply["notices"]


def test_typed_positive_capture_cannot_unmask_a_negated_range(http):
    prior = {
        "topic": "canal bridges",
        "time": {"start": "2002-03", "end": "2017"},
    }
    date = "2019 to 1991"
    query = f"Exclude {date}"
    reply = typed_turn(
        http, query, [operation("time", "set", date, date)], prior
    )
    assert reply["state"]["time"] == prior["time"]
    assert date in reply["notices"][0]
    assert not any("已改為" in notice for notice in reply["notices"])


def test_invalid_topic_cannot_reset_the_conditions(http):
    prior = {
        "topic": "canal bridges",
        "formats": formats(["XML"]),
        "time": {"start": "2001", "end": "2010"},
    }
    quote = "permit suffix .dbf"
    reply = typed_turn(
        http,
        quote,
        [
            operation("topic", "new", " ", " "),
            operation("extensions_include", "add", quote, ".dbf"),
        ],
        prior,
    )
    for field in ("topic", "formats", "time"):
        assert reply["state"][field] == prior[field]
    assert reply["state"]["extensions"] == formats(["dbf"])
    assert reply["notices"]
