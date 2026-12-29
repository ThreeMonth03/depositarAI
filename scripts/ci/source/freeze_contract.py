"""Freeze a reader once with python -m scripts.ci.source.freeze_contract."""

import json
from pathlib import Path

from pydantic import BaseModel
from pydantic.json_schema import JsonSchemaMode, models_json_schema

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import (
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import DatasetReply, TurnRequest
from depositarai.api.retrieval import card_fields
from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION

SCHEMAS = Path("tests/website_backend/schemas")


def reader_schema():
    models: list[tuple[type[BaseModel], JsonSchemaMode]] = [
        (model, "validation")
        for model in (
            TurnRequest,
            ConditionEditRequest,
            TurnResponse,
            OverviewRequest,
            OverviewResponse,
            DatasetReply,
        )
    ]
    refs, schema = models_json_schema(models)
    # Card.presentation is a dict checked by a field validator. Preserve
    # the reader's allowed keys even though Pydantic sees an open object.
    presentation = schema["$defs"]["Card"]["properties"]["presentation"]
    presentation["anyOf"][0] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            name: {
                "type": {dict: "object", list: "array", str: "string"}[kind]
            }
            for name, (_, kind) in card_fields.PRESENTATION_FIELDS.items()
        },
    }
    for definition in schema["$defs"].values():
        definition.pop("description", None)
        definition.pop("title", None)
        for field in definition.get("properties", {}).values():
            field.pop("description", None)
            field.pop("title", None)
    return {
        **schema,
        "anyOf": [refs[model] for model in models],
    }


if __name__ == "__main__":
    SCHEMAS.mkdir(exist_ok=True)
    path = SCHEMAS / f"{CONVERSATION_CONTRACT_VERSION}.json"
    with path.open("x", encoding="utf-8") as output:
        json.dump(
            reader_schema(), output, sort_keys=True, separators=(",", ":")
        )
        output.write("\n")
