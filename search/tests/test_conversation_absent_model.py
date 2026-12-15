"""CPU-only checks for turns that have no usable model proposal."""

from contextlib import AsyncExitStack
from itertools import product
from pathlib import Path
import unittest
from unittest.mock import patch

from search.api.conversation.contract import ConditionEditRequest, TurnRequest
from search.api.conversation.engine import ConversationEngine
from search.api.retrieval.engine import RetrievalEngine
from search.api.shared.admission import FairQueue
from search.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
)
from search.api.shared.config import Settings
from search.tests.fixtures import PLAN, ConversationFixture, formats


TEXT_TRIGGERS = {
    "queue-full": None,
    "planner-busy": BackendBusy("synthetic planner busy"),
    "unreadable": {"error": "planner_incomplete"},
    "invalid": {"action": "new_search", "topic": ["invalid"]},
    "timeout": BackendTimeout("synthetic planner timeout"),
    "failure": BackendFailure("synthetic planner failure"),
}

QUERIES = {
    "topic": ("find dune transect data", "找沙丘樣線資料"),
    "topic-switch": (
        "switch to dune transects, only PDF",
        "改查沙丘樣線，只要 PDF",
    ),
    "time": ("dune transects, 2020 to 2022", "沙丘樣線，2020 年到 2022 年"),
    "file": ("dune transects, PDF only", "沙丘樣線，只要 PDF"),
    "extension": (
        "dune transects, only .tiff files",
        "沙丘樣線，只要 .tiff 檔案",
    ),
    "place": ("dune transects, Tainan City", "沙丘樣線，臺南市"),
    "distance": ("dune transects, within 5 km", "沙丘樣線，5 公里內"),
    "language": (
        "find English-language dune transect datasets",
        "找英文的沙丘樣線資料",
    ),
    "mixed": (
        "dune transects, 2020 to 2022, PDF only, Tainan City",
        "沙丘樣線，2020 年到 2022 年，只要 PDF，臺南市",
    ),
}

TOPICS = ("marsh surveys", "鹽沼調查")
PENDING = ("marsh surveys near Taipei City", "臺北市附近的鹽沼調查")
CONTEXT = {"reference_time": "2026-08-10T01:00:00Z", "timezone": "Asia/Taipei"}
SETTINGS = Settings(
    "a" * 40, "b" * 64, Path("/synthetic-catalog"), Path("/unused"), True, 20
)


def prior_state(language):
    return {
        "topic": TOPICS[language],
        "time": {"start": "2024", "end": "2024"},
        "formats": formats(["CSV"]),
    }


def sweep_cases():
    for language, category, context, trigger in product(
        range(2), QUERIES, ("fresh", "committed", "pending"), TEXT_TRIGGERS
    ):
        yield (
            (language, category, context, trigger),
            TurnRequest(
                query=QUERIES[category][language],
                state=prior_state(language) if context != "fresh" else {},
                pending=PENDING[language] if context == "pending" else None,
                context=CONTEXT,
            ),
        )
    for language, trigger in product(range(2), TEXT_TRIGGERS):
        yield (
            (language, "pending-format", "pending", trigger),
            TurnRequest(
                query="PDF",
                state=prior_state(language),
                pending=PENDING[language],
                context=CONTEXT,
            ),
        )
    edits = {
        "topic": {"op": "repeat"},
        "time": {
            "op": "update",
            "value": {"group": "time", "start_year": 2021, "end_year": 2022},
        },
        "file": {
            "op": "update",
            "value": {
                "group": "formats_include",
                "mode": "any",
                "values": ["PDF"],
            },
        },
        "extension": {"op": "remove", "group": "extensions_include"},
        "place": {"op": "remove", "group": "place"},
        "language": {"op": "remove", "group": "language_include"},
    }
    for language, (category, edit) in product(range(2), edits.items()):
        yield (
            (language, category, "committed", "filter-bar"),
            (
                ConditionEditRequest(
                    state={
                        **prior_state(language),
                        "place": "region:南部",
                        "extensions": formats(["tiff"]),
                        "language": formats(["英文"]),
                    },
                    edit=edit,
                    context=CONTEXT,
                )
            ),
        )


class AbsentBackend(ConversationFixture):
    def __init__(self, proposal):
        super().__init__()
        self.plan = proposal

    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan":
            if self.plan is None:
                raise AssertionError("the queued-out turn called Propose")
            if isinstance(self.plan, Exception):
                self.calls.append((operation, payload, timeout))
                raise self.plan
        return await super().call(operation, payload, timeout)


