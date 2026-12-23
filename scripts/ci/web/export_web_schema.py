"""Export the browser response models without opening a website listener."""

import json

from pydantic import BaseModel
from pydantic.json_schema import JsonSchemaMode, models_json_schema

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


if __name__ == "__main__":
    print(json.dumps(browser_schema(), ensure_ascii=False, indent=2))
