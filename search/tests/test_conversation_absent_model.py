"""CPU-only checks for turns that have no usable model proposal."""

from contextlib import AsyncExitStack, nullcontext
from itertools import product
from pathlib import Path
import unittest
from unittest.mock import patch

from search.api.conversation.contract import (
    ConditionEditRequest,
    SearchState,
    TurnRequest,
)
from search.api.conversation.engine import ConversationEngine
from search.api.retrieval.engine import RetrievalEngine
from search.api.retrieval.schemas import Conditions
from search.api.shared.admission import FairQueue
from search.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
)
from search.api.shared.config import Settings
from search.catalog.query import normalize_query
from search.planning.predicates import validate_conditions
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


PRIOR_NAMES = {
    "time": "年份或時間範圍",
    "unapplied_time": "農曆日期",
    "formats": "檔案格式",
    "extensions": "副檔名",
    "publisher": "發布者",
    "data_type": "資料類型",
    "language": "語言",
    "place": "地區",
}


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
                pending="臺北市，請選擇",
                previous_search={"query": "old topic", "query_zh": "原主題"},
                map_area="county:67000" if trigger == "queue-full" else None,
                context=CONTEXT,
            ),
        )
    for trigger in TEXT_TRIGGERS:
        yield (
            ("resolved choice", trigger),
            TurnRequest(
                query="Find tidal gauges",
                submitted_query="第一個",
                state=full_state,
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
    async def test_absent_payload_only_uses_typed_condition_row(self):
        cases = [*sweep_cases(), *generated_variants()]
        for key, request in cases:
            trigger = key[-1]
            typed = isinstance(request, ConditionEditRequest)
            with self.subTest(case=key):
                with (
                    self.assertLogs("search.api.conversation.engine")
                    if not typed
                    else nullcontext()
                ):
                    result, calls = await run_case(request, trigger)
                (payload,) = [
                    body
                    for operation, body, _ in calls
                    if operation == "retrieve"
                ]
                text = (
                    request.query
                    if typed
                    else request.submitted_query or request.query
                )
                self.assertEqual(normalize_query(text), payload["query"])
                if typed:
                    expected = request.apply_area(
                        request.plan().apply(request.state)
                    )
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
                    proposed = any(
                        op == "conversation_plan"
                        and body.get("operation_query")
                        for op, body, _ in calls
                    )
                    admitted_fallback = proposed and trigger in {
                        "planner-busy",
                        "timeout",
                        "failure",
                    }
                    queued_fallback = trigger == "queue-full" and not (
                        request.pending
                        or request.submitted_query
                        or request.map_area
                    )
                    preserve = request.state.has_search and (
                        admitted_fallback or queued_fallback
                    )
                    expected = (
                        request.state if preserve else SearchState(topic=text)
                    )
                    self.assertEqual(expected, result.state)
                    if preserve:
                        self.assertTrue(
                            result.message.items[0]["params"]["labels"]
                        )
                    self.assertIsNone(result.search.applied_conditions)
                    self.assertEqual("not_run", result.search.rerank_status)
                    self.assertEqual([], result.notices)
                    self.assertIsNone(result.followup_notice)
                    self.assertIn("這則訊息中的條件未套用", result.message)
                    self.assertIn("請使用條件列", result.message)
                    for field, name in PRIOR_NAMES.items():
                        if getattr(request.state, field):
                            self.assertIn(name, result.message)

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
            "search.api.conversation.cues.version_exclusion",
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
        self.assertEqual(["scope"], [op for op, _, _ in calls])

    async def test_retrieval_failure_leaves_the_previous_state(self):
        request = TurnRequest(
            query="only PDF",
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
        self.assertIn("stage=plain_search", logs.output[-1])

    async def test_a_usable_model_proposal_can_choose_a_different_topic(self):
        backend = AbsentBackend({**PLAN, "topic": "tidal gauge reports"})
        engine = ConversationEngine(SETTINGS, backend)
        request = TurnRequest(query="dune transects, PDF only")
        result = await engine.turn(request, "synthetic")
        self.assertEqual("tidal gauge reports", result.state.topic)
        self.assertIn("conversation_plan", [op for op, _, _ in backend.calls])


if __name__ == "__main__":
    unittest.main()
