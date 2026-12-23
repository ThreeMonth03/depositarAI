"""Check that every reader follows the table of the declared choices."""

import importlib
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
from tests.support.dataset_fixtures import condition_document
from tests.support.sealed_catalog_fixture import evaluate

INDEX = "depositarai.planning.index_filters"
QUERY = "depositarai.api.retrieval.query"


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
            table.Text("感測器", "Sensor"),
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


def test_the_index_and_the_filter_follow_one_more_choice(invented):
    index, query = invented(INDEX), invented(QUERY)
    fields = index.mapping()["properties"][index.FIELD]["properties"]
    assert fields["sensor"] == fields["guessed_sensor"] == {"type": "keyword"}
    assert fields["sensor_known"] == {"type": "boolean"}
    rows = {}
    for name, values in {
        "declared": {"sensor": ("radar",), "guessed_sensor": "sonar"},
        "derived": {"guessed_sensor": "radar"},
        "other": {"sensor": ("sonar",)},
        "without": {},
    }.items():
        row = index.metadata(condition_document() | values, "a" * 64)
        assert row.keys() == fields.keys()
        rows[name] = {f"{index.FIELD}.{key}": row[key] for key in row}

    def kept(**group):
        wanted = {"sensor": {"mode": "any", "include": [], "exclude": []}}
        wanted["sensor"].update(group)
        found = query.condition_filter(wanted)
        return {name for name, row in rows.items() if evaluate(found, row)}

    assert kept(include=["radar"]) == {"declared", "derived", "without"}
    assert kept(exclude=["radar"]) == {"other", "without"}


def test_a_derived_value_only_fills_a_gap():
    language = next(item for item in CHOICES if item.name == "language")
    derived = {"inferred_language": "zho"}
    assert language.values({"language": ("eng",), **derived}) == ("eng",)
    assert language.values({"language": (), **derived}) == ("zho",)
    assert language.values({"inferred_language": None}) == ()
    publisher = next(item for item in CHOICES if item.name == "publisher")
    assert publisher.values({"publisher": (), **derived}) == ()
