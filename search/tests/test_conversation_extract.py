"""Exercise the Read stage with synthetic conversation turns."""

import unittest
from dataclasses import FrozenInstanceError
from functools import cached_property
from itertools import product
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from search.api.conversation import engine, extract
from search.api.conversation.condition_edits import ConditionEditRequest
from search.api.conversation.engine import (
    LOGGER,
    UNAVAILABLE,
    ConversationEngine,
)
from search.api.conversation.public_replies import MESSAGES
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.shared.config import Settings
from search.catalog.errors import UnsafeQuery
from search.reranker.contract import rank_scores
from tests.support.dataset_fixtures import PLAN, ConversationFixture

pytestmark = pytest.mark.image

_EXCLUDED_REVERSED_RANGES = (
    "Exclude 2025 to 2024 H1",
    "Exclude 2025 to 2024 Q1",
    "排除2025年到2024年上半年",
    "排除2025年到2024年第1季",
)


class ReadTests(unittest.TestCase):
    def read_text(self, query, **kwargs):
        return extract.read(TurnRequest(query=query, **kwargs)).text

    def test_dates_and_ranges(self):
        for query in ("on 2019-04-19", "2019 年 4 月 19 日"):
            with self.subTest(query=query):
                dates = self.read_text(query).dates
                self.assertEqual("2019-04-19", dates.calendar.exact)
        for query, bounds in (
            ("April 2019 to May 2023", ("2019-04", "2023-05")),
            ("2019 年至 2023 年", ("2019", "2023")),
        ):
            with self.subTest(query=query):
                period = self.read_text(query).filters[0].period
                self.assertEqual(bounds, (period.start, period.end))
                with self.assertRaises(ValidationError):
                    period.start = None

    def test_quantity_years(self):
        for query in ("at least 2023 records", "至少 2023 筆資料"):
            with self.subTest(query=query):
                dates = self.read_text(query).dates
                self.assertIn("2023", dates.quantity_years)

    def test_filter_clause_extensions(self):
        for query in (
            "GeoJSON only, only .tiff files",
            "只要 GeoJSON，副檔名只要 .tiff",
        ):
            with self.subTest(query=query):
                text = self.read_text(query)
                self.assertEqual(
                    ((".tiff",), False), text.filters[-1].extension
                )

    def test_place_and_distance(self):
        for query in ("Tainan City", "臺南市"):
            with self.subTest(query=query):
                self.assertEqual(
                    "county:67000", self.read_text(query).filters[0].area
                )
        for query in ("within 7 km", "7 公里內"):
            with self.subTest(query=query):
                text = self.read_text(query)
                self.assertTrue(text.distance)
                self.assertTrue(text.empty_query)
                self.assertFalse(text.filter_only)

    def test_language_and_question(self):
        for query in ("How many nests were recorded?", "有幾個巢位？"):
            with self.subTest(query=query):
                self.assertTrue(
                    self.read_text(query).clauses.cues.value_question
                )
        english = self.read_text("find English datasets about birds")
        chinese = self.read_text("找中文的巢位調查")
        self.assertEqual(("English",), english.clauses.cues.language)
        self.assertEqual("zho", chinese.language)
        self.assertEqual("找巢位調查", chinese.query)

    def test_switch_and_retention(self):
        state = SearchState(topic="潮位觀測")
        chinese = self.read_text("改查果園清冊", state=state)
        english = self.read_text("switch to orchard inventories", state=state)
        self.assertEqual("果園清冊", chinese.clauses.topic_switch)
        self.assertEqual("orchard inventories", english.clauses.topic_switch)
        for query in ("retain the time filter", "時間條件保留"):
            with self.subTest(query=query):
                self.assertTrue(self.read_text(query).clauses.carries_time)

    def test_filter_only_and_structured_input(self):
        for query in ("PDF only", "只要 PDF"):
            with self.subTest(query=query):
                evidence = extract.read(
                    TurnRequest(query=query, map_area="county:67000")
                )
                self.assertTrue(evidence.text.filter_only)
                self.assertEqual("county:67000", evidence.filter_bar.map_area)
                self.assertIsNone(evidence.filter_bar.edit)
        structured = ConditionEditRequest(
            edit={"op": "repeat"},
            state=SearchState(topic="nest surveys"),
        )
        evidence = extract.read(structured)
        self.assertIsNone(evidence.text)
        self.assertEqual(structured.edit, evidence.filter_bar.edit)
        with self.assertRaises(FrozenInstanceError):
            evidence.text = None

    def test_read_fields_are_total_over_text_variants(self):
        queries = (
            "",
            " ",
            "!",
            "？！",
            "orchard surveys",
            "果園調查",
            "within 7 km",
            "7 公里內",
            "only .tiff files",
            "只要 .tiff 檔案",
            "Please write a poem, only .tiff files",
            "請寫一首詩，只要 .tiff 檔案",
            "April 2019 to May 2023",
            "2019 年至 2023 年",
            "May 2023 to April 2019",
            "2025 年至 2024 年",
            "August to May",
            "8 月到 5 月",
            "2024 年到 2025 年上半年",
            "2025 年到 2024 年第 1 季",
            "2024 Q1 to 2025 Q4",
            "2025 H2 to 2024 H1",
            "2024 年下半年",
            "2024 年第 4 季",
            "first half of 2024",
            "first quarter of 2024",
            *_EXCLUDED_REVERSED_RANGES,
            "after 9999",
            "民國 0 年",
            "2019-02-30",
            "改成 2024 年",
            "只要",
            "at least 2023 records",
            "至少 2023 筆資料",
        )
        endings = ("", ",", "，", ",,", "；", "、", "。")
        topics = ("", "orchard surveys", "果園調查")
        pending_queries = (None, "orchard surveys", "果園調查", "7 公里內")
        for query, ending, topic, pending in product(
            queries, endings, topics, pending_queries
        ):
            with self.subTest(
                query=query, ending=ending, topic=topic, pending=pending
            ):
                request = TurnRequest(
                    query="fixture seed",
                    state=SearchState(topic=topic),
                    pending=pending,
                ).model_copy(update={"query": query + ending})
                for text in (
                    extract.read(request).text,
                    extract.read_text(request),
                ):
                    self.assert_cached_fields(text)
                    self.assertEqual(not text.query, text.empty_query)

    def assert_cached_fields(self, text):
        filters = text.filters
        groups = (text, text.dates, text.files)
        if not isinstance(filters, extract.Unreadable):
            groups += filters
        for group in groups:
            for name, descriptor in vars(type(group)).items():
                if isinstance(descriptor, cached_property):
                    self.assertIs(getattr(group, name), getattr(group, name))

    def test_partial_year_guard_skips_rejected_or_non_time_wording(self):
        with patch.object(extract, "_civil_bounds") as bounds:
            for query in (
                *_EXCLUDED_REVERSED_RANGES,
                "整理 2024 年上半年",
                "整理 2024 年第 1 季",
            ):
                with self.subTest(query=query):
                    self.assertIsNone(self.read_text(query).dates.part_year)
        bounds.assert_not_called()
        self.assertEqual(
            ("2024-01-01", "2024-06-30"),
            self.read_text("2024年上半年").dates.part_year,
        )

    def test_parser_failures_are_cached_as_unreadable_evidence(self):
        cases = (
            ("closed_range_edit", "orchard surveys", None, "closed_switch"),
            (
                "format_replacement",
                "only PDF",
                "files",
                "standalone_replacement",
            ),
            ("literal_search_time", "2024年", "filters", "period"),
        )
        for parser, query, group, field in cases:
            with self.subTest(field=field):
                text = self.read_text(query)
                evidence = getattr(text, group) if group else text
                if group == "filters":
                    evidence = evidence[0]
                error = ValueError("synthetic parse error")
                with patch.object(extract, parser, side_effect=error) as read:
                    result = getattr(evidence, field)
                    self.assertIsInstance(result, extract.Unreadable)
                    self.assertIs(error, result.error)
                    self.assertIs(result, getattr(evidence, field))
                read.assert_called_once()

    def test_unreadable_evidence_rejects_direct_consumption(self):
        for kind in (ValueError, OverflowError, UnsafeQuery):
            error = kind("synthetic parse error")
            result = extract.Unreadable(error)
            for consume in (bool, iter):
                with self.subTest(kind=kind, consume=consume):
                    with self.assertRaisesRegex(TypeError, "read_value"):
                        consume(result)
            with self.assertRaises(kind) as caught:
                extract.read_value(result)
            self.assertIs(error, caught.exception)

    def test_read_records_empty_and_unreadable_fields(self):
        empty = TurnRequest(query="fixture").model_copy(update={"query": ""})
        text = extract.read(empty).text
        self.assertTrue(text.empty_query)
        self.assertEqual("unreadable", text.calendar.reason)
        self.assertEqual((), text.filters)
        for query in (
            "Please write a poem, only .tiff files,",
            "請寫一首詩，只要 .tiff 檔案，",
        ):
            with self.subTest(query=query):
                text = self.read_text(
                    query, state=SearchState(topic="orchards")
                )
                self.assertEqual(
                    extract.UnreadableClause(""), text.mixed_file_edit
                )

    def test_read_filter_bar_edits(self):
        edits = (
            {"op": "repeat"},
            {"op": "remove", "group": "place"},
            {"op": "add", "value": {"group": "place", "area": "county:67000"}},
            {
                "op": "choose",
                "choice": {
                    "time": {"start": "2023", "end": "2024"},
                    "format": "PDF",
                },
            },
        )
        for edit, topic in product(edits, ("orchard surveys", "果園調查")):
            with self.subTest(edit=edit, topic=topic):
                request = ConditionEditRequest(
                    edit=edit,
                    state=SearchState(topic=topic, place="county:63000"),
                )
                evidence = extract.read(request)
                self.assertIsNone(evidence.text)
                self.assertEqual(request.edit, evidence.filter_bar.edit)


class ReadOrderingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/unused"), Path("/unused"), True, 20
            ),
            self.backend,
        )

    async def test_distance_only_pending_reply_searches_pending_topic(self):
        for query, pending in (
            ("within 7 km", "orchard surveys"),
            ("7 公里內", "果園調查"),
        ):
            for topic in ("", pending):
                with self.subTest(query=query, committed=bool(topic)):
                    self.backend.calls.clear()
                    request = TurnRequest(
                        query=query,
                        pending=pending,
                        state=SearchState(topic=topic),
                    )
                    result = await self.engine.turn(request, "distance")
                    self.assertEqual("ok", result.status)
                    self.assertEqual(pending, result.state.topic)
                    self.assertIn(
                        "未套用的條件：附近或距離篩選。", result.notices
                    )
                    operations = [op for op, _, _ in self.backend.calls]
                    self.assertEqual("scope", operations[0])
                    self.assertIn("retrieve", operations)
                    self.assertNotIn("conversation_plan", operations)

    async def test_scope_precedes_unreadable_mixed_file_clause(self):
        request_id = "mixed-clause"
        for query in (
            "orchard surveys, only .tiff files,",
            "只要 .tiff 檔案，",
        ):
            for verdict, status, reason, message in (
                (
                    "out_of_scope",
                    "rejected",
                    "off_topic",
                    MESSAGES["off_topic"],
                ),
                ("search", "unavailable", "none", UNAVAILABLE),
            ):
                with self.subTest(query=query, verdict=verdict):
                    self.backend.calls.clear()
                    self.backend.scope = {"decision": verdict}
                    request = TurnRequest(
                        query=query, state=SearchState(topic="orchard surveys")
                    )
                    if verdict == "search":
                        with self.assertLogs(LOGGER, "WARNING") as captured:
                            result = await self.engine.turn(
                                request, request_id
                            )
                        self.assertEqual(
                            [
                                f"WARNING:{LOGGER.name}:conversation_failed "
                                f"request_id={request_id} "
                                "stage=scope kind=ValueError"
                            ],
                            captured.output,
                        )
                    else:
                        with self.assertNoLogs(LOGGER, "WARNING"):
                            result = await self.engine.turn(
                                request, request_id
                            )
                    self.assertEqual(status, result.status)
                    self.assertEqual(reason, result.reason)
                    self.assertEqual(message, result.message)
                    self.assertEqual(request.state, result.state)
                    self.assertEqual(
                        ["scope"], [op for op, _, _ in self.backend.calls]
                    )

    def use_low_relevance(self):
        call = self.backend.call

        async def low_relevance(operation, payload, timeout):
            result = await call(operation, payload, timeout)
            if operation == "rerank":
                return rank_scores([-15.0] * len(payload["passages"]))
            return result

        self.enterContext(patch.object(self.backend, "call", low_relevance))

    def operations(self):
        return [op for op, _, _ in self.backend.calls]

    async def test_unreadable_file_residual_does_not_abort_search(self):
        self.use_low_relevance()
        self.enterContext(
            patch.object(engine, "_catalog_subject", return_value=True)
        )
        for query, topic, missing_topic in (
            ("dune transects, only PDF", "dune transects", True),
            ("沙丘樣線，只要 PDF", "沙丘樣線", True),
            ("find dune transects", "dune transects", False),
            ("請找沙丘樣線", "沙丘樣線", False),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = (
                    {
                        **PLAN,
                        "action": "clarify",
                        "topic": None,
                        "reason": "missing_topic",
                    }
                    if missing_topic
                    else {**PLAN, "topic": topic}
                )
                read_stages = []

                def reject_residual(_):
                    read_stages.append(self.operations())
                    raise ValueError("synthetic file residual failure")

                residual = extract._read_field(reject_residual)
                residual.__set_name__(extract.FileEvidence, "residual")
                with (
                    patch.object(extract.FileEvidence, "residual", residual),
                    self.assertNoLogs(LOGGER, "WARNING"),
                ):
                    result = await self.engine.turn(
                        TurnRequest(query=query), "file-residual"
                    )
                self.assertEqual("ok", result.status)
                self.assertEqual(0, result.search.relevant_count)
                self.assertTrue(read_stages)
                self.assertIn("conversation_plan", read_stages[0])
                self.assertEqual(
                    not missing_topic, "retrieve" in read_stages[0]
                )
                self.assertIn("retrieve", self.operations())

    async def test_unreadable_cue_query_is_read_again_after_retrieval(self):
        self.use_low_relevance()
        state = SearchState(topic="salt marsh surveys")
        read_cue = extract.cue_text
        for query, persistent in product(
            (
                "change dates to 2024-02-30, only .tiff files",
                "日期改成 2024-02-30，只要 .tiff 檔案",
            ),
            (False, True),
        ):
            with self.subTest(query=query, persistent=persistent):
                self.backend.calls.clear()
                attempts = []
                req = TurnRequest(query=query, state=state)

                def fail_after_retrieval(request, waived):
                    if (
                        request.query == req.query
                        and "rerank" in self.operations()
                    ):
                        attempts.append(request.query)
                        if persistent or len(attempts) == 1:
                            raise ValueError("synthetic cue read failure")
                    return read_cue(request, waived)

                with patch.object(
                    extract, "cue_text", side_effect=fail_after_retrieval
                ):
                    if persistent:
                        with self.assertLogs(LOGGER, "WARNING") as captured:
                            result = await self.engine.turn(req, "cue-retry")
                        self.assertEqual("unavailable", result.status)
                        self.assertIn(
                            "stage=retrieval_pipeline kind=ValueError",
                            captured.output[0],
                        )
                    else:
                        with self.assertNoLogs(LOGGER, "WARNING"):
                            result = await self.engine.turn(req, "cue-retry")
                        self.assertEqual("ok", result.status)
                        self.assertEqual(0, result.search.relevant_count)
                self.assertEqual([req.query, req.query], attempts)

    async def test_unreadable_raw_time_preserves_parser_error(self):
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "time_op": "set",
            "time": {"start": "2021-04", "end": "2021-04"},
        }
        state = SearchState(
            topic="salt marsh surveys",
            time={"start": "2021", "end": "2021"},
        )
        read_wording = extract.time_wording
        for query, kind in product(
            (
                "Salt marsh surveys 《Spring 2021 tidal flat maps》",
                "鹽沼測量《2021 年春季潮灘圖》",
            ),
            (ValueError, TypeError, OverflowError, UnsafeQuery),
        ):
            with self.subTest(query=query, kind=kind):
                error = kind("synthetic raw time wording failure")

                def reject_raw_wording(wording, raw=query, failure=error):
                    if wording == raw:
                        raise failure
                    return read_wording(wording)

                self.backend.calls.clear()
                request = TurnRequest(query=query, state=state)
                with patch.object(
                    extract, "time_wording", side_effect=reject_raw_wording
                ):
                    await self.assert_raw_time_failure(request, error)
                self.assertEqual(
                    ["scope", "conversation_plan"], self.operations()
                )

    async def assert_raw_time_failure(self, request, error):
        kind = type(error)
        if isinstance(error, (OverflowError, UnsafeQuery)):
            with (
                self.assertNoLogs(LOGGER, "WARNING"),
                self.assertRaises(kind) as caught,
            ):
                await self.engine.turn(request, "raw-time")
            self.assertIs(error, caught.exception)
            return
        with self.assertLogs(LOGGER, "WARNING") as captured:
            result = await self.engine.turn(request, "raw-time")
        self.assertEqual("unavailable", result.status)
        self.assertEqual(UNAVAILABLE, result.message)
        self.assertEqual(request.state, result.state)
        self.assertEqual(
            [
                f"WARNING:{LOGGER.name}:conversation_failed "
                "request_id=raw-time stage=conversation_plan "
                f"kind={kind.__name__}"
            ],
            captured.output,
        )

    async def test_civil_refinement_reads_the_period_again_after_planning(
        self,
    ):
        self.backend.plan = {**PLAN, "action": "refine", "topic": None}
        state = SearchState(
            topic="dune transects", time={"start": "2021", "end": "2021"}
        )
        read_addition = extract.period_addition
        for query in ("Keep looking for dune transects", "繼續查沙丘樣線"):
            with self.subTest(query=query):
                self.backend.calls.clear()
                after_planning = []

                def fail_late(text):
                    if "conversation_plan" in self.operations():
                        after_planning.append(text)
                        raise ValueError("synthetic period addition failure")
                    return read_addition(text)

                with (
                    patch.object(
                        extract, "period_addition", side_effect=fail_late
                    ),
                    self.assertNoLogs(LOGGER, "WARNING"),
                ):
                    result = await self.engine.turn(
                        TurnRequest(query=query, state=state),
                        "civil-refinement",
                    )
                self.assertEqual([query], after_planning)
                self.assertEqual("ok", result.status)
                self.assertEqual(state.time, result.state.time)
                self.assertEqual(
                    ["未套用的條件：未能確定的搜尋期間。"], result.notices
                )

    async def test_excluded_reversed_ranges_keep_search_and_notice(self):
        self.backend.plan = {**PLAN, "action": "refine", "topic": None}
        for query in _EXCLUDED_REVERSED_RANGES:
            with self.subTest(query=query):
                self.backend.calls.clear()
                request = TurnRequest(
                    query=query,
                    state={
                        "topic": "orchard surveys",
                        "time": {"start": "2021", "end": "2021"},
                    },
                )
                result = await self.engine.turn(request, "excluded-range")
                self.assertEqual("ok", result.status)
                self.assertEqual(request.state.time, result.state.time)
                self.assertIn(
                    "未套用的條件：排除 2024～2025 年。", result.notices
                )
                operations = [op for op, _, _ in self.backend.calls]
                self.assertEqual(
                    ["scope", "conversation_plan"], operations[:2]
                )
                self.assertIn("retrieve", operations)

    async def test_excluded_reversed_ranges_keep_shown_record_scope(self):
        for query, decision in product(
            _EXCLUDED_REVERSED_RANGES, ("unsafe", "out_of_scope")
        ):
            with self.subTest(query=query, decision=decision):
                self.backend.calls.clear()
                self.backend.scope = {"decision": decision}
                request = TurnRequest(
                    query=query,
                    state={
                        "topic": "orchard surveys",
                        "time": {"start": "2021", "end": "2021"},
                    },
                    previous_dataset_ids=[
                        "00000000-0000-0000-0000-000000000001"
                    ],
                )
                result = await self.engine.turn(
                    request, "shown-excluded-range"
                )
                reason = "unsafe" if decision == "unsafe" else "off_topic"
                self.assertEqual(
                    ("rejected", reason), (result.status, result.reason)
                )
                self.assertEqual(
                    ["scope"], [op for op, _, _ in self.backend.calls]
                )

    async def test_unreadable_followup_switch_is_consumed_after_scope(self):
        request = TurnRequest(query="orchard surveys")
        with patch.object(
            extract, "_read_closed_switch", side_effect=ValueError("synthetic")
        ) as read:
            self.backend.scope = {"decision": "unsafe"}
            result = await self.engine.turn(request, "unsafe")
            self.assertEqual(
                ("rejected", "unsafe"), (result.status, result.reason)
            )
            self.assertEqual(
                ["scope"], [op for op, _, _ in self.backend.calls]
            )
            read.assert_not_called()

            self.backend.scope = {"decision": "search"}
            self.backend.calls.clear()
            result = await self.engine.turn(request, "unreadable")
            self.assertEqual(
                ("unavailable", "none"), (result.status, result.reason)
            )
            self.assertEqual(
                ["scope"], [op for op, _, _ in self.backend.calls]
            )
            read.assert_called_once()
