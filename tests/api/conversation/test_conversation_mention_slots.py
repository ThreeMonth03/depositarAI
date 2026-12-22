"""Check the grammar and state edits without running an inference model."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st

from search.api.conversation.check import files, format_members
from search.api.conversation.extract import read
from search.api.conversation.mention_edits import (
    SlotEdits,
    apply_file_roles,
    apply_time_roles,
    missing_roles,
)
from search.api.conversation.mention_read import condition_mentions
from search.api.conversation.mention_slots import (
    FILE_ROLES,
    TIME_ROLES,
    Mention,
    checked_roles,
)
from search.api.conversation.notices import stated_condition_labels
from search.api.conversation.planner_schema import slotted_plan_schema
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.conversation.worker import plan
from search.api.retrieval.schemas import ExtensionCondition, FormatCondition
from search.api.shared.dates import Interval
from search.model_policy import PLANNER_MODEL, PLANNER_MODEL_DIGEST
from tests.support.conversation_http import ConversationHTTPCase

pytestmark = [pytest.mark.web, pytest.mark.web_common]


def role_map(*roles):
    return {str(index): {"role": role} for index, role in enumerate(roles, 1)}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            'Garden: ＣＳＶ, CSV, .tar.gz and 2008-02-29, "2014 atlas"',
            [
                ("formats", "CSV", ("CSV",)),
                ("extensions", ".tar.gz", ("tar.gz",)),
                ("time", "2008-02-29", ("2008-02-29", "2008-02-29")),
                ("time", "2014", ("2014", "2014")),
            ],
        ),
        (
            "記錄 民國112年二月三日及一共 2021 筆，GeoPackage",
            [
                ("time", "民國112年二月三日", ("2023-02-03", "2023-02-03")),
                ("formats", "GeoPackage", ("GPKG",)),
            ],
        ),
        (
            "8 April 2004 through June 2006; March to May 2009",
            [
                ("time", "8 April 2004", ("2004-04-08", "2004-04-08")),
                ("time", "June 2006", ("2006-06", "2006-06")),
                ("time", "March", ("2009-03", "2009-03")),
                ("time", "May 2009", ("2009-05", "2009-05")),
            ],
        ),
        (
            'Inventory of "PDF history"; request ODS, .xYz.',
            [
                ("formats", "ODS", ("ODS",)),
                ("extensions", ".xYz", ("xyz",)),
            ],
        ),
        ("Neat shelves and five records", []),
    ],
)
def test_read_mention_spans(query, expected):
    mentions = read(TurnRequest(query=query)).text.mentions
    assert [(m.field, m.text, m.values) for m in mentions] == expected


def test_schema_has_one_required_enum_per_normalized_operand():
    mentions = condition_mentions("Wheat CSV .csv, 2008, CSV and 2008")
    schema = slotted_plan_schema(mentions, ranks=[1])
    for branch in schema["anyOf"]:
        assert branch["required"].count("mention_roles") == 1
        assert branch["properties"]["mention_roles"] == {
            "$ref": "#/$defs/MentionRoles"
        }
    rules = schema["$defs"]["MentionRoles"]
    assert rules["required"] == ["1", "2", "3"]
    assert rules["additionalProperties"] is False
    assert list(rules["properties"]) == rules["required"]
    for rule, mention in zip(
        rules["properties"].values(), mentions, strict=True
    ):
        assert rule["required"] == ["role"]
        assert rule["additionalProperties"] is False
        assert rule["properties"]["role"] == {
            "type": "string",
            "enum": list(
                TIME_ROLES if mention.field == "time" else FILE_ROLES
            ),
        }
    assert (
        rules["properties"]["3"]["properties"]["role"]["enum"][0] == "single"
    )
    search = schema["anyOf"][0]["properties"]
    assert (
        search["formats"]["enum"] == search["extensions"]["enum"] == ["keep"]
    )


def capture_request(payload, model_output=None):
    requests = []

    def send(request, **_kwargs):
        if request.method == "GET":
            envelope = {
                "models": [
                    {"name": PLANNER_MODEL, "digest": PLANNER_MODEL_DIGEST}
                ]
            }
        else:
            requests.append(request.body)
            envelope = {"done": False}
            if model_output is not None:
                envelope = {
                    "done": True,
                    "done_reason": "stop",
                    "message": {"content": json.dumps(model_output)},
                }
        return SimpleNamespace(status=200, body=json.dumps(envelope).encode())

    transport = SimpleNamespace(send=send)
    with patch(
        "search.api.conversation.worker.ModelTransport", return_value=transport
    ):
        output = plan(payload)
    return requests[0], output


@pytest.mark.parametrize(
    ("payload", "baseline"),
    [
        (
            {"query": "Orchard pollinators"},
            "f2c30ea111732f2c57d02ffafa8c8085260bcda04879705bc58ff6de17128f9a",
        ),
        (
            {
                "query": "Show the past three years",
                "state": {"topic": "Beekeeping"},
                "retry_after": "planner_condition_evidence",
            },
            "017445fa3d3fa19be91739bed715c53de94096a0bbe9ac323f33cdda636be287",
        ),
        (
            {
                "query": "Who collected it?",
                "state": {"topic": "Beekeeping"},
                "shown_records": [
                    {
                        "rank": 1,
                        "dataset_id": "00000000-0000-4000-8000-000000000001",
                        "title": "Orchard pollinators (1998)",
                    },
                ],
            },
            "3116250f28d1f87361b7a491eac5d6109042235d80cd74f51269ad2245ec7267",
        ),
    ],
)
def test_mention_free_ollama_request_parity(payload, baseline):
    # SHA-256 of the POST body emitted at 6158d8a90 for each request.
    body, _ = capture_request(payload)
    assert hashlib.sha256(body).hexdigest() == baseline


@pytest.mark.parametrize(
    ("roles", "accepted"),
    [
        (role_map("exclude", "start"), True),
        (role_map("exclude"), False),
        (role_map("exclude", "start", "title"), False),
        (role_map("end", "include_add"), False),
        (role_map("retain", "not_time"), False),
        (
            {"1": {"role": "subject", "value": "PDF"}, "2": {"role": "title"}},
            False,
        ),
        (None, False),
    ],
)
def test_worker_validates_generated_roles(roles, accepted):
    reply = {
        "action": "new_search",
        "topic": "Orchard pollinators",
        "formats": "keep",
        "extensions": "keep",
        "time": "keep",
        "reason": "none",
    }
    if roles is not None:
        reply["mention_roles"] = roles
    body, output = capture_request(
        {"query": "Orchard pollinators: PDF, 2004"}, reply
    )
    request = json.loads(body)
    assert json.loads(request["messages"][1]["content"])["mentions"] == {
        "1": ["formats", "PDF"],
        "2": ["time", "2004"],
    }
    assert "MentionRoles" in request["format"]["$defs"]
    if accepted:
        assert output["mention_roles"] == roles
    else:
        assert output == {"error": "planner_invalid_output"}


@pytest.mark.parametrize("role", FILE_ROLES)
@pytest.mark.parametrize("field", ["formats", "extensions"])
@given(
    partition=st.lists(st.integers(0, 2), min_size=4, max_size=4),
    operand=st.integers(0, 3),
    mode=st.sampled_from(("any", "all")),
)
def test_file_edits_across_committed_states(
    role, field, partition, operand, mode
):
    kind, values = (
        (FormatCondition, ("CSV", "PDF", "ZIP", "ODS"))
        if field == "formats"
        else (ExtensionCondition, ("tar.gz", "pdf", "zst", "ods"))
    )
    before_include = {v for v, side in zip(values, partition) if side == 1}
    before_exclude = {v for v, side in zip(values, partition) if side == 2}
    previous = (
        kind(
            mode=mode,
            include=sorted(before_include),
            exclude=sorted(before_exclude),
        )
        if before_include or before_exclude
        else None
    )
    value = values[operand]
    mention = Mention(field, (0, len(value)), value, (value,))
    roles = checked_roles((mention,), role_map(role))
    actual = apply_file_roles(
        previous, [(mention.values, roles["1"].role)], kind
    )
    expected_include, expected_exclude = (
        before_include.copy(),
        before_exclude.copy(),
    )
    if role == "include_add":
        expected_include.add(value)
        expected_exclude.discard(value)
    if role == "include_only":
        expected_include = {value}
        expected_exclude.discard(value)
    if role == "exclude":
        expected_include.discard(value)
        expected_exclude.add(value)
    if role == "withdraw":
        expected_include.discard(value)
        expected_exclude.discard(value)
    assert set(getattr(actual, "include", ())) == expected_include
    assert set(getattr(actual, "exclude", ())) == expected_exclude
    assert before_include == set(getattr(previous, "include", ()))
    assert before_exclude == set(getattr(previous, "exclude", ()))
    if actual and len(actual.include) > 1:
        assert actual.mode == previous.mode


@pytest.mark.parametrize("role", TIME_ROLES)
@given(
    previous_start=st.one_of(st.none(), st.integers(1900, 1999).map(str)),
    previous_end=st.integers(2021, 2099).map(str),
    year=st.integers(2001, 2020).map(str),
)
def test_time_edits_across_committed_states(
    role, previous_start, previous_end, year
):
    previous = Interval(start=previous_start, end=previous_end)
    mention = Mention("time", (0, 4), year, (year, year))
    roles = checked_roles((mention,), role_map(role))
    actual = apply_time_roles(previous, [(mention.values, roles["1"].role)])
    if role == "withdraw":
        assert actual is None
        return
    assert actual == Interval(
        start=year if role in {"start", "single"} else previous_start,
        end=year if role in {"end", "single"} else previous_end,
    )


def test_uncommitted_endpoint_is_open():
    assert apply_time_roles(
        None, [(("2006-11", "2006-11"), "end")]
    ) == Interval(start=None, end="2006-11")


def test_reordered_or_disjoint_periods_cannot_be_applied():
    for edits in (
        [(("2015", "2015"), "start"), (("2011", "2011"), "end")],
        [(("2015", "2015"), "single"), (("2011", "2011"), "single")],
    ):
        with pytest.raises(ValueError):
            apply_time_roles(None, edits)


@pytest.fixture
def api(request):
    case = ConversationHTTPCase()
    case.setUp()
    request.addfinalizer(case.doCleanups)
    return case


def typed_turn(api, query, state, roles, **reply):
    api.use_model_output(mention_roles=role_map(*roles), **reply)
    result = api.send(query=query, state=state).json()
    assert any(
        operation == "conversation_plan"
        for operation, _, _ in api.backend.calls
    )
    return result


def disclosed(reply):
    return [
        label["value"]
        for item in reply.get("notice_details", {}).get("notices", [])
        if item["code"] == "conditions_omitted"
        for label in item["params"]["labels"]
    ]


def test_mixed_typed_edit_reaches_committed_state(api):
    value = typed_turn(
        api,
        "My orchard scans: ODS, PDF, .pbf and through 2014",
        {
            "topic": "Orchard scans",
            "time": {"start": "2006", "end": "2020"},
            "formats": {"include": ["CSV", "PDF"], "exclude": ["ZIP"]},
            "extensions": {"include": ["geojson"]},
        },
        ["include_add", "withdraw", "exclude", "end"],
        action="refine",
        topic=None,
    )
    assert value["status"] == "ok", value
    assert value["state"]["topic"] == "Orchard scans"
    assert value["state"]["time"] == {"start": "2006", "end": "2014"}
    assert value["state"]["formats"]["include"] == ["CSV", "ODS"]
    assert value["state"]["formats"]["exclude"] == ["ZIP"]
    assert value["state"]["extensions"]["include"] == ["geojson"]
    assert value["state"]["extensions"]["exclude"] == ["pbf"]
    assert not disclosed(value)
    assert "mention_roles" not in value["plan"]


@pytest.mark.parametrize("file_role", ["optional", "not_condition"])
def test_inert_mentions_are_disclosed_without_literal_edits(api, file_role):
    value = typed_turn(
        api,
        "Orchard scans PDF 2014",
        {"topic": "Orchard scans", "formats": {"include": ["CSV"]}},
        [file_role, "not_time"],
        action="refine",
        topic=None,
    )
    assert value["status"] == "ok", value
    assert value["state"]["formats"]["include"] == ["CSV"]
    assert value["state"]["time"] is None
    assert "PDF" in disclosed(value)
    assert any("2014" in label for label in disclosed(value))


@pytest.mark.parametrize(
    ("query", "roles", "expected"),
    [
        (
            "Find orchard scans without .pbf",
            ["include_add"],
            "exclude_extension .pbf",
        ),
        ("Find orchard scans excluding 2014", ["single"], "2014"),
        ("Find orchard scans dated 2005-02-29", ["single"], "2005-02-29"),
        (
            "Find orchard scans from 2005-02-29 to 2013-02-29",
            ["start", "end"],
            "2005-02-29",
        ),
        (
            "Find orchard scans in .extensionwaytoolong",
            ["include_only"],
            ".extensionwaytoolong",
        ),
        ("Find orchard scans 2014", ["title"], "2014"),
    ],
)
def test_conflicting_slot_is_disclosed_without_an_inversion(
    api, query, roles, expected
):
    result = typed_turn(api, query, {}, roles, topic="Orchard scans")
    assert result["status"] == "ok", result
    assert result["state"]["time"] is None
    assert result["state"]["extensions"] is None
    assert any(expected in label for label in disclosed(result)), result


def test_previous_exclusion_survives_include_only(api):
    result = typed_turn(
        api,
        "Orchard scans that come in ODS",
        {
            "topic": "Orchard scans",
            "formats": {"include": ["CSV"], "exclude": ["PDF"]},
        },
        ["include_only"],
        action="refine",
        topic=None,
    )
    assert result["status"] == "ok", result
    assert result["state"]["formats"] == {
        "include": ["ODS"],
        "exclude": ["PDF"],
        "mode": "any",
    }


def test_slot_disclosure_mask_keeps_unslotted_wording():
    query = "orchards .xyz and 2012, .XYZ, at least 24 records"
    slots = SlotEdits.read(
        query, condition_mentions(query), role_map("include_add", "not_time")
    )
    state = SearchState(extensions=ExtensionCondition(include=["xyz"]))
    assert (
        slots.unassigned_text(state)
        == "orchards      and 2012,     , at least 24 records"
    )


def test_worker_caps_normalized_mentions_and_discloses_the_rest(api):
    query = "Tree surveys " + ", ".join(
        [".PBF", ".pbf", *(f".x{i}" for i in range(12))]
    )
    mentions = condition_mentions(query)
    assert len(mentions) == 12
    assert len(mentions[0].spans) == 2
    value = typed_turn(
        api,
        query,
        {},
        ["include_only", *(["not_condition"] * 11)],
        topic="Tree surveys",
    )
    assert value["state"]["extensions"]["include"] == ["pbf"]
    assert ".x11" in disclosed(value)


def test_overflow_discloses_missing_years_but_not_the_rescued_format(api):
    years = range(2001, 2015)
    query = "Tree surveys, " + ", ".join(map(str, years)) + ", PDF"
    value = typed_turn(api, query, {}, ["not_time"] * 12, topic="Tree surveys")
    assert value["status"] == "ok", value
    assert value["state"]["formats"]["include"] == ["PDF"]
    assert disclosed(value) == [f"period {year}" for year in years]


def test_overflow_date_disclosure_uses_committed_coverage():
    query = "Tree surveys " + ", ".join(
        [*(f".x{i}" for i in range(12)), "2006", "2008-02-29", "2005-02-29"]
    )
    slots = SlotEdits.read(
        query, condition_mentions(query), role_map(*(["not_condition"] * 12))
    )
    state = SearchState(time=Interval(start="2006", end="2006"))
    assert list(missing_roles(slots, state)) == [
        "2008 年 2 月 29 日",
        "2005-02-29",
    ]


@pytest.mark.parametrize(
    ("suffix_clause", "extensions"),
    [
        (" in csv, tsv or .zip", ["csv", "tsv", "zip"]),
        (", extensions csv or .zip", ["csv", "zip"]),
    ],
)
def test_mixed_extensions_share_the_same_facet(api, suffix_clause, extensions):
    value = typed_turn(
        api,
        f"Tree surveys{suffix_clause}",
        {},
        ["include_only", *(["include_add"] * (len(extensions) - 1))],
        topic="Tree surveys",
    )
    assert value["state"]["extensions"]["include"] == extensions
    assert value["state"]["formats"] is None
    assert value["notices"] == []


def test_coupled_dates_and_formats_keep_the_warning(api):
    value = typed_turn(
        api,
        "2004 CSV tree surveys and 2007 PDF tree surveys",
        {},
        ["single", "include_only", "single", "include_only"],
        topic="tree surveys",
    )
    assert value["state"]["time"] == {"start": "2004", "end": "2007"}
    assert value["state"]["formats"]["include"] == ["CSV", "PDF"]
    assert len(value["condition_choices"]) == 2
    assert not disclosed(value)


@pytest.mark.parametrize("field", ["include", "exclude"])
def test_withdrawal_wins_when_the_filter_exists(api, field):
    value = typed_turn(
        api,
        "No PDF filter anymore",
        {"topic": "Tree surveys", "formats": {field: ["PDF"]}},
        ["withdraw"],
        action="refine",
        topic=None,
    )
    assert value["state"]["formats"] is None
    assert not disclosed(value)


_ZH_TW_TIDE = "找 2007 到 2013 年的潮位資料，只要 PNG", "潮位資料"
_ZH_CN_TIDE = "找 2007 到 2013 年的潮位数据，只要 PNG", "潮位数据"
_EN_TIDE = (
    "Find tide gauge records from 2007 to 2013, only PNG",
    "Tide gauge records",
)


@pytest.mark.parametrize(
    ("initial", "followup", "role"),
    [
        (_ZH_TW_TIDE, "請撤銷只收 PNG 的規定", "include_only"),
        (_ZH_TW_TIDE, "PNG 的檔案格式限制請拿掉", "include_add"),
        (_ZH_TW_TIDE, "PNG 也行，各種檔案格式都可接受", "optional"),
        (_ZH_CN_TIDE, "撤掉仅限 PNG 的要求", "include_only"),
        (_ZH_CN_TIDE, "PNG 的文件格式限制请解除", "include_add"),
        (_ZH_CN_TIDE, "PNG 也行，其他文件格式也能接受", "include_add"),
        (_EN_TIDE, "Please lift the restriction to PNG", "include_add"),
        (
            _EN_TIDE,
            "The PNG file format restriction can be lifted",
            "include_only",
        ),
        (
            _EN_TIDE,
            "PNG is okay but any other file format works too",
            "include_add",
        ),
    ],
    ids=[
        f"{language}-{cue}"
        for language in ("zh-tw", "zh-cn", "en")
        for cue in ("leading-verb", "trailing-verb", "widening")
    ],
)
def test_format_withdrawal_preserves_committed_coverage(
    api, initial, followup, role
):
    query, topic = initial
    first = typed_turn(
        api, query, {}, ["start", "end", "include_only"], topic=topic
    )
    assert first["status"] == "ok", first
    previous = first["state"]
    assert previous["formats"]["include"] == ["PNG"]
    assert previous["time"] == {"start": "2007", "end": "2013"}

    api.backend.calls.clear()
    second = typed_turn(
        api,
        followup,
        previous,
        [role],
        action="refine",
        topic=None,
        decisions={
            "format": {
                "operation": "clear",
                "source": "turn",
                "text": followup,
            },
            "time": {
                "operation": "keep",
                "source": "previous",
                "text": "time",
            },
        },
    )
    assert second["status"] == "ok", second
    assert second["state"]["topic"] == topic
    assert second["state"]["time"] == previous["time"]
    assert second["state"]["formats"] is None
    assert not disclosed(second)


def test_later_withdrawal_wins_over_first_occurrence_of_format(api):
    query = "PNG is fine, but drop the PNG requirement and exclude SVG"
    time = {"start": "2007", "end": "2013"}
    result = typed_turn(
        api,
        query,
        {
            "topic": "Tide gauge records",
            "time": time,
            "formats": {"include": ["PNG"], "exclude": ["ZIP"]},
        },
        ["include_only", "exclude"],
        action="refine",
        topic=None,
        decisions={
            "format": {"operation": "relax", "source": "turn", "text": query}
        },
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == time
    assert result["state"]["formats"] == {
        "mode": "any",
        "include": [],
        "exclude": ["ZIP", "SVG"],
    }
    assert not disclosed(result)


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("Find clear PNG photos of coral reefs", "PNG"),
        ("Show trade CSV files", "CSV"),
        ("找清除 PNG 雜訊的影像資料", "PNG"),
        ("找清除 PNG 噪声的图像数据", "PNG"),
    ],
)
def test_format_topic_words_allow_new_inclusion(api, query, name):
    result = typed_turn(api, query, {}, ["include_only"], topic="Dataset")
    assert result["status"] == "ok", result
    assert result["state"]["formats"] == {
        "mode": "any",
        "include": [name],
        "exclude": [],
    }
    assert result["notices"] == []


@pytest.mark.parametrize(
    ("query", "name", "operation", "omitted"),
    [
        ("Show trade CSV files", "CSV", None, False),
        ("Show clear PNG scans", "PNG", None, False),
        ("也顯示清除 PNG 影像雜訊的資料", "PNG", None, False),
        ("Lift the PNG restriction", "PNG", "keep", True),
        ("Clear the PNG restriction", "PNG", "keep", True),
        ("解除 PNG 格式限制", "PNG", "set", True),
        ("清除 PNG 格式限制", "PNG", "set", True),
        (
            "Drop the PNG restriction. Actually no, only PNG",
            "PNG",
            "clear",
            False,
        ),
        ("取消 PNG 限制，還是只要 PNG", "PNG", "relax", False),
    ],
)
def test_format_withdrawal_requires_cue_and_planner_agreement(
    api, query, name, operation, omitted
):
    decision = {"operation": operation, "source": "turn", "text": query}
    result = typed_turn(
        api,
        query,
        {"topic": "Tide gauge", "formats": {"include": [name]}},
        ["include_only"],
        action="refine",
        topic=None,
        decisions={"format": decision} if operation else None,
    )
    assert result["status"] == "ok", result
    assert result["state"]["formats"]["include"] == [name]
    assert disclosed(result) == (
        [f"remove_included_format {name}"] if omitted else []
    )


@pytest.mark.parametrize("consumer", ["files", "format_members", "notices"])
@pytest.mark.parametrize(
    "query", ["Show clear PNG scans", "顯示清除 PNG 雜訊的檔案"]
)
def test_shared_format_cues_keep_catalogue_topic_words(consumer, query):
    if consumer == "files":
        plan = SimpleNamespace(formats="keep", topic=None)
        assert files.reconcile_formats(query, plan, None) == (None, ["PNG"])
    elif consumer == "format_members":
        assert format_members.turn_reading(query, None) == (
            {"PNG"},
            set(),
            set(),
        )
    else:
        state = SearchState(
            topic="Tide gauge", formats=FormatCondition(include=["PNG"])
        )
        assert stated_condition_labels(query, state, None, ()) == []


def test_withdrawal_beyond_slot_limit_is_not_a_missing_inclusion(api):
    clause = "PNG 的檔案格式限制請拿掉"
    query = ", ".join(map(str, range(2001, 2014))) + "。" + clause
    time = {"start": "2000", "end": "2013"}
    result = typed_turn(
        api,
        query,
        {"topic": "潮位資料", "time": time, "formats": {"include": ["PNG"]}},
        ["not_time"] * 12,
        action="refine",
        topic=None,
        decisions={
            "format": {"operation": "clear", "source": "turn", "text": clause}
        },
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == time
    assert result["state"]["formats"] is None
    assert not disclosed(result)


@pytest.mark.parametrize(
    "query",
    [
        "Please lift the spreadsheet restriction",
        "取消試算表格式限制",
    ],
)
def test_format_withdrawal_of_unsaved_alias_member_is_a_noop(api, query):
    result = typed_turn(
        api,
        query,
        {"topic": "Tide gauge", "formats": {"include": ["CSV"]}},
        ["include_add"],
        action="refine",
        topic=None,
    )
    assert result["state"]["formats"] is None
    assert result["notices"] == []


@pytest.mark.parametrize(
    ("query", "operation", "widens"),
    [
        ("Any other file format is fine too", "clear", True),
        ("其他文件格式也可以", "relax", True),
        ("Show clear scans", "clear", False),
        ("也顯示清除影像雜訊的資料", "relax", False),
    ],
)
def test_unnamed_format_widening_needs_its_own_clause(
    api, query, operation, widens
):
    time = {"start": "2007", "end": "2013"}
    previous = {
        "topic": "Tide gauge",
        "time": time,
        "formats": {"include": ["PNG"]},
    }
    result = typed_turn(
        api,
        query,
        previous,
        [],
        action="refine",
        topic=None,
        decisions={
            "format": {"operation": operation, "source": "turn", "text": query}
        },
    )
    assert result["state"]["time"] == time
    formats = result["state"]["formats"]
    assert (formats["include"] if formats else []) == (
        [] if widens else ["PNG"]
    )
    if widens:
        assert result["notices"] == []


@pytest.mark.parametrize(
    "query",
    [
        "Lift the PNG restriction for 2007 or use PDF for 2013",
        "解除 PNG 的限制於 2007 年，或用 PDF 查 2013 年",
    ],
)
def test_paired_condition_limit_cannot_restore_a_canceled_format(api, query):
    time = {"start": "2007", "end": "2013"}
    result = typed_turn(
        api,
        query,
        {
            "topic": "Tide gauge records",
            "time": time,
            "formats": {"include": ["PNG"]},
        },
        ["include_add", "start", "include_add", "end"],
        action="refine",
        topic=None,
        decisions={
            "format": {"operation": "relax", "source": "turn", "text": query}
        },
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == time
    assert result["state"]["formats"] is None
    assert result["notices"] == []
    assert [choice["format"] for choice in result["condition_choices"]] == [
        "PDF"
    ]


@pytest.mark.parametrize(
    "query",
    [
        "2004 CSV tree surveys and 2007 PDF tree surveys, drop ZIP",
        "2004 年 CSV 樹木調查和 2007 年 PDF 樹木調查，取消 ZIP 限制",
    ],
)
def test_unrelated_withdrawal_preserves_paired_choices(api, query):
    result = typed_turn(
        api,
        query,
        {"topic": "Tree surveys", "formats": {"exclude": ["ZIP"]}},
        ["single", "include_only", "single", "include_only", "withdraw"],
        action="refine",
        topic=None,
    )
    assert result["state"]["time"] == {"start": "2004", "end": "2007"}
    assert result["state"]["formats"] == {
        "mode": "any",
        "include": ["CSV", "PDF"],
        "exclude": [],
    }
    assert [c["format"] for c in result["condition_choices"]] == ["CSV", "PDF"]
    assert result["condition_warning"]
    assert result["notices"] == []


@pytest.mark.parametrize(
    ("query", "cleared"),
    [("Remove the 2014 year limit", True), ("Exclude 2014", False)],
)
def test_coverage_withdrawal_requires_cancellation(api, query, cleared):
    time = {"start": "2014", "end": "2014"}
    value = typed_turn(
        api,
        query,
        {"topic": "Tree surveys", "time": time},
        ["withdraw"],
        action="refine",
        topic=None,
    )
    assert value["state"]["time"] == (None if cleared else time)
    assert not any("exclude" in label for label in disclosed(value))
    assert bool(disclosed(value)) != cleared


@pytest.mark.parametrize(
    "query", ["Clear 2004–2007", "取消 2004 到 2007 年的限制"]
)
def test_range_withdrawal_keeps_base_notice(api, query):
    time = {"start": "2004", "end": "2007"}
    result = typed_turn(
        api,
        query,
        {"topic": "Orchard scans", "time": time},
        ["withdraw", "withdraw"],
        action="refine",
        topic=None,
    )
    assert result["state"]["time"] == time
    assert disclosed(result)


@pytest.mark.parametrize(
    "title", ["2004–2007 Orchard Atlas", "2004 到 2007 年果園圖集"]
)
def test_range_in_title_keeps_the_title_roles(api, title):
    result = typed_turn(api, title, {}, ["title", "title"], topic=title)
    assert result["state"]["time"] is None
    assert result["state"]["topic"] == title


@pytest.mark.parametrize("role", ["not_time", "single", "title"])
def test_lunar_reply_is_kept_as_unapplied_time(api, role):
    lunar = {"calendar": "lunar", "text": "農曆2024年正月初一"}
    value = typed_turn(
        api,
        "找樹木普查，農曆2024年正月初一",
        {},
        [role],
        topic="樹木普查",
        time=lunar,
    )
    assert value["state"]["time"] is None
    assert value["state"]["unapplied_time"] == lunar
    assert [item["code"] for item in value["notice_details"]["notices"]] == [
        "lunar_time_unapplied"
    ]


def test_different_worker_mentions_degrade_instead_of_applying_roles(api):
    with patch(
        "search.api.conversation.worker.condition_mentions",
        return_value=condition_mentions("Tree surveys in ZIP"),
    ):
        value = typed_turn(
            api,
            "Tree surveys in PDF",
            {},
            ["include_only"],
            topic="Tree surveys",
        )
    assert value["status"] == "degraded"
    assert value["reason"] == "plan_unavailable"
    assert value["state"]["formats"] is None


@pytest.mark.parametrize(
    ("query", "topic", "roles", "formats"),
    [
        ("Find 2014 orchard scans", "Orchard scans", ["start"], None),
        ("找 2014 年的果園影像", "果園影像", ["start"], None),
        (
            "Find 2014 orchard scans, CSV only",
            "Orchard scans",
            ["start", "include_only"],
            ["CSV"],
        ),
        (
            "找 2014 年的果園影像，只要 CSV",
            "果園影像",
            ["start", "include_only"],
            ["CSV"],
        ),
    ],
)
def test_bare_year_in_first_search_is_a_single_year(
    api, query, topic, roles, formats
):
    result = typed_turn(api, query, {}, roles, topic=topic)
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {"start": "2014", "end": "2014"}
    applied = result["state"]["formats"]
    assert (applied["include"] if applied else None) == formats
    assert not disclosed(result)


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("Change the period to 2014", "Orchard scans"),
        ("期間改成 2014 年", "果園影像"),
        ("Find orchard scans from archives but 2014 only", "Orchard scans"),
        ("找到 2014 年的果園影像", "果園影像"),
        ("找來自 2014 年的果園影像", "果園影像"),
        ("找来自 2014 年的果園影像", "果園影像"),
        ("看到 2014 年的果園影像", "果園影像"),
        ("查到 2014 年的果園影像", "果園影像"),
        ("得到 2014 年的果園影像", "果園影像"),
        ("收到 2014 年的果園影像", "果園影像"),
        ("Find orchard scans, data from 2014", "Orchard scans"),
        ("Orchard scans, from 2014", "Orchard scans"),
        ("Orchard scans, from archives in 2014", "Orchard scans"),
        ("Orchard scans, by agency in 2014", "Orchard scans"),
        ("Orchard scans, to find the 2014 data", "Orchard scans"),
        ("Orchard scans, beginning in early 2014", "Orchard scans"),
        ("Orchard scans, 2014 mentioned through the present", "Orchard scans"),
    ],
)
@pytest.mark.parametrize("role", ["start", "end"])
def test_bare_year_in_follow_up_replaces_both_endpoints(
    api, query, topic, role
):
    result = typed_turn(
        api,
        query,
        {"topic": topic, "time": {"start": "2007", "end": "2018"}},
        [role],
        action="refine",
        topic=None,
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {"start": "2014", "end": "2014"}
    assert result["state"]["topic"] == topic
    assert not disclosed(result)


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("Find 2014 orchard scans, until 2018", "Orchard scans"),
        ("找 2014 年的果園影像，涵蓋至 2018 年為止", "果園影像"),
    ],
)
def test_bare_year_and_separate_open_bound_do_not_form_a_range(
    api, query, topic
):
    result = typed_turn(api, query, {}, ["start", "end"], topic=topic)
    assert result["status"] == "ok", result
    assert result["state"]["time"] is None
    labels = disclosed(result)
    assert any(
        "2014" in label and not label.startswith("set_coverage_")
        for label in labels
    ), labels
    assert "set_coverage_end 2018" in disclosed(result)


@pytest.mark.parametrize(
    ("phrase", "side"),
    [
        ("2014 年起", "start"),
        ("2014 年之後", "start"),
        ("2014 年之前", "end"),
        ("2014 年以前", "end"),
        ("2014 年以後", "start"),
        ("2014 年後 半導體", "start"),
        ("截至 2014 年", "end"),
        ("since 2014", "start"),
        ("after 2014", "start"),
        ("before 2014", "end"),
        ("until 2014", "end"),
        ("through 2014", "end"),
        ("不早於 2014 年", "start"),
        ("不晚於 2014 年", "end"),
        ("no earlier than 2014", "start"),
        ("not before 2014", "start"),
        ("no later than 2014", "end"),
        ("not after 2014", "end"),
    ],
)
@pytest.mark.parametrize("role", ["single", "start", "end"])
def test_written_open_bound_grounds_role(api, phrase, side, role):
    result = typed_turn(
        api, f"Orchard scans, {phrase}", {}, [role], topic="Orchard scans"
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == dict.fromkeys(("start", "end")) | {
        side: "2014"
    }
    assert not disclosed(result)


@pytest.mark.parametrize(
    "phrase",
    [
        "到 2014 年",
        "至 2014 年",
        "直到 2014 年",
        "最晚到 2014 年",
        "2014 年底前",
        "to 2014",
        "till 2014",
        "by 2014",
        "pre-2014",
        "earlier than 2014",
        "ending in 2014",
        "2014 年以來",
        "自 2014 年",
        "從 2014 年",
        "自 2014 年以來",
        "最早 2014 年",
        "2014 年初以後",
        "starting 2014",
        "beginning in 2014",
        "post-2014",
        "later than 2014",
        "newer than 2014",
        "2014 to present",
        "2014-present",
        "2014 to date",
        "from 2014 on",
        "by the year 2014",
        "2014 up through the present",
        "2014 年到現在",
        "2014 年到现在",
        "2014 年至今天",
        "2014 年到目前",
        "starting from 2014",
        "start from 2014",
        "available from 2014",
        "2014 and newer",
        "2014 or older",
        "before the end of 2014",
        "since the start of 2014",
        "as late as 2014",
        "as early as 2014",
        "2014 and onward",
        "from 2014 and onwards",
        "2014 年及以後",
        "2014 年及以后",
        "2014 年（含）以後",
        "2014 年(含)以前",
        "2014 年或以後",
        "2014 年（含当年）以前",
        "2014 年（含）及以後",
        "2014 年或更早",
        "2014 and all later years",
        "2014 and subsequent years",
        "2014 年（不含）以後",
        "2014 年以降",
        "2014 年為起點",
        "2014 年，一直到現在",
        "2014年以及之后",
        "2014年及未来年份",
        "2014 年【含】以前",
        "2014 年或是更早",
        "from 2014 (exclusive) onward",
        "from 2014 right up to now",
        "2014 to the latest available year",
        "2014 or anything older",
    ],
)
@pytest.mark.parametrize("role", ["single", "start", "end"])
def test_bound_like_word_preserves_planner_role(api, phrase, role):
    result = typed_turn(
        api, f"Orchard scans, {phrase}", {}, [role], topic="Orchard scans"
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {
        side: "2014" if role in (side, "single") else None
        for side in ("start", "end")
    }


@pytest.mark.parametrize(
    "phrase",
    [
        "2014 年前後",
        "2014 年前半",
        "2014 年前半年",
        "2014 年後半",
        "2014 年後半年",
        "2014 年前三季",
        "2014 年前 3 個月",
        "before and after 2014",
        "2014 年前或後",
        "2014 年之前或之後",
        "2014 年之前還是之後",
        "before or after 2014",
    ],
)
@pytest.mark.parametrize("role", ["single", "start", "end"])
def test_compound_period_keeps_omission_notice(api, phrase, role):
    result = typed_turn(
        api, f"Orchard scans, {phrase}", {}, [role], topic="Orchard scans"
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] is None
    assert any("2014" in label for label in disclosed(result)), result


@pytest.mark.parametrize(
    "phrase",
    [
        "2004 到 2007",
        "2004–2007",
        "between 2004 and 2007",
        "2004 年至 2007 年",
    ],
)
@pytest.mark.parametrize("role", TIME_ROLES)
def test_written_range_grounds_both_endpoints(api, phrase, role):
    result = typed_turn(
        api,
        f"Orchard scans, {phrase}",
        {},
        [role, role],
        topic="Orchard scans",
    )
    assert result["status"] == "ok", result
    expected = (
        {"start": "2004", "end": "2007"}
        if role in {"start", "end", "single"}
        else None
    )
    assert result["state"]["time"] == expected
    if expected:
        assert not disclosed(result)


@pytest.mark.parametrize(
    ("phrase", "roles", "first", "last"),
    [
        ("2014 年上半年", ["single"], "01", "06"),
        ("2014 年下半年", ["single"], "07", "12"),
        ("January to June 2014", ["start", "end"], "01", "06"),
        ("July to December 2014", ["start", "end"], "07", "12"),
        ("2014 年 3 月到 6 月", ["start", "end"], "03", "06"),
        ("2014 年 3 月至 6 月", ["start", "end"], "03", "06"),
        ("2014 年 3 月–6 月", ["start", "end"], "03", "06"),
        ("March to June 2014", ["start", "end"], "03", "06"),
    ],
)
def test_exact_month_period_applies(api, phrase, roles, first, last):
    result = typed_turn(
        api, f"Orchard scans, {phrase}", {}, roles, topic="Orchard scans"
    )
    assert result["state"]["time"] == {
        "start": f"2014-{first}",
        "end": f"2014-{last}",
    }
    assert not disclosed(result)


def test_endpoint_roles_apply_a_range_and_an_open_bound(api):
    result = typed_turn(
        api,
        "Find garden inventories from 2004 to 2007 in .xyz",
        {},
        ["start", "end", "include_only"],
        topic="Garden inventories",
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {"start": "2004", "end": "2007"}
    assert result["state"]["extensions"]["include"] == ["xyz"]
    assert not disclosed(result)
    result = typed_turn(
        api,
        "Find orchard scans until 2014",
        {},
        ["end"],
        topic="Orchard scans",
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {"start": None, "end": "2014"}
    assert not disclosed(result)


def test_written_range_still_applies_with_a_year_in_the_title(api):
    result = typed_turn(
        api,
        'Find "2012 Orchard Atlas" records from 2004 to 2007',
        {},
        ["title", "start", "end"],
        topic="2012 Orchard Atlas",
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {"start": "2004", "end": "2007"}
    assert not disclosed(result)


def test_dotted_suffix_cannot_be_rescued_as_a_format(api):
    result = typed_turn(
        api,
        "Find orchard scans without .pdf",
        {},
        ["exclude"],
        topic="Orchard scans",
        formats={
            "include": {"mode": "any", "values": ["PDF"]},
            "exclude": "keep",
        },
    )
    assert result["status"] == "ok", result
    assert result["state"]["formats"] is None
    assert result["state"]["extensions"]["exclude"] == ["pdf"]
    assert not disclosed(result)


def test_absolute_title_can_coexist_with_relative_coverage(api):
    result = typed_turn(
        api,
        'Find "2012 Orchard Atlas" covering the past 2 years',
        {},
        ["title"],
        topic="2012 Orchard Atlas",
        time={
            "kind": "relative",
            "mode": "rolling",
            "unit": "year",
            "value": 2,
            "text": "past 2 years",
        },
    )
    assert result["status"] == "ok", result
    assert result["state"]["topic"] == "2012 Orchard Atlas"
    assert result["state"]["time"] is not None
    assert not disclosed(result)


def test_file_negation_does_not_apply_to_later_coverage(api):
    result = typed_turn(
        api,
        "Find orchard scans, excluding .pbf and covering 2004 to 2007",
        {},
        ["exclude", "start", "end"],
        topic="Orchard scans",
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {"start": "2004", "end": "2007"}
    assert result["state"]["extensions"]["exclude"] == ["pbf"]
    assert not disclosed(result)


@pytest.mark.parametrize(
    ("query", "role", "operand"),
    [
        ("Orchard scans, prefer .xyz", "include_add", ".xyz"),
        ("Orchard scans, only PDF", "not_condition", "PDF"),
        (
            "Orchard scans, drop PDF",
            "include_add",
            "remove_included_format PDF",
        ),
        ("Orchard scans, without PDF", "withdraw", "exclude_format PDF"),
        ("Orchard scans, move the coverage start to 2021", "single", "2021"),
    ],
)
def test_closed_guards_disclose_role_conflicts(api, query, role, operand):
    state = {
        "topic": "Orchard scans",
        "time": {"start": "2000", "end": "2010"},
    }
    result = typed_turn(api, query, state, [role], action="refine", topic=None)
    assert result["status"] == "ok", result
    assert result["state"]["time"] == state["time"]
    assert result["state"]["extensions"] is None
    assert result["state"]["formats"] is None
    assert any(operand in label for label in disclosed(result)), result


def test_refine_from_empty_state_cannot_apply_a_slot(api):
    result = typed_turn(
        api,
        "Orchard scans in ODS",
        {},
        ["include_add"],
        action="refine",
        topic=None,
    )
    assert result["status"] == "clarification_required"
    assert result["state"]["formats"] is None
    assert disclosed(result) == ["ODS"]


def test_slot_decisions_do_not_override_typed_edits(api):
    result = typed_turn(
        api,
        "Orchard scans, ODS, until 2012",
        {"topic": "Orchard scans", "time": {"start": "2003", "end": "2014"}},
        ["include_add", "end"],
        action="refine",
        topic=None,
        decisions={
            "format": {"operation": "keep", "source": "turn", "text": "ODS"},
            "time": {
                "operation": "keep",
                "source": "turn",
                "text": "until 2012",
            },
            "subject": {
                "operation": "keep",
                "source": "turn",
                "text": "Orchard scans",
            },
        },
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] == {"start": "2003", "end": "2012"}
    assert result["state"]["formats"]["include"] == ["ODS"]
    assert not disclosed(result)


def test_unresolved_relative_time_is_disclosed_alongside_inactive_title(api):
    result = typed_turn(
        api,
        'Find "2014 Garden Notes" covering this year',
        {},
        ["title"],
        topic="2014 Garden Notes",
        time={
            "kind": "relative",
            "mode": "calendar",
            "unit": "year",
            "value": 0,
            "text": "last year",
        },
    )
    assert result["status"] == "ok", result
    assert result["state"]["time"] is None
    assert "this year" in disclosed(result)
