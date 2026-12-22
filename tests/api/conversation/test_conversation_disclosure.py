"""Verify condition disclosure through the production turn endpoint."""

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest

from search.api.conversation import engine
from search.api.conversation.calendar import corrected_range_notice
from search.api.conversation.civil_dates import CalendarText
from search.api.conversation.commit import PreparedTurn, pack_search_notices
from search.api.conversation.disclosure import (
    disclose_missing_conditions,
    missing_stated_places,
    truthful_search_notices,
)
from search.api.conversation.notice_codes import coded
from search.api.conversation.notices import (
    add_stated_notices,
    merge_omitted_notice,
    omitted_notice,
)
from search.api.conversation.planner_models import TurnPlan
from search.api.conversation.wire_types import (
    PlanRequest,
    SearchState,
    TurnRequest,
)
from search.api.retrieval.engine import RetrievalEngine
from search.api.shared.backend import BackendFailure
from search.api.shared.dates import Interval
from tests.support.conversation_http import (
    CLOCK,
    ConversationHTTPCase,
    slot_replies,
)
from tests.support.dataset_fixtures import PLAN, formats, include

pytestmark = pytest.mark.image


@pytest.fixture
def api(request):
    case = ConversationHTTPCase()
    case.setUp()
    case.slot_fixture = getattr(request.function, "slot_fixture", None)
    request.addfinalizer(case.doCleanups)
    case.enterContext(patch.object(RetrievalEngine, "supports_place", True))
    return case


def decision(operation, text, **extra):
    return {"operation": operation, "text": text, "source": "turn", **extra}


def run_search(api, query, *, previous=None, **plan):
    api.use_model_output(**plan)
    response = api.send(query=query, state=previous or {})
    assert response.status_code == 200, response.text
    reply = response.json()
    assert reply["status"] == "ok", reply
    assert any(op == "conversation_plan" for op, _, _ in api.backend.calls)
    return reply


def assert_omitted(reply, *operands):
    details = reply["notice_details"]["notices"]
    values = [
        label["value"]
        for item in details
        if item.get("code") == "conditions_omitted"
        for label in item["params"]["labels"]
    ]
    for operand in operands:
        assert any(
            operand.casefold() in label.casefold() for label in values
        ), reply


def fixture_notices(api, notices):
    prepare = engine.ConversationEngine._prepare_turn

    async def append(turn, *args, **kwargs):
        prepared = await prepare(turn, *args, **kwargs)
        return replace(prepared, notices=[*prepared.notices, *notices])

    api.enterContext(
        patch.object(engine.ConversationEngine, "_prepare_turn", append)
    )


@pytest.mark.parametrize(
    ("query", "field", "used", "additional"),
    [
        ("Export tide gate readings in CSV and ODS", "formats", "CSV", "ODS"),
        ("潮門流量紀錄要 CSV 和 ODS", "formats", "CSV", "ODS"),
        (
            "Archive comparisons using .laz and .xyz",
            "extensions",
            "laz",
            "xyz",
        ),
        ("潮線掃描清冊請用 .laz 和 .xyz", "extensions", "laz", "xyz"),
    ],
)
@slot_replies("include_add", "include_add")
def test_grounded_file_lists_rescue_additional_members(
    api, query, field, used, additional
):
    reply = run_search(
        api,
        query,
        previous={"topic": "tide gate readings"},
        action="refine",
        topic=None,
        decisions={"format": decision("set", query)},
        **{field: include(used)},
    )
    expected = formats([used, additional])
    assert reply["state"][field] == expected
    assert reply["search"]["applied_conditions"][field] == expected
    assert reply["notices"] == []
    _assert_written_values(
        reply, {"topic": "tide gate readings"}, {field: expected}, set()
    )


