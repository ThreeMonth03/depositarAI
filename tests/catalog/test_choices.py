"""Check that every reader follows the table of the declared choices."""

import importlib
import json
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import replace
from itertools import product
from types import ModuleType, SimpleNamespace
from typing import get_args
from unittest import mock

import pytest

from depositarai.api.retrieval.facets import result_facets
from depositarai.catalog.choices import (
    CATALOG_FIELDS,
    CHOICES,
    CHOICES_BY_NAME,
    CKAN_CHOICES,
    CatalogField,
    CatalogGroup,
    Choice,
    empty_choices,
)
from depositarai.catalog.resources import (
    PUBLISHER_URL_PREFIX,
    is_publisher_url,
    publisher_url,
)
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import classify_parts
from tests.support.dataset_fixtures import condition_document, formats
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


def test_the_types_name_every_choice():
    assert get_args(CatalogField) == CATALOG_FIELDS
    assert get_args(CatalogGroup) == tuple(
        f"{name}_{side}"
        for name in CATALOG_FIELDS
        for side in ("include", "exclude")
    )


@pytest.mark.parametrize("choice", CHOICES, ids=lambda choice: choice.name)
def test_each_label_is_in_the_language_of_its_readers(choice: Choice):
    """A name such as CC BY is the same for all of them."""
    for text in (choice.label, *choice.all_labels.values()):
        assert not re.search("[一-龥]", text.en)
        assert text.zh == text.en or re.search("[一-龥]", text.zh)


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
            "license_title",
            derived="guessed_sensor",
            unknown_if_missing=True,
            gaps=("no sensor",),
            groups={"active": "emits"},
            on_card={"sonar": table.Text("聲納。", "By sound.")},
            ask_publisher=("sonar",),
            aliases=("instrument",),
            words={
                "雷達": ("radar",),
                "NC-7 radar": ("radar",),
                "非雷達": ("lidar", "sonar"),
                "sundial": (),
                "emitting": ("active",),
            },
        )
        with mock.patch.multiple(
            table,
            CHOICES=(*CHOICES, sensor),
            CATALOG_FIELDS=(*CATALOG_FIELDS, "sensor"),
            CKAN_CHOICES=(*CKAN_CHOICES, sensor),
            CHOICES_BY_NAME=CHOICES_BY_NAME | {"sensor": sensor},
        ):
            yield importlib.import_module


def test_one_more_choice_filters_without_a_new_index(
    invented: Callable[[str], ModuleType],
):
    index = invented("depositarai.conditions.index_fields")
    assert index.mapping() == index_fields.mapping()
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

    def left_out(**group: list[str]):
        wanted = {"mode": "any", "include": [], "exclude": []} | group
        query = search.validate_conditions({"sensor": wanted})
        return search.outside_choices(catalog, query)

    assert left_out(include=["radar"]) == {"other"}
    assert left_out(exclude=["radar"]) == {"declared", "derived"}
    # The site's choice has no dedicated index field. The ID exclusion
    # and the independent verification must agree before ranking.
    verification = invented("depositarai.api.retrieval.retrieval_backend")
    with mock.patch.object(
        verification, "sealed_bundle", return_value=catalog
    ):
        before = list(rows)
        conditions = {"sensor": formats(["radar"])}
        excluded = search.outside_choices(
            catalog, search.validate_conditions(conditions)
        )
        kept = [key for key in before if key not in excluded]
        checked = verification._condition_states(
            {"ids": kept, "conditions": conditions}, None
        )
    assert kept == ["declared", "derived", "without"]
    assert checked["states"] == {
        "declared": "match",
        "derived": "match",
        "without": "unknown",
    }


def test_a_count_says_one_more_choice(
    invented: Callable[[str], ModuleType],
):
    counts = invented("depositarai.api.conversation.catalog_counts")
    fields = ("time", "place", "formats", "extensions", *CATALOG_FIELDS)
    group = SimpleNamespace(include=["radar"], exclude=[], mode="any")
    state = SimpleNamespace(**dict.fromkeys(fields), sensor=group)
    assert list(counts._filters_basis(state, 1)) == ["Sensor (remote) radar"]


def test_a_publisher_link_must_name_one_organization():
    assert is_publisher_url(PUBLISHER_URL_PREFIX + "lab")
    assert not is_publisher_url(PUBLISHER_URL_PREFIX + "lab%2Fother")
    assert not is_publisher_url(PUBLISHER_URL_PREFIX + "lab%252Fother")


