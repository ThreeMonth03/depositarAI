"""Exercise the two private senders against the readers shipped with them."""

import asyncio
import json
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pydantic_core import SchemaValidator, ValidationError
from pydantic_core import core_schema as core

from depositarai.api.conversation.app import _respond
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.notice_codes import (
    coded,
    notice_details,
)
from depositarai.api.conversation.wire.public_replies import (
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_replies import (
    OVERVIEW_PUBLISHER_HEADER,
    TURN_CONTRACT_HEADER,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    TurnRequest,
)
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.http_server.views import JSONRenderer
from depositarai.transport.version import (
    ALTERNATIVES_VERSION,
    CONVERSATION_CONTRACT_VERSION,
    COUNT_SELECTION_VERSION,
    OLDEST_VERSION,
    OVERVIEW_FIELDS_VERSION,
    PLACE_CHOICES_VERSION,
    REMOVAL_OFFERS_VERSION,
    RESULT_NOTE_VERSION,
    SUPPORTED_CONTRACTS,
    TURN_LOCALE_VERSION,
)
from depositarai.website_backend import upstream as api
from depositarai.website_backend.public_reply import browser_turn
from depositarai.website_backend.session_status import session_status
from depositarai.website_backend.sessions import (
    SavedReply,
    Session,
    SessionError,
    Sessions,
)
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.turn import _project_result, _settle
from depositarai.website_backend.upstream import Upstream, UpstreamError
from depositarai.website_backend.user_turn import (
    UserTurn,
    upstream_turn,
    user_turn,
)
from scripts.ci.source.freeze_contract import SCHEMAS, reader_schema
from tests.support.web_support import SETTINGS, plain_search

from .search_replies import full_search_reply, recovery_request

QUESTIONS = Path(__file__).parents[2] / "web/tests/question-texts.json"


@pytest.mark.parametrize(
    ("part", "count", "suffix", "status"),
    json.loads(QUESTIONS.read_text("utf-8")),
)
def test_question_limits(part: str, count: int, suffix: str, status: str):
    raw = part * count + suffix
    if status == "ready":
        turn = user_turn({"version": 0, "query": raw})
        assert isinstance(turn, UserTurn)
        assert turn.query == TurnRequest(query=raw).query
        assert TurnRequest(query=turn.query).query == turn.query
    else:
        with pytest.raises(ValidationError):
            user_turn({"version": 0, "query": raw})
        with pytest.raises(ValidationError):
            TurnRequest(query=raw)


def _read(version):
    return json.loads((SCHEMAS / f"{version}.json").read_text())


def _changes(old, new, path=""):
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(old.keys() | new.keys()):
            child = f"{path}.{key}" if path else key
            if key not in old or key not in new:
                yield child
            else:
                yield from _changes(old[key], new[key], child)
    elif type(old) is not type(new) or old != new:
        yield path


def test_turn_uses_one_version_and_one_margin(monkeypatch):
    clock = 0
    calls = []
    limits = []
    info = {
        "conversation_contract_version": 32,
        "catalog_manifest_sha256": "b" * 64,
        "eligibility": {"sha256": "c" * 64},
    }

    def handle(request):
        nonlocal clock
        calls.append(request.method)
        if request.method == "GET":
            clock += 2
            return httpx.Response(200, json=info)
        assert "locale" not in json.loads(request.content)
        clock += 119
        return httpx.Response(200, json=full_search_reply().model_dump())

    factory = httpx.AsyncClient

    def client(**kwargs):
        limits.append(kwargs["timeout"].read)
        return factory(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(api, "monotonic", lambda: clock)
    monkeypatch.setattr(api, "read_secret", lambda _: "a" * 64)
    monkeypatch.setattr(api.httpx, "AsyncClient", client)
    upstream = Upstream(SETTINGS)

    async def run():
        async with api.turn_budget():
            before = await upstream.catalog_snapshot()
            await upstream.turn({"query": "Rain", "locale": "en"})
            assert before == ("b" * 64, "c" * 64)
            assert await upstream.catalog_snapshot() == before

    asyncio.run(run())
    assert calls == ["GET", "POST", "GET"]
    assert limits == [5, 122, 1]


def test_private_contract_is_frozen():
    expected = {f"{v}.json" for v in SUPPORTED_CONTRACTS}
    actual = {path.name for path in SCHEMAS.glob("*.json")}
    message = (
        "Raise the contract number with a new CHANGES entry in "
        "transport/version.py. Run python -m scripts.ci.source.freeze_contract"
        " to freeze the new file. Remove files for unsupported numbers."
    )
    assert actual == expected, message
    current = CONVERSATION_CONTRACT_VERSION
    changes = list(_changes(_read(current), reader_schema()))
    assert not changes, f"Contract {current}: {', '.join(changes)}. {message}"


def _object(node):
    if "properties" in node:
        required = node.get("required", ())
        fields = {
            name: core.typed_dict_field(
                _model(value), required=name in required
            )
            for name, value in node["properties"].items()
        }
        assert node["additionalProperties"] is False
        return core.typed_dict_schema(fields, extra_behavior="forbid")
    values = node.get("additionalProperties", True)
    keys = node.get("propertyNames", {})
    return core.dict_schema(_model(keys), _model(values))


def _unique(values):
    if len(set(values)) != len(values):
        raise ValueError("duplicate items")
    return values


def _array(node):
    items = core.list_schema(
        _model(node.get("items", True)),
        min_length=node.get("minItems"),
        max_length=node.get("maxItems"),
    )
    if node.get("uniqueItems"):
        return core.no_info_after_validator_function(_unique, items)
    return items


def _model(node):
    """Compile the Pydantic JSON schema subset into strict core models."""
    if node is True or node == {}:
        return core.any_schema()
    if "$ref" in node:
        return core.definition_reference_schema(node["$ref"])
    if "const" in node or "enum" in node:
        return core.literal_schema(node.get("enum", [node.get("const")]))
    if "discriminator" in node:
        tag = node["discriminator"]
        choices = {
            key: core.definition_reference_schema(ref)
            for key, ref in tag["mapping"].items()
        }
        return core.tagged_union_schema(choices, tag["propertyName"])
    if "anyOf" in node:
        return core.union_schema([_model(item) for item in node["anyOf"]])
    kind = node["type"]
    if kind == "object":
        return _object(node)
    if kind == "array":
        return _array(node)
    if kind == "string":
        return core.str_schema(
            min_length=node.get("minLength"),
            max_length=node.get("maxLength"),
            pattern=node.get("pattern"),
        )
    if kind in ("integer", "number"):
        number = core.int_schema if kind == "integer" else core.float_schema
        return number(ge=node.get("minimum"), le=node.get("maximum"))
    return {"null": core.none_schema, "boolean": core.bool_schema}[kind]()


@cache
def _reader(version, name):
    definitions = [
        {**_model(node), "ref": f"#/$defs/{key}"}
        for key, node in _read(version)["$defs"].items()
    ]
    root = core.definition_reference_schema(f"#/$defs/{name}")
    return SchemaValidator(core.definitions_schema(root, definitions))


def _validate(version, name, data):
    try:
        _reader(version, name).validate_python(data, strict=True)
    except ValidationError as error:
        paths = [
            ".".join(str(part) for part in item["loc"] if part != "typed-dict")
            for item in error.errors()
        ]
        raise AssertionError(f"{version} {name}: {', '.join(paths)}") from None


def _replies():
    search = full_search_reply()
    yield search
    example = {
        "dataset_id": search.search.cards[0].dataset_id,
        "title": "Rain",
        "url": search.search.cards[0].url,
        "resource_formats": ["PDF"],
        "temporal_coverage": search.search.cards[0].temporal_coverage,
        "licence": {"id": "cc-by"},
    }
    yield TurnResponse.model_validate(
        {
            **search.model_dump(),
            "comparison_visible_count": None,
            "search": {
                **search.search.model_dump(),
                "cards": [],
                "candidate_count": 0,
                "facets": {},
                "more_relevant": None,
                "filter_suggestions": [
                    {
                        "group": "formats_include",
                        "count": 1,
                        "example": example,
                    }
                ],
            },
        }
    )
    access = {"file_access": {"include": ["available"]}}
    yield TurnResponse.model_validate(
        {
            **search.model_dump(),
            "state": {"topic": search.state.topic, **access},
            "changes": {"kept": access, "added": {}, "removed": {}},
            "plan": {
                **search.plan.model_dump(),
                "file_access": {
                    "include": {"mode": "any", "values": ["available"]},
                    "exclude": "keep",
                },
            },
            "search": {
                **search.search.model_dump(),
                "applied_conditions": access,
                "parsed_conditions": access,
                "facets": {
                    "file_access": [{"value": "available", "count": 1}]
                },
                "alternatives": {"file_access": ["on_request"]},
                "filter_suggestions": [
                    {"group": "file_access_include", "count": 1}
                ],
                "cards": [
                    {
                        **search.search.cards[0].model_dump(),
                        "time_relation": None,
                        "format_match": None,
                        "condition_parts": {"file_access": "match"},
                    }
                ],
            },
        }
    )
    fields = {"state": search.state, "revision": search.revision}
    yield TurnResponse(
        status="degraded",
        message=coded("degraded", "Plain search"),
        search=plain_search(),
        retrieval_text=search.retrieval_text,
        **fields,
    )
    yield TurnResponse(
        status="rejected",
        reason="distress",
        message="Help",
        log_without_question=True,
        **fields,
    )
    for status in ("ok", "clarification_required"):
        yield TurnResponse(
            status=status,
            reason="catalog_count",
            message="Count",
            count_selection=CountSelection(
                scope=SearchState(browse=True),
                forms=[],
                reference=False,
                quoted=[],
                basis="",
                lang=1,
                kind="years",
                translation_failed=True,
                added_fields=["formats"],
            )
            if status == "ok"
            else None,
            **fields,
        )
    yield TurnResponse(
        status="ok",
        reason="agent_answer",
        message="Answer",
        answer={
            "agent": "catalog",
            "title": {"zh": "資料", "en": "Data"},
            "displays": [{"kind": "text", "text": "Example"}],
        },
        **fields,
    )
    yield TurnResponse(
        status="clarification_required",
        reason="missing_topic",
        message="Which topic?",
        **fields,
    )
    yield TurnResponse(
        status="ok",
        reason="earlier_search",
        message="Earlier search",
        plan={
            "action": "ask_about_earlier_search",
            "earlier_search": 1,
            "record_rank": None,
        },
        **fields,
    )
    yield TurnResponse(
        status="clarification_required",
        reason="missing_topic",
        message=coded(
            "ambiguous_place",
            "Which place?",
            value="Town",
            options=["A", "B"],
            codes=["10002", "10004"],
            count=2,
        ),
        state={
            "topic": "Rain",
            "place_choices": {
                "Town": {
                    "topic": "Rain",
                    "areas": ["county:10002", "county:10004"],
                }
            },
        },
        revision=search.revision,
    )
    yield OverviewResponse(
        status="ok",
        output_language="en",
        revision=search.revision,
        sentences=[
            {"text": "Water levels", "sources": [1], "field": "title"},
            {
                "text": "Depths",
                "sources": [1],
                "field": "column",
                "resource_id": "11111111-1111-4111-8111-111111111111",
            },
        ],
    )


def _sent(reply, version=None):
    headers = {OVERVIEW_PUBLISHER_HEADER: "1"}
    if version is not None:
        headers[TURN_CONTRACT_HEADER] = str(version)
    return json.loads(JSONRenderer().render(_respond(reply, headers).data))


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_replies_reach_the_frozen_reader(version):
    for reply in _replies():
        sent = _sent(reply, version)
        _validate(version, type(reply).__name__, sent)
        if isinstance(reply, OverviewResponse):
            assert sent["sentences"][1].get("resource_id") == (
                reply.sentences[1].resource_id
                if version >= OVERVIEW_FIELDS_VERSION
                else None
            )
            assert sent.get("output_language") == (
                "en" if version >= OVERVIEW_FIELDS_VERSION else None
            )


@pytest.mark.parametrize("group,count", [("formats_include", 21), ("all", 7)])
def test_empty_search_offers_reach_contract_38_and_later(group, count):
    reply = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and not item.search.cards
    )
    offer = {"group": group, "count": count}
    data = reply.model_dump()
    data["search"]["filter_suggestions"] = [offer]
    reply = TurnResponse.model_validate(data)
    for version in SUPPORTED_CONTRACTS:
        sent = _sent(reply, version)
        _validate(version, "TurnResponse", sent)
        assert sent["search"].get("filter_suggestions") == (
            [offer] if version >= REMOVAL_OFFERS_VERSION else None
        )


def _page(sent, *, current=False):
    value = {
        "version": 1,
        "result": sent,
        "context_used": {"reference_date": "2026-01-01", "timezone": "UTC"},
    }
    return browser_turn(value, SETTINGS.key_file, current=current)["result"]


def _with_alternatives():
    return next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and item.search.alternatives
    )


