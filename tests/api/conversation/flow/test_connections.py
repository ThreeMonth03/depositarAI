"""Validate entry points, typed edges and the order of steps."""

import re
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation.agents import load
from depositarai.api.conversation.agents.classes import operator_diagnostics
from depositarai.api.conversation.agents.load import DEFAULT
from depositarai.api.conversation.flow import MessagePiece, prepare
from depositarai.api.conversation.message import Judged, MessageReading
from depositarai.api.conversation.overview.ask import WriteDrafts
from depositarai.api.conversation.planning import NoPlan, PlanSearch
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.conversation.wire.public_replies import UNAVAILABLE
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from tests.support.site_flow import site_engine

from .fixtures import rows


@pytest.mark.parametrize(
    ("name", "change", "error"),
    [
        ("judge", {"class": "unknown.Check"}, "cannot import"),
        ("judge", {"class": "JudgeMessage"}, "file.Class"),
        ("judge", {"id": "read"}, "id: already used by row 2"),
        ("judge", {"next": []}, "mapping of outcomes"),
        ("judge", {"model": "scope"}, "only id"),
        ("judge", {"next": {}}, "next"),
        (
            "judge",
            {"next": {"judged": "agents", "other": "end"}},
            "next.*unknown outcome",
        ),
        (
            "read",
            {"next": {"read": "agents"}},
            "MessageReading.*Judged.*row 3",
        ),
        ("read", {"next": {"read": "read"}}, "must be below"),
        ("read", {"next": {"read": "missing"}}, "no row has"),
        ("read", {"next": {"read": "end"}}, "TurnResponse"),
        (
            "judge",
            {"next": {"judged": "agents", "refused": "missing"}},
            "next.refused.*end",
        ),
        ("plan", {"next": {"planned": "apply"}}, "next"),
        ("edit", {"next": {"edited": "end"}}, "TurnResponse"),
    ],
)
def test_bad_edges_fail_before_a_turn(name, change, error):
    plan = rows()
    next(row for row in plan if row.get("id") == name).update(change)
    with pytest.raises(ValueError, match=f"row .*{error}"):
        prepare(plan, MessagePiece)


@pytest.mark.parametrize(
    "entry",
    [
        {"message": "judge", "edit": "edit"},
        {"message": "read", "edit": "read"},
        {"message": "edit", "edit": "read"},
        {"message": "read", "edit": "missing"},
        {"message": "read", "edit": []},
    ],
)
def test_bad_entries_fail_at_start(entry):
    plan = rows()
    plan[0]["entry"] = entry
    with pytest.raises(SettingsError, match="row 1: entry"):
        prepare(plan, MessagePiece)


@pytest.mark.parametrize("first", [{}, {"entry": {"message": "read"}}])
def test_a_list_for_messages_begins_with_its_entries(first):
    with pytest.raises(SettingsError, match="row 1: begin with entry"):
        prepare([first, *rows()[1:]], MessagePiece)


@pytest.mark.parametrize("name", ["message", "literal"])
@pytest.mark.parametrize("key", ["id", "next", "private_key"])
def test_only_entry_belongs_in_the_first_row(tmp_path, name, key):
    plan = yaml.safe_load(DEFAULT.read_bytes())[name]
    plan[0][key] = "EXAMPLE_PRIVATE_TEXT"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({name: plan}))
    with pytest.raises(
        SettingsError, match="row 1: .*use only entry"
    ) as caught:
        load.load(load.read_settings(None), tmp_path)
    assert "private_key" not in str(caught.value)
    assert "EXAMPLE_PRIVATE_TEXT" not in str(caught.value)
    with (
        operator_diagnostics(),
        pytest.raises(SettingsError, match=f'"{key}": use only entry'),
    ):
        load.load(load.read_settings(None), tmp_path)


def test_old_flow_reports_entry_and_moved_class_together(tmp_path):
    plan = rows()
    plan[0] = {
        "id": "dispatch",
        "class": "depositarai.api.conversation.message.Dispatch",
        "next": plan[0]["entry"],
    }
    plan[-1]["class"] = "depositarai.api.conversation.engine.PlainSearch"
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    with pytest.raises(SettingsError) as error:
        site_engine(tmp_path)
    first, last = error.value.mistakes
    assert "row 1:" in first and "entry" in first
    assert f"row {len(plan)}:" in last and "ImportError" in last


def test_step_for_the_wrong_list_fails_at_start():
    plan = rows()
    plan[1]["class"] = f"{WriteDrafts.__module__}.WriteDrafts"
    with pytest.raises(SettingsError, match="row 2.*MessagePiece"):
        prepare(plan, MessagePiece)


