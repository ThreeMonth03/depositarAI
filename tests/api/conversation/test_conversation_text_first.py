"""Exercise text-resolved roles with deliberately incorrect planner replies."""

import pytest

from search.api.conversation.mention_read import condition_mentions
from search.api.conversation.planner_schema import slotted_plan_schema
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.tests.test_conversation_mention_slots import api as api
from search.tests.test_conversation_mention_slots import typed_turn

pytestmark = [pytest.mark.web, pytest.mark.web_common]

TOPIC = "Tide gauge"
STATE = {"topic": TOPIC}
FORMATS = {"include": ["ODS", "PDF"], "exclude": ["ZIP", "PNG"]}
EXTENSIONS = {"include": ["csv"], "exclude": ["tar.gz"]}


def checked_turn(
    api, query, state, roles=(), *, previous_topic=TOPIC, **reply
):
    result = typed_turn(
        api,
        query,
        state,
        roles,
        **{"action": "refine", "topic": None, **reply},
    )
    assert result["status"] == "ok", result
    assert result["state"]["topic"] == previous_topic
    (retrieval,) = [p for op, p, _ in api.backend.calls if op == "retrieve"]
    for field in ("formats", "extensions", "time"):
        assert retrieval["conditions"].get(field) == result["state"][field]
    assert result["notices"] == []
    return result["state"]


@pytest.mark.parametrize(
    ("query", "formats", "roles"),
    [
        ("Exclude PDF and CSV", ["PDF", "CSV"], ["include_only"] * 2),
        ("排除 PDF 和 CSV", ["PDF", "CSV"], ["include_only"] * 2),
        ("PDF 不选", ["PDF"], ["include_only"]),
        ("Tide gauge without .pbf", [], ["include_add"]),
        (
            "Lift the PDF restriction, then exclude PDF",
            ["PDF"],
            ["include_only"],
        ),
    ],
)
def test_format_polarity(api, query, formats, roles):
    before = {**STATE, "formats": {"include": ["ODS", "PDF"]}}
    state = checked_turn(api, query, before, roles)
    assert state["formats"]["include"] == (
        ["ODS"] if formats else ["ODS", "PDF"]
    )
    assert state["formats"]["exclude"] == formats
    assert state["extensions"] == (
        None if formats else {"mode": "any", "include": [], "exclude": ["pbf"]}
    )


@pytest.mark.parametrize(
    "query",
    [
        "Not only PDF",
        "不只 PDF",
        "Whether or not PDF",
        "《排除 PDF》",
        'Read "Exclude PDF"',
        "Search CSV parsing tools",
        "Lift the PDF restriction",
    ],
)
def test_no_file_exclusion_enum_for_other_readings(query):
    schema = slotted_plan_schema(condition_mentions(query), query=query)
    for slot in (
        schema["$defs"].get("MentionRoles", {}).get("properties", {}).values()
    ):
        assert slot["properties"]["role"]["enum"] != ["exclude"]


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("Only SPSS system file", "SAV"),
        ("只要 SPSS 系統檔的", "SAV"),
        ("仅限 SPSS 系统文件", "SAV"),
        ("Compressed QGIS project only", "QGZ"),
        ("僅限 QGIS 壓縮專案", "QGZ"),
        ("仅限 QGIS 压缩项目", "QGZ"),
        ("Only MATLAB MAT-file", "MAT"),
        ("只要 MATLAB MAT 檔", "MAT"),
        ("仅限 MATLAB MAT 文件", "MAT"),
        ("Only PDF", "PDF"),
        ("僅限 CSV 的", "CSV"),
        ("仅限 ODS", "ODS"),
    ],
)
def test_only_format_recovers_subject_error(api, query, name):
    (mention,) = condition_mentions(query)
    assert mention.values == (name,)
    state = checked_turn(
        api,
        query,
        STATE,
        ["subject"],
        action="new_search",
        topic="Invented marine survey",
        decisions={
            "subject": {"operation": "set", "source": "turn", "text": query}
        },
    )
    assert state["formats"]["include"] == [name]
    schema = slotted_plan_schema((mention,), query=query)
    slot = schema["$defs"]["MentionRoles"]["properties"]["1"]
    assert slot["properties"]["role"]["enum"] == ["include_only"]


@pytest.mark.parametrize(
    "query", ["SPSS", "QGIS projects", "MATLAB", ".sav", ".qgz", ".mat"]
)
def test_software_alias_controls(query):
    assert all(m.field != "formats" for m in condition_mentions(query))


@pytest.mark.parametrize(
    "query", ["Only PDF tide gauges", "《Only PDF》", "只要 CSV 潮位資料"]
)
def test_condition_only_subject_controls(query):
    schema = slotted_plan_schema(condition_mentions(query), query=query)
    slots = schema["$defs"].get("MentionRoles", {}).get("properties", {})
    assert all(
        slot["properties"]["role"]["enum"] != ["include_only"]
        for slot in slots.values()
    )


def test_condition_only_pending_answer_keeps_ambiguous_role():
    schema = slotted_plan_schema(
        condition_mentions("Only PDF"), query="Only PDF", pending=True
    )
    assert (
        "subject"
        in schema["$defs"]["MentionRoles"]["properties"]["1"]["properties"][
            "role"
        ]["enum"]
    )


@pytest.mark.parametrize(
    ("query", "name", "includes", "excludes"),
    [
        ("Lift the PDF restriction", "PDF", ["ODS"], ["ZIP", "PNG"]),
        ("取消 PDF 格式限制", "PDF", ["ODS"], ["ZIP", "PNG"]),
        ("Stop excluding ZIP", "ZIP", ["ODS", "PDF"], ["PNG"]),
        ("撤銷 ZIP 的排除", "ZIP", ["ODS", "PDF"], ["PNG"]),
        ("撤销 ZIP 的排除", "ZIP", ["ODS", "PDF"], ["PNG"]),
        ("Stop excluding PDF", "PDF", ["ODS", "PDF"], ["ZIP", "PNG"]),
        ("Lift the PNG restriction", "PNG", ["ODS", "PDF"], ["ZIP", "PNG"]),
        ("Stop excluding CSV", "CSV", ["ODS", "PDF"], ["ZIP", "PNG"]),
        (
            "Exclude ZIP, then stop excluding ZIP",
            "ZIP",
            ["ODS", "PDF"],
            ["PNG"],
        ),
    ],
)
def test_named_withdrawal_scopes_group(api, query, name, includes, excludes):
    state = checked_turn(
        api,
        query,
        {**STATE, "formats": FORMATS},
        ["exclude"],
        decisions={
            "format": {"operation": "set", "source": "turn", "text": query}
        },
    )
    assert state["formats"]["include"] == includes, name
    assert state["formats"]["exclude"] == excludes


@pytest.mark.parametrize(
    ("query", "cleared"),
    [
        ("Keep the topic, lift format restrictions", "formats"),
        ("Keep the topic, any format is fine", "formats"),
        ("維持主題，檔案格式不拘", "formats"),
        ("维持主题，文件格式随意", "formats"),
        ('Keep the topic, "lift format restrictions"', None),
        ("Keep the topic, clear extensions", "extensions"),
    ],
)
def test_format_waiver_scope(api, query, cleared):
    before = {**STATE, "formats": FORMATS, "extensions": EXTENSIONS}
    state = checked_turn(
        api, query, before, formats="clear", extensions="keep"
    )
    for field in ("formats", "extensions"):
        assert state[field] == (
            None if cleared == field else {"mode": "any", **before[field]}
        )