def test_removal_offers_keep_examples_and_large_counts():
    data = _with_alternatives().model_dump()
    search = data["search"]
    (offer,) = search["filter_suggestions"]
    card = search["cards"][0]
    offer["example"] = {
        key: card[key]
        for key in (
            "dataset_id",
            "title",
            "url",
            "resource_formats",
            "temporal_coverage",
            "licence",
        )
    }
    with pytest.raises(ValidationError, match="invalid filter suggestions"):
        TurnResponse.model_validate(data)
    offer["example"]["dataset_id"] = "00000000-0000-4000-8000-000000000001"
    for count in (1, 21):
        offer["count"] = count
        reply = TurnResponse.model_validate(data)
        for version in SUPPORTED_CONTRACTS:
            sent = _sent(reply, version)
            _validate(version, "TurnResponse", sent)
            if version >= REMOVAL_OFFERS_VERSION:
                assert sent["search"]["filter_suggestions"] == [offer]


def test_alternatives_reach_only_readers_that_know_them():
    reply = _with_alternatives()
    for version in SUPPORTED_CONTRACTS:
        search = _sent(reply, version)["search"]
        assert search.get("alternatives") == (
            reply.search.alternatives
            if version >= ALTERNATIVES_VERSION
            else None
        )
    data = reply.model_dump()
    for current in (False, True):
        shown = _page(data, current=current)["search"]
        assert shown.get("alternatives") == (
            reply.search.alternatives if current else None
        )
        assert shown["facets"] == data["search"]["facets"]