@pytest.mark.parametrize(
    ("query", "topic", "time_quote", "place_quote", "carries_time"),
    [
        (
            "Search dune migration, with the years and county carried over.",
            "dune migration",
            "years and county carried over",
            "county carried over",
            False,
        ),
        (
            "改找沙丘遷移，沿用剛才的縣市和年份",
            "沙丘遷移",
            "沿用剛才的縣市和年份",
            "沿用剛才的縣市",
            True,
        ),
    ],
)
def test_switch_uses_existing_time_and_place_cues(
    api, query, topic, time_quote, place_quote, carries_time
):
    previous = {
        "topic": "harbor tides",
        "time": {"start": "2011", "end": "2016"},
        "place": "county:" + "10015",
        "formats": formats(["PDF"]),
    }
    reply = run_search(
        api,
        query,
        previous=previous,
        topic=topic,
        decisions={
            "subject": decision("set", topic),
            "time": decision("keep", time_quote),
            "place": decision("keep", place_quote, reference="previous"),
        },
    )
    assert reply["state"]["topic"] == topic
    assert reply["state"]["time"] == (
        previous["time"] if carries_time else None
    )
    assert reply["state"]["place"] == previous["place"]
    assert reply["state"]["formats"] is None


@pytest.mark.parametrize(
    ("query", "topic", "facet", "quote"),
    [
        (
            "Find reservoir readings for all years",
            "reservoir readings",
            "time",
            "all years",
        ),
        ("改查不同年份的水庫蓄水量", "水庫蓄水量", "time", "不同年份"),
        ("改查各縣市的橋梁數量", "橋梁數量", "place", "各縣市"),
        (
            "Look at bridge inventories across all counties instead",
            "bridge inventories",
            "place",
            "all counties",
        ),
        (
            "Look for time series of estuary salinity instead",
            "estuary salinity",
            "time",
            "time series",
        ),
        (
            "Switch to ferry inspection records with exact dates",
            "ferry inspection records",
            "time",
            "exact dates",
        ),
    ],
)
def test_descriptive_switch_keep_drops_old_conditions(
    api, query, topic, facet, quote
):
    reply = run_search(
        api,
        query,
        previous={
            "topic": "harbor tides",
            "time": {"start": "2011", "end": "2016"},
            "place": "county:" + "10002",
            "formats": formats(["CSV"]),
        },
        topic=topic,
        decisions={
            "subject": decision("set", topic),
            facet: decision("keep", quote),
        },
    )
    assert reply["state"]["topic"] == topic
    assert all(
        reply["state"].get(field) is None
        for field in ("time", "place", "formats")
    )
    assert reply["notices"] == []


@slot_replies("not_condition")
def test_switch_discloses_named_format_that_was_not_carried(api):
    topic = "dune migration"
    quote = "keep the same CSV format"
    previous = {"topic": "harbor tides", "formats": formats(["CSV"])}
    reply = run_search(
        api,
        f"Search {topic}, {quote}",
        previous=previous,
        topic=topic,
        decisions={
            "subject": decision("set", topic),
            "format": decision("keep", quote),
        },
        formats={"include": "keep", "exclude": ["CSV"]},
    )
    assert reply["state"]["topic"] == topic
    assert reply["state"]["formats"] is None
    assert_omitted(reply, "CSV")
    _assert_written_values(reply, previous, {"topic": topic}, {"CSV"})


def test_invented_planner_conditions_are_silent(api):
    reply = run_search(
        api,
        "Find osprey nesting surveys",
        topic="osprey nesting surveys",
        formats=include("PDF"),
        extensions=include("csv"),
        time={"start": "2004", "end": "2004"},
        decisions={
            "place": decision("set", "Hualien County", reference="named")
        },
    )
    assert all(
        reply["state"].get(facet) is None
        for facet in ("time", "formats", "extensions", "place")
    )
    assert reply["notices"] == []
    _assert_written_values(
        reply, {}, {"topic": "osprey nesting surveys"}, set()
    )


