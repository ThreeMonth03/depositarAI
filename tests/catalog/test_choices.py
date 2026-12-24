"""Check that every reader follows the table of the declared choices."""

import importlib
import json
import sys
from typing import get_args
from unittest import mock

import pytest

from depositarai.catalog.choices import (
    CATALOG_FIELDS,
    CHOICES,
    CatalogField,
    CatalogGroup,
)
from depositarai.conditions import index_filters
from tests.support.dataset_fixtures import condition_document


def test_the_types_name_every_choice():
    assert get_args(CatalogField) == CATALOG_FIELDS
    assert get_args(CatalogGroup) == tuple(
        f"{name}_{side}"
        for name in CATALOG_FIELDS
        for side in ("include", "exclude")
    )


@pytest.fixture
def invented():
    """Import the product again, with one more choice in its table."""
    with mock.patch.dict(sys.modules):
        for name in list(sys.modules):
            if name.partition(".")[0] == "depositarai":
                del sys.modules[name]
        table = importlib.import_module("depositarai.catalog.choices")
        sensor = table.Choice(
            "sensor",
            table.Text("感測器(遙測)", "Sensor (remote)"),
            "sensor",
            derived="guessed_sensor",
            unknown_if_missing=True,
        )
        with mock.patch.multiple(
            table,
            CHOICES=(*CHOICES, sensor),
            CATALOG_FIELDS=(*CATALOG_FIELDS, "sensor"),
        ):
            yield importlib.import_module


def test_one_more_choice_filters_without_a_new_index(invented):
    index = invented("depositarai.conditions.index_filters")
    assert index.mapping() == index_filters.mapping()
    values = {
        "declared": {"sensor": ("radar",), "guessed_sensor": "sonar"},
        "derived": {"guessed_sensor": "radar"},
        "other": {"sensor": ("sonar",)},
        "without": {},
    }
    rows = {name: condition_document() | row for name, row in values.items()}
    for row in rows.values():
        assert index.metadata(row, "a" * 64).keys() == set(
            index.mapping()["properties"][index.FIELD]["properties"]
        )
    bundle = invented("depositarai.catalog.bundle")
    catalog = bundle.CatalogBundle("a" * 64, "b" * 64, (), {}, rows)
    assert catalog.condition_values["sensor"] == {"radar", "sonar"}
    search = invented("depositarai.api.retrieval.index")

    def left_out(**group):
        wanted = {"mode": "any", "include": [], "exclude": []} | group
        query = search.validate_conditions({"sensor": wanted})
        return search.outside_choices(catalog, query)

    assert left_out(include=["radar"]) == {"other"}
    assert left_out(exclude=["radar"]) == {"declared", "derived"}


@pytest.mark.parametrize(
    "phrase", ["不限感測器(遙測)", "any sensor (remote) is fine"]
)
def test_one_more_choice_reaches_the_planner(invented, phrase):
    read = invented("depositarai.api.conversation.turn.mentions").read_mentions
    ask = invented("depositarai.api.conversation.turn.ask")
    wire = invented("depositarai.api.conversation.wire.types")
    state = wire.SearchState(topic="帆船", sensor={"include": ["radar"]})
    found = read(phrase)
    message = json.loads(ask.turn_message(phrase, state, found, {}))
    assert message["search"] == {
        "subject": "帆船",
        "dataset sensor (remote)": "one selected",
    }
    assert message["conditions"] == {
        "1": {"field": "dataset sensor (remote)", "phrase": phrase}
    }


def test_a_derived_value_only_fills_a_gap():
    language = next(item for item in CHOICES if item.name == "language")
    derived = {"inferred_language": "zho"}
    assert language.values({"language": ("eng",), **derived}) == ("eng",)
    assert language.values({"language": (), **derived}) == ("zho",)
    assert language.values({"inferred_language": None}) == ()
    publisher = next(item for item in CHOICES if item.name == "publisher")
    assert publisher.values({"publisher": (), **derived}) == ()
