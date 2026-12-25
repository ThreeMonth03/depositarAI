"""Export what the page takes from the website, without a listener."""

import json

from pydantic import BaseModel
from pydantic.json_schema import JsonSchemaMode, models_json_schema

from depositarai.catalog.choices import CHOICES, Text
from depositarai.catalog.resources import (
    MAX_COLUMN_TOTAL_CHARS,
    PUBLISHER_SLUG,
)
from depositarai.catalog.spatial import areas, regions
from depositarai.conditions.query import MAX_BOX_DEGREES
from depositarai.limits import LIMITS
from depositarai.site import BUILT_IN
from depositarai.website_backend.public_reply import PUBLIC_RESPONSES
from depositarai.website_backend.session_status import MAX_LOOKUP_ATTEMPTS


def browser_schema():
    models: list[tuple[type[BaseModel], JsonSchemaMode]] = [
        (model, "serialization") for model in PUBLIC_RESPONSES.values()
    ]
    refs, schema = models_json_schema(models, title="Browser responses")
    # Keep TypeScript names tied to the referenced model names.
    for definition in schema["$defs"].values():
        for field in definition.get("properties", {}).values():
            if "$ref" in field:
                field.pop("title", None)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **schema,
        "anyOf": [refs[model] for model in models],
    }


def choice_texts(locale):
    """Name the choices and their values in one language of the page."""
    return {
        "catalogNames": {
            choice.name: getattr(choice.label, locale) for choice in CHOICES
        },
        "valueLabels": {
            choice.name: {
                value: getattr(label, locale)
                for value, label in choice.value_labels.items()
            }
            for choice in CHOICES
        },
        "examples": {
            choice.name: getattr(choice.examples, locale)
            for choice in CHOICES
            if choice.examples
        },
        "cardNotes": {
            choice.name: {
                value: getattr(text, locale)
                for value, text in choice.on_card.items()
            }
            for choice in CHOICES
        },
    }


if __name__ == "__main__":
    contract = {
        "schema": browser_schema(),
        "choices": {
            **{locale: choice_texts(locale) for locale in Text._fields},
            "common": [choice.name for choice in CHOICES if choice.common],
        },
        "site": {
            "address": BUILT_IN.address,
            "publisherSlug": PUBLISHER_SLUG.pattern,
            "name": BUILT_IN.name,
            "title": BUILT_IN.title,
        },
        "limits": {
            **LIMITS,
            # The page checks these too, but no text for visitors has them.
            "mapBoxDegrees": MAX_BOX_DEGREES,
            "lookupAttempts": MAX_LOOKUP_ATTEMPTS,
            "columnCharacters": MAX_COLUMN_TOTAL_CHARS,
        },
        "mapAreas": {
            "areas": {
                code: {"name": name, "neighbors": neighbors}
                for code, (name, neighbors) in areas().items()
            },
            "regions": regions(),
        },
    }
    print(json.dumps(contract, ensure_ascii=False, indent=2))
