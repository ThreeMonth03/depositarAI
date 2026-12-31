"""Check time budgets and the recorded outcome of each attempt."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from depositarai.api.conversation import context, engine, planning
from depositarai.api.conversation.message import MessageReading
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval import search_run
from depositarai.api.shared import model_transport
from depositarai.api.shared.backend_contract import (
    before_deadline,
    parent_deadline,
)
from depositarai.api.shared.model_calls import ModelCalls
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_slots import (
    ModelSlots,
    current_model_slots,
    model_caller,
)
from tests.support.dataset_fixtures import PLAN, browse_bundle, in_memory
from tests.support.model_requests import ADDRESS, PLAN_TEXT, REPLIES, OurModel

from .fixtures import CENSUS, PlanningCase


class PlanningBoundaryTests(PlanningCase):
    def timed_plans(self, first_seconds):
        # A whole second: with a fraction, a sum at the limit is rounded.
        now = float(round(time.monotonic()))
        end = now + 30
        clock = SimpleNamespace(monotonic=lambda: now)
        budgets = []

        def answer(payload):
            nonlocal now
            budgets.append(round(parent_deadline.get() - now, 3))
            if payload["second_try"] is None:
                now += first_seconds
                return {"error": "planner_incomplete"}
            now += 9
            return PLAN

        self.backend.plan = answer
        with (
            patch("asyncio.to_thread", in_memory),
            patch(
                "depositarai.api.conversation.execute.browse.sealed_bundle",
                return_value=browse_bundle(),
            ),
            patch.object(engine, "time", clock),
            patch.object(context, "time", clock),
            patch.object(planning, "time", clock),
            patch.object(search_run, "time", clock),
            before_deadline(end),
        ):
            result = asyncio.run(
                self.engine.turn(TurnRequest(query="氣候"), "test")
            )
        return result, budgets

    def test_retry_needs_time_for_another_plan_as_long_as_the_first(self):
        for first, expected in ((11, [20]), (10, [20, 10])):
            with self.subTest(first=first):
                _, budgets = self.timed_plans(first)
                self.assertEqual(expected, budgets)

    def test_both_plans_cost_time_even_when_the_first_is_unusable(self):
        result, budgets = self.timed_plans(6)
        self.assertEqual("ok", result.status)
        self.assertEqual("氣候", result.state.topic)
        self.assertEqual([20, 14], budgets)
        self.assertEqual(15_000, result.timing_ms["conversation_plan"])
        self.assertEqual(15_000, result.timing_ms["total"])
        [remaining] = [
            timeout
            for op, _, timeout in self.backend.calls
            if op == "retrieve"
        ]
        self.assertEqual(15, round(remaining, 3))

    def test_counting_each_reply_preserves_the_search_and_its_retry(self):
        self.check_replies(REPLIES)

    def test_a_hosted_planner_has_the_same_limit_and_retry(self):
        # The form of a service has no roles when there are none.
        wrapped = '{"reply":' + PLAN_TEXT.replace(',"roles":{}', "") + "}"
        replies = {
            "used": ("stop", wrapped, ""),
            "complete_at_limit": ("length", wrapped, ""),
            "cut_at_limit": ("length", wrapped[:-1], ""),
            "invalid_json": ("stop", "PRIVATE", ""),
            "outside_schema": ("stop", wrapped.replace("氣候", ""), ""),
        }
        service = ModelService(ADDRESS, "test")
        with patch.object(
            model_transport.ModelService,
            "from_environment",
            return_value=service,
        ):
            self.check_replies(replies)

    def test_a_topic_from_elsewhere_still_gets_a_second_read(self):
        model = OurModel(PLAN_TEXT.replace("氣候", "火山"), "length")
        calls = ModelCalls()
        with model_caller(None, calls):
            result = self.scripted_turn("氣候", model, PLAN, first_search=True)
        self.assertEqual("氣候", result.state.topic)
        self.assertEqual(1, len(model.requests))
        self.assertEqual("topic from elsewhere", calls.retry_reason)

    def check_replies(self, replies):
        query = "氣候"
        good = self.scripted_turn(query, PLAN, first_search=True)
        failed = {"error": "planner_incomplete"}
        plain = self.scripted_turn(query, failed, failed, first_search=True)
        for outcome, (stop, content, thinking) in replies.items():
            model = OurModel(content, stop, thinking)
            slots = ModelSlots()
            token = current_model_slots.set(slots)
            self.addCleanup(current_model_slots.reset, token)
            calls = ModelCalls()
            used = outcome in {"used", "complete_at_limit"}
            attempts = 1 if used else 2
            with (
                self.subTest(outcome=outcome),
                model_caller(None, calls),
            ):
                actual = self.scripted_turn(
                    query, *([model] * attempts), first_search=True
                )
                expected = good if used else plain
                timings = {"timing_ms": True, "search": {"timing_ms"}}
                self.assertEqual(
                    expected.model_dump(exclude=timings),
                    actual.model_dump(exclude=timings),
                )
                self.assertEqual(attempts, len(model.requests))
                self.assertEqual(
                    None if used else "unreadable reply", calls.retry_reason
                )
                self.assertIn(
                    f'outcome="{outcome}"}} {attempts}\n', slots.metrics()
                )

    def test_each_second_request_keeps_its_first_doubt(self):
        refine = {"kind": "refine"}
        cases = {
            planning.PlannerRetry.POSSIBLE_SEARCH: (
                "Sorry, Taipei 2020",
                refine,
            ),
            planning.PlannerRetry.NO_TOPIC: (
                "CSV, river levels",
                {"kind": "new_search"},
            ),
            planning.PlannerRetry.UNREADABLE: (
                "氣候",
                {"error": "planner_incomplete"},
            ),
            planning.PlannerRetry.NO_CHANGE: ("只要冬天的", refine),
            planning.PlannerRetry.FOREIGN_TOPIC: (
                "只要冬天的",
                {**refine, "topic": CENSUS},
            ),
            planning.PlannerRetry.REFUSED_WITH_TITLES: (
                "只要冬天的",
                {"kind": "unsafe"},
            ),
            planning.PlannerRetry.UNUSABLE_COUNT: (
                "How many people visited Taijiang National Park last year?",
                {
                    "kind": "count",
                    "topic": "people visited Taijiang National Park",
                },
            ),
            planning.PlannerRetry.ASKED_BACK: (
                "river levels",
                {"kind": "clarify"},
            ),
            planning.PlannerRetry.REFUSED_ALONE: (
                "river levels",
                {"kind": "unsafe"},
            ),
        }
        self.backend.opinion = {"asks_for": "data"}
        self.assertEqual(set(planning.PlannerRetry), cases.keys())
        for reason, (query, first) in cases.items():
            calls = ModelCalls()
            with self.subTest(reason=reason), model_caller(None, calls):
                self.scripted_turn(
                    query,
                    first,
                    {"error": "planner_incomplete"},
                    first_search=reason
                    in {
                        planning.PlannerRetry.NO_TOPIC,
                        planning.PlannerRetry.UNUSABLE_COUNT,
                        planning.PlannerRetry.ASKED_BACK,
                        planning.PlannerRetry.REFUSED_ALONE,
                    },
                )
                self.assertEqual(reason, calls.retry_reason)
                self.assertEqual(2, calls.snapshot()["planner"]["attempts"])

    def test_only_an_actual_retry_records_the_first_doubt(self):
        for left, expected in ((0, None), (60, "unreadable reply")):
            calls = ModelCalls()
            attempt = AsyncMock(
                side_effect=[
                    (None, "unreadable reply"),
                    (PLAN, ""),
                ]
            )
            with (
                model_caller(None, calls),
                patch.object(planning.PlanSearch, "_ask_and_check", attempt),
                patch.object(planning, "_seconds_left", return_value=left),
            ):
                proposed = planning.PlanSearch()._propose(
                    None,
                    planning.Judged(
                        MessageReading(SearchState(), (), False), ()
                    ),
                    [],
                )
                if expected is None:
                    with self.assertRaises(planning.PlanUnavailableError):
                        asyncio.run(proposed)
                else:
                    self.assertEqual(PLAN, asyncio.run(proposed))
            self.assertEqual(expected, calls.retry_reason)
            self.assertEqual(
                1 if expected is None else 2,
                calls.snapshot()["planner"]["attempts"],
            )
