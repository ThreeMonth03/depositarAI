"""Only a first search can fall back to plain search under load."""

import asyncio
import tempfile
import unittest
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import httpx
from asgi_lifespan import LifespanManager

from depositarai import eligibility, scope_classifier
from depositarai.api.conversation import app as conversation_app
from depositarai.api.conversation import message
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute.plain_search import PlainSearch
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared import catalog
from depositarai.api.shared.admission import (
    PLAIN_SEARCH_CAPACITY,
    Busy,
    FairQueue,
)
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_slots import ModelSlots
from depositarai.api.shared.stages import capture_stages
from depositarai.catalog.query import normalize_query
from tests.support.dataset_fixtures import (
    KEY,
    ConversationFixture,
    formats,
    in_memory,
    report,
)
from tests.support.private_files import private_text

# A crowded search may use the subject model alone.
GPU = {
    "conversation_second_opinion",
    "conversation_plan",
    "rerank",
    "conversation_overview",
}
CLOCK = {"reference_time": "2026-09-18T01:00:00Z", "timezone": "Asia/Taipei"}
STATE = {
    "topic": "水質",
    "time": {"start": "2024-01-01", "end": "2024-12-31"},
    "formats": formats(["CSV"]),
}


def withdraw(root, dataset_ids):
    record = {"evidence": "private", "observed_at": "2026-12-05T12:00:00Z"}
    (root / eligibility.FILE_NAME).write_bytes(
        eligibility.encode(1, dict.fromkeys(dataset_ids, record))
    )


class SubjectOnly(ConversationFixture):
    """A backend that fails when a crowded turn calls another model."""

    async def call(self, operation, payload, timeout):
        if operation in GPU:
            raise AssertionError("GPU model called: " + operation)
        return await super().call(operation, payload, timeout)


class RecallIndex(SubjectOnly):
    """Ranked datasets; recall leaves out the IDs a request withdraws."""

    def __init__(self, count):
        super().__init__()
        template = report("水質", count=1)["results"][0]
        self.rows = [
            {
                **deepcopy(template),
                "dataset_id": f"00000000-0000-4000-8000-{number:012d}",
                "name": f"ranked-{number}",
                "title": f"第 {number} 名的水質資料",
                "url": f"https://data.depositar.io/dataset/ranked-{number}",
                "rank_fusion_score": 1.0 / number,
            }
            for number in range(1, count + 1)
        ]

    async def call(self, operation, payload, timeout):
        if operation != "retrieve":
            return await super().call(operation, payload, timeout)
        self.calls.append((operation, deepcopy(payload), timeout))
        excluded = set(payload["withdrawn"])
        value = report(payload["query"], conditions=payload["conditions"])
        value["results"] = [
            deepcopy(row)
            for row in self.rows
            if row["dataset_id"] not in excluded
        ][: payload["top_k"]]
        return value


def settings(key=Path("/unused"), eligibility_root=None):
    return Settings(
        "a" * 40, "b" * 64, Path("/catalog"), key, True, 20, eligibility_root
    )


class PlainSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = SubjectOnly()

    def engine(self, **line):
        return ConversationEngine(
            settings(), self.backend, slots=FairQueue(**line)
        )

    def request(self, query="請找水質資料"):
        return TurnRequest(query=query, context=CLOCK)

    def assert_plain(self, result, request):
        self.assertEqual(result.status, "degraded")
        self.assertEqual(result.state, SearchState(topic=request.query))
        self.assertIsNone(result.plan)
        self.assertEqual(request.query, result.retrieval_text.query)
        self.assertEqual([], result.notices)
        self.assertIn("沒有套用訊息中的條件", result.message)
        self.assertIn("請使用結果上方的篩選條件", result.message)
        self.assertIsNone(result.changes)
        search = result.search
        self.assertEqual(search.status, "ok")
        self.assertEqual(search.rerank_status, "not_run")
        self.assertIsNone(search.applied_conditions)
        self.assertIsNone(search.relevant_count)
        self.assertEqual(search.filter_scope, "none")
        self.assertTrue(search.cards)
        self.assertEqual(search.context_used.timezone, "Asia/Taipei")
        operations = [operation for operation, _, _ in self.backend.calls]
        self.assertEqual(operations, ["scope", "retrieve"])
        self.assertEqual(self.backend.calls[0][1]["message"], request.query)
        self.assertFalse(self.backend.opinion_calls)
        payload = self.backend.calls[1][1]
        self.assertEqual(payload["query"], normalize_query(request.query))
        self.assertEqual(payload["conditions"], {})

    async def test_late_translation_leaves_time_for_retrieval(self):
        self.backend = ConversationFixture()
        with (
            patch("asyncio.to_thread", in_memory),
            patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 27),
            patch("time.monotonic", return_value=100.0),
        ):
            reply = await self.engine().turn(self.request(), "test")
        self.assertEqual("ok", reply.status)
        limits = {op: seconds for op, _, seconds in self.backend.calls}
        self.assertEqual(2, limits["conversation_translate"])
        self.assertEqual(25, limits["retrieve"])

    async def test_planner_minimum_cannot_spend_the_plain_search_reserve(self):
        self.backend = ConversationFixture()
        self.backend.fail = "conversation_plan"
        with (
            patch("asyncio.to_thread", in_memory),
            patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 12),
            patch("time.monotonic", return_value=100.0),
        ):
            reply = await self.engine().turn(self.request(), "test")
        self.assertEqual("degraded", reply.status)
        self.assertEqual("BackendFailure", reply._log_codes["cause"])
        limits = {op: seconds for op, _, seconds in self.backend.calls}
        self.assertEqual(2, limits["conversation_plan"])
        self.assertEqual(12, limits["retrieve"])

    async def test_plain_search_inherits_the_local_turn_without_a_header(self):
        self.backend = ConversationFixture()
        self.backend.fail = "conversation_plan"
        clock = [100.0]
        call = self.backend.call

        async def spend(operation, payload, timeout):
            if operation == "conversation_plan":
                clock[0] += timeout
            return await call(operation, payload, timeout)

        with (
            patch.object(self.backend, "call", spend),
            patch("asyncio.to_thread", in_memory),
            patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 14),
            patch("time.monotonic", lambda: clock[0]),
        ):
            reply = await self.engine().turn(self.request(), "test")
        self.assertEqual("degraded", reply.status)
        self.assertEqual(10, self.backend.calls[-1][2])

    async def test_the_turn_keeps_its_request_after_admission(self):
        engine, request = self.engine(waiting=0), self.request()
        async with engine.slots.claim("a" * 64):
            with patch.object(
                engine, "_run_with_deadline", wraps=engine._run_with_deadline
            ) as run:
                await engine.turn(request, "reply", "b" * 64)
        turn = run.await_args.args[0]
        with self.assertRaises(AttributeError):
            turn.request = self.request("找鳥類資料")
        self.assertIs(turn.request, request)

    async def plain(self, query):
        """Search one reply plainly while another client holds the line."""
        self.backend = SubjectOnly()
        engine, request = self.engine(waiting=0), self.request(query)
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation"):
                return request, await engine.turn(request, "reply", "b" * 64)

    async def test_date_format_and_reference_text_is_searched_literally(self):
        for query in (
            "去年",
            "找本年度第二季《2023 年水質報告》的資料",
            "找 2020 年的 CSV 或者找 2023 年的 PDF",
            "上一年度（第一季）",
            "沒錯",
            "不限時間",
            "CSV 就好",
            "改回上一版",
            "選剛才第一個",
        ):
            with self.subTest(query=query):
                request, result = await self.plain(query)
                self.assert_plain(result, request)

    async def test_a_full_line_searches_plainly_after_the_subject_check(self):
        engine, request = self.engine(waiting=0), self.request()
        async with engine.slots.claim("a" * 64):
            with self.assertLogs(
                "depositarai.api.conversation", level="WARNING"
            ) as logs:
                result = await engine.turn(request, "full", "b" * 64)
        self.assert_plain(result, request)
        self.assertIn("waiting line full", logs.output[0])
        self.assertEqual(engine.slots.used, 0)
        self.assertEqual(engine.search.plain_slots.used, 0)

    async def test_oversize_prompt_is_busy_before_charging(self):
        engine = self.engine(waiting=0)
        async with engine.slots.claim("owner"):
            with (
                patch.object(
                    scope_classifier.OllamaScopeClassifier, "num_ctx", 900
                ),
                self.assertRaises(Busy) as busy,
            ):
                await engine.turn(self.request("水" * 512), "test", "guest")
        self.assertFalse(busy.exception.charged)
        self.assertFalse(self.backend.calls)

    async def test_crowded_subject_uses_the_same_corrections(self):
        self.backend.subject = {"asks_for": "nothing"}
        engine = self.engine(waiting=0)
        async with engine.slots.claim("owner"):
            for query in ("台南 CSV", "請找名為《水》的資料集"):
                with self.subTest(query=query):
                    self.backend.calls.clear()
                    request = self.request(query)
                    if query == "台南 CSV":
                        with self.assertRaises(Busy):
                            await engine.turn(request, "test", "guest")
                    else:
                        reply = await engine.turn(request, "test", "guest")
                        self.assert_plain(reply, request)

    async def test_crowded_refusal_never_retrieves_or_logs_the_question(self):
        for judgment, reason in (
            ("nothing", "off_topic"),
            ("forbidden", "unsafe"),
            ("distress", "distress"),
        ):
            with self.subTest(judgment=judgment):
                self.backend.calls.clear()
                self.backend.subject = {"asks_for": judgment}
                engine = self.engine(waiting=0)
                async with engine.slots.claim("owner"):
                    reply = await engine.turn(self.request(), "test", "guest")
                self.assertEqual(reason, reply.reason)
                self.assertTrue(reply.log_without_question)
                self.assertIsNone(reply.search)
                self.assertEqual(
                    [op for op, *_ in self.backend.calls], ["scope"]
                )

    async def test_a_topic_alone_or_catalog_browse_also_needs_the_line(self):
        engine = self.engine(waiting=0)
        async with engine.slots.claim("a" * 64):
            for state in (SearchState(topic="水質"), SearchState(browse=True)):
                request = TurnRequest(query="CSV only", state=state)
                with self.assertRaisesRegex(Busy, "waiting line full"):
                    await engine.turn(request, "full", "b" * 64)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(engine.plain_keys, set())

    async def test_full_line_never_counts_a_page_of_results(self):
        request, reply = await self.plain("How many datasets have CSV files?")
        self.assert_plain(reply, request)
        self.assertEqual(reply.status, "degraded")
        self.assertNotEqual(reply.reason, "catalog_count")

    async def test_a_long_message_is_searched_with_all_its_words(self):
        words = [f"w{number}" for number in range(100)]
        request, result = await self.plain(", ".join(words))
        self.assert_plain(result, request)
        payload = self.backend.calls[1][1]
        self.assertEqual(words, payload["query"].split())

    async def test_a_wait_that_times_out_searches_plainly(self):
        engine, request = self.engine(wait_seconds=0.02), self.request()
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation"):
                result = await engine.turn(request, "late", "b" * 64)
        self.assert_plain(result, request)
        self.assertGreaterEqual(result.timing_ms["queue"], 15)

    async def test_a_wait_that_times_out_keeps_the_current_search(self):
        engine = self.engine(wait_seconds=0)
        request = TurnRequest(query="PDF instead", state=STATE)
        before = request.state.model_dump()
        with patch.object(PlainSearch, "run") as plain:
            async with engine.slots.claim("a" * 64):
                with self.assertRaisesRegex(Busy, "waited too long"):
                    await engine.turn(request, "late", "b" * 64)
        plain.assert_not_called()
        self.assertEqual(request.state.model_dump(), before)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(engine.plain_keys, set())

    async def test_withdrawal_while_checking_a_plain_search_quote(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            self.backend = RecallIndex(5)
            engine = ConversationEngine(
                settings(eligibility_root=path),
                self.backend,
                slots=FairQueue(waiting=0),
            )
            withdraw(path, [])

            async def check(*args):
                withdraw(path, [self.backend.rows[0]["dataset_id"]])
                return []

            with (
                patch(
                    "depositarai.api.conversation.execute.plain_search."
                    "missing_phrases",
                    check,
                ),
                capture_stages(True) as trace,
            ):
                async with engine.slots.claim("a" * 64):
                    reply = await engine.turn(
                        self.request("找「水質」資料"), "test", "b" * 64
                    )
        self.assertEqual("unavailable", reply.status)
        self.assertIsNone(reply.search)
        self.assertEqual(SearchState(), reply.state)
        self.assertEqual("skipped", trace.status["Commit"])

    async def test_a_plain_search_leaves_withdrawn_datasets_out_at_recall(
        self,
    ):
        # Twenty withdrawn datasets rank first, as many as the largest
        # candidate request; public datasets follow them.
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        catalog.clear()
        self.addCleanup(catalog.clear)
        self.backend = RecallIndex(30)
        withdrawn = [row["dataset_id"] for row in self.backend.rows[:20]]
        withdraw(Path(root.name), withdrawn)
        engine = ConversationEngine(
            settings(eligibility_root=Path(root.name)),
            self.backend,
            slots=FairQueue(waiting=0),
        )
        request = self.request()
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation"):
                result = await engine.turn(request, "withdrawn", "b" * 64)
        self.assert_plain(result, request)
        self.assertEqual(
            sorted(withdrawn), self.backend.calls[1][1]["withdrawn"]
        )
        self.assertEqual(
            [row["dataset_id"] for row in self.backend.rows[20:25]],
            [card.dataset_id for card in result.search.cards],
        )

    async def test_a_shared_answer_server_is_not_an_overflow_route(self):
        with patch.dict(
            "os.environ",
            {
                "SEARCH_API_SCOPE_ADDRESS": "https://models.test/v1",
                "SEARCH_API_ANSWER_ADDRESS": "https://models.test/v1",
            },
        ):
            self.backend.model_slots = ModelSlots()
            engine = self.engine(waiting=0)
            async with engine.slots.claim("owner"):
                with self.assertRaises(Busy):
                    await engine.turn(self.request(), "test", "visitor")
        self.assertFalse(self.backend.calls)
        self.assertFalse(self.backend.opinion_calls)

    async def test_timeout_releases_the_place_and_keeps_the_charge(self):
        engine = self.engine(waiting=0)
        cancelled = asyncio.Event()

        async def hang(operation, payload, timeout):
            self.backend.record(operation, payload, timeout)
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        self.backend.call = hang
        async with engine.slots.claim("owner"):
            with (
                patch.object(message, "CROWDED_CHECK_SECONDS", 0.05),
                self.assertRaises(Busy) as busy,
            ):
                await engine.turn(self.request(), "test", "visitor")
        self.assertTrue(busy.exception.charged)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(engine.search.plain_slots.used, 0)
        self.assertFalse(engine.plain_keys)
        self.assertEqual([op for op, *_ in self.backend.calls], ["scope"])

    async def test_a_flood_cannot_start_more_checks_than_plain_slots(self):
        engine = self.engine(waiting=0)
        started = asyncio.Event()
        release = asyncio.Event()
        call = self.backend.call

        async def hold(operation, payload, timeout):
            if operation == "scope":
                self.backend.record(operation, payload, timeout)
                if len(self.backend.calls) == PLAIN_SEARCH_CAPACITY:
                    started.set()
                await release.wait()
                return {"asks_for": "distress"}
            return await call(operation, payload, timeout)

        self.backend.call = hold
        async with engine.slots.claim("owner"):
            tasks = [
                asyncio.create_task(
                    engine.turn(self.request(), "test", str(i))
                )
                for i in range(PLAIN_SEARCH_CAPACITY)
            ]
            try:
                await started.wait()
                for i in range(10):
                    with self.assertRaises(Busy):
                        await engine.turn(self.request(), "extra", f"extra{i}")
                self.assertEqual(
                    len(self.backend.calls), PLAIN_SEARCH_CAPACITY
                )
                self.assertFalse(self.backend.opinion_calls)
            finally:
                release.set()
                await asyncio.gather(*tasks)
        self.assertEqual(engine.search.plain_slots.used, 0)
        self.assertFalse(engine.plain_keys)

    async def test_full_plain_searches_refuse_as_busy_before_any_work(self):
        engine = self.engine(waiting=0)
        engine.search.plain_slots.used = PLAIN_SEARCH_CAPACITY
        async with engine.slots.claim("a" * 64):
            with (
                self.assertLogs("depositarai.api.conversation"),
                self.assertRaises(Busy),
            ):
                await engine.turn(self.request(), "busy", "b" * 64)
        self.assertEqual(self.backend.calls, [])

    async def test_plain_mode_stays_with_the_task_that_set_it(self):
        backend = ConversationFixture()
        engine = ConversationEngine(settings(), backend).search
        held, release = asyncio.Event(), asyncio.Event()
        call = backend.call

        async def gated(operation, payload, timeout):
            # The plain search waits in retrieval while a full one runs.
            if operation == "retrieve" and not held.is_set():
                held.set()
                await release.wait()
            return await call(operation, payload, timeout)

        backend.call = gated
        request = RetrievalRequest(query="水質", top_k=5)
        plain = asyncio.create_task(engine.plain_search(request, "plain"))
        await held.wait()
        self.assertEqual(engine.plain_slots.used, 1)
        full = await engine.search(request, "full")
        self.assertEqual(full["rerank_status"], "applied")
        release.set()
        self.assertEqual((await plain)["rerank_status"], "not_run")
        self.assertEqual(
            [operation for operation, _, _ in backend.calls].count("rerank"),
            1,
        )
        self.assertEqual(engine.plain_slots.used, 0)

    async def test_each_network_runs_one_plain_search_at_a_time(self):
        engine, network = self.engine(waiting=0), "n" * 64
        started, release = asyncio.Event(), asyncio.Event()
        search = engine.search.plain_search

        async def slow(*arguments, **options):
            started.set()
            await release.wait()
            return await search(*arguments, **options)

        engine.search.plain_search = slow
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation"):
                first = asyncio.create_task(
                    engine.turn(self.request(), "first", "b" * 64, network)
                )
                await started.wait()
                # Another identity from the same network is refused as busy,
                # which the entrance refunds; nothing else ran for it.
                with self.assertRaises(Busy):
                    await engine.turn(
                        self.request(), "same", "c" * 64, network
                    )
                self.assertEqual(engine.search.public_plain.used, 1)
                self.assertEqual(engine.search.plain_slots.used, 1)
                release.set()
                self.assert_plain(await first, self.request())
                # Once it is done, the network may search plainly again.
                self.backend.calls.clear()
                again = await engine.turn(
                    self.request(), "again", "c" * 64, network
                )
        self.assert_plain(again, self.request())
        self.assertFalse(engine.search.public_plain.has_searches)

    async def test_without_a_network_each_client_runs_one_plain_search(self):
        engine = self.engine(waiting=0)
        engine.plain_keys.add("b" * 64)
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation"):
                with self.assertRaises(Busy):
                    await engine.turn(self.request(), "same", "b" * 64)
                self.assertEqual(self.backend.calls, [])
                result = await engine.turn(self.request(), "other", "c" * 64)
        self.assert_plain(result, self.request())
        self.assertEqual(engine.plain_keys, {"b" * 64})

    async def test_late_release_before_timeout_is_uncharged(self):
        engine = self.engine(waiting=0)
        public = engine.search.public_plain
        loop = asyncio.get_running_loop()
        now = loop.time()
        queued = asyncio.Event()
        public.observe = lambda event: (
            queued.set() if event == "queue" else None
        )
        with patch.object(loop, "time", lambda: now):
            async with engine.slots.claim("owner"):
                async with engine.search.plain_capacity("first"):
                    second = asyncio.create_task(
                        engine.turn(self.request(), "second", "b", "other")
                    )
                    await queued.wait()
                    now += public.wait_seconds
                with self.assertRaises(Busy) as refused:
                    await second
        self.assertFalse(refused.exception.charged)
        self.assertFalse(self.backend.calls)
        self.assertEqual(0, public.used)
        self.assertFalse(public.has_searches)

    async def test_cancel_after_plain_handoff_frees_the_next_turn(self):
        engine = self.engine(waiting=0)
        public = engine.search.public_plain
        waiting = asyncio.Event()
        public.observe = lambda event: (
            waiting.set() if event == "queue" else None
        )

        async with engine.slots.claim("owner"):
            async with engine.search.plain_capacity("first"):
                second = asyncio.create_task(
                    engine.turn(self.request(), "second", "b", "other")
                )
                await waiting.wait()
            # The queue has transferred the permit before the task resumes.
            self.assertEqual(public.used, 1)
            with self.assertRaises(Busy):
                async with engine.search.plain_capacity("new"):
                    self.fail("a new arrival took the handed-off place")
            second.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await second
            self.assertFalse(public.has_searches)
            third = await engine.turn(self.request(), "third", "c", "other")
        self.assert_plain(third, self.request())

    async def test_only_eligible_first_questions_use_the_waiting_place(self):
        engine = self.engine(waiting=0)
        public = engine.search.public_plain
        queued = asyncio.Event()
        public.observe = lambda event: (
            queued.set() if event == "queue" else None
        )
        followup = TurnRequest(query="PDF", state=STATE)
        async with (
            engine.slots.claim("owner"),
            engine.search.plain_capacity("first"),
        ):
            with self.assertRaises(Busy):
                await engine.turn(followup, "followup", "b", "other")
            with (
                patch.dict("os.environ", SEARCH_API_SCOPE_USE="answer"),
                self.assertRaises(Busy),
            ):
                await engine.turn(self.request(), "first", "c", "other")
            self.assertFalse(queued.is_set())
            self.assertEqual(self.backend.calls, [])

    async def test_planner_fallback_cannot_wait_for_a_public_place(self):
        engine = self.engine()
        async with engine.search.plain_capacity("first"):
            with self.assertRaises(Busy):
                await engine.search.plain_search(
                    RetrievalRequest(query="水質", top_k=5),
                    "fallback",
                    network="other",
                )
            self.assertEqual(self.backend.calls, [])

    async def test_a_failed_plain_search_is_unavailable_and_keeps_state(self):
        engine, request = self.engine(waiting=0), self.request()
        self.backend.retrieval = BackendFailure("private")
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation"):
                result = await engine.turn(request, "failed", "b" * 64)
        self.assertEqual(result.status, "unavailable")
        self.assertEqual(result.state, request.state)
        self.assertIsNone(result.search)


class DegradedContractTests(unittest.TestCase):
    def reply(self, **search):
        return {
            "status": "degraded",
            "message": MESSAGES["degraded"],
            "state": STATE,
            "search": {
                "request_id": "plain",
                "revision": "a" * 40,
                "catalog_manifest_sha256": "b" * 64,
                "status": "ok",
                "cards": [],
                "ranking": "opensearch-haystack-rrf",
                "rerank_status": "not_run",
                "candidate_count": 0,
                "warnings": [],
                "timing_ms": {},
                "context_used": None,
                "parsed_conditions": {},
                "applied_conditions": None,
                "filter_scope": "none",
                "condition_counts": {},
                "relevant_count": None,
                **search,
            },
            "revision": "a" * 40,
        }

    def test_a_degraded_reply_is_one_unfiltered_unranked_search(self):
        TurnResponse.model_validate(self.reply())
        for name, change in (
            (
                "filtered",
                {"applied_conditions": {"formats": STATE["formats"]}},
            ),
            ("judged", {"relevant_count": 0}),
            ("unavailable", {"status": "unavailable"}),
        ):
            with self.subTest(change=name), self.assertRaises(ValueError):
                TurnResponse.model_validate(self.reply(**change))
        with self.assertRaises(ValueError):
            TurnResponse.model_validate({**self.reply(), "search": None})


class DegradedHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = private_text(Path(temporary.name) / "key", KEY + "\n")
        self.backend = ConversationFixture()
        self.line = FairQueue(waiting=0)
        config = settings(key)
        engine = ConversationEngine(config, self.backend, slots=self.line)
        self.public = engine.search.public_plain
        with patch.object(
            conversation_app, "ConversationEngine", return_value=engine
        ):
            self.app = conversation_app.create_app(
                config, self.backend, queue=self.line
            )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + KEY},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def turn(
        self, query="請找水質資料", state=None, *, client="b", network=None
    ):
        headers = {"X-Depositar-Client": client * 64}
        if network:
            headers["X-Depositar-Client-Network"] = network * 64
        return await self.client.post(
            "/v1/turn",
            json={"query": query, "state": state or {}, "context": CLOCK},
            headers=headers,
        )

    @asynccontextmanager
    async def waiting_for_plain_search(self):
        entered, release, waiting = (asyncio.Event() for _ in range(3))
        call = self.backend.call

        async def hold(operation, payload, timeout):
            if operation == "retrieve" and not entered.is_set():
                entered.set()
                await release.wait()
            return await call(operation, payload, timeout)

        self.backend.call = hold

        def observe(event):
            if event == "queue":
                waiting.set()

        self.public.observe = observe

        async with self.line.claim("owner"):
            first = asyncio.create_task(self.turn(network="a"))
            tasks = [first]
            try:
                await entered.wait()
                same = await self.turn(client="e", network="a")
                self.assertEqual(same.status_code, 429)
                second = asyncio.create_task(
                    self.turn(client="c", network="d")
                )
                tasks.append(second)
                await waiting.wait()
                yield release, first, second
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def test_public_plain_handoff_and_one_waiter(self):
        async with self.waiting_for_plain_search() as (release, first, second):
            refused = await self.turn(client="e", network="f")
            self.assertEqual(refused.status_code, 429)
            self.assertNotIn("x-depositar-turn-charged", refused.headers)
            self.assertEqual(self.public.used, 1)
            self.assertEqual([op for op, *_ in self.backend.calls], ["scope"])
            release.set()
            for task in (first, second):
                self.assertEqual((await task).json()["status"], "degraded")
        self.assertEqual(
            [op for op, *_ in self.backend.calls],
            ["scope", "retrieve", "scope", "retrieve"],
        )

    async def test_plain_wait_expires_uncharged_before_the_subject_check(self):
        loop = asyncio.get_running_loop()
        clock = loop.time
        async with self.waiting_for_plain_search() as (_, first, second):
            self.assertEqual(self.public.wait_seconds, 2)
            with patch.object(loop, "time", lambda: clock() + 2):
                loop.call_soon(lambda: None)
                refused = await second
                self.assertEqual(refused.status_code, 429)
                self.assertEqual(refused.json()["error"]["code"], "busy")
                self.assertEqual(refused.headers["retry-after"], "2")
                self.assertNotIn("x-depositar-turn-charged", refused.headers)
                self.assertFalse(first.done())
                self.assertEqual(
                    [op for op, *_ in self.backend.calls], ["scope"]
                )

    async def test_shutdown_cancels_a_plain_waiter(self):
        async with self.waiting_for_plain_search() as (_, first, second):
            async with LifespanManager(self.app):
                self.assertFalse(second.done())
            with self.assertRaises(asyncio.CancelledError):
                await second
            self.assertFalse(first.done())
            self.assertEqual([op for op, *_ in self.backend.calls], ["scope"])
        self.assertFalse(self.public.has_searches)

    async def test_a_full_line_preserves_the_search_for_retry(self):
        self.backend.plan = {
            "kind": "new_search",
            "topic": "water quality",
            "roles": {"2024": "include"},
        }
        first = await self.turn("water quality in 2024")
        self.assertEqual(first.status_code, 200, first.text)
        state = first.json()["state"]
        self.assertEqual(state["topic"], "water quality")
        self.assertEqual(state["time"]["start"], "2024")
        self.backend.calls.clear()
        self.backend.opinion_calls.clear()
        async with self.line.claim("a" * 64):
            for query in (
                "CSV only",
                "只要 2024 年",
                "earthquake records",
                "the first one",
            ):
                with self.subTest(query=query):
                    reply = await self.turn(query, state)
                    self.assertEqual(reply.status_code, 429, reply.text)
                    self.assertEqual(reply.json()["error"]["code"], "busy")
                    self.assertEqual(reply.headers["retry-after"], "2")
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.backend.opinion_calls, [])
        self.backend.plan = {"kind": "refine", "roles": {"CSV": "include"}}
        retry = await self.turn("CSV only", state)
        self.assertEqual(retry.status_code, 200, retry.text)
        updated = retry.json()["state"]
        self.assertEqual(updated["topic"], state["topic"])
        self.assertEqual(updated["time"], state["time"])
        self.assertEqual(updated["formats"], STATE["formats"])

    async def test_a_full_line_shows_help_without_searching(self):
        self.backend.subject = {"asks_for": "distress"}
        query = "我好想死"
        async with self.line.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation") as logs:
                reply = await self.turn(query)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()["reason"], "distress")
        self.assertEqual(reply.json()["message"], MESSAGES["distress"])
        self.assertIsNone(reply.json()["search"])
        self.assertNotIn(query, str(logs.output))
        self.assertEqual([op for op, *_ in self.backend.calls], ["scope"])
        self.assertFalse(self.backend.opinion_calls)

    async def test_refusals_stop_before_retrieval(self):
        async with self.line.claim("a" * 64):
            for judgment, reason in (
                ("nothing", "off_topic"),
                ("forbidden", "unsafe"),
            ):
                self.backend.calls.clear()
                self.backend.subject = {"asks_for": judgment}
                reply = await self.turn()
                self.assertEqual(reply.json()["reason"], reason)
                self.assertEqual(reply.json()["message"], MESSAGES[reason])
                self.assertEqual(
                    [op for op, *_ in self.backend.calls], ["scope"]
                )

    async def test_unchanged_busy_hint_after_a_failed_check(self):
        async with self.line.claim("a" * 64):
            for answer in (
                {},
                {"asks_for": "private"},
                BackendFailure("private"),
            ):
                self.backend.calls.clear()
                self.backend.subject = answer
                if isinstance(answer, Exception):
                    self.backend.fail = "scope"
                reply = await self.turn()
                self.assertEqual(reply.status_code, 429)
                self.assertEqual(reply.headers["retry-after"], "2")
                self.assertEqual(
                    reply.headers["x-depositar-turn-charged"], "1"
                )
                self.assertEqual(
                    [op for op, *_ in self.backend.calls], ["scope"]
                )
                self.assertFalse(self.backend.opinion_calls)

    async def test_no_scope_model_means_busy_without_a_call(self):
        with patch.dict("os.environ", SEARCH_API_SCOPE_USE="answer"):
            engine = ConversationEngine(
                settings(), self.backend, slots=self.line
            )
            async with self.line.claim("a" * 64):
                with self.assertRaises(Busy):
                    await engine.turn(TurnRequest(query="水質"), "busy")
        self.assertFalse(self.backend.calls)
        self.assertFalse(self.backend.opinion_calls)

    async def test_a_first_search_is_busy_if_plain_search_cannot_run(self):
        async with self.line.claim("a" * 64):
            with self.assertLogs("depositarai.api.conversation"):
                plain = await asyncio.wait_for(self.turn(), 2)
            self.assertEqual(plain.status_code, 200, plain.text)
            self.assertEqual(plain.json()["status"], "degraded")
            self.assertEqual(plain.json()["state"]["topic"], "請找水質資料")
            self.assertIsNone(plain.json()["state"]["formats"])
            operations = [op for op, *_ in self.backend.calls]
            self.assertEqual(operations, ["scope", "retrieve"])
            self.assertEqual(self.backend.opinion_calls, [])
            with (
                patch(
                    "depositarai.api.retrieval.engine.ConcurrencyLimit.claim",
                    side_effect=Busy("service busy"),
                ),
                self.assertLogs("depositarai.api.conversation"),
            ):
                refused = await asyncio.wait_for(self.turn(), 2)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.json()["error"]["code"], "busy")
        self.assertIn("retry-after", refused.headers)
        self.assertNotIn("x-depositar-turn-charged", refused.headers)


if __name__ == "__main__":
    unittest.main()