def test_tight_reply_keeps_cards_and_selected_labels_before_alternatives():
    reply = _with_alternatives()
    full = _sent(reply, ALTERNATIVES_VERSION)
    del full["search"]["alternatives"]
    with patch(
        "depositarai.api.conversation.app.turn_response_budget",
        return_value=len(JSONRenderer().render(full)),
    ):
        assert _sent(reply, ALTERNATIVES_VERSION) == full


@pytest.mark.parametrize(
    "labels", [["available"], ["on_request", "on_request"], [" "], ["x"] * 32]
)
def test_invalid_alternatives_cannot_replace_counted_choices(labels):
    data = _with_alternatives().model_dump()
    data["search"]["alternatives"]["file_access"] = labels
    with pytest.raises(ValidationError):
        TurnResponse.model_validate(data)


def test_only_pages_with_removal_offers_show_four_suggestions():
    result = next(
        item.model_dump()
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and not item.search.cards
    )
    search = result["search"]
    search["filter_suggestions"] = [
        {"group": group, "count": count}
        for group, count in zip(
            ("formats_include", "time", "place", "language_include"),
            (21, 4, 3, 2),
            strict=True,
        )
    ]
    for conditions in (
        result["state"],
        search["parsed_conditions"],
        search["applied_conditions"],
    ):
        conditions.update(place="county:10002", language={"include": ["eng"]})
    reply = TurnResponse.model_validate(result)
    for current in (False, True):
        shown = _page(reply.model_dump(), current=current)["search"]
        assert shown.get("filter_suggestions") == (
            search["filter_suggestions"] if current else None
        )


