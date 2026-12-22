"""Exercise text-resolved roles with deliberately incorrect planner replies."""

import json

import pytest

from search.api.conversation.mention_read import condition_mentions
from search.api.retrieval.engine import RetrievalEngine
from tests.api.conversation.test_conversation_mention_slots import api as api
from tests.api.conversation.test_conversation_mention_slots import (
    capture_request,
    disclosed,
    role_map,
    typed_turn,
)

pytestmark = [pytest.mark.web, pytest.mark.web_common]

TOPIC = "Tide gauge"
STATE = {"topic": TOPIC}
FORMATS = {"include": ["ODS", "PDF"], "exclude": ["ZIP", "PNG"]}
EXTENSIONS = {"include": ["csv"], "exclude": ["tar.gz"]}


def role_enums(query, *, pending=None):
    raw, _ = capture_request(
        {"query": query, "state": STATE, "pending": pending}
    )
    definitions = json.loads(raw)["format"]["$defs"]
    slots = definitions.get("MentionRoles", {}).get("properties", {})
    return [slot["properties"]["role"]["enum"] for slot in slots.values()]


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
        ("Include PDF, then exclude PDF", ["PDF"], ["include_add"]),
        ("使用 PDF，然後排除 PDF", ["PDF"], ["include_add"]),
        ("Whether or not PDF, then exclude PDF", ["PDF"], ["optional"]),
        ("無論有沒有 PDF，然後排除 PDF", ["PDF"], ["optional"]),
        ("Tide gauge without PDF", ["PDF"], ["withdraw"]),
        ("Tide gauge without .pbf", [], ["include_add"]),
        (
            "Lift the PDF restriction, then exclude PDF",
            ["PDF"],
            ["include_only"],
        ),
    ],
)
@pytest.mark.parametrize("correct", [False, True])
def test_format_polarity(api, query, formats, roles, correct):
    if correct:
        roles = ["exclude"] * len(roles)
    assert role_enums(query) == [["exclude"]] * len(roles)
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
    "query", ["Exclude PDF, then include PDF", "排除 PDF，然後使用 PDF"]
)
@pytest.mark.parametrize("role", ["exclude", "include_add"])
def test_last_format_clause_includes(api, query, role):
    assert role_enums(query) == [["include_add", "include_only"]]
    state = checked_turn(api, query, {**STATE, "formats": FORMATS}, [role])
    assert state["formats"] == {"mode": "any", **FORMATS}


@pytest.mark.parametrize("role", ["optional", "include_add"])
@pytest.mark.parametrize(
    ("query", "notice"),
    [
        ("要不要 PDF", ["exclude_format PDF"]),
        ("不要排除 PDF", ["exclude_format PDF"]),
        ("不要限制 PDF", ["exclude_format PDF"]),
        ("With or without PDF", ["exclude_format PDF"]),
        ("Can't do without PDF", ["exclude_format PDF"]),
        ("Not only PDF", []),
    ],
)
def test_ambiguous_format_polarity_keeps_base_notice(api, query, role, notice):
    assert ["exclude"] not in role_enums(query)
    result = typed_turn(
        api,
        query,
        {**STATE, "formats": FORMATS},
        [role],
        action="refine",
        topic=None,
    )
    assert result["state"]["formats"] == {"mode": "any", **FORMATS}
    assert disclosed(result) == notice


