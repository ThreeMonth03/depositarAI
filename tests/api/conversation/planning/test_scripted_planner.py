"""Check the scripted planner that the other tests of this folder use."""

import asyncio
import json

from depositarai.api.conversation.turn.ask import planner_request
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState
from tests.support.dataset_fixtures import (
    PLAN,
    ConversationFixture,
    FixtureError,
    RoleChoice,
)

from .fixtures import PlanningCase


def test_planner_records_each_choice_in_request_order():
    backend = ConversationFixture()
    query = "只要 2024 年的 CSV，不要 PDF"
    request = planner_request(query, SearchState(), read_mentions(query), {})
    backend.plan = {**PLAN, "roles": {"CSV": "only", "3": "exclude"}}
    reply = asyncio.run(backend.call("conversation_plan", dict(request), 1))
    assert json.loads(reply["reply"])["roles"] == {
        "1": "include",
        "2": "only",
        "3": "exclude",
    }
    assert backend.planner_choices == [
        [
            RoleChoice("2024 年", "include", False),
            RoleChoice("CSV", "only", True),
            RoleChoice("PDF", "exclude", True),
        ]
    ]


class PlanningBoundaryTests(PlanningCase):
    def test_no_test_can_script_an_impossible_reply(self):
        query = "第一筆是誰做的？"
        for plan in (
            {"kind": "record_question", "record": 1},
            {"kind": "record_question", "outside_schema": True},
        ):
            with (
                self.subTest(plan=plan),
                self.assertRaises(FixtureError),
            ):
                self.scripted_turn(query, plan)