@pytest.mark.parametrize(
    ("query", "field", "old", "edit", "expected"),
    [
        (
            "Discard PDF from the accepted formats",
            "formats",
            ["PDF", "CSV"],
            include("CSV"),
            ["CSV"],
        ),
        (
            "XLSX 不要了，只留 TSV",
            "formats",
            ["XLSX", "TSV"],
            include("TSV"),
            ["TSV"],
        ),
        (
            "CSV 換成 JSON",
            "formats",
            ["CSV"],
            include("JSON"),
            ["JSON"],
        ),
        ("Remove .grd", "extensions", ["grd", "xyz"], include("xyz"), ["xyz"]),
        ("拿掉 .laz", "extensions", ["laz", "xyz"], include("laz"), ["xyz"]),
    ],
)
@slot_replies(
    "withdraw",
    variants={
        ("XLSX", "TSV"): (
            "withdraw",
            "include_only",
        ),
        ("CSV", "JSON"): (
            "withdraw",
            "include_only",
        ),
    },
)
def test_a_named_file_withdrawal_is_applied(
    api, query, field, old, edit, expected
):
    reply = run_search(
        api,
        query,
        previous={"topic": "tidepool maps", field: formats(old)},
        action="refine",
        topic=None,
        decisions={"format": decision("set", query)},
        **{field: edit},
    )
    assert reply["state"][field] == formats(expected)
    assert reply["notices"] == []


@pytest.mark.parametrize(
    ("query", "topic", "quote"),
    [
        (
            "Search culvert inspections instead, set the period to 2017.",
            "culvert inspections",
            "period",
        ),
        ("改查攔砂壩巡檢，期間改成 2017 年", "攔砂壩巡檢", "期間"),
    ],
)
@slot_replies("single")
def test_switch_period_operand_overrides_facet_only_keep(
    api, query, topic, quote
):
    reply = run_search(
        api,
        query,
        previous={
            "topic": "springflow measurements",
            "time": {"start": "2000", "end": "2022"},
        },
        topic=topic,
        decisions={
            "subject": decision("set", topic),
            "time": decision("keep", quote),
        },
    )
    assert reply["state"]["time"] == {"start": "2017", "end": "2017"}
    assert reply["notices"] == []


def test_switch_does_not_carry_a_negated_period(api):
    topic = "riparian vegetation"
    reply = run_search(
        api,
        "Search riparian vegetation, but don't keep the years.",
        previous={
            "topic": "well depth",
            "time": {"start": "2000", "end": "2022"},
        },
        topic=topic,
        decisions={
            "subject": decision("set", topic),
            "time": decision("keep", "keep the years"),
        },
    )
    assert reply["state"]["time"] is None
    assert reply["notices"] == []


_PRIOR_SPAN = {"start": "1999", "end": "2022"}


def _condition_values(state, field="") -> Iterator[tuple[str, object]]:
    if isinstance(state, dict):
        for key, value in state.items():
            yield from _condition_values(value, f"{field}.{key}")
    elif isinstance(state, list):
        for value in state:
            yield field, value
    elif state is not None:
        yield field, state


def _assert_written_values(reply, previous, written, permitted_notices):
    # The expected operands come from the fixture wording and prior state.
    gained = set(_condition_values(reply["state"])) - set(
        _condition_values(previous)
    )
    assert gained <= set(_condition_values(written))
    for item in (reply.get("notice_details") or {}).get("notices", ()):
        assert item["code"] == "conditions_omitted"
        assert {label["value"] for label in item["params"]["labels"]} <= set(
            permitted_notices
        )