@pytest.mark.parametrize(
    "query",
    [
        "不只 PDF",
        "Whether or not PDF",
        "《排除 PDF》",
        'Read "Exclude PDF"',
        "Search CSV parsing tools",
        "Lift the PDF restriction",
    ],
)
def test_no_file_exclusion_enum_for_other_readings(query):
    assert ["exclude"] not in role_enums(query)


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("Only SPSS system file", "SAV"),
        ("只要 SPSS 系統檔的", "SAV"),
        ("仅限 SPSS 系统文件", "SAV"),
        ("Compressed QGIS project only", "QGZ"),
        ("僅限 QGIS 壓縮專案", "QGZ"),
        ("僅限壓縮的 QGIS 專案", "QGZ"),
        ("仅限 QGIS 的压缩项目", "QGZ"),
        ("仅限 QGIS 压缩项目", "QGZ"),
        ("Only MATLAB MAT-file", "MAT"),
        ("只要 MATLAB MAT 檔", "MAT"),
        ("仅限 MATLAB MAT 文件", "MAT"),
        ("Only PDF", "PDF"),
        ("僅限 CSV 的", "CSV"),
        ("仅限 ODS", "ODS"),
    ],
)
@pytest.mark.parametrize("correct", [False, True])
def test_only_format_recovers_subject_error(api, query, name, correct):
    (mention,) = condition_mentions(query)
    assert mention.values == (name,)
    assert role_enums(query) == [["include_only"]]
    state = checked_turn(
        api,
        query,
        STATE,
        ["include_only" if correct else "subject"],
        action="refine" if correct else "new_search",
        topic=None if correct else "Invented marine survey",
        decisions=None
        if correct
        else {
            "subject": {"operation": "set", "source": "turn", "text": query}
        },
    )
    assert state["formats"]["include"] == [name]


@pytest.mark.parametrize(
    "query", ["SPSS", "QGIS projects", "MATLAB", ".sav", ".qgz", ".mat"]
)
def test_software_alias_controls(query):
    assert all(m.field != "formats" for m in condition_mentions(query))


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("Only PDF canal repairs", "canal repairs"),
        ("《Only PDF: Canal repairs》", "Only PDF: Canal repairs"),
        ("只要 CSV 河道維護資料", "河道維護"),
    ],
)
def test_condition_only_subject_controls(api, query, topic):
    assert ["include_only"] not in role_enums(query)
    result = typed_turn(
        api,
        query,
        STATE,
        ["include_only"] * len(condition_mentions(query)),
        action="new_search",
        topic=topic,
    )
    assert result["status"] == "ok", result
    assert result["state"]["topic"] == topic


def test_condition_only_pending_answer_keeps_ambiguous_role(api):
    pending = "Find canal repairs in PDF or CSV"
    (roles,) = role_enums("Only PDF", pending=pending)
    assert "subject" in roles
    result = typed_turn(
        api,
        "Only PDF",
        STATE,
        ["subject"],
        pending=pending,
        action="refine",
        topic=None,
    )
    assert result["status"] == "ok", result
    assert result["state"]["formats"] is None
    assert any(
        p["pending"] == pending
        for op, p, _ in api.backend.calls
        if op == "conversation_plan"
    )


@pytest.mark.parametrize(
    ("query", "includes", "excludes"),
    [
        ("Lift the PDF restriction", ["ODS"], ["ZIP", "PNG"]),
        ("取消 PDF 格式限制", ["ODS"], ["ZIP", "PNG"]),
        ("Stop excluding ZIP", ["ODS", "PDF"], ["PNG"]),
        ("撤銷 ZIP 的排除", ["ODS", "PDF"], ["PNG"]),
        ("撤销 ZIP 的排除", ["ODS", "PDF"], ["PNG"]),
        ("Stop excluding PDF", ["ODS", "PDF"], ["ZIP", "PNG"]),
        ("Lift the PNG restriction", ["ODS", "PDF"], ["ZIP"]),
        ("取消 PNG 格式限制", ["ODS", "PDF"], ["ZIP"]),
        (
            "Exclude ZIP, then stop excluding ZIP",
            ["ODS", "PDF"],
            ["PNG"],
        ),
    ],
)
@pytest.mark.parametrize("role", ["exclude", "withdraw"])
def test_named_withdrawal_scopes_group(api, query, includes, excludes, role):
    state = checked_turn(
        api,
        query,
        {**STATE, "formats": FORMATS},
        [role],
        decisions={
            "format": {
                "operation": "relax" if role == "withdraw" else "set",
                "source": "turn",
                "text": query,
            }
        },
    )
    assert state["formats"]["include"] == includes
    assert state["formats"]["exclude"] == excludes


