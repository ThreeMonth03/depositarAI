"""Prove that no declared condition can skip a check of the search.

Every choice of the table is tested here, also one that is added later. A
new *kind* of statement in the table fails the first test. Before you list it
there, make sure that it can't turn off one of the checks below.
"""

import asyncio
import dataclasses
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, get_args
from unittest.mock import AsyncMock, patch

import pytest

from depositarai.api.conversation.actions import EditConditions
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.overview.sentences import checked_sentences
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import planner_request
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
    InvalidCatalogConditionError,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.facets import MAX_FACET_BYTES, result_facets
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stage_contract import (
    CheckedPlan,
    CommittedState,
    PlanningField,
)
from depositarai.api.shared.stages import ConditionOutcome
from depositarai.catalog.choices import CATALOG_FIELDS, CHOICES, Choice
from depositarai.catalog.policy import MAX_CATALOG_LABEL, MAX_FACET_OPTIONS
from depositarai.conditions.predicates import MAX_GROUP_VALUES, choice_state
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import KEY, ConversationFixture
from tests.support.overview_fixtures import conditions, document, draft

EACH_CHOICE = pytest.mark.parametrize(
    "choice", CHOICES, ids=[choice.name for choice in CHOICES]
)


def group(include: Sequence[str] = (), exclude: Sequence[str] = ()):
    return {"mode": "any", "include": [*include], "exclude": [*exclude]}


def is_data(value: object):
    """Whether a value is only text, yes, no or nothing, and never code."""
    if isinstance(value, Mapping):
        return is_data((*value.keys(), *value.values()))
    if isinstance(value, tuple):
        return all(map(is_data, value))
    return value is None or type(value) in {str, bool}


def phrases(choice: Choice):
    """What people write for the values, and to lift the whole condition."""
    names = (choice.label.zh, choice.label.en, *choice.aliases)
    lifts = (f"不限{x}" if not x.isascii() else f"any {x}" for x in names)
    return [*choice.words, *lifts]


def test_the_table_makes_only_the_known_statements():
    assert {field.name for field in dataclasses.fields(Choice)} == {
        "name",
        "label",
        "source",
        "derived",
        "common",
        "unknown_if_missing",
        "value_labels",
        "catalog_labels",
        "on_card",
        "ask_publisher",
        "gaps",
        "groups",
        "aliases",
        "words",
        "examples",
        "meaning",
        "from_question",
    }
    for choice in CHOICES:
        # A subclass could replace how a record is read.
        assert type(choice) is Choice
        assert is_data(dataclasses.astuple(choice)), choice.name
        assert {*choice.from_question} <= {"include", "exclude"}


class ScopeTests(ConversationHTTPCase):
    def outcome(self, query: str, decision: str, state: SearchState):
        self.backend.calls.clear()
        self.backend.scope = {"decision": decision}
        reply = self.send(query=query, state=state.model_dump()).json()
        operations = [name for name, *_ in self.backend.calls]
        self.assertEqual("scope", operations[0], query)
        self.assertNotIn("retrieve", operations, query)
        return reply["status"], reply["reason"]

    def test_every_phrase_of_a_choice_goes_through_the_scope_check(self):
        self.backend.plan = {"kind": "refine"}
        for choice in CHOICES:
            state = SearchState(topic="潮位", **{choice.name: group(["x"])})
            for phrase in phrases(choice):
                with self.subTest(phrase):
                    self.assertEqual(
                        ("rejected", "unsafe"),
                        self.outcome(phrase, "unsafe", state),
                    )
                    self.assertEqual(
                        ("rejected", "off_topic"),
                        self.outcome(
                            f"幫我寫一首關於 {phrase} 的詩",
                            "out_of_scope",
                            state,
                        ),
                    )


@EACH_CHOICE
@pytest.mark.parametrize("side", ["include", "exclude"])
def test_a_vanished_label_can_stay_or_go_but_not_be_added_again(
    choice: Choice, side: str, tmp_path: Path
):
    backend = ConversationFixture()
    engine = ConversationEngine(
        Settings("a" * 40, "b" * 64, tmp_path, tmp_path / "key"), backend
    )
    name = choice.name
    state = SearchState(topic="潮位", **{name: group(**{side: ["old"]})})
    group_name = f"{name}_{side}"
    remove = ConditionEditRequest(
        state=state, edit={"op": "remove", "group": group_name}
    )
    # The replacement catalog has a different label for this field.
    values = AsyncMock(return_value={name: {"other"}})
    with patch.object(EditConditions, "catalog_values", values):
        value = {"group": group_name, "values": ["old", "other"]}
        update = ConditionEditRequest(
            state=state, edit={"op": "update", "value": value}
        )
        result = asyncio.run(engine.turn(update, "update"))
        assert result.status == "ok"
        assert getattr(getattr(result.state, name), side) == ["old", "other"]
        backend.calls.clear()
        result = asyncio.run(engine.turn(remove, "remove"))
        assert result.status == "ok"
        assert getattr(result.state, name) is None
        _, payload, _ = next(c for c in backend.calls if c[0] == "retrieve")
        assert name not in payload["conditions"]
        backend.calls.clear()
        add = ConditionEditRequest(
            state=result.state,
            edit={
                "op": "add",
                "value": {"group": group_name, "values": ["old"]},
            },
        )
        with pytest.raises(InvalidCatalogConditionError):
            asyncio.run(engine.turn(add, "add"))
        assert not backend.calls