@pytest.mark.parametrize(
    ("query", "quote", "role", "year", "planned"),
    [
        ("請改查 2014 年以後", "2014 年", "start", "2014", ("1999", "2014")),
        ("改成 2011 年以前", "2011 年", "end", "2011", ("2011", "2022")),
        ("from 2017 onward", "2017", "start", "2017", ("1999", "2017")),
        ("until 2016", "2016", "end", "2016", ("2016", "2022")),
        ("Through 2013", "Through 2013", "end", "2013", ("1999", "2013")),
        ("截至 2013 年", "截至 2013 年", "end", "2013", ("1999", "2013")),
    ],
)
@slot_replies("single")
def test_open_bound_keeps_main_state_and_discloses_written_cue(
    api, query, quote, role, year, planned
):
    previous = {"topic": "storm drain inventory", "time": _PRIOR_SPAN}
    reply = run_search(
        api,
        query,
        previous=previous,
        action="refine",
        topic=None,
        time=dict(zip(("start", "end"), planned)),
        decisions={"time": decision("set", quote)},
    )
    assert reply["state"]["time"] == previous["time"]
    assert_omitted(reply, f"set_coverage_{role} {year}")
    bound = "after" if role == "start" else "before"
    _assert_written_values(
        reply,
        previous,
        {"time": {role: year}},
        {f"set_coverage_{role} {year}", f"period_{bound} {year}"},
    )


@pytest.mark.parametrize(
    ("query", "role", "year"),
    [
        ("把終點改成 2015", "end", "2015"),
        ("Move the coverage end to 2018", "end", "2018"),
        ("起點改成 2006", "start", "2006"),
        ("Set the coverage start to 2008", "start", "2008"),
    ],
)
@pytest.mark.parametrize(
    "planner_operand", ["correct", "inverted", "invented"]
)
def test_coverage_state_and_labels_only_use_written_operands(
    api, query, role, year, planner_operand
):
    previous = {"topic": "spillway surveys", "time": _PRIOR_SPAN}
    other = "start" if role == "end" else "end"
    proposals = {
        "correct": {role: year},
        "inverted": {other: year},
        "invented": {
            role: year,
            other: "1984" if other == "start" else "2099",
        },
    }
    reply = run_search(
        api,
        query,
        previous=previous,
        action="refine",
        topic=None,
        time={**_PRIOR_SPAN, **proposals[planner_operand]},
        decisions={"time": decision("set", year)},
        mention_roles={
            "1": {"role": other if planner_operand == "inverted" else role}
        },
    )
    _assert_written_values(
        reply,
        previous,
        {"time": {role: year}},
        {f"set_coverage_{role} {year}"},
    )


@pytest.mark.parametrize(
    ("query", "topic", "old_topic"),
    [
        ("Switch to annual", "annual", "oyster bed salinity"),
        ("改成每月更新", "每月更新", "鹽田蒸發量"),
    ],
)
def test_qualifier_switch_keeps_the_previous_subject(
    api, query, topic, old_topic
):
    reply = run_search(
        api,
        query,
        previous={"topic": old_topic},
        topic=topic,
        decisions={"subject": decision("set", topic)},
    )
    assert reply["state"]["topic"] == f"{old_topic} {topic}"
    assert reply["notices"] == []


@pytest.mark.parametrize(
    ("query", "topic", "quote"),
    [
        (
            "Find culvert repairs, keep the dates; consult the 1978 notes",
            "culvert repairs",
            "keep the dates",
        ),
        (
            "改查涵洞修繕，沿用這個期間，參考 1978 年備註",
            "涵洞修繕",
            "沿用這個期間",
        ),
    ],
)
@slot_replies("not_time")
def test_switch_keeps_coverage_when_the_written_year_is_incidental(
    api, query, topic, quote
):
    previous = {
        "topic": "canal inspection",
        "time": {"start": "1997", "end": "2022"},
    }
    reply = run_search(
        api,
        query,
        previous=previous,
        topic=topic,
        decisions={
            "subject": decision("set", topic),
            "time": decision("keep", quote),
        },
    )
    assert reply["state"]["time"] == previous["time"]
    assert_omitted(reply, "1978")