@pytest.mark.parametrize("eligible", [True, False, None])
def test_recovery_checks_only_offers_with_examples(eligible):
    result = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and not item.search.cards
    )
    saved = SavedReply(
        revision=result.revision,
        result=result.model_dump(),
        context_used={"reference_date": "2026-01-01", "timezone": "UTC"},
    )
    offers = saved.result["search"]["filter_suggestions"]
    offers.append({"group": "time", "count": 1})
    example = offers[0]["example"]
    if eligible is None:
        example.pop("dataset_id")
    request = recovery_request()
    session = Session(1, version=1)
    store = SimpleNamespace(
        reconcile=AsyncMock(return_value=(session, "committed", saved))
    )
    trace = SearchTrace(SETTINGS, AsyncMock())
    upstream = SimpleNamespace(eligible=AsyncMock(return_value=eligible))
    response = asyncio.run(session_status(request, store, trace, upstream))
    if eligible is None:
        upstream.eligible.assert_not_called()
    else:
        upstream.eligible.assert_awaited_once_with([example["dataset_id"]])
    public = browser_turn(response.data, SETTINGS.key_file, current=True)
    shown = public["result"]["search"]["filter_suggestions"]
    if eligible:
        assert len(shown) == 2
        assert "dataset_id" not in shown[0]["example"]
        assert shown[0]["example"]["title"] == "Rain"
    else:
        assert shown == [offers[1]]
    assert len(offers) == 2


