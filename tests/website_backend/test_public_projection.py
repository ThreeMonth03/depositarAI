"""Check browser reply models against the projection before issue 896."""

import json
import unittest

import pytest
from pydantic import ValidationError

from search.operations.shared.paths import repository_root
from search.web.public_models import PublicConditionIds, PublicConditionTools
from search.web.public_reply import PUBLIC_RESPONSES

pytestmark = [pytest.mark.web, pytest.mark.web_common]

_PREVIOUS = json.loads(
    (
        repository_root()
        / "tests/support/fixture_data/browser-projection-before-896.json"
    ).read_text()
)
_NOTICE_PATHS = {
    ("result", "message"),
    ("result", "notices"),
    ("result", "followup_notice"),
    ("result", "condition_warning"),
}


def _object(schema, definitions):
    if "$ref" in schema:
        return definitions[schema["$ref"].split("/")[-1]]
    return schema


class PublicProjectionTests(unittest.TestCase):
    def assert_shape(self, previous, schema, path=()):
        if path in _NOTICE_PATHS or previous is True:
            return
        schema = _object(schema, self.definitions)
        if "anyOf" in schema:
            for alternative in schema["anyOf"]:
                if alternative.get("type") != "null":
                    self.assert_shape(previous, alternative, path)
            return
        if isinstance(previous, str):
            previous = _PREVIOUS[previous]
        if isinstance(previous, list):
            self.assert_shape(previous[0], schema["items"], path)
            return
        self.assertIs(schema["additionalProperties"], False, path)
        fields = schema["properties"]
        self.assertEqual(set(previous), set(fields), path)
        for key, shape in previous.items():
            self.assert_shape(shape, fields[key], (*path, key))

    def test_condition_id_can_be_omitted_but_cannot_be_null(self):
        model = PublicConditionIds.model_validate({})
        self.assertEqual({}, model.model_dump(mode="json", exclude_unset=True))
        with self.assertRaises(ValidationError):
            PublicConditionIds.model_validate({"time": None})

    def test_schema_keeps_the_exact_previous_public_field_paths(self):
        for name, model in (
            *PUBLIC_RESPONSES.items(),
            ("conditionTools", PublicConditionTools),
        ):
            with self.subTest(name=name):
                previous = _PREVIOUS[name]
                if name == "turn":
                    previous = {
                        **previous,
                        "condition_tools": "conditionTools",
                    }
                schema = model.model_json_schema(mode="serialization")
                self.definitions = schema.get("$defs", {})
                self.assert_shape(previous, schema)
