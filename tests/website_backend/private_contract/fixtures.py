"""Read frozen schemas and build replies for each private contract."""

import json
from functools import cache

from pydantic_core import SchemaValidator, ValidationError
from pydantic_core import core_schema as core

from depositarai.api.conversation.app import _respond
from depositarai.api.conversation.wire.notice_codes import coded
from depositarai.api.conversation.wire.older_websites import (
    OVERVIEW_PUBLISHER_HEADER,
    TURN_CONTRACT_HEADER,
)
from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.api.conversation.wire.turn_replies import (
    TurnResponse,
)
from depositarai.api.conversation.wire.types import CountSelection, SearchState
from depositarai.http_server.views import JSONRenderer
from depositarai.website_backend.public_reply import browser_turn
from scripts.ci.source.freeze_contract import SCHEMAS
from tests.support.web_support import SETTINGS, plain_search
from tests.website_backend.search_replies import full_search_reply


def _read(version):
    return json.loads((SCHEMAS / f"{version}.json").read_text())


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
    for part in ("help#terms", "help#page"):
        yield TurnResponse(
            status="rejected",
            reason="off_topic",
            message=coded("off_topic", "No search"),
            about_site=part,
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


def empty_search_reply():
    return next(
        item
        for item in _replies()
        if isinstance(item, TurnResponse)
        and item.search
        and not item.search.cards
    )


def _sent(reply, version=None):
    headers = {OVERVIEW_PUBLISHER_HEADER: "1"}
    if version is not None:
        headers[TURN_CONTRACT_HEADER] = str(version)
    return json.loads(JSONRenderer().render(_respond(reply, headers).data))


def _page(sent, *, current=False):
    value = {
        "version": 1,
        "result": sent,
        "context_used": {"reference_date": "2026-01-01", "timezone": "UTC"},
    }
    return browser_turn(value, SETTINGS.key_file, current=current)["result"]
