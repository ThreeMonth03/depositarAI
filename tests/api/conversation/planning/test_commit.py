"""Check when a plan takes effect and when a turn releases capacity."""

import asyncio
from unittest.mock import AsyncMock, patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.admission import Busy
from tests.support.conversation_http import CLOCK
from tests.support.dataset_fixtures import IDS, PLAN, ConversationFixture
from tests.support.dataset_fixtures import formats as format_state

from .fixtures import PlanningCase


class PlanningBoundaryTests(PlanningCase):
    def test_capacity_lost_after_admission_is_not_a_busy_reply(self):
        # Callers read 429 busy as "never admitted"; a planned turn has run.
        request = TurnRequest(query="氣候", context=CLOCK)
        with patch.object(
            self.engine.search,
            "search",
            AsyncMock(side_effect=Busy("retrieval busy")),
        ):
            result = asyncio.run(self.engine.turn(request, "busy-after-plan"))
        self.assertEqual(result.status, "unavailable")
        self.assertIn("conversation_plan", result.timing_ms)
        self.assertIs(result.state, request.state)
        self.assertEqual(self.engine.slots.used, 0)

    def test_failure_fallback_and_timing_keep_commit_boundary(self):
        for failing in ("retrieve", "rerank"):
            with self.subTest(stage=failing):
                backend = ConversationFixture()
                backend.plan = {
                    **PLAN,
                    "kind": "refine",
                    "topic": None,
                    "roles": {"CSV": "include"},
                }
                backend.fail = failing
                engine = ConversationEngine(self.settings, backend)
                request = TurnRequest(
                    query="CSV", state=SearchState(topic="氣候"), context=CLOCK
                )
                original = request.model_dump()
                result = asyncio.run(engine.turn(request, "planning-fallback"))
                self.assertEqual(request.model_dump(), original)
                self.assertIn("conversation_plan", result.timing_ms)
                self.assertGreaterEqual(result.timing_ms["total"], 0)
                self.assertNotIn("private error", result.model_dump_json())
                if failing == "retrieve":
                    self.assertEqual(result.status, "unavailable")
                    self.assertIs(result.state, request.state)
                    self.assertIsNone(result.search)
                    self.assertEqual(result.notices, [])
                else:
                    self.assertEqual(result.status, "ok")
                    self.assertEqual(
                        result.state.formats.model_dump(),
                        format_state(["CSV"]),
                    )
                    self.assertEqual(result.search.rerank_status, "fallback")
                    self.assertEqual(
                        result.search.warnings,
                        [
                            "unknown_condition_results_retained",
                            "rerank_unavailable",
                        ],
                    )
                    # Retrieval order is kept within each condition label.
                    unknown = [
                        card.dataset_id
                        for card in result.search.cards
                        if card.condition_status == "unknown"
                    ]
                    self.assertEqual(unknown[0], IDS[0])

    def test_planner_cancellation_releases_capacity(self):
        async def scenario():
            entered, finished = asyncio.Event(), asyncio.Event()
            original_call = self.backend.call

            async def paused(operation, payload, timeout):
                value = await original_call(operation, payload, timeout)
                if operation == "conversation_plan":
                    entered.set()
                    try:
                        await asyncio.Future()
                    finally:
                        finished.set()
                return value

            self.backend.call = paused
            request = TurnRequest(
                query="氣候", state=SearchState(topic="河川"), context=CLOCK
            )
            original = request.model_dump()
            task = asyncio.create_task(
                self.engine.turn(request, "planning-cancel")
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=2)
                self.assertTrue(finished.is_set())
                self.assertEqual(request.model_dump(), original)
            finally:
                self.backend.call = original_call
                if not task.done():
                    task.cancel()
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True), timeout=2
                )
            result = await self.engine.turn(request, "planning-reuse")
            self.assertEqual(result.status, "ok")
            self.assertEqual(request.model_dump(), original)

        asyncio.run(scenario())
