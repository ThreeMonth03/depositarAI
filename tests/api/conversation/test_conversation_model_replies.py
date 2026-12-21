"""Regression replays of live-model proposals from main and its candidate."""

import json
import unittest
from collections import deque
from unittest.mock import patch

import pytest

from search.api.conversation import engine, worker
from search.operations.shared.paths import repository_root
from tests.support.conversation_http import with_slot_reply
from tests.support.dataset_fixtures import (
    IDS,
    ConversationHTTPFixture,
    browse_bundle,
)

pytestmark = pytest.mark.image


class CapturedPlanHTTPTests(unittest.TestCase):
    def setUp(self):
        self.http = ConversationHTTPFixture(self)
        bundle = browse_bundle()
        for row in bundle.documents:
            bundle.condition_metadata[row["dataset_id"]]["title"] = row[
                "title"
            ]
        self.enterContext(
            patch.object(
                engine.catalog_answers, "sealed_bundle", return_value=bundle
            )
        )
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
            (
                repository_root()
                / "tests/support/conversation_model_replies.json"
            ).read_text(encoding="utf-8")
        )
        for name, case in cases.items():
            with self.subTest(name=name):
                self._assert_search(self._replay(case), case["expected"])

    def _replay(self, case):
        proposals = deque(case["proposals"])
        backend = self.http.backend
        other_call = backend.call

        def generate(_prompt, message, _schema, **_kwargs):
            raw = proposals.popleft() if len(proposals) > 1 else proposals[0]
            mentions = json.loads(message).get("mentions")
            if mentions:
                raw = with_slot_reply(raw, mentions, case["roles"])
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
                query=case["query"],
                state=case["previous"],
                previous_dataset_ids=IDS[:3] if case.get("shown") else [],
            )
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertEqual("ok", result["status"])
        if case.get("repair"):
            self.assertIn("conversation_search_repair", result["timing_ms"])
        return result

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