async def run_case(request, trigger, *, scope="search", retrieval_error=None):
    backend = AbsentBackend(TEXT_TRIGGERS.get(trigger))
    backend.scope = {"decision": scope}
    backend.retrieval = retrieval_error
    engine = ConversationEngine(SETTINGS, backend, slots=FairQueue(waiting=0))
    with patch.object(RetrievalEngine, "supports_place", True):
        async with AsyncExitStack() as stack:
            if trigger == "queue-full":
                await stack.enter_async_context(engine.slots.claim("holder"))
            result = await engine.turn(request, "synthetic", "client")
    return result, backend.calls


class AbsentModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_triggers_apply_the_latest_pending_format(self):
        for language, trigger in product(range(2), TEXT_TRIGGERS):
            request = TurnRequest(
                query="PDF",
                pending=PENDING[language],
                state=prior_state(language),
                context=CONTEXT,
            )
            with self.subTest(language=language, trigger=trigger):
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(request, trigger)
                self.assertEqual("ok", result.status)
                self.assertEqual(request.state.topic, result.state.topic)
                self.assertEqual(request.state.time, result.state.time)
                self.assertEqual(["PDF"], result.state.formats.include)
                self.assertIsNone(result.state.place)
                self.assertEqual("not_run", result.search.rerank_status)
                operations = [operation for operation, _, _ in calls]
                self.assertEqual(
                    0
                    if trigger == "queue-full"
                    else 2
                    if trigger in {"unreadable", "invalid"}
                    else 1,
                    operations.count("conversation_plan"),
                )
                self.assertNotIn("conversation_translate", operations)
                self.assertNotIn("rerank", operations)
                self.assertEqual(
                    {"mode": "any", "include": ["PDF"], "exclude": []},
                    next(
                        payload for op, payload, _ in calls if op == "retrieve"
                    )["conditions"]["formats"],
                )

    async def test_only_the_readable_edit_commits_in_a_compound_turn(self):
        request = TurnRequest(
            query="再加上 2022 年，格式改成 PDF",
            state=prior_state(1),
            context=CONTEXT,
        )
        with self.assertLogs("search.api.conversation.engine"):
            result, _ = await run_case(request, "queue-full")
        self.assertEqual("ok", result.status)
        self.assertEqual(request.state.topic, result.state.topic)
        self.assertEqual(request.state.time, result.state.time)
        self.assertEqual(["PDF"], result.state.formats.include)
        self.assertTrue(any("2022" in notice for notice in result.notices))

    async def test_explicit_time_clear_keeps_the_committed_subject(self):
        request = TurnRequest(query="不限時間", state=prior_state(1))
        with self.assertLogs("search.api.conversation.engine"):
            result, _ = await run_case(request, "queue-full")
        self.assertEqual("ok", result.status)
        self.assertIsNone(result.state.time)
        self.assertEqual(request.state.topic, result.state.topic)
        self.assertEqual(request.state.formats, result.state.formats)

    async def test_filter_bar_edits_skip_the_planner(self):
        for key, request in sweep_cases():
            language, category, _, trigger = key
            if trigger != "filter-bar":
                continue
            with self.subTest(language=language, category=category):
                result, calls = await run_case(request, trigger)
                self.assertEqual("ok", result.status)
                expected = request.apply_area(
                    request.plan().apply(request.state)
                )
                self.assertEqual(expected, result.state)
                self.assertFalse(
                    {"scope", "conversation_plan", "conversation_translate"}
                    & {op for op, _, _ in calls}
                )

    async def test_scope_rejection_cannot_turn_into_an_absent_proposal(self):
        request = TurnRequest(query="dune transects, only PDF")
        result, calls = await run_case(request, "failure", scope="unsafe")
        self.assertEqual(
            ("rejected", "unsafe"), (result.status, result.reason)
        )
        self.assertEqual(["scope"], [op for op, _, _ in calls])

    async def test_retrieval_failure_leaves_the_previous_state(self):
        request = TurnRequest(
            query="PDF",
            pending=PENDING[0],
            state=prior_state(0),
        )
        with self.assertLogs("search.api.conversation.engine") as logs:
            result, _ = await run_case(
                request, "timeout", retrieval_error=BackendFailure("synthetic")
            )
        self.assertEqual("unavailable", result.status)
        self.assertEqual(request.state, result.state)
        self.assertIn(
            "stage=conversation_plan kind=BackendTimeout", logs.output[0]
        )
        self.assertIn("stage=retrieval_pipeline", logs.output[-1])

    async def test_a_usable_model_proposal_can_choose_a_different_topic(self):
        backend = AbsentBackend({**PLAN, "topic": "tidal gauge reports"})
        engine = ConversationEngine(SETTINGS, backend)
        request = TurnRequest(query="dune transects, PDF only")
        result = await engine.turn(request, "synthetic")
        self.assertEqual("tidal gauge reports", result.state.topic)
        self.assertIn("conversation_plan", [op for op, _, _ in backend.calls])


if __name__ == "__main__":
    unittest.main()