@pytest.mark.parametrize(
    ("query", "topic", "place", "missed"),
    [
        (
            "Search for cave surveys in Yilan and Taitung.",
            "cave surveys",
            "Yilan",
            "Taitung",
        ),
        ("查洞穴測繪，只限宜蘭縣和臺東縣。", "洞穴測繪", "宜蘭縣", "臺東縣"),
    ],
)
def test_place_miss_discloses_the_unapplied_area(
    api, query, topic, place, missed
):
    reply = run_search(
        api,
        query,
        topic=topic,
        decisions={
            "subject": decision("set", topic),
            "place": decision("set", place, reference="named"),
        },
    )
    assert_omitted(reply, missed)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("I am interested in the 1987 annotations", "1987"),
        ("用附記 1987 的說明交叉比照", "1987"),
        ("Please show coverage through 2014", "2014"),
        ("觀測期間請到 2014 年為止", "2014"),
    ],
)
@slot_replies(
    "not_time", variants={("2014",): ("single",), ("2014 年",): ("single",)}
)
def test_missed_written_time_names_the_operand(api, query, expected):
    reply = run_search(
        api,
        query,
        previous={
            "topic": "estuary bathymetry",
            "time": {"start": "1999", "end": "2005"},
        },
        action="refine",
        topic=None,
        time=(
            {"start": "2014", "end": "2014"} if expected == "2014" else "keep"
        ),
        decisions={
            "time": decision("set" if expected == "2014" else "keep", query)
        },
    )
    assert_omitted(reply, expected)


def test_restored_coverage_has_no_applied_range_claim(api):
    previous = {
        "topic": "marsh elevation",
        "time": {"start": "2000", "end": "2009"},
    }
    fixture_notices(api, [corrected_range_notice("2012", "2018")])
    reply = run_search(
        api,
        "Do not use the stretch between 2018 and 2012.",
        previous=previous,
        action="refine",
        topic=None,
        mention_roles={"1": {"role": "excluded"}, "2": {"role": "excluded"}},
    )
    assert reply["state"]["time"] == previous["time"]
    assert all(
        item.get("code") != "range_corrected"
        for item in reply["notice_details"]["notices"]
    )
    assert_omitted(reply, "2012", "2018")


def test_backstop_merges_with_omissions_at_the_notice_cap(api):
    query = "Look up orchard drainage with JSON and GeoPackage exports."
    fixture_notices(
        api,
        [
            omitted_notice([label])
            for label in ("GEOJSON", "XLSX", ".txt", "PDF")
        ],
    )
    reply = run_search(
        api,
        query,
        topic="orchard drainage",
        formats=include("CSV"),
        mention_roles={
            "1": {"role": "not_condition"},
            "2": {"role": "not_condition"},
        },
    )
    assert len(reply["notices"]) == 4
    assert_omitted(reply, "GPKG", "GEOJSON", "XLSX", ".txt", "PDF")
    assert all("CSV" not in notice for notice in reply["notices"])
    assert any(
        {"kind": "literal", "value": "JSON"} in item["params"]["labels"]
        for item in reply["notice_details"]["notices"]
        if item.get("code") == "conditions_omitted"
    )


@pytest.mark.parametrize(
    ("wording", "mode"),
    [("both .kml and .kmz", "all"), ("either .kml or .kmz", "any")],
)
@slot_replies("include_add", "include_add")
def test_written_suffix_group_mode_applies_without_notice(api, wording, mode):
    reply = run_search(
        api,
        f"Find tide records, {wording}",
        topic="tide records",
        extensions=include("kml", "kmz"),
    )
    assert reply["state"]["extensions"] == formats(["kml", "kmz"], mode=mode)
    assert reply["notices"] == []