@pytest.mark.parametrize(
    ("query", "cleared"),
    [
        ("Keep the topic, lift format restrictions", "formats"),
        ("Keep the topic, any format is fine", "formats"),
        ("維持主題，檔案格式不拘", "formats"),
        ("维持主题，文件格式随意", "formats"),
        ("維持主題，格式不拘", "formats"),
        ("維持主題，什麼格式都行", "formats"),
        ("維持主題，不限格式", "formats"),
        ("Keep the topic, any format works", "formats"),
        ("Keep the topic, format doesn't matter", "formats"),
        ('Keep the topic, "lift format restrictions"', None),
        ("Keep the topic, clear extensions", "extensions"),
    ],
)
@pytest.mark.parametrize("operation", ["keep", "clear"])
def test_format_waiver_scope(api, query, cleared, operation):
    before = {**STATE, "formats": FORMATS, "extensions": EXTENSIONS}
    state = checked_turn(
        api, query, before, formats=operation, extensions="keep"
    )
    for field in ("formats", "extensions"):
        assert state[field] == (
            None if cleared == field else {"mode": "any", **before[field]}
        )


@pytest.mark.parametrize(
    ("query", "target", "action"),
    [
        ("那地下水補注呢？", "地下水補注", "clarify"),
        ("那么地下水补给呢？", "地下水补给", "refine"),
        ("What about groundwater recharge?", "groundwater recharge", "refine"),
        ("How about groundwater?", "groundwater", "new_search"),
        ("改為查河川潮位", "河川潮位", "refine"),
        ("改为查河川潮位", "河川潮位", "new_search"),
        ("改為搜尋地下水補注", "地下水補注", "refine"),
        ("改为搜索地下水补给", "地下水补给", "refine"),
        ("改为查询河川潮位", "河川潮位", "refine"),
        ("改為查詢河川潮位", "河川潮位", "refine"),
        ("改成查河川潮位", "河川潮位", "refine"),
        ("改为搜寻河川潮位", "河川潮位", "refine"),
        ("Switch to tidal gauge repair", "tidal gauge repair", "refine"),
        (
            "Find tidal gauge repair instead",
            "tidal gauge repair",
            "new_search",
        ),
    ],
)
@pytest.mark.parametrize("correct", [False, True])
def test_explicit_topic_switch(api, query, target, action, correct):
    before = {
        "topic": "潮位" if "潮位" in query else "tidal gauge",
        "formats": FORMATS,
    }
    proposal = target
    if query.startswith("那"):
        proposal = None
    elif "about" in query:
        proposal = before["topic"]
    reason = "missing_topic" if action == "clarify" and not correct else "none"
    state = checked_turn(
        api,
        query,
        before,
        previous_topic=target,
        action="new_search" if correct else action,
        reason=reason,
        topic=target if correct else proposal,
    )
    assert state["formats"] is None


@pytest.mark.parametrize(
    ("query", "target", "place"),
    [
        (
            "What about groundwater recharge in Tainan in 2024 as CSV?",
            "groundwater recharge",
            "Tainan",
        ),
        ("那麼臺南 2024 年的地下水補注 CSV 呢？", "地下水補注", "臺南"),
    ],
)
@pytest.mark.parametrize("correct", [False, True])
def test_question_switch_keeps_written_conditions(
    api, monkeypatch, query, target, place, correct
):
    monkeypatch.setattr(RetrievalEngine, "supports_place", True)
    result = typed_turn(
        api,
        query,
        {**STATE, "formats": FORMATS},
        ["single", "include_only"],
        action="new_search" if correct else "refine",
        topic=target if correct else None,
        decisions={
            "place": {"operation": "set", "source": "turn", "text": place}
        },
    )
    assert result["status"] == "ok", result
    assert result["notices"] == []
    state = result["state"]
    assert state["topic"] == target
    assert state["place"] == "prefer:67000"
    assert state["time"] == {"start": "2024", "end": "2024"}
    assert state["formats"]["include"] == ["CSV"]
    assert state["formats"]["exclude"] == []