def test_recovery_cannot_return_a_different_saved_reply():
    saved = SavedReply(
        revision="a", result=full_search_reply().model_dump(), context_used={}
    )
    other = saved.model_copy(update={"revision": "b"})
    session = Session(1, version=1)
    store = SimpleNamespace(
        reconcile=AsyncMock(
            side_effect=[
                (session, "committed", saved),
                (session, "committed", other),
            ]
        )
    )
    request = recovery_request()
    upstream = SimpleNamespace(eligible=AsyncMock(return_value=True))
    response = asyncio.run(
        session_status(request, store, SearchTrace(SETTINGS, None), upstream)
    )
    assert response.data == {"status": "committed", "version": 1}


def test_result_note_reaches_only_readers_that_know_it():
    note = "Two publishers"
    data = full_search_reply().model_dump()
    data["result_note"] = note
    reply = TurnResponse.model_validate(data)
    for version in SUPPORTED_CONTRACTS:
        sent = _sent(reply, version)
        _validate(version, "TurnResponse", sent)
        if version < RESULT_NOTE_VERSION:
            assert "result_note" not in sent
        else:
            assert sent["result_note"] == note
            assert _page(sent)["result_note"] == note


def test_search_words_require_contract_38_or_later():
    data = full_search_reply().model_dump()
    words = {
        "your_words": "Rain",
        "translation": "雨",
        "also_looked_for": [],
        "preferred_place": [],
        "translation_unavailable": False,
        "missing_phrases": [],
    }
    data["search_words"] = words
    reply = TurnResponse.model_validate(data)
    for version in SUPPORTED_CONTRACTS:
        sent = _sent(reply, version)
        _validate(version, "TurnResponse", sent)
        assert sent.get("search_words") == (words if version >= 38 else None)
    page = _page(sent)
    assert page["search_words"] == words
    assert "retrieval_text" not in page
    assert "ranking_query" not in page


def test_town_relation_reaches_only_readers_that_know_it():
    reply = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse) and item.search and item.search.cards
    )
    for version in SUPPORTED_CONTRACTS:
        sent = _sent(reply, version)
        _validate(version, "TurnResponse", sent)
        card = sent["search"]["cards"][0]
        assert card.get("place_relation") == (
            "town" if version >= 38 else None
        )
    assert "place_relation" not in _page(sent)["search"]["cards"][0]
    assert (
        _page(sent, current=True)["search"]["cards"][0]["place_relation"]
        == "town"
    )


def test_only_contract_40_receives_the_names_of_files():
    reply = full_search_reply()
    for version in SUPPORTED_CONTRACTS:
        sent = _sent(reply, version)
        _validate(version, "TurnResponse", sent)
        card = _page(sent, current=True)["search"]["cards"][0]
        shown = card["presentation"]
        assert shown.get("file_names") == (
            ["water.csv"] if version == 40 else None
        )
        assert shown["filename_years"] == [2020]

    data = reply.model_dump()
    presentation = data["search"]["cards"][0]["presentation"]
    data["search"]["cards"][0]["presentation"] = {
        "file_names": presentation["file_names"]
    }
    only = type(reply).model_validate(data)
    assert "presentation" not in _sent(only, 39)["search"]["cards"][0]


