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
from search.tests.fixtures import PLAN, ConversationFixture, formats, report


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
VERSION_TITLES = (
    "Nova 5.0 flood tables",
    "Nova 4.2 flood tables",
    "Aster 4.2 flood tables",
)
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
    def __init__(self, proposal, *, titles=()):
        super().__init__()
        self.plan = proposal
        self.titles = titles

    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan":
            if self.plan is None:
                raise AssertionError("the queued-out turn called Propose")
            if isinstance(self.plan, Exception):
                self.calls.append((operation, payload, timeout))
                raise self.plan
        if operation == "retrieve" and self.titles:
            self.calls.append((operation, payload, timeout))
            result = report(
                payload["query"],
                count=len(self.titles),
                conditions=payload["conditions"],
            )
            for row, title in zip(result["results"], self.titles, strict=True):
                row["title"] = title
            return result
        return await super().call(operation, payload, timeout)


async def run_case(
    request, trigger, *, scope="search", retrieval_error=None, titles=()
):
    backend = AbsentBackend(TEXT_TRIGGERS.get(trigger), titles=titles)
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
    async def test_pending_format_requires_closed_wording(self):
        for language, trigger, closed in product(
            range(2), TEXT_TRIGGERS, (True, False)
        ):
            request = TurnRequest(
                query="only PDF" if closed else "PDF",
                pending=PENDING[language],
                state=prior_state(language),
                context=CONTEXT,
            )
            with self.subTest(
                language=language, trigger=trigger, closed=closed
            ):
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(request, trigger)
                self.assertEqual("ok" if closed else "degraded", result.status)
                self.assertEqual(request.state.topic, result.state.topic)
                notice = result.message + "".join(result.notices)
                self.assertIn("年份", notice)
                self.assertIn("檔案格式沒有沿用", notice)
                if closed:
                    self.assertIsNone(result.state.time)
                    self.assertEqual(["PDF"], result.state.formats.include)
                else:
                    self.assertEqual(request.state, result.state)
                    self.assertIn("未套用的條件：PDF", notice)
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
                    {"formats": formats(["PDF"])} if closed else {},
                    next(
                        payload for op, payload, _ in calls if op == "retrieve"
                    )["conditions"],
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
        self.assertIsNone(result.state.time)
        self.assertEqual(["PDF"], result.state.formats.include)
        self.assertIn("2022", "".join(result.notices))
        self.assertIn("年份", "".join(result.notices))

    async def test_explicit_time_clear_keeps_the_committed_subject(self):
        request = TurnRequest(query="不限時間", state=prior_state(1))
        with self.assertLogs("search.api.conversation.engine"):
            result, _ = await run_case(request, "queue-full")
        self.assertEqual("ok", result.status)
        self.assertIsNone(result.state.time)
        self.assertEqual(request.state.topic, result.state.topic)
        self.assertIsNone(result.state.formats)
        self.assertIn("檔案格式沒有沿用", "".join(result.notices))

    async def test_topic_switch_starts_fresh_unless_time_is_retained(self):
        queries = (
            (0, "switch to dune transects, only PDF", False),
            (0, "instead, dune transects, only PDF", False),
            (1, "改查沙丘樣線，只要 PDF", False),
            (
                0,
                "switch to dune transects, keep the date range, only PDF",
                True,
            ),
            (1, "改查沙丘樣線，保留原本的時間，只要 PDF", True),
        )
        for (language, query, keep_time), trigger, pending in product(
            queries, TEXT_TRIGGERS, (False, True)
        ):
            with self.subTest(query=query, trigger=trigger, pending=pending):
                request = TurnRequest(
                    query=query,
                    state={
                        **prior_state(language),
                        "place": "region:南部",
                        "extensions": formats(["csv"]),
                    },
                    pending=PENDING[language] if pending else None,
                    context=CONTEXT,
                )
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(request, trigger)
                self.assertEqual("ok", result.status)
                self.assertEqual("new_search", result.plan.action)
                self.assertEqual(
                    ("dune transects", "沙丘樣線")[language],
                    result.state.topic,
                )
                self.assertEqual(
                    request.state.time if keep_time else None,
                    result.state.time,
                )
                self.assertEqual(["PDF"], result.state.formats.include)
                self.assertIsNone(result.state.place)
                expected = {"formats": formats(["PDF"])}
                if keep_time:
                    expected["time"] = {
                        "start": "2024-01-01",
                        "end": "2024-12-31",
                    }
                retrieve = next(p for op, p, _ in calls if op == "retrieve")
                self.assertEqual(expected, retrieve["conditions"])

    async def test_unrecognized_switches_drop_and_disclose_prior_conditions(
        self,
    ):
        queries = (
            "Could you switch to dune transects, only PDF?",
            "Change to dune transects, only PDF.",
            "Switch to dune transects, keep the year, only PDF",
            "Switch to dune transects, same year, only PDF",
        )
        for query, trigger in product(queries, TEXT_TRIGGERS):
            with self.subTest(query=query, trigger=trigger):
                request = TurnRequest(
                    query=query,
                    state={
                        **prior_state(0),
                        "place": "region:南部",
                        "extensions": formats(["csv"]),
                        "language": formats(["eng"]),
                    },
                    context=CONTEXT,
                )
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(request, trigger)
                self.assertEqual("ok", result.status)
                self.assertEqual("new_search", result.plan.action)
                self.assertIn("dune transects", result.state.topic)
                self.assertIsNone(result.state.time)
                self.assertIsNone(result.state.place)
                self.assertIsNone(result.state.language)
                self.assertIsNone(result.state.extensions)
                retrieve = next(p for op, p, _ in calls if op == "retrieve")
                self.assertEqual(
                    {"formats": formats(["PDF"])}, retrieve["conditions"]
                )
                notice = "".join(result.notices)
                for label in ("年份", "地區", "檔案格式", "副檔名", "語言"):
                    self.assertIn(label, notice)
                self.assertIn("沒有沿用", notice)

    async def test_exclusion_operands_never_become_inclusions(self):
        queries = (
            "dune transects, not PDF",
            "dune transects, no PDF",
            "dune transects, except PDF",
            "dune transects, without PDF",
            "沙丘樣線，不要 PDF",
            "沙丘樣線，排除 PDF",
        )
        for query, trigger in product(queries, TEXT_TRIGGERS):
            with self.subTest(query=query, trigger=trigger):
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(
                        TurnRequest(query=query), trigger
                    )
                self.assertEqual("ok", result.status)
                expected = {"mode": "any", "include": [], "exclude": ["PDF"]}
                self.assertEqual(expected, result.state.formats.model_dump())
                applied = result.search.applied_conditions
                self.assertEqual(expected, applied.formats.model_dump())
                retrieve = next(p for op, p, _ in calls if op == "retrieve")
                self.assertEqual({"formats": expected}, retrieve["conditions"])

    async def test_uncertain_exclusion_is_disclosed_and_unapplied(self):
        queries = (
            "dune transects, maybe not PDF",
            "dune transects, I don't want PDF",
            "dune transects, avoid PDF",
            "沙丘樣線not PDF",
        )
        for query, trigger, has_other_filter in product(
            queries, TEXT_TRIGGERS, (False, True)
        ):
            with self.subTest(
                query=query, trigger=trigger, has_other_filter=has_other_filter
            ):
                if has_other_filter:
                    query += ", 2020 to 2022"
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(
                        TurnRequest(query=query, context=CONTEXT), trigger
                    )
                self.assertEqual(
                    "ok" if has_other_filter else "degraded", result.status
                )
                self.assertIsNone(result.state.formats)
                notice = " ".join([result.message, *result.notices])
                self.assertIn("PDF", notice)
                self.assertIn("未套用", notice)
                retrieve = next(p for op, p, _ in calls if op == "retrieve")
                expected = (
                    {"time": {"start": "2020-01-01", "end": "2022-12-31"}}
                    if has_other_filter
                    else {}
                )
                self.assertEqual(expected, retrieve["conditions"])

    async def test_checked_cpu_retrieval_excludes_the_requested_version(self):
        queries = (
            "Find Nova 5.0 flood tables, PDF only. Exclude 4.x builds.",
            "找 Nova 5.0 洪水表，只要 PDF，排除4.x版",
        )
        for query, trigger in product(queries, TEXT_TRIGGERS):
            with self.subTest(query=query, trigger=trigger):
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(
                        TurnRequest(query=query),
                        trigger,
                        titles=VERSION_TITLES,
                    )
                self.assertEqual("ok", result.status)
                self.assertEqual(
                    {VERSION_TITLES[0], VERSION_TITLES[2]},
                    {card.title for card in result.search.cards},
                )
                self.assertEqual(
                    ["已排除可從目錄辨識的指定版本：Nova 4.x。"],
                    result.notices,
                )
                self.assertEqual("not_run", result.search.rerank_status)
                self.assertNotIn("rerank", [op for op, _, _ in calls])

    async def test_conflicting_time_and_retention_leave_coverage_unapplied(
        self,
    ):
        queries = (
            "Estuary acoustics; 2017 to 2019; 2020 to 2022; XLSX only",
            "Estuary acoustics; retain the date range; "
            "clear the date filter; XLSX only",
            "Estuary acoustics; retain the coverage period? No. XLSX only",
            "找潮間帶藻類；保留時間；清除所有條件；只要 XLSX",
        )
        for query, trigger in product(queries, TEXT_TRIGGERS):
            with self.subTest(query=query, trigger=trigger):
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(
                        TurnRequest(query=query, state=prior_state(0)), trigger
                    )
                actual = next(p for op, p, _ in calls if op == "retrieve")
                self.assertEqual(
                    {"formats": formats(["XLSX"])}, actual["conditions"]
                )
                self.assertIsNone(result.state.time)
                self.assertEqual(1, len(result.notices))
                self.assertIn("年份或時間範圍", result.notices[0])

    async def test_format_conflict_does_not_discard_an_independent_time(self):
        queries = (
            "Estuary acoustics; XLSX only; any format will do; 2017 to 2019",
            "Estuary acoustics; XLSX only; exclude XLSX; 2017 to 2019",
            "潮間帶藻類；只要 XLSX？算了。2017 年到 2019 年",
        )
        for query, trigger in product(queries, TEXT_TRIGGERS):
            with self.subTest(query=query, trigger=trigger):
                with self.assertLogs("search.api.conversation.engine"):
                    result, calls = await run_case(
                        TurnRequest(query=query), trigger
                    )
                actual = next(p for op, p, _ in calls if op == "retrieve")
                self.assertEqual(
                    {"time": {"start": "2017-01-01", "end": "2019-12-31"}},
                    actual["conditions"],
                )
                self.assertEqual(1, len(result.notices))
                self.assertIn("未套用的條件：XLSX", result.notices[0])

    async def test_version_exclusions_are_atomic_and_report_the_exact_operands(
        self,
    ):
        titles = tuple(
            f"{edition} estuary acoustics"
            for edition in ("Mica 6.0", "Mica 5.6", "Mica 4.1", "Quartz 4.1")
        )
        cases = (
            ("exclude 4.1 releases", True),
            ("omit 4.1 releases", False),
            ("retain 5.x releases", False),
            ("4.1 releases", False),
        )
        for (tail, complete), trigger in product(cases, TEXT_TRIGGERS):
            with self.subTest(tail=tail, trigger=trigger):
                query = (
                    "Find Mica 6.0 estuary acoustics; XLSX only; exclude 5.x; "
                    f"{tail}"
                )
                with self.assertLogs("search.api.conversation.engine"):
                    result, _ = await run_case(
                        TurnRequest(query=query), trigger, titles=titles
                    )
                self.assertEqual(
                    {titles[0], titles[-1]} if complete else set(titles),
                    {card.title for card in result.search.cards},
                )
                self.assertEqual(
                    ["已排除可從目錄辨識的指定版本：Mica 5.x、Mica 4.1。"]
                    if complete
                    else ["未套用的條件：指定版本排除。"],
                    result.notices,
                )
                self.assertIsNone(result.followup_notice)

    async def test_prior_losses_and_current_omissions_share_one_notice(self):
        request = TurnRequest(
            query="Estuary acoustics; skip XLSX if practical; 2017 to 2019",
            state=prior_state(0),
        )
        for trigger in TEXT_TRIGGERS:
            with self.subTest(trigger=trigger):
                with self.assertLogs("search.api.conversation.engine"):
                    result, _ = await run_case(request, trigger)
                self.assertEqual("ok", result.status)
                self.assertEqual(1, len(result.notices))
                self.assertIn("未套用的條件：XLSX", result.notices[0])
                self.assertIn(
                    "上一輪的年份或時間範圍、檔案格式沒有沿用",
                    result.notices[0],
                )
                self.assertIsNone(result.followup_notice)

    async def test_version_notice_shares_the_response_with_other_notices(self):
        notices = ["甲。", "乙。", "丙。", "丁。"]
        request = TurnRequest(
            query="Find Mica 6.0 estuary acoustics; XLSX only; exclude 5.x"
        )
        with (
            patch(
                "search.api.conversation.notices.for_turn",
                return_value=notices,
            ),
            self.assertLogs("search.api.conversation.engine"),
        ):
            result, _ = await run_case(request, "queue-full")
        self.assertEqual("ok", result.status)
        self.assertEqual(
            ["甲。乙。丙。丁。已排除可從目錄辨識的指定版本：Mica 5.x。"],
            result.notices,
        )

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
