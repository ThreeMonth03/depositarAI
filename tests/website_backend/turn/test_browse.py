"""Check a search by period alone and the next question with a topic."""

from unittest.mock import patch

from tests.support.dataset_fixtures import browse_bundle, formats

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_bare_time_browses_in_the_browser(self):
        backend = self.use_conversation_engine()
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"去年": "include"},
        }
        with patch(
            "depositarai.api.conversation.execute.periods.sealed_bundle",
            return_value=browse_bundle(),
        ):
            reply = self.reference_turn("去年", 0)
        self.assertEqual("none", reply.reason)
        self.assertEqual([], reply.notices)
        self.assertEqual("", reply.state.topic)
        self.assertEqual(
            "2025-01-01", reply.search.applied_conditions.time.start
        )
        self.assertEqual(
            "2025-12-31", reply.search.applied_conditions.time.end
        )
        self.assertEqual(reply.state, self.store.get(self.token).state)
        self.assertEqual(
            ["scope", "conversation_plan"], [op for op, _, _ in backend.calls]
        )

    def test_a_subject_after_browsing_keeps_the_conditions(self):
        backend = self.use_conversation_engine()
        self.enterContext(
            patch(
                "depositarai.api.conversation.execute.periods.sealed_bundle",
                return_value=browse_bundle(),
            )
        )
        backend.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"PDF": "include", "2020 年": "include"},
        }
        first = self.reference_turn("PDF、2020 年", 0)
        self.assertTrue(first.state.browse)
        topic = "外海湧浪紀錄"
        backend.plan = {"kind": "refine", "topic": topic}
        backend.calls.clear()
        second = self.reference_turn(topic, 1)
        self.assertFalse(second.state.browse)
        self.assertEqual(topic, second.state.topic)
        self.assertEqual(first.state.formats, second.state.formats)
        self.assertEqual(first.state.time, second.state.time)
        self.assertEqual([], second.notices)
        (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual(topic, payload["query"])
        self.assertEqual(formats(["PDF"]), payload["conditions"]["formats"])
        self.assertEqual(
            {"start": "2020-01-01", "end": "2020-12-31"},
            payload["conditions"]["time"],
        )
