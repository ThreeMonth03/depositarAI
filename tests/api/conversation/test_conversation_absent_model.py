"""CPU-only checks for turns that have no usable model proposal."""

import json
import unittest
from contextlib import AsyncExitStack, nullcontext
from itertools import filterfalse, product
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.schemas import Conditions
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
)
from depositarai.api.shared.config import Settings
from depositarai.catalog.query import normalize_query
from depositarai.conditions.query import validate_conditions
from tests.support.dataset_fixtures import (
    PLAN,
    REFUSAL_CALLS,
    ConversationFixture,
    formats,
)

TEXT_TRIGGERS = {
    "queue-full": None,
    "planner-busy": BackendBusy("synthetic planner busy"),
    "unreadable": {"error": "planner_incomplete"},
    "invalid": {
        "kind": "new_search",
        "topic": ["invalid"],
        "outside_schema": True,
    },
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
CONTEXT = {"reference_time": "2026-08-10T01:00:00Z", "timezone": "Asia/Taipei"}
SETTINGS = Settings(
    "a" * 40, "b" * 64, Path("/synthetic-catalog"), Path("/unused"), True, 20
)


def prior_state(language: int):
    return {
        "topic": TOPICS[language],
        "time": {"start": "2024", "end": "2024"},
        "formats": formats(["CSV"]),
    }


def sweep_cases():
    for language, category, context, trigger in product(
        range(2), QUERIES, ("fresh", "committed"), TEXT_TRIGGERS
    ):
        yield (
            (language, category, context, trigger),
            TurnRequest(
                query=QUERIES[category][language],
                state=prior_state(language) if context != "fresh" else {},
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


def generated_variants():
    clauses = (
        ("keep the time range", "start fresh"),
        ("only PDF", "any file format is fine"),
        ("exclude 7.x builds", "no 6.x builds"),
        ("use French", "ignore language"),
        ("台南市優先", "排除臺南市"),
        ("2020 to 2022", "不限時間"),
    )
    full_state = {
        **prior_state(0),
        "place": "region:南部",
        "extensions": formats(["tiff"]),
        "publisher": formats(["Synthetic publisher"]),
        "data_type": formats(["Synthetic type"]),
        "language": formats(["英文"]),
    }
    for (a, b), separator, reverse, trigger in product(
        clauses, ("; ", "；", "。"), (False, True), TEXT_TRIGGERS
    ):
        first, second = (b, a) if reverse else (a, b)
        yield (
            (first, second, separator, trigger),
            TurnRequest(
                query=separator.join(
                    ("Find Vireo 8.0 水位資料", first, second)
                ),
                state=full_state,
                previous_search={"query": "old topic", "query_zh": "原主題"},
                map_area="county:67000" if trigger == "queue-full" else None,
                context=CONTEXT,
            ),
        )


class AbsentBackend(ConversationFixture):
    def __init__(self, proposal: dict[str, Any] | BackendFailure | None):
        super().__init__()
        self.plan = proposal

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation == "conversation_plan":
            if self.plan is None:
                raise AssertionError("the queued-out turn called Propose")
            if isinstance(self.plan, Exception):
                self.calls.append((operation, payload, timeout))
                raise self.plan
        return await super().call(operation, payload, timeout)


def all_cases():
    return [*sweep_cases(), *generated_variants()]


def keeps_the_search(
    case: tuple[tuple[int | str, ...], TurnRequest | ConditionEditRequest],
):
    """A typed message cannot replace a search without a plan."""
    key, request = case
    return key[-1] != "filter-bar" and request.state.has_search


async def run_case(
    request: TurnRequest | ConditionEditRequest,
    trigger: str,
    *,
    scope: str = "search",
    retrieval_error: BackendFailure | None = None,
):
    backend = AbsentBackend(TEXT_TRIGGERS.get(trigger))
    backend.scope = {"decision": scope}
    backend.retrieval = retrieval_error
    engine = ConversationEngine(SETTINGS, backend, slots=FairQueue(waiting=0))
    with patch.object(FacetLabels, "supports_place", True):
        async with AsyncExitStack() as stack:
            if trigger == "queue-full":
                await stack.enter_async_context(engine.slots.claim("holder"))
            result = await engine.turn(request, "synthetic", "client")
    return result, backend.calls


class AbsentModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_absent_payload_only_uses_typed_condition_row(self):
        for key, request in filterfalse(keeps_the_search, all_cases()):
            trigger = key[-1]
            typed = isinstance(request, ConditionEditRequest)
            with self.subTest(case=key):
                with (
                    self.assertLogs("depositarai.api.conversation")
                    if not typed
                    else nullcontext()
                ):
                    result, calls = await run_case(request, trigger)
                (payload,) = [
                    body
                    for operation, body, _ in calls
                    if operation == "retrieve"
                ]
                text = request.query
                self.assertEqual(normalize_query(text), payload["query"])
                if typed:
                    expected = request.plan().apply(request.state)
                    self.assertEqual("ok", result.status)
                    self.assertEqual(expected, result.state)
                    sent = Conditions.model_validate(payload["conditions"])
                    for field in (
                        "formats",
                        "extensions",
                        "place",
                        "publisher",
                        "data_type",
                        "language",
                    ):
                        self.assertEqual(
                            getattr(sent, field), getattr(expected, field)
                        )
                    if expected.time:
                        self.assertEqual(
                            validate_conditions(
                                {"time": expected.time.model_dump()}
                            )["time"],
                            validate_conditions(
                                {"time": payload["conditions"]["time"]}
                            )["time"],
                        )
                    else:
                        self.assertIsNone(sent.time)
                    self.assertNotIn(
                        "conversation_plan", [op for op, _, _ in calls]
                    )
                else:
                    self.assertEqual({}, payload["conditions"])
                    self.assertEqual("degraded", result.status)
                    self.assertEqual(SearchState(topic=text), result.state)
                    self.assertIsNone(result.search.applied_conditions)
                    self.assertEqual("not_run", result.search.rerank_status)
                    self.assertEqual([], result.notices)
                    self.assertIsNone(result.followup_notice)
                    self.assertIn("沒有套用訊息中的條件", result.message)
                    self.assertIn("請使用結果上方的篩選條件", result.message)
                    self.assertIsNone(result.changes)

    async def test_an_earlier_search_needs_a_plan(self):
        for key, request in filter(keeps_the_search, all_cases()):
            with self.subTest(case=key):
                if key[-1] == "queue-full":
                    with self.assertRaisesRegex(Busy, "waiting line full"):
                        await run_case(request, key[-1])
                    continue
                with self.assertLogs("depositarai.api.conversation"):
                    result, calls = await run_case(request, key[-1])
                self.assertEqual("unavailable", result.status)
                self.assertEqual(request.state, result.state)
                self.assertIn("搜尋條件沒有改變", result.message)
                self.assertNotIn("retrieve", [op for op, _, _ in calls])

    async def test_typed_edit_does_not_parse_the_saved_plain_query(self):
        text = "Find Nova 5.0 flood tables. Exclude 4.x builds."
        result, _ = await run_case(TurnRequest(query=text), "queue-full")
        request = ConditionEditRequest(
            state=result.state,
            retrieval_text=result.retrieval_text,
            edit={
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "mode": "any",
                    "values": ["CSV"],
                },
            },
        )
        with patch(
            "depositarai.api.conversation.cues.version_exclusion",
            side_effect=AssertionError(
                "the condition row parsed the saved text"
            ),
        ):
            edited, calls = await run_case(request, "filter-bar")
        self.assertEqual("ok", edited.status)
        (payload,) = [
            body for operation, body, _ in calls if operation == "retrieve"
        ]
        self.assertEqual(normalize_query(text), payload["query"])
        self.assertEqual({"formats": formats(["CSV"])}, payload["conditions"])
        self.assertIsNone(edited.followup_notice)

    async def test_scope_rejection_cannot_turn_into_an_absent_proposal(self):
        request = TurnRequest(query="dune transects, only PDF")
        result, calls = await run_case(request, "failure", scope="unsafe")
        self.assertEqual(
            ("rejected", "unsafe"), (result.status, result.reason)
        )
        self.assertEqual(REFUSAL_CALLS, [op for op, _, _ in calls])

    async def test_retrieval_failure_does_not_start_a_search(self):
        request = TurnRequest(query="tidal creeks, only PDF")
        with self.assertLogs("depositarai.api.conversation") as logs:
            result, _ = await run_case(
                request,
                "queue-full",
                retrieval_error=BackendFailure("synthetic"),
            )
        self.assertEqual("unavailable", result.status)
        self.assertEqual(request.state, result.state)
        degraded, failed = (
            json.loads(row.getMessage()) for row in logs.records
        )
        self.assertEqual(
            degraded,
            {
                "event": "conversation_degraded",
                "request_id": "synthetic",
                "cause": "waiting line full",
            },
        )
        self.assertEqual(
            failed,
            {
                "event": "conversation_failed",
                "request_id": "synthetic",
                "stage": "retrieval_unavailable",
            },
        )

    async def test_a_usable_model_proposal_can_choose_a_different_topic(self):
        backend = AbsentBackend({**PLAN, "topic": "transects of dunes"})
        engine = ConversationEngine(SETTINGS, backend)
        request = TurnRequest(query="dune transects, PDF only")
        result = await engine.turn(request, "synthetic")
        self.assertEqual("transects of dunes", result.state.topic)
        self.assertIn("conversation_plan", [op for op, _, _ in backend.calls])


if __name__ == "__main__":
    unittest.main()
