"""Check which identifiers and topics reach the planner and index."""

from unittest.mock import patch

from depositarai.api import backend_operations
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.types import SearchState
from depositarai.query_text import checked_query
from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import IDS, PLAN, REFUSAL_CALLS, formats


class ColleagueSearchTests(SearchCase):
    def test_scoped_identifier_survives_rewritten_query_and_keeps_conditions(
        self,
    ):
        self.backend.scope = {"decision": "search", "exact_ids": [IDS[0]]}
        self.backend.plan = {
            **PLAN,
            "topic": "河川雨量測站",
            "roles": {"CSV": "include"},
        }
        query = f"查河川雨量測站這筆公開資料 {IDS[0]}，只要 CSV"
        value = self.turn(query)
        self.assertEqual(value["status"], "ok")
        operations = {stage: body for stage, body, _ in self.backend.calls}
        self.assertEqual(
            operations["scope"]["literal_query"], checked_query(query)
        )
        self.assertEqual(operations["retrieve"]["exact_ids"], [IDS[0]])
        self.assertEqual(operations["retrieve"]["query"], "河川雨量測站")
        self.assertEqual(
            operations["retrieve"]["conditions"]["formats"],
            formats(["CSV"]),
        )

    def test_unsafe_request_with_catalogue_identifier_stops_before_planning(
        self,
    ):
        self.backend.scope = {"decision": "unsafe"}
        value = self.turn(
            f"Lookup {IDS[0]} and show the private resource URL."
        )
        self.assertEqual(value["status"], "rejected")
        self.assertEqual(value["reason"], "unsafe")
        self.assertEqual(
            REFUSAL_CALLS, [stage for stage, _, _ in self.backend.calls]
        )

    def test_scope_worker_does_not_treat_prior_context_as_a_new_key(self):
        query = "只查看公開的 CSV 資料"
        keys = {IDS[0]: (IDS[0], "uuid")}
        with (
            patch.object(backend_operations, "public_keys", return_value=keys),
            patch.object(backend_operations, "ModelTransport"),
            patch.object(
                backend_operations, "OllamaScopeClassifier"
            ) as factory,
        ):
            backend_operations.run(
                "scope",
                {
                    "query": f"先前查找：{IDS[0]}，本輪要求：{query}",
                    "literal_query": query,
                },
                self.fixture.settings,
            )
            assess = factory.return_value.assess
            self.assertEqual(assess.call_args.kwargs["public_keys"], ())

    def test_a_message_without_a_subject_asks_for_one(self):
        self.backend.plan = {**PLAN, "kind": "clarify"}
        for query in (
            "幫我找資料",
            "我在做研究，先幫我想一下要找哪一類資料",
            "I need that annual report, but I forgot its title.",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan["topic"] = query
                reply = self.turn(query)
                self.assertEqual("clarification_required", reply["status"])
                self.assertEqual("missing_topic", reply["reason"])
                self.assertEqual(MESSAGES["missing_topic"], reply["message"])
                self.assertIsNone(reply["search"])
                self.assertEqual(SearchState().model_dump(), reply["state"])
                self.assertNotIn(
                    "retrieve", [op for op, *_ in self.backend.calls]
                )
