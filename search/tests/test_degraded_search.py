"""A turn the line cannot take gets a plain search that runs no model."""

import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from search import eligibility
from search.api.conversation import app as conversation_app
from search.api.conversation.contract import (
    MESSAGES,
    SearchState,
    TurnRequest,
    TurnResponse,
)
from search.api.conversation.engine import ConversationEngine
from search.api.retrieval.schemas import RetrievalRequest
from search.api.shared import catalog
from search.api.shared.admission import PLAIN_SEARCH_SLOTS, Busy, FairQueue
from search.api.shared.backend import BackendFailure
from search.api.shared.config import Settings
from search.tests.fixtures import KEY, ConversationFixture, formats, report

# Operations served by the GPU models; a plain search must call none.
GPU = {"scope", "conversation_plan", "rerank", "conversation_overview"}
CLOCK = {"reference_time": "2026-09-18T01:00:00Z", "timezone": "Asia/Taipei"}
STATE = {
    "topic": "水質",
    "time": {"start": "2024-01-01", "end": "2024-12-31"},
    "formats": formats(["CSV"]),
}


class CPUOnly(ConversationFixture):
    """A backend that fails the test when any GPU model is called."""

    async def call(self, operation, payload, timeout):
        if operation in GPU:
            raise AssertionError("GPU model called: " + operation)
        return await super().call(operation, payload, timeout)