def test_a_card_says_what_the_table_says(
    invented: Callable[[str], ModuleType], subtests: pytest.Subtests
):
    results = invented("depositarai.api.retrieval.results")
    for publisher, link in (
        ("harbour", {"url": publisher_url("harbour")}),
        ("lab-2_a", {"url": publisher_url("lab-2_a")}),
        ("", {}),
        ("..", {}),
        ("lab/other", {}),
        ("lab%2Fother", {}),
        ("lab\\other", {}),
        ("a lab", {}),
    ):
        row = {"organization_name": publisher}
        for metadata, notes in (
            ({"sensor": ("radar",)}, None),
            ({}, None),
            ({"sensor": ("radar", "sonar")}, [{"value": "sonar"} | link]),
            ({"guessed_sensor": "sonar"}, [{"value": "sonar"} | link]),
        ):
            with subtests.test(publisher=publisher, metadata=metadata):
                card = {}
                results.add_card_facts(card, row, metadata)
                expected = notes and [
                    {"condition": "sensor", **n} for n in notes
                ]
                assert card.get("notes") == expected


@pytest.mark.parametrize(
    ("text", "emits", "values"),
    [
        ("radar", True, ("radar", "active")),
        ("camera", False, ("camera",)),
        # Only the site's own "true" puts a record in the group.
        ("camera", "yes", ("camera",)),
        ("no sensor", None, ()),
        ("", None, ()),
        (None, True, ("active",)),
    ],
)
def test_a_choice_reads_one_text_its_gaps_and_its_groups(
    invented: Callable[[str], ModuleType],
    text: str | None,
    emits: bool | str | None,
    values: tuple[str, ...],
):
    row = _record(1, "ships") | {"license_title": text, "emits": emits}
    built = SealedCatalogFixture([row])
    try:
        loaded = invented("depositarai.catalog.bundle").CatalogBundle.load(
            built.path, expected_manifest_sha256=built.manifest_sha256
        )
    finally:
        built.close()
    assert loaded.condition_metadata[row["id"]]["sensor"] == values


@pytest.mark.parametrize(
    ("message", "phrases", "included", "unused"),
    [
        ("雷達船隻", ["雷達"], ["radar"], []),
        # The longer phrase wins, and one phrase may stand for two values.
        ("非雷達船隻", ["非雷達"], ["lidar", "sonar"], []),
        ("ships, nc 7 radars", ["nc 7 radars"], ["radar"], []),
        # A phrase without values can't apply, so a notice names it.
        ("sundial ships", ["sundial"], None, ["sundial"]),
        ("sundials of radarless ships", ["sundials"], None, ["sundials"]),
        ("「雷達」船隻", [], None, []),
    ],
)
def test_the_words_of_a_choice_become_conditions(
    invented: Callable[[str], ModuleType],
    message: str,
    phrases: list[str],
    included: list[str] | None,
    unused: list[str],
):
    read = invented("depositarai.api.conversation.turn.mentions").read_mentions
    turn = invented("depositarai.api.conversation.turn.apply")
    wire = invented("depositarai.api.conversation.wire.types")
    found = read(message)
    assert [(item.field, item.text) for item in found] == [
        ("sensor", phrase) for phrase in phrases
    ]
    roles = {"1": "include"} if found else {}
    applied = turn.apply_roles(
        wire.SearchState(), found, roles, "船隻", "new_search"
    )
    group = applied.state.sensor
    assert (group and group.include) == included
    assert all(
        any(phrase in notice for notice in applied.notices)
        for phrase in unused
    )
    assert bool(applied.notices) == bool(unused)


@pytest.mark.parametrize("message", ["不要雷達", "雷達", "雷達，2019 年"])
def test_without_the_planner_a_phrase_does_nothing(
    invented: Callable[[str], ModuleType], message: str
):
    read = invented("depositarai.api.conversation.turn.mentions").read_mentions
    rules = invented("depositarai.api.conversation.turn.roles")
    wire = invented("depositarai.api.conversation.wire.types")
    roles = rules.plain_roles(message, read(message), wire.SearchState())
    assert {*roles.values()} == {"unsure"}