@pytest.mark.parametrize(
    ("grounded", "end"), [(True, "2016"), (False, "2012")]
)
def test_commit_keeps_the_quoted_endpoint(api, grounded, end):
    query = "Move the coverage end to 2012; through 2016."
    previous = {
        "topic": "sand transport",
        "time": {"start": "1999", "end": "2022"},
    }
    reply = run_search(
        api,
        query,
        previous=previous,
        action="refine",
        topic=None,
        mention_roles={
            "1": {"role": "not_time" if grounded else "end"},
            "2": {"role": "end" if grounded else "not_time"},
        },
    )
    assert reply["state"]["time"] == {"start": "1999", "end": end}
    assert_omitted(reply, "2012" if grounded else "2016")


def test_invented_area_claim_is_removed(api):
    topic = "reef profiles"
    plan = TurnPlan.model_validate({**PLAN, "topic": topic})
    raw = TurnPlan.model_validate(
        {
            **PLAN,
            "topic": topic,
            "time_op": "relative",
            "relative_time": {
                "kind": "relative",
                "mode": "rolling",
                "unit": "year",
                "value": 4,
                "text": "past four years",
            },
            "place_evidence": {"key": f"county:{10015}", "source": "record"},
        }
    )
    prepared = PreparedTurn(
        plan,
        raw_plan=raw,
        notices=[coded("applied_area", "fixture", value="花蓮縣")],
    )
    with patch.object(
        engine.ConversationEngine, "_prepare_turn", return_value=prepared
    ):
        response = api.send(query=topic)
    assert response.status_code == 200, response.text
    assert response.json()["notices"] == []


def test_omitted_notice_discards_blank_and_punctuation_only_labels():
    assert not omitted_notice(["", ".", "！？", " [ ] "])
    notice = omitted_notice([".", "CSV", "CSV。", " [ ] "])
    assert notice == "未套用的條件：CSV。"
    assert notice.items[0]["params"]["labels"] == [
        {"kind": "literal", "value": "CSV"}
    ]


def test_pack_search_notices_drops_empty_omissions_before_packing():
    labels = ("CSV", "JSON", ".txt", "2012")
    notices = [omitted_notice([label]) for label in labels]
    empty = omitted_notice(["", "！？"])
    assert pack_search_notices([empty, *notices, empty]) == notices


def test_notice_merge_preserves_quantity_notice_at_capacity():
    missing = omitted_notice(["JSON"])
    assert merge_omitted_notice("ordinary notice", missing) is None
    assert (
        merge_omitted_notice(coded("conditions_omitted", "fixture"), missing)
        is None
    )
    state = SearchState()
    query = "show at least 3500 records"
    notices = add_stated_notices(
        ["a", "b", "c", "d"], state, CalendarText(query), query
    )
    assert len(notices) == 4
    assert "3500" in notices[-1]
    assert list(missing_stated_places("Hualien County", state)) == [
        "Hualien County"
    ]


@pytest.mark.parametrize("topic_repair", [False, True])
def test_retry_retains_original_decoded_operands(topic_repair):
    first = {**PLAN, "topic": "marsh counts"}
    last = {**first, "topic": "marsh counts and shore depth"}
    if topic_repair:
        subjects = ("marsh counts", "shore depth")
        followup = last
    else:
        subjects = ()
        first["decisions"] = {}
        followup = BackendFailure("fixture")
    query = "Find marsh counts and shore depth."
    call = AsyncMock(side_effect=[first, followup])

    async def propose():
        return await engine._planner_output(
            PlanRequest(query=query),
            None,
            "retry",
            call,
            asyncio.get_running_loop().time() + 120,
            subjects,
            (query,),
        )

    checked, _, raw = asyncio.run(propose())
    assert call.await_count == 2
    assert checked["topic"] == (last if topic_repair else first)["topic"]
    assert raw.topic == first["topic"]


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("Find the 1998 Coastal Flood Census.", "Coastal Flood Census 1998"),
        ("找1998海岸淹水普查报告。", "1998海岸淹水普查報告"),
        ('Find "Wetland Baseline 1986"', "Wetland Baseline 1986"),
    ],
)
@slot_replies("title")
def test_title_year_is_accounted_for_as_a_subject(api, query, topic):
    reply = run_search(api, query, topic=topic)
    assert reply["state"]["topic"] == topic
    assert reply["state"]["time"] is None
    assert reply["notices"] == []