class RecallIndex(CPUOnly):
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
        self.backend = CPUOnly()

    def engine(self, **line):
        return ConversationEngine(
            settings(), self.backend, slots=FairQueue(**line)
        )

    def request(self, query="只要 PDF", pending="最近的水質"):
        return TurnRequest(
            query=query,
            state=SearchState.model_validate(STATE),
            pending=pending,
            context=CLOCK,
        )

    def assert_plain(
        self, result, request, searched="只要 PDF", *, omitted=""
    ):
        self.assertEqual(result.status, "degraded")
        message = MESSAGES["degraded"]
        conditions = omitted or ("PDF" if request.query == "只要 PDF" else "")
        if conditions:
            message += f"未套用的條件：{conditions}。"
        self.assertEqual(result.message, message)
        # The conditions stay as they were for the next turn.
        self.assertEqual(result.state, request.state)
        self.assertIsNone(result.plan)
        search = result.search
        self.assertEqual(search.status, "ok")
        self.assertEqual(search.rerank_status, "not_run")
        self.assertIsNone(search.applied_conditions)
        self.assertIsNone(search.relevant_count)
        self.assertEqual(search.filter_scope, "none")
        self.assertTrue(search.cards)
        self.assertEqual(search.context_used.timezone, "Asia/Taipei")
        operations = [operation for operation, _, _ in self.backend.calls]
        self.assertEqual(operations, ["retrieve"])
        payload = self.backend.calls[0][1]
        self.assertEqual(payload["query"], searched)
        self.assertEqual(payload["conditions"], {})

    def assert_omission_search(self, request, result, *labels):
        self.assertEqual("degraded", result.status)
        self.assertEqual("none", result.reason)
        self.assertEqual(request.state, result.state)
        self.assertIsNone(result.plan)
        self.assertEqual("ok", result.search.status)
        self.assertIsNone(result.search.applied_conditions)
        self.assertEqual(["retrieve"], [op for op, _, _ in self.backend.calls])
        self.assertEqual({}, self.backend.calls[0][1]["conditions"])
        for label in labels:
            self.assertIn(label, result.message)

    async def plain(self, query, pending):
        """Search one reply plainly while another client holds the line."""
        self.backend = CPUOnly()
        engine, request = self.engine(waiting=0), self.request(query, pending)
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("search.api.conversation.engine"):
                return request, await engine.turn(request, "reply", "b" * 64)

    async def test_fresh_time_only_turn_can_use_plain_search_when_busy(self):
        engine = self.engine(waiting=0)
        async with engine.slots.claim("a" * 64):
            for query in ("去年", "2020 年以前", "去年到今年", "since 2015"):
                with self.subTest(query=query):
                    self.backend.calls.clear()
                    request = TurnRequest(query=query, context=CLOCK)
                    with self.assertLogs("search.api.conversation.engine"):
                        result = await engine.turn(request, "reply", "b" * 64)
                    self.assert_omission_search(request, result)

    async def test_current_quarter_with_a_title_searches_plainly_when_busy(
        self,
    ):
        for title in ("《2023 年水質報告》", "〈民國112年水質報告〉"):
            with self.subTest(title=title):
                query = f"找本年度第二季{title}的資料"
                request, result = await self.plain(query, None)
                self.assert_plain(
                    result, request, f"找本年度第二季 {title[1:-1]} 的資料"
                )

    async def test_open_period_reports_unapplied_time_when_busy(self):
        query = "找 2020 年以前的水質資料"
        request, result = await self.plain(query, None)
        self.assert_omission_search(request, result, "2020 年")

    async def test_a_bare_answer_searches_the_question_it_answers(self):
        for query, pending, searched in (
            # A yes to the offered order searches that order.
            (
                "是",
                "找 2025 年到 2020 年的河川資料",
                "找 2020年到2025年的河川資料",
            ),
            ("對的", "民國114年至109年的人口", "2020年到2025年的人口"),
            # A time waiver searches the subject it waived the time of.
            ("不限時間", "最近的水質", "最近的水質"),
            ("都可以", "找 2025 年到 2020 年的河川資料", None),
        ):
            with self.subTest(query=query, pending=pending):
                request, result = await self.plain(query, pending)
                self.assert_plain(result, request, searched or pending)

    async def test_legacy_range_exclusion_recovers_subject_when_busy(self):
        request, result = await self.plain(
            "沒錯", "海岸地形，請略過2024年9月至2018年採集的紀錄，只要 CSV"
        )
        self.assert_omission_search(request, result)
        searched = self.backend.calls[0][1]["query"]
        self.assertIn("海岸地形", searched)
        self.assertIn("略過", searched)

    async def test_any_other_reply_is_searched_as_written(self):
        for query, pending in (
            # No order was offered, so there is nothing to confirm.
            ("是", "最近的水質"),
            ("不限時間的河川", "最近的水質"),
            ("是", None),
            ("不限時間", None),
        ):
            with self.subTest(query=query, pending=pending):
                request, result = await self.plain(query, pending)
                self.assert_plain(result, request, query)

    async def test_a_full_line_searches_plainly_without_any_model(self):
        engine, request = self.engine(waiting=0), self.request()
        async with engine.slots.claim("a" * 64):
            with self.assertLogs(
                "search.api.conversation.engine", level="WARNING"
            ) as logs:
                result = await engine.turn(request, "full", "b" * 64)
        self.assert_plain(result, request)
        self.assertIn("waiting line full", logs.output[0])
        self.assertEqual(engine.slots.used, 0)
        self.assertEqual(engine.search.plain_slots.used, 0)

    async def test_full_queue_respects_subject_withdrawals(self):
        for query, topic, replacement, question in (
            (
                "Forget lock inspection reports.",
                "lock inspection reports",
                "",
                "What would you like to search for next?",
            ),
            ("橋墩檢測不用了。", "橋墩檢測", "", "接下來想找哪一類資料集？"),
            (
                "Drop lock inspection reports; find mooring surveys instead.",
                "lock inspection reports",
                "mooring surveys",
                "",
            ),
            ("橋墩檢測不用了，河道影像就好。", "橋墩檢測", "河道影像", ""),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                engine = self.engine(waiting=0)
                request = TurnRequest(
                    query=query, state=SearchState(topic=topic), context=CLOCK
                )
                async with engine.slots.claim("other"):
                    with self.assertLogs("search.api.conversation.engine"):
                        reply = await engine.turn(request, "full", "caller")
                if replacement:
                    self.assert_plain(reply, request, replacement)
                else:
                    self.assertEqual("clarification_required", reply.status)
                    self.assertEqual("missing_topic", reply.reason)
                    self.assertEqual(question, reply.message)
                    self.assertEqual([], self.backend.calls)

    async def test_unresolved_references_keep_the_topic_when_busy(
        self,
    ):
        engine = self.engine(waiting=0)
        async with engine.slots.claim("a" * 64):
            for query in (
                "改回上一版",
                "選剛才第一個",
                "改回上一版吧",
                "第一個就好",
                "回到前一版",
                "改回上一個版本",
                "剛剛那個選項",
            ):
                with self.subTest(query=query):
                    self.backend.calls.clear()
                    request = self.request(query)
                    result = await engine.turn(request, "reply", "b" * 64)
                    self.assert_omission_search(request, result, query)
                    self.assertEqual(
                        request.state.topic, self.backend.calls[0][1]["query"]
                    )
                    self.backend.calls.clear()
            missing = await engine.turn(
                TurnRequest(query="回到前一版"), "missing", "b" * 64
            )
            self.assertEqual("clarification_required", missing.status)
            self.assertEqual([], self.backend.calls)

    async def test_new_dated_alternatives_report_plain_omissions(self):
        query = "找 2020 年的 CSV 或者找 2023 年的 PDF"
        request, result = await self.plain(query, None)
        self.assert_omission_search(request, result, "2020 年", "2023 年")
        self.assertEqual([], result.condition_choices)

    async def test_partial_reply_to_old_alternatives_searches_plainly(
        self,
    ):
        alternatives = "找 2020 年的 CSV，或者找 2023 年的 PDF"
        for query, pending in (
            ("CSV 就好", alternatives),
            ("不限時間", alternatives),
        ):
            with self.subTest(query=query):
                request, result = await self.plain(query, pending)
                self.assert_omission_search(request, result)
                self.assertEqual([], result.condition_choices)

    async def test_unsupported_fiscal_periods_are_omitted_in_plain_search(
        self,
    ):
        for query in (
            "上一年度（第一季）",
            "上一年度 Q1",
            "上一年度與 2024 年第一季",
            "找本年度第二季與 2023 年的水質資料",
            "找民國112年與本年度 Q2 的水質資料",
        ):
            with self.subTest(query=query):
                request, result = await self.plain(query, None)
                self.assert_omission_search(request, result, "年度")

    async def test_compound_period_addition_can_search_plainly(self):
        addition = "再加上 2022 年，格式改成 PDF"
        for query, pending in (
            (addition, None),
            ("是", addition),
            ("好", addition),
        ):
            with self.subTest(query=query):
                request, result = await self.plain(query, pending)
                self.assert_omission_search(request, result)

    async def test_a_wait_that_times_out_searches_plainly(self):
        engine, request = self.engine(wait_seconds=0.02), self.request()
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("search.api.conversation.engine"):
                result = await engine.turn(request, "late", "b" * 64)
        self.assert_plain(result, request)
        self.assertGreaterEqual(result.timing_ms["queue"], 15)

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
        Path(root.name, eligibility.FILE_NAME).write_bytes(
            eligibility.encode(
                1,
                {
                    key: {
                        "evidence": "private",
                        "observed_at": "2026-12-05T12:00:00Z",
                    }
                    for key in withdrawn
                },
            )
        )
        engine = ConversationEngine(
            settings(eligibility_root=Path(root.name)),
            self.backend,
            slots=FairQueue(waiting=0),
        )
        request = self.request()
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("search.api.conversation.engine"):
                result = await engine.turn(request, "withdrawn", "b" * 64)
        self.assert_plain(result, request)
        self.assertEqual(
            sorted(withdrawn), self.backend.calls[0][1]["withdrawn"]
        )
        self.assertEqual(
            [row["dataset_id"] for row in self.backend.rows[20:25]],
            [card.dataset_id for card in result.search.cards],
        )

    async def test_full_plain_searches_refuse_as_busy_before_any_work(self):
        engine = self.engine(waiting=0)
        engine.search.plain_slots.used = PLAIN_SEARCH_SLOTS
        async with engine.slots.claim("a" * 64):
            with (
                self.assertLogs("search.api.conversation.engine"),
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
            with self.assertLogs("search.api.conversation.engine"):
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
                self.assertEqual(engine.plain_keys, {network})
                release.set()
                self.assert_plain(await first, self.request())
                # Once it is done, the network may search plainly again.
                self.backend.calls.clear()
                again = await engine.turn(
                    self.request(), "again", "c" * 64, network
                )
        self.assert_plain(again, self.request())
        self.assertEqual(engine.plain_keys, set())

    async def test_without_a_network_each_client_runs_one_plain_search(self):
        engine = self.engine(waiting=0)
        engine.plain_keys.add("b" * 64)
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("search.api.conversation.engine"):
                with self.assertRaises(Busy):
                    await engine.turn(self.request(), "same", "b" * 64)
                self.assertEqual(self.backend.calls, [])
                result = await engine.turn(self.request(), "other", "c" * 64)
        self.assert_plain(result, self.request())
        self.assertEqual(engine.plain_keys, {"b" * 64})

    async def test_a_failed_plain_search_is_unavailable_and_keeps_state(self):
        engine, request = self.engine(waiting=0), self.request()
        self.backend.retrieval = BackendFailure("private")
        async with engine.slots.claim("a" * 64):
            with self.assertLogs("search.api.conversation.engine"):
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
        key = Path(temporary.name) / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        self.backend = CPUOnly()
        self.line = FairQueue(waiting=0)
        app = conversation_app.create_app(
            settings(key), self.backend, queue=self.line
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + KEY},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def turn(self):
        return await self.client.post(
            "/v1/turn",
            json={"query": "只要 PDF", "state": STATE, "context": CLOCK},
            headers={"X-Depositar-Client": "b" * 64},
        )

    async def test_busy_is_kept_only_when_a_plain_search_cannot_run(self):
        async with self.line.claim("a" * 64):
            with self.assertLogs("search.api.conversation.engine"):
                plain = await asyncio.wait_for(self.turn(), 2)
            self.assertEqual(plain.status_code, 200, plain.text)
            self.assertEqual(plain.json()["status"], "degraded")
            self.assertEqual(
                plain.json()["state"]["formats"], STATE["formats"]
            )
            with (
                patch(
                    "search.api.retrieval.engine.Slots.claim",
                    side_effect=Busy("service busy"),
                ),
                self.assertLogs("search.api.conversation.engine"),
            ):
                refused = await asyncio.wait_for(self.turn(), 2)
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.json()["error"]["code"], "busy")
        self.assertIn("retry-after", refused.headers)


if __name__ == "__main__":
    unittest.main()
