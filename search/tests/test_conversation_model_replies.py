"""Regression replays from the live-model candidate on main at 47b1c335."""

from collections import deque
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from search.api.conversation import engine, worker
from search.tests.fixtures import ConversationHTTPFixture, browse_bundle


class CapturedPlanHTTPTests(unittest.TestCase):
    def setUp(self):
        self.http = ConversationHTTPFixture(self)
        bundle = browse_bundle()
        self.enterContext(
            patch.object(engine, "sealed_bundle", return_value=bundle)
        )
        self.enterContext(
            patch.object(engine.periods, "sealed_bundle", return_value=bundle)
        )
        self.enterContext(
            patch(
                "search.api.retrieval.index.sealed_bundle", return_value=bundle
            )
        )

    def test_live_planner_regressions(self):
        cases = json.loads(
            Path(__file__)
            .with_name("conversation_model_replies.json")
            .read_text()
        )
        for name, case in cases.items():
            with self.subTest(name=name):
                self._replay(case)

    def _replay(self, case):
        proposals = deque(case["proposals"])
        backend = self.http.backend
        other_call = backend.call

        def generate(*_args, **_kwargs):
            raw = proposals.popleft() if len(proposals) > 1 else proposals[0]
            return {"status": "ok", "visible_output": json.dumps(raw)}

        async def call(operation, payload, timeout):
            if operation == "conversation_plan":
                return worker.plan(payload)
            return await other_call(operation, payload, timeout)

        with (
            patch.object(backend, "call", side_effect=call),
            patch.object(worker, "LocalPlanner") as planner,
            patch.object(worker, "ModelTransport"),
        ):
            planner.return_value.generate.side_effect = generate
            response = self.http.turn(
                query=case["query"], state=case["previous"]
            )
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertEqual("ok", result["status"])
        self._assert_search(result, case["expected"])

    def _assert_search(self, result, expected):
        state, search = result["state"], result["search"]
        if expected["topic"]:
            for term in expected["topic"]:
                self.assertIn(
                    term, result["retrieval_text"]["query"].casefold()
                )
                self.assertIn(term, state["topic"].casefold())
        else:
            self.assertEqual("", state["topic"])
            self.assertEqual("catalog-selection", search["ranking"])
        if years := expected["time"]:
            self.assertEqual(
                dict(zip(("start", "end"), map(str, years))), state["time"]
            )
            applied = search["applied_conditions"]["time"]
            self.assertEqual(f"{years[0]}-01-01", applied["start"])
            self.assertEqual(f"{years[1]}-12-31", applied["end"])
        else:
            self.assertIsNone(state["time"])
        for field in ("formats", "extensions"):
            self.assertEqual(expected[field], state[field])
            self.assertEqual(
                expected[field],
                (search["applied_conditions"] or {}).get(field),
            )
        if expected["notice"] == "reversed":
            self.assertEqual(1, len(result["notices"]))
            self.assertIn("已改為", result["notices"][0])
        elif expected["notice"] == "roc":
            self.assertTrue(result["notices"])
            self.assertTrue(
                all("已換算為西元" in note for note in result["notices"])
            )
        else:
            self.assertEqual([], result["notices"])
