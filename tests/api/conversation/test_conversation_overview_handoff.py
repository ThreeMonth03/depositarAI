"""Keep search responses independent of overview generation."""

import pytest

from search.api.conversation.wire_types import TurnRequest
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import PLAN

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ConversationHTTPTests(ConversationHTTPCase):
    def test_pipeline_uses_one_planner_no_summary(self):
        response = self.send()
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["status"], "ok")
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
                "rerank",
            ],
        )
        self.assertEqual(value["state"]["topic"], "氣候")
        self.assertEqual(
            value["search"]["context_used"]["reference_date"], "2026-09-18"
        )
        self.assertTrue(
            {"answer", "planning_status", "clarification"}.isdisjoint(
                value["search"]
            )
        )

    def test_overview_question_wording_does_not_change_search(self):
        topic = "北溪 河深"
        self.backend.plan = {**PLAN, "topic": topic}
        for query, expected in (
            ("北溪有多深？", topic),
            ("How deep is North Creek?", "deep North Creek"),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                value = self.send(query=query).json()
                self.assertEqual(
                    ("ok", []), (value["status"], value["notices"])
                )
                calls = {op: payload for op, payload, _ in self.backend.calls}
                self.assertEqual(
                    TurnRequest(query=query).query, calls["scope"]["query"]
                )
                self.assertFalse(calls["conversation_plan"]["value_question"])
                self.assertEqual(expected, calls["retrieve"]["query"])