def test_the_table_says_what_a_question_can_set(
    invented: Callable[[str], ModuleType], subtests: pytest.Subtests
):
    read = invented("depositarai.api.conversation.turn.mentions").read_mentions
    turn = invented("depositarai.api.conversation.turn.apply")
    wire = invented("depositarai.api.conversation.wire.types")
    sides = ("include", "exclude")
    for allowed in (sides, ("include",), ("exclude",), ()):
        sensor = replace(turn.CHOICES_BY_NAME["sensor"], from_question=allowed)
        with mock.patch.dict(turn.CHOICES_BY_NAME, sensor=sensor):
            for role in sides:
                with subtests.test(allowed=allowed, role=role):
                    applied = turn.apply_roles(
                        wire.SearchState(),
                        read("雷達船隻"),
                        {"1": role},
                        "船隻",
                        "new_search",
                    )
                    group = applied.state.sensor
                    if role in allowed:
                        assert getattr(group, role) == ["radar"]
                        assert applied.notices == ()
                    else:
                        assert group is None
                        # Name the button without guessing the person's intent.
                        name = "感測器(遙測)"
                        assert applied.notices == (
                            f"未套用的條件：「雷達」（要依{name}篩選，"
                            f"請用結果上方的「{name}」按鈕）。",
                        )
                        labels = [{"kind": "category", "value": "sensor 雷達"}]
                        assert applied.notices[0].items[0]["params"] == {
                            "labels": labels
                        }


RADARS = {"a": ("radar", "active"), "b": ("lidar", "active"), "c": None}


@pytest.mark.parametrize(
    ("message", "roles", "sensors", "included"),
    [
        ("emitting radar", ("include", "include"), RADARS, ["radar"]),
        # The planner may give the two phrases different roles.
        ("only emitting radar", ("only", "include"), RADARS, ["radar"]),
        # This radar isn't active, so the visitor wants either of them.
        (
            "emitting radar",
            ("include", "include"),
            {"a": ("radar",), "b": ("active",)},
            ["active", "radar"],
        ),
        # Both find the same datasets, so neither is narrower.
        (
            "emitting radar",
            ("include", "include"),
            {"a": ("radar", "active")},
            ["active", "radar"],
        ),
        # No dataset has a radar, or the labels are missing.
        (
            "emitting radar",
            ("include", "include"),
            {"b": ("lidar", "active")},
            ["active", "radar"],
        ),
        ("emitting radar", ("include", "include"), {}, ["active", "radar"]),
        ("emitting radar", ("include", "exclude"), RADARS, ["active"]),
    ],
)
def test_a_narrower_phrase_wins_over_its_group(
    invented: Callable[[str], ModuleType],
    message: str,
    roles: tuple[str, ...],
    sensors: Mapping[str, tuple[str, ...]],
    included: list[str] | None,
):
    read = invented("depositarai.api.conversation.turn.mentions").read_mentions
    turn = invented("depositarai.api.conversation.turn.apply")
    rules = invented("depositarai.api.conversation.turn.roles")
    wire = invented("depositarai.api.conversation.wire.types")
    message = message.replace("radar", "NC-7 radar")
    roles = dict(zip("12", roles, strict=True))
    labels = {
        key: {"sensor": values} if values else {}
        for key, values in sensors.items()
    }
    found = rules.narrowed(read(message), roles, labels)
    applied = turn.apply_roles(
        wire.SearchState(), found, roles, "ships", "new_search"
    )
    assert applied.state.sensor.include == included
    # Both phrases count as used, because the narrower one fulfils both.
    assert applied.notices == ()


@pytest.mark.parametrize(
    ("message", "cue"),
    [
        # A clause of its own gives the refusal to the sensor alone.
        ("不要 NC-7 radar，但要 PDF", ""),
        ("PDF, but not from an NC-7 radar", ""),
        ("no NC-7 radar, PDF", "unclear_refusal"),
        ("不要 NC-7 radar 和 PDF", "undecided"),
    ],
)
def test_the_refusal_of_a_phrase_is_none_of_a_format(
    invented: Callable[[str], ModuleType], message: str, cue: str
):
    read = invented("depositarai.api.conversation.turn.mentions").read_mentions
    cues = {item.field: item.cue for item in read(message)}
    assert cues == {"sensor": "undecided", "formats": cue}
    rules = invented("depositarai.api.conversation.turn.roles")
    wire = invented("depositarai.api.conversation.wire.types")
    (sensor,) = (item for item in read(message) if item.field == "sensor")
    assert set(rules.allowed_roles(sensor, wire.SearchState())) == {
        "unsure",
        "topic",
        "exclude",
    }