@slot_replies("withdraw")
def test_inverted_format_withdrawal_does_not_reinstate_the_member(api):
    reply = run_search(
        api,
        "ODS 不要了",
        action="refine",
        topic=None,
        previous={"topic": "石灰岩地形", "formats": formats(["CSV", "ODS"])},
        formats=include("ODS"),
    )
    assert reply["state"]["formats"] == formats(["CSV"])
    assert reply["notices"] == []


def test_replacement_preserves_an_independent_exclusion(api):
    reply = run_search(
        api,
        "Replace CSV with PDF, and exclude ZIP",
        previous={"topic": "Runoff", "formats": formats(["CSV"])},
        action="refine",
        topic=None,
        mention_roles={
            "1": {"role": "withdraw"},
            "2": {"role": "include_only"},
            "3": {"role": "exclude"},
        },
    )
    assert reply["state"]["formats"] == formats(["PDF"], exclude=["ZIP"])
    assert reply["notices"] == []


@slot_replies("not_time")
def test_quoted_date_operand_can_be_disclosed(api):
    reply = run_search(
        api, "Search runoff totals for '2020'", topic="runoff totals"
    )
    assert reply["state"]["time"] is None
    assert_omitted(reply, "2020")


def test_grounded_closed_endpoint_is_compared_to_the_committed_endpoint():
    query = "Use 2012 for the end"
    request = TurnRequest(
        query=query, state=SearchState(time=Interval(start="1999", end="2022"))
    )
    raw = TurnPlan.model_validate(
        {
            **PLAN,
            "topic": "flood levels",
            "time_op": "set",
            "time": {"start": "1999", "end": "2012"},
            "decisions": {"time": decision("set", query)},
        }
    )
    prepared = PreparedTurn(raw, raw_plan=raw)
    expected = omitted_notice(["設定涵蓋期間終點為 2012"])
    assert disclose_missing_conditions(
        request.state, request, prepared, []
    ) == [expected]
    assert disclose_missing_conditions(
        request.state, request, prepared, [expected]
    ) == [expected]


@pytest.mark.parametrize(("years", "missing"), [(4, True), (6, False)])
def test_the_written_relative_operand_has_to_ground_the_proposed_span(
    years, missing
):
    phrase = "past four years"
    request = TurnRequest(
        query=f"Search flood levels for the {phrase}.", context=CLOCK
    )
    raw = TurnPlan.model_validate(
        {
            **PLAN,
            "topic": "flood levels",
            "time_op": "relative",
            "relative_time": {
                "kind": "relative",
                "mode": "rolling",
                "unit": "year",
                "value": years,
                "text": phrase,
            },
        }
    )
    prepared = PreparedTurn(raw, raw_plan=raw)
    assert disclose_missing_conditions(
        SearchState(), request, prepared, []
    ) == ([omitted_notice([phrase])] if missing else [])


def test_disclosure_reuses_an_ambiguous_place_notice():
    request = TurnRequest(query="Search for tidal records in 中正區")
    plan = TurnPlan.model_validate({**PLAN, "topic": "tidal records"})
    ambiguity = coded("ambiguous_place", "地區選單", value="中正區")
    assert disclose_missing_conditions(
        SearchState(topic="tidal records"),
        request,
        PreparedTurn(plan),
        [ambiguity],
    ) == [ambiguity]


def test_a_stale_applied_area_names_the_written_area():
    assert truthful_search_notices(
        [coded("applied_area", "篩選宜蘭縣", value="宜蘭縣")],
        SearchState(),
        "查宜蘭縣的地下水",
    ) == [omitted_notice(["宜蘭縣"])]