def test_only_contract_40_and_the_current_page_receive_the_format_match():
    reply = full_search_reply()
    match = reply.model_dump()["search"]["cards"][0]["format_match"]
    for version in (39, 40):
        sent = _sent(reply, version)
        _validate(version, "TurnResponse", sent)
        card = sent["search"]["cards"][0]
        assert card.get("format_match") == (match if version == 40 else None)
    assert "format_match" not in _page(sent)["search"]["cards"][0]
    assert (
        _page(sent, current=True)["search"]["cards"][0]["format_match"]
        == match
    )


def test_missing_contract_header_uses_the_minimum_supported_version():
    for reply in _replies():
        assert _sent(reply) == _sent(reply, OLDEST_VERSION)


def test_the_current_website_gets_every_field():
    for reply in _replies():
        expected = json.loads(reply.model_dump_json())
        if isinstance(reply, TurnResponse) and (
            details := notice_details(reply)
        ):
            expected["notice_details"] = details
        assert _sent(reply, CONVERSATION_CONTRACT_VERSION) == expected


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_count_reply_fields_follow_the_website_contract(version):
    before_locale = version < TURN_LOCALE_VERSION
    counts = [
        reply
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.reason == "catalog_count"
    ]
    assert counts
    for reply in counts:
        data = _sent(reply, version)
        assert data["message"] == reply.message
        assert ("count_selection" in data) == (
            reply.status == "ok" and version >= COUNT_SELECTION_VERSION
        )
        if version == 39 and reply.status == "ok":
            _validate(version, "TurnResponse", data)
            assert (
                not {"kind", "translation_failed", "added_fields"}
                & data["count_selection"].keys()
            )
        known = "catalog_metadata" if reply.status == "ok" else "missing_topic"
        assert data["reason"] == (known if before_locale else reply.reason)


@pytest.mark.parametrize(
    "version", range(TURN_LOCALE_VERSION, CONVERSATION_CONTRACT_VERSION + 1)
)
def test_count_list_button_requires_count_selection(version):
    """The page offers its button only for a count_version."""
    count = next(
        reply
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.count_selection
    )
    received = TurnResponse.model_validate(_sent(count, version))
    session = Session(1)
    _settle(session, received, TurnRequest(query="How many datasets?"))
    page = _project_result(session, received)
    assert page["catalog_count"] is True
    assert "count_selection" not in page
    if version >= COUNT_SELECTION_VERSION:
        assert page["count_version"] == session.version
        return
    assert "count_version" not in page
    with pytest.raises(SessionError):
        session.saved_search(session.version)


def test_topic_only_edit_keeps_the_saved_subject_and_translation():
    session = Session(2)
    session.state = SearchState(
        topic="Rain",
        formats={"include": ["CSV"]},
        time={"start": "2020", "end": "2021"},
        place="county:10002",
    )
    session.retrieval_text = RetrievalText(
        query="Rain", query_zh="雨", search_words="water"
    )
    edit = {"op": "topic_only"}
    request = upstream_turn(
        user_turn({"version": 2, "edit": edit}),
        session,
        Sessions(),
        {"reference_time": "2026-01-01T00:00:00Z", "timezone": "Asia/Taipei"},
    )
    assert request.plan().apply(session.state) == SearchState(topic="Rain")
    assert request.retrieval_text == RetrievalText(query="Rain", query_zh="雨")
    assert session.state.formats
    _validate(38, "ConditionEditRequest", request.model_dump())
    with pytest.raises(SessionError):
        user_turn({"version": 2, "edit": {**edit, "topic": "Changed"}})