@pytest.mark.parametrize(
    "phrase",
    [
        "不限感測器(遙測)",
        "any sensor (remote) is fine",
        "any instrument is fine",
    ],
)
def test_one_more_choice_reaches_the_planner(
    invented: Callable[[str], ModuleType], phrase: str
):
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
        "1": {
            "field": "dataset sensor (remote)",
            "phrase": phrase,
            "roles": ["unsure", "topic", "remove"],
        }
    }


def test_the_open_licences_are_those_that_the_site_marks():
    rows = [
        {"license_id": "cc-by", "isopen": True},
        {"license_id": "cc-by-nc-sa", "isopen": False},
        # The site can add a licence, and the product follows its mark.
        {"license_id": "new-licence", "isopen": True},
        {"license_id": "other", "isopen": False},
        {"license_id": "notspecified", "isopen": False},
        {},
    ]
    named = {"license_id": "notspecified", "license_title": ""}
    built = SealedCatalogFixture(
        [_record(n, f"d-{n}") | named | row for n, row in enumerate(rows)]
    )
    built.close()
    values = [
        built.bundle.condition_metadata[row["dataset_id"]]["licence"]
        for row in sorted(
            built.bundle.documents, key=lambda row: row["dataset_id"]
        )
    ]
    assert values == [
        ("cc-by", "open"),
        ("cc-by-nc-sa",),
        ("new-licence", "open"),
        ("other",),
        (),
        (),
    ]
    wanted = {"licence": formats(["open"])}
    documents = [condition_document() | {"licence": one} for one in values]
    found = [
        classify_parts(condition_fields(row), wanted) for row in documents
    ]
    assert [parts["licence"] for parts in found] == [
        *("match", "outside", "match", "outside", "unknown", "unknown")
    ]
    # The list on the page never offers "not specified".
    options = result_facets(documents, {})["licence"]
    assert {option["value"]: option["count"] for option in options} == {
        "open": 2,
        "cc-by": 1,
        "cc-by-nc-sa": 1,
        "new-licence": 1,
        "other": 1,
    }


@pytest.mark.parametrize("choice", CHOICES, ids=lambda choice: choice.name)
def test_a_choice_without_any_value_is_not_offered(choice: Choice):
    """One dataset with a value is enough, also if no result has it."""
    records = {"a": {}, "b": {choice.name: ()}}
    assert empty_choices(records) == {*CATALOG_FIELDS}
    records["c"] = (
        {choice.derived: "x"} if choice.derived else {choice.name: ("x",)}
    )
    empty = empty_choices(records)
    assert empty == {*CATALOG_FIELDS} - {choice.name}
    assert result_facets([{}, {}], {}, empty) == {choice.name: []}


@pytest.mark.parametrize(
    ("choice", "group", "mark"),
    [
        pytest.param(choice, *names, id=f"{choice.name}-{names[0]}")
        for choice in CHOICES
        for names in choice.groups.items()
    ],
)
def test_a_record_cannot_claim_the_name_of_a_group(
    choice: Choice, group: str, mark: str
):
    wide = "".join(chr(ord(letter) + 0xFEE0) for letter in group)
    marks = (False, None, "true", True)
    texts = (group, f" {group} ", wide, "a-plain-value")
    rows = [
        _record(n, f"d-{n}") | {choice.source: text, mark: marked}
        for n, (text, marked) in enumerate(product(texts, marks))
    ]
    built = SealedCatalogFixture(rows)
    built.close()
    found = sorted(built.bundle.condition_metadata.items())
    values = [record[choice.name] for _, record in found]
    # Only the mark of the site adds the group, and it adds it once.
    assert values == [
        *(((), (), (), (group,)) * 3),
        *(("a-plain-value",),) * 3,
        ("a-plain-value", group),
    ]


def test_a_derived_value_only_fills_a_gap():
    language = next(item for item in CHOICES if item.name == "language")
    derived = {"inferred_language": "zho"}
    assert language.values({"language": ("eng",), **derived}) == ("eng",)
    assert language.values({"language": (), **derived}) == ("zho",)
    assert language.values({"inferred_language": None}) == ()
    publisher = next(item for item in CHOICES if item.name == "publisher")
    assert publisher.values({"publisher": (), **derived}) == ()


def test_catalog_labels_keep_plain_text_and_reserve_group_names():
    licence = next(item for item in CHOICES if item.name == "licence")
    assert licence.declared_labels(
        {"license_id": ("  Sea   &amp;  Land ", "A\tB", "open")}
    ) == {"Sea & Land"}
