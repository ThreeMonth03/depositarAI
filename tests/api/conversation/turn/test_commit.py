"""Name the conditions that a message ended."""

from itertools import product

import pytest

from depositarai.api.conversation.commit import turn_notices
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire_types import SearchState

HERON = {
    "topic": "夜鷺",
    "time": {"start": "2016", "end": "2018"},
    "formats": {"include": ["KML"]},
    "place": f"prefer:{10015}",
}


def cleared(query, roles, state=None, topic=None):
    """Return the ended conditions that the reply names."""
    previous = SearchState.model_validate(state or HERON)
    mentions = read_mentions(query)
    numbers = {str(n): role for n, role in enumerate(roles, 1)}
    applied = apply_roles(previous, mentions, numbers, topic, "refine")
    return [
        label["value"]
        for notice in turn_notices(
            query, previous, mentions, applied, "refine"
        )
        for item in notice.items
        if item.get("code") == "conditions_cleared"
        for label in item["params"]["labels"]
    ]


@pytest.mark.parametrize(
    ("query", "ended"),
    [
        ("up to 2015", ["period_after 2016"]),
        ("直到 2012 年", ["period_after 2016"]),
        ("before 2010", ["period_after 2016"]),
        ("since 2020", ["period_before 2018"]),
        ("2019 年以後", ["period_before 2018"]),
        # The other end still holds.
        ("up to 2017", []),
        ("2017 年以後", []),
        ("2020 年", []),
    ],
)
def test_the_person_hears_which_end_of_the_period_ended(query, ended):
    assert cleared(query, ["include"]) == ended
    # A more precise subject changes nothing about that.
    assert cleared(query, ["include"], topic="夜鷺巢位") == ended


@pytest.mark.parametrize(
    ("query", "roles", "ended"),
    [
        ("取消所有條件", ["remove"], ["place", "time", "formats"]),
        ("取消所有條件，但保留地區", ["remove", "keep"], ["time", "formats"]),
        ("取消所有條件，格式不變", ["remove", "keep"], ["place", "time"]),
        (
            "clear all filters, but keep the format",
            ["remove", "keep"],
            [
                "place",
                "time",
            ],
        ),
    ],
)
def test_the_cleared_conditions_leave_out_the_kept_ones(query, roles, ended):
    assert cleared(query, roles) == ended


@pytest.mark.parametrize(
    ("query", "roles", "ended"),
    [
        # Without 只 or 改成, the person may not expect the KML to go.
        ("CSV", ["only"], ["KML"]),
        ("CSV is fine too", ["only"], ["KML"]),
        ("CSV", ["also"], []),
        ("只要 CSV", ["only"], []),
        ("改成 CSV", ["only"], []),
        ("CSV instead", ["only"], []),
        ("make that CSV", ["only"], []),
        ("不要 KML，要 CSV", ["exclude", "only"], []),
        ("格式不限", ["remove"], []),
        # Adding a format does not replace the others.
        ("only add CSV", ["only"], []),
        ("CSV, but not from 2012", ["only", "exclude"], ["KML"]),
        # The wording takes nothing away, and the planner does.
        ("don't take KML away, just add CSV", ["remove", "also"], ["KML"]),
        ("別動到 KML 的設定", ["remove"], ["KML"]),
        ("2016 到 2018 年的夜鷺", ["remove"], ["time"]),
        ("2020 年", ["include"], []),
        ("不限時間", ["remove"], []),
    ],
)
def test_the_person_hears_of_a_condition_that_ends_unasked(
    query, roles, ended
):
    assert cleared(query, roles) == ended


EVERY_FIELD = {
    "topic": "夜鷺",
    "time": {"start": "2016", "end": "2018"},
    "formats": {"include": ["KML", "PDF"]},
    "extensions": {"include": ["zip"]},
    "place": f"county:{63000}",
}


@pytest.mark.parametrize("subject", ["", "找巢位，"])
@pytest.mark.parametrize(
    "wording", ["{}", "要{}", "加{}", "{}別拿掉", "不要匯出{}", "keep {}"]
)
@pytest.mark.parametrize(
    "value",
    ["CSV", "KML", "KML、CSV", ".zip", ".rar", "2016 到 2018 年", "台北"],
)
def test_no_condition_ends_in_silence(value, wording, subject):
    """A condition stays, or the message or the reply names its end.

    The placement of the mentions cannot show this. A KML that ended because
    of a role for "KML" has its place, although the message asked to keep it.
    """
    query = subject + wording.format(value)
    previous = SearchState.model_validate(EVERY_FIELD)
    mentions = read_mentions(query)
    for roles in product(*(allowed_roles(m, previous) for m in mentions)):
        numbers = {str(n): role for n, role in enumerate(roles, 1)}
        after = apply_roles(previous, mentions, numbers, None, "refine").state
        named = cleared(query, roles, EVERY_FIELD)
        refused = {
            text
            for mention in mentions
            if mention.cue == "exclude"
            for text in (mention.field, *mention.values)
        }
        for field in ("formats", "extensions"):
            before = set(getattr(previous, field).include)
            now = set(getattr(getattr(after, field), "include", ()))
            assert before <= now | refused | {*named}, roles
        for field in ("time", "place"):
            ended = not getattr(after, field)
            assert not ended or field in refused | {*named}, roles