def test_usual_must_name_an_outcome(monkeypatch):
    monkeypatch.setattr(PlanSearch, "usual", "planed")
    with pytest.raises(SettingsError, match="row 5: .*usual.*planned"):
        prepare(rows(), MessagePiece)


def test_optional_must_be_a_tuple(monkeypatch):
    monkeypatch.setattr(PlanSearch, "optional", ["count"])
    with pytest.raises(SettingsError, match="row 5: .*optional.*tuple"):
        prepare(rows(), MessagePiece)


def test_main_wiring_cannot_send_ordinary_plans_to_count(tmp_path):
    plan = rows()
    plan[2]["next"] = {"judged": "agents", "refused": "end"}
    plan[4]["next"] |= {"planned": "count", "count": "apply"}
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    with pytest.raises(
        SettingsError, match=r"row 5: next\.planned.*CountCatalog"
    ):
        site_engine(tmp_path)


def test_main_wiring_cannot_send_counts_to_ordinary_apply():
    plan = rows()
    plan[4]["next"]["count"] = "apply"
    plan.pop(6)
    with pytest.raises(
        SettingsError, match=r"row 5: next\.count.*CountCatalog"
    ):
        prepare(plan, MessagePiece)


@pytest.mark.parametrize("extra", [False, True])
def test_a_judged_flow_requires_one_plain_step(extra):
    plan = rows()
    planner = next(row for row in plan if row.get("id") == "plan")
    if extra:
        plan.append({**plan[-1], "id": "second"})
        planner["class"] = f"{__name__}.TwoFallbacks"
        planner["next"]["other"] = "second"
    else:
        plan = plan[:3] + plan[-3:-1]
        plan[2]["class"] = f"{__name__}.NoFallback"
        plan[2]["next"] = {"judged": "stop"}
        plan.insert(
            3,
            {
                "id": "stop",
                "class": f"{__name__}.Stop",
                "next": {"answered": "end"},
            },
        )
    with pytest.raises(SettingsError, match="NoPlan") as caught:
        prepare(plan, MessagePiece)
    if extra:
        assert f"row {len(plan) - 1}" in str(caught.value)
        assert f"row {len(plan)}" in str(caught.value)


class Stop(MessagePiece):
    Input = Judged
    Output: ClassVar = {"answered": TurnResponse}

    async def run(self, turn, value):
        return "answered", turn.response("unavailable", UNAVAILABLE)


class NoFallback(MessagePiece):
    Input = MessageReading
    Output: ClassVar = {"judged": Judged}

    async def run(self, turn, value):
        return "judged", Judged(value, KINDS)


class TwoFallbacks(PlanSearch):
    Output: ClassVar = {**PlanSearch.Output, "other": NoPlan}


def test_every_step_must_be_reachable():
    plan = rows()
    plan.append({**plan[-1], "id": "unused"})
    with pytest.raises(SettingsError) as error:
        prepare(plan, MessagePiece)
    assert str(error.value) == (
        f"row {len(plan)}: id: no row above leads to it, "
        "so write this id under next there"
    )


def test_a_row_above_the_ones_that_name_it_learns_its_place():
    plan = rows()
    for row in plan[-2:]:
        row["next"]["reply"] = "again"
    plan.insert(
        -2,
        {
            "id": "again",
            "class": f"{__name__}.Again",
            "next": {"done": "end"},
        },
    )
    with pytest.raises(SettingsError) as error:
        prepare(plan, MessagePiece)
    last = len(plan)
    assert str(error.value) == (
        f"row {last - 2}: id: put this row below row {last - 1}, "
        f"row {last} because a row can only lead to rows below it"
    )
    prepare([*plan[:-3], *plan[-2:], plan[-3]], MessagePiece)


class Again(MessagePiece):
    Input = TurnResponse
    Output: ClassVar = {"done": TurnResponse}

    async def run(self, turn, value):
        return "done", value


def test_a_list_with_only_the_own_rows_asks_for_the_whole_one():
    plan = [{"entry": {"message": "read", "edit": "edit"}}, rows()[1]]
    plan[1]["next"]["read"] = "judge"
    with pytest.raises(
        SettingsError, match=r"row 1: entry\.edit: no row has this id.*whole"
    ):
        prepare(plan, MessagePiece)


@pytest.mark.parametrize("name", ["message", "literal", "summary"])
def test_one_list_can_be_copied_alone(tmp_path, name):
    """A list must not use an anchor of another one."""
    text = DEFAULT.read_text()
    [alone] = re.findall(rf"^{name}:\n(?:[ #].*\n|\n)+", text, re.M)
    (tmp_path / "flow.yaml").write_text(alone)
    site = load.load(load.read_settings(None), tmp_path)
    assert site.flow_overrides == {name: load.FlowOverride()}
