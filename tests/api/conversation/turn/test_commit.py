"""Name the conditions that a message ended."""

import pytest

from search.api.conversation.commit import turn_notices
from search.api.conversation.turn.apply import apply_roles
from search.api.conversation.turn.ask import Reply
from search.api.conversation.turn.mentions import read_mentions
from search.api.conversation.wire_types import SearchState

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
            query, previous, mentions, applied, Reply("refine")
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