def _requests():
    sessions = Sessions()
    session = Session(0)
    context = {
        "reference_time": "2026-01-01T00:00:00Z",
        "timezone": "Asia/Taipei",
    }
    options = {"version": 0, "locale": "en"}
    yield upstream_turn(
        user_turn({**options, "query": "Rain"}), session, sessions, context
    )
    session.state = SearchState(
        topic="Rain",
        place_choices={
            "Town": {
                "topic": "Rain",
                "areas": ["county:10002", "county:10004"],
            }
        },
    )
    session.retrieval_text = RetrievalText(query="Rain", search_words="water")
    session.version = 1
    session.remember_search()
    session.state = SearchState(
        topic="Rivers",
        formats={"include": ["CSV"]},
        place_choices={
            "Town": {
                "topic": "Rivers",
                "areas": ["county:10002", "county:10004"],
            }
        },
    )
    session.retrieval_text = RetrievalText(
        query="Rivers", search_words="streams"
    )
    session.version = 2
    session.message = "Rivers"
    session.has_previous_results = True
    session.previous_dataset_ids = ("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",)
    for page in (
        {"query": "More?"},
        {
            "edit": {
                "op": "remove",
                "id": sessions.condition_ids(session)["formats_include"],
            }
        },
        {"edit": {"op": "repeat"}},
        {
            "edit": {
                "op": "add",
                "value": {
                    "group": "place_choice",
                    "name": "Town",
                    "code": "10002",
                },
            }
        },
        {"edit": {"op": "restore", "version": 1}},
    ):
        yield upstream_turn(
            user_turn({**page, "version": 2}), session, sessions, context
        )
    yield OverviewRequest(
        query="Rain",
        locale="en",
        catalog_manifest_sha256="b" * 64,
        dataset_ids=list(session.previous_dataset_ids),
        confirmed_sources=[1],
        place="near:65000100",
    )


@pytest.mark.parametrize("version", SUPPORTED_CONTRACTS)
def test_requests_reach_the_frozen_reader(version):
    upstream = Upstream(SETTINGS)
    info = {"conversation_contract_version": version}
    with (
        patch.object(upstream, "_version", AsyncMock(return_value=info)),
        patch.object(upstream, "_post", AsyncMock()) as post,
    ):
        for request in _requests():
            original = request.model_dump()
            send = (
                upstream.overview
                if isinstance(request, OverviewRequest)
                else upstream.turn
            )
            asyncio.run(send(original))
            data = json.loads(json.dumps(post.await_args.args[1]))
            _validate(version, type(request).__name__, data)
            assert original == request.model_dump()
            if version == CONVERSATION_CONTRACT_VERSION:
                assert data == original
            if (
                version < PLACE_CHOICES_VERSION
                and original.get("edit", {}).get("value", {}).get("group")
                == "place_choice"
            ):
                assert data["edit"] == {"op": "repeat"}
                assert data["state"]["place"] == "county:10002"
                assert data["state"]["place_source"] == "text"
                assert data["state"]["topic"] == "Rivers"
            if (
                version == OLDEST_VERSION
                and original.get("edit", {}).get("op") == "restore"
            ):
                assert data["state"]["topic"] == "Rain"
                assert data["retrieval_text"]["query"] == "Rain"


def test_previous_count_and_restore_reach_the_previous_release():
    upstream = Upstream(SETTINGS)
    count = next(
        reply.count_selection
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.count_selection
    )
    with patch.object(upstream, "_contract", AsyncMock(return_value=39)):
        for request in (
            TurnRequest(
                query="How many of them?",
                state=count.scope,
                previous_count=count,
            ),
            ConditionEditRequest(
                state=count.scope, edit={"op": "repeat"}, count_selection=count
            ),
        ):
            payload = request.model_dump()
            old = asyncio.run(upstream._turn_payload(payload))
            _validate(39, type(request).__name__, old)
            assert payload == request.model_dump()
            assert "previous_count" not in old


def test_earlier_topics_alone_need_the_contract_lookup():
    upstream = Upstream(SETTINGS)
    payload = {"query": "Rain", "earlier_topics": ["Water"]}
    with patch.object(
        upstream,
        "_version",
        return_value={"conversation_contract_version": 32},
    ):
        old = asyncio.run(upstream._turn_payload(payload))
    assert old == {"query": "Rain"}
    assert payload["earlier_topics"] == ["Water"]


@pytest.mark.parametrize("version", [32, 39, 40])
def test_only_a_current_api_gets_the_earlier_searches(version):
    upstream = Upstream(SETTINGS)
    earlier = {"earlier_searches": [{"topic": "Water"}]}
    payload = {"query": "Rain", **earlier}
    with patch.object(
        upstream,
        "_version",
        return_value={"conversation_contract_version": version},
    ):
        sent = asyncio.run(upstream._turn_payload(payload))
    assert sent == {"query": "Rain"} | (earlier if version == 40 else {})
    assert payload == {"query": "Rain", **earlier}


