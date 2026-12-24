"""Export what the page takes from the website, without a listener."""

import json

from pydantic import BaseModel
from pydantic.json_schema import JsonSchemaMode, models_json_schema

from depositarai.catalog.choices import CHOICES, Text
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.catalog.spatial import areas, regions
from depositarai.site import BUILT_IN
from depositarai.website_backend.public_reply import PUBLIC_RESPONSES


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
    }


if __name__ == "__main__":
    contract = {
        "schema": browser_schema(),
        "choices": {locale: choice_texts(locale) for locale in Text._fields},
        "site": {"address": BUILT_IN.address, "name": BUILT_IN.name},
        "limits": {"queryLength": MAX_QUERY_CHARS},
        "mapAreas": {
            "areas": {
                code: {"name": name, "neighbors": neighbors}
                for code, (name, neighbors) in areas().items()
            },
            "regions": regions(),
        },
    }
    print(json.dumps(contract, ensure_ascii=False, indent=2))