class LimitTests(ConversationHTTPCase):
    def status(self, **body: Any):
        self.backend.calls.clear()
        reply = self.client.post(
            "/v1/turn", headers={"Authorization": "Bearer " + KEY}, json=body
        )
        searched = "retrieve" in [name for name, *_ in self.backend.calls]
        self.assertEqual(reply.status_code == 200, searched)
        return reply.status_code

    def search(self, **groups: dict[str, Any]):
        state = {"topic": "潮位", **groups}
        return self.status(query="找潮位", context=CLOCK, state=state)

    def test_a_group_has_few_and_short_values(self):
        most = [f"value {n}" for n in range(MAX_GROUP_VALUES)]
        for choice in CHOICES:
            for side in ("include", "exclude"):
                for values, code in (
                    (most, 200),
                    ([*most, "one more"], 422),
                    (["x" * MAX_CATALOG_LABEL], 200),
                    (["x" * (MAX_CATALOG_LABEL + 1)], 422),
                    (["see https://example.org/"], 422),
                ):
                    groups = {choice.name: group(**{side: values})}
                    with self.subTest(choice.name, side=side, values=values):
                        self.assertEqual(code, self.search(**groups))

    def test_all_groups_share_one_limit(self):
        long = [f"{n}" * MAX_CATALOG_LABEL for n in range(MAX_GROUP_VALUES)]
        for choice in CHOICES:
            for other in {*CATALOG_FIELDS} - {choice.name}:
                groups = {choice.name: group(long), other: group(long)}
                with self.subTest(choice.name, other=other):
                    self.assertEqual(422, self.search(**groups))

    def test_the_list_on_the_page_offers_only_values_of_the_catalog(self):
        known = {name: frozenset({"known"}) for name in CATALOG_FIELDS}
        state = {"topic": "潮位"}
        with patch.object(
            EditConditions, "catalog_values", AsyncMock(return_value=known)
        ):
            for name in CATALOG_FIELDS:
                for value, code in (("known", 200), ("invented", 422)):
                    chosen = {"group": f"{name}_include", "values": [value]}
                    edit = {"op": "add", "value": chosen}
                    with self.subTest(name, value=value):
                        self.assertEqual(
                            code, self.status(state=state, edit=edit)
                        )


@pytest.mark.parametrize(
    ("choice", "phrase"),
    [
        pytest.param(choice, phrase, id=phrase)
        for choice in CHOICES
        for phrase, values in choice.words.items()
        if values
    ],
)
@pytest.mark.parametrize(
    "group_in_force", [None, group(["x"]), group(exclude=["x"])]
)
@pytest.mark.parametrize("side", ["include", "exclude"])
def test_a_question_sets_only_what_the_choice_allows(
    choice: Choice,
    phrase: str,
    group_in_force: dict[str, Any] | None,
    side: str,
):
    """A refusal that can't be a condition leaves the search as it is."""
    state = SearchState(topic="潮位", **{choice.name: group_in_force})
    (mention,) = read_mentions(phrase)
    # Beside values in force, the planner is offered "only".
    role = side if side in allowed_roles(mention, state) else "only"
    applied = apply_roles(state, (mention,), {"1": role}, None, "refine")
    if side in choice.from_question:
        held = getattr(getattr(applied.state, choice.name), side)
        assert {*choice.words[phrase]} <= {*held}
        assert applied.notices == ()
    else:
        assert applied.state == state
        assert applied.placed == {"1": "notice"}
        # The notice names the phrase, and not what the model made of it.
        assert mention.text in applied.notices[0]
        assert "排除" not in applied.notices[0]


@EACH_CHOICE
def test_the_planner_reads_the_meaning_only_beside_a_phrase(choice: Choice):
    state = SearchState(topic="潮位", **{choice.name: group(["x"])})
    for phrase in choice.words or [choice.label.en]:
        for query, told in ((phrase, True), ("tides", False)):
            mentions = read_mentions(query)
            request = planner_request(query, state, mentions, {})
            assert (choice.meaning in request.message) == (
                told or not choice.meaning
            )


@EACH_CHOICE
def test_the_offered_values_stay_within_the_reply(choice: Choice):
    rows = [
        {choice.name: tuple(f"{n} {k} " + "字" * 200 for k in range(30))}
        for n in range(20)
    ]
    options = result_facets(rows, {})[choice.name]
    assert 0 < len(options) <= MAX_FACET_OPTIONS
    assert len(json.dumps(options, ensure_ascii=False)) < MAX_FACET_BYTES


def test_a_trace_has_room_for_every_condition():
    fields = [*get_args(PlanningField)]
    assert CheckedPlan(action="refine", fields=fields).fields == fields
    keys = (*fields, "unsupported", "unapplied_time")
    outcomes = {key: [*ConditionOutcome] for key in keys}
    CommittedState(
        action="refine", has_topic=True, browse=False, outcomes=outcomes
    )


@EACH_CHOICE
def test_a_summary_never_takes_a_claim_from_a_choice(choice: Choice):
    """The record has to support a sentence; a filter value doesn't."""
    claim = "Zephyr 2099"
    values = {**conditions(None, None), choice.name: (claim,)}
    facts = dataset_input(1, document("a"), values)
    for english, text in ((False, f"收錄{claim}。"), (True, f"has {claim}.")):
        shown, _ = checked_sentences(
            [draft(1, text)], [facts], "潮位", english=english
        )
        assert claim not in json.dumps(shown, ensure_ascii=False)


@EACH_CHOICE
def test_a_dataset_without_the_value_is_never_confirmed(choice: Choice):
    wanted = "any", ("wanted",), ()
    missing = "unknown" if choice.unknown_if_missing else "outside"
    for record, expected in (
        ({}, missing),
        ({choice.name: ()}, missing),
        ({choice.name: ("other",)}, "outside"),
    ):
        assert choice_state(choice, choice.values(record), wanted) == expected
    assert choice_state(choice, ("wanted",), wanted) == "match"