@pytest.mark.parametrize(
    "query",
    [
        "What about those?",
        "What about Tide gauge?",
        "How about monthly?",
        "What about PDF?",
        "那 2013 年呢？",
        "What about last year?",
        "那麼去年呢？",
        "那臺南呢？",
        "What about Taipei?",
        "What about the second one?",
        "What about how many results?",
        "How about earlier?",
        "What about more?",
        "What about the licence?",
        "What about its publisher?",
        "What about format?",
        "那麼更早的呢？",
        "那麼格式呢？",
        "那麼授權呢？",
        "那麼第一個呢？",
        "那這筆呢？",
    ],
)
def test_question_switch_requires_distinct_subject(api, query):
    mentions = condition_mentions(query)
    api.use_model_output(
        action="refine",
        topic=None,
        mention_roles=role_map(
            *("title" if m.field == "time" else "subject" for m in mentions)
        ),
    )
    result = api.send(query=query, state=STATE).json()
    if result["status"] == "ok":
        assert result["state"]["topic"] == TOPIC
    else:
        assert result["status"] in {"clarification_required", "rejected"}
        assert all(op != "retrieve" for op, _, _ in api.backend.calls)


def test_question_switch_supersedes_stale_pending(api):
    pending = "Find embankment repairs in 2021 or 2022"
    state = checked_turn(
        api,
        "What about groundwater recharge?",
        {**STATE, "formats": FORMATS},
        previous_topic="groundwater recharge",
        pending=pending,
        action="clarify",
        reason="missing_topic",
    )
    assert state["formats"] is state["time"] is None
    (payload,) = [
        p for op, p, _ in api.backend.calls if op == "conversation_plan"
    ]
    assert payload["pending"] == pending


@pytest.mark.parametrize(
    ("query", "field", "expected"),
    [
        (
            "改为查 PDF",
            "formats",
            {"mode": "any", "include": ["PDF"], "exclude": []},
        ),
        ("改为查 2021 年", "time", {"start": "2021", "end": "2021"}),
    ],
)
def test_switch_operand_can_refine_a_condition(api, query, field, expected):
    api.use_model_output(
        action="new_search",
        topic="Invented marine survey",
        mention_roles={
            "1": {"role": "single" if field == "time" else "include_only"}
        },
    )
    result = api.send(
        query=query, state={**STATE, "extensions": EXTENSIONS}
    ).json()
    assert result["status"] == "ok", result
    state = result["state"]
    assert state["topic"] == TOPIC
    assert state["extensions"] == {"mode": "any", **EXTENSIONS}
    assert state[field] == expected
    if field == "time":
        expected = {"start": "2021-01-01", "end": "2021-12-31"}
    (retrieval,) = [p for op, p, _ in api.backend.calls if op == "retrieve"]
    assert retrieval["conditions"].get(field) == expected
    assert result["notices"] == []


@pytest.mark.parametrize(
    "query",
    [
        "What about groundwater recharge?",
        "那麼地下水補注呢？",
    ],
)
@pytest.mark.parametrize("reason", ["unsafe", "off_topic"])
@pytest.mark.parametrize("scope_search", [False, True])
def test_question_switch_preserves_rejections(
    api, query, reason, scope_search
):
    api.backend.scope = {
        "decision": "search" if scope_search else "out_of_scope"
    }
    api.use_model_output(action="reject", reason=reason, topic=None)
    value = api.send(query=query, state=STATE).json()
    assert (value["status"], value["reason"]) == (
        "rejected",
        reason if scope_search else "off_topic",
    )
    operations = [op for op, _, _ in api.backend.calls]
    assert ("conversation_plan" in operations) == scope_search
    assert "retrieve" not in operations