def test_card_status_ignores_unsupported_file_access():
    reply = next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse) and item.state.file_access
    )
    card = reply.search.cards[0]
    card.condition_status = "unknown"
    card.condition_parts = {"file_access": "unknown"}
    old = _sent(reply, OLDEST_VERSION)["search"]["cards"][0]
    assert old["condition_status"] == "not_checked"
    assert old["condition_parts"] == {}
    card.condition_parts = {"formats": "match", "file_access": "unknown"}
    old = _sent(reply, OLDEST_VERSION)["search"]["cards"][0]
    assert old["condition_status"] == "match"
    assert old["condition_parts"] == {"formats": "match"}


def test_overview_advertises_the_reader_and_accepts_the_previous_reply():
    upstream = Upstream(SETTINGS)
    reply = next(r for r in _replies() if isinstance(r, OverviewResponse))
    older = _sent(reply, TURN_LOCALE_VERSION)
    assert "field" not in older["sentences"][0]
    assert OverviewResponse.model_validate(older).sentences[0].field is None
    with patch.object(upstream, "_post", AsyncMock()) as post:
        asyncio.run(upstream.overview({}))
    headers = post.await_args.kwargs["admission"]
    assert headers[TURN_CONTRACT_HEADER] == str(CONVERSATION_CONTRACT_VERSION)


def test_a_count_cannot_open_under_different_filters():
    count = CountSelection(
        scope=SearchState(topic="Rain", formats={"include": ["PDF"]}),
        forms=["Rain"],
        reference=False,
        quoted=[],
        basis="Rain, PDF",
        lang=1,
    )
    state = SearchState(topic="Rain")
    for edit in ({"op": "repeat"}, {"op": "restore", "state": state}):
        with pytest.raises(ValidationError, match="needs its saved search"):
            ConditionEditRequest(state=state, edit=edit, count_selection=count)


def test_api_without_count_selection_rejects_count_replay():
    upstream = Upstream(SETTINGS)
    info = {"conversation_contract_version": COUNT_SELECTION_VERSION - 1}
    count = next(
        reply.count_selection
        for reply in _replies()
        if isinstance(reply, TurnResponse) and reply.count_selection
    )
    request = ConditionEditRequest(
        state=count.scope, edit={"op": "repeat"}, count_selection=count
    )
    with (
        patch.object(upstream, "_version", AsyncMock(return_value=info)),
        patch.object(upstream, "_post", AsyncMock()) as post,
        pytest.raises(UpstreamError) as error,
    ):
        asyncio.run(upstream.turn(request.model_dump()))
    assert error.value.status == 422
    post.assert_not_awaited()


def test_api_that_counts_only_years_refuses_a_month():
    upstream = Upstream(SETTINGS)
    month = {"start": "2024-02", "end": "2024-02"}
    years = {"group": "time", "start_year": 2024, "end_year": 2024}

    def sent(version, **fields):
        info = {"conversation_contract_version": version}
        payload = {
            "state": {"topic": "Rain"},
            "edit": {"op": "add", "value": {**years, **fields}},
        }
        with patch.object(upstream, "_version", AsyncMock(return_value=info)):
            assert asyncio.run(upstream._turn_payload(payload)) == payload

    sent(COUNT_SELECTION_VERSION, period=month)
    sent(COUNT_SELECTION_VERSION - 1)
    with pytest.raises(UpstreamError) as error:
        sent(COUNT_SELECTION_VERSION - 1, period=month)
    assert error.value.status == 422


def test_api_without_file_access_refuses_the_filter():
    upstream = Upstream(SETTINGS)
    info = {"conversation_contract_version": OLDEST_VERSION}
    with patch.object(upstream, "_version", AsyncMock(return_value=info)):
        for payload in (
            {
                "query": "Rain",
                "state": {
                    "topic": "Rain",
                    "file_access": {"include": ["available"]},
                },
            },
            {
                "state": {"topic": "Rain"},
                "edit": {
                    "op": "add",
                    "value": {
                        "group": "file_access_include",
                        "values": ["available"],
                    },
                },
            },
        ):
            with pytest.raises(UpstreamError) as error:
                asyncio.run(upstream._turn_payload(payload))
            assert error.value.status == 422
